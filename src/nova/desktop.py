"""Local JSON-lines desktop bridge assembly container. stdout is reserved for protocol replies."""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from pathlib import Path
import sys
from typing import Any

from nova.app import build_parser
from nova.bridge import BridgeRegistry, BridgeRuntime, DomainEventBus, LegacyCompatTable, Principal
from nova.bridge.plugins import register_default_plugins
from nova.bridge import session_ops
from nova.bridge.session_ops import clipboard_files  # noqa: F401  (re-exported for compat)
from nova.bridge_policy import DelegationParentCache
from nova.config import parse_args
from nova.delegation.settlement import recover_application
from nova.directories import state_database
from nova.execution import ExecutionHost
from nova.runtime import make_controller, make_model
from nova.store.lock import HomeLock, HomeLockedError
from nova.store.sqlite import Store


class DesktopBridge:
    """Thin assembly container wiring Store, ExecutionHost, BridgeRegistry, and BridgeRuntime."""

    RUNTIME_BOOL_KEYS = (
        'enable_file_writes', 'enable_code_run', 'enable_web', 'enable_gui',
        'subagent_host_execute', 'auto_project_rules', 'enable_automation',
        'enable_workbench', 'enable_projects', 'enable_skills', 'enable_codegraph_plugin',
    )
    RUNTIME_EXTRA_KEYS = (
        'default_approval_mode', 'file_scope', 'trusted_paths',
        'default_subagent_mode', 'default_subagent_model',
    )
    _RUNTIME_BOOL_KEYS = RUNTIME_BOOL_KEYS
    _RUNTIME_EXTRA_KEYS = RUNTIME_EXTRA_KEYS
    DEFAULT_MAX_IDLE_CONTROLLERS = 32

    def __init__(self, store, args, demo=False):
        self.store, self.args, self.demo = store, args, demo
        raw_max_idle = getattr(args, 'max_idle_controllers', self.DEFAULT_MAX_IDLE_CONTROLLERS)
        if raw_max_idle is not None and (
            isinstance(raw_max_idle, bool) or not isinstance(raw_max_idle, int) or raw_max_idle < 0
        ):
            raise ValueError('max_idle_controllers must be a non-negative integer or None')
        self._max_idle_controllers: int | None = raw_max_idle
        self._load_runtime_options()
        from nova.credential_vault import vault_for

        self.credential_vault = vault_for(args) if getattr(args, 'home', None) is not None else None
        if self.credential_vault is not None:
            args.credential_vault = self.credential_vault
        self.host = ExecutionHost()
        from nova.extensions import CODEGRAPH_EXTENSION_ID, ExtensionManager

        self.extensions = ExtensionManager(self.args)
        self.codegraph = None
        self._codegraph_host_unsub = None

        async def _before_codegraph_ext_mutate():
            if self.codegraph is not None:
                await self.codegraph.stop_active_jobs()

        def _after_codegraph_ext_change(_action: str):
            if self.codegraph is not None:
                self.codegraph.on_writer_changed()

        self.extensions.register_hooks(
            CODEGRAPH_EXTENSION_ID,
            before_mutate=_before_codegraph_ext_mutate,
            after_change=_after_codegraph_ext_change,
        )
        if getattr(self.args, 'enable_codegraph_plugin', False):
            self._init_codegraph()
        self.controllers = self.host.controllers
        self.tasks = self.host.tasks
        self.errors = self.host.errors
        self._serving = False
        self.automation = None
        if getattr(self.args, 'enable_automation', False):
            from nova.automation.service import AutomationHost

            self.automation = AutomationHost(self)
        self.novalink = None
        self.workbench = None
        self._mutation_lock = None
        self._config_generation = 0
        self._compacting_sessions = set()
        self._background_managers = {}
        self._idle_trim_task: asyncio.Task | None = None
        self._idle_trim_host_unsub = self.host.subscribe(self._on_host_settled)
        self.event_bus = DomainEventBus(store)
        self.bridge_registry = BridgeRegistry()
        self.legacy_compat = LegacyCompatTable()
        self.bridge_runtime = BridgeRuntime(self, self.bridge_registry, self.event_bus)
        self._last_watermark_check = 0.0
        self._retention_host_unsub = self.host.subscribe(self._on_retention_run_finished)
        register_default_plugins(self.bridge_registry, self.legacy_compat)

    def _get_mutation_lock(self):
        if self._mutation_lock is None:
            self._mutation_lock = asyncio.Lock()
        return self._mutation_lock

    def mutation_lock(self):
        return self._get_mutation_lock()

    @property
    def is_serving(self) -> bool:
        return bool(self._serving)

    @property
    def compacting_sessions(self) -> set[str]:
        return self._compacting_sessions

    def runtime_options_path(self):
        cfg = getattr(self.args, 'config_dir', None)
        return Path(cfg) / 'desktop_runtime.json' if cfg is not None else None

    _runtime_options_path = runtime_options_path

    def default_approval_mode(self):
        mode = getattr(self.args, 'default_approval_mode', None) or getattr(self.args, 'approval_mode', 'trusted')
        return mode if mode in ('trusted', 'auto') else 'trusted'

    _default_approval_mode = default_approval_mode

    def _default_subagent_mode(self):
        mode = getattr(self.args, 'default_subagent_mode', None)
        return mode if mode in ('off', 'auto') else 'auto'

    def _resolve_default_subagent_spec(self, model):
        profile_id = getattr(self.args, 'default_subagent_model', None)
        if profile_id and getattr(self.args, 'config_dir', None) is not None:
            try:
                from nova.model.profiles import load_model_config
                from nova.model.resolve import resolve_model

                return resolve_model(load_model_config(self.args.config_dir), profile_id=profile_id)
            except Exception:
                pass
        return getattr(model, 'spec', None)

    def _load_runtime_options(self):
        if not hasattr(self.args, 'subagent_host_execute'):
            self.args.subagent_host_execute = True
        if not hasattr(self.args, 'auto_project_rules'):
            self.args.auto_project_rules = True
        path = self._runtime_options_path()
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for key in self._RUNTIME_BOOL_KEYS:
            if isinstance(data.get(key), bool):
                setattr(self.args, key, data[key])
        if data.get('default_approval_mode') in ('trusted', 'auto'):
            self.args.default_approval_mode = data['default_approval_mode']
        elif data.get('default_approval_mode') == 'smart':
            self.args.default_approval_mode = 'trusted'
        if data.get('default_subagent_mode') in ('off', 'auto'):
            self.args.default_subagent_mode = data['default_subagent_mode']
        elif data.get('default_subagent_mode') == 'explicit':
            self.args.default_subagent_mode = 'auto'
        if data.get('default_subagent_model') is None or isinstance(data.get('default_subagent_model'), str):
            val = (data.get('default_subagent_model') or '').strip()
            self.args.default_subagent_model = val or None
        if data.get('file_scope') in ('workspace', 'trusted_paths', 'full'):
            self.args.file_scope = data['file_scope']
        if isinstance(data.get('trusted_paths'), list) and all(isinstance(x, str) for x in data['trusted_paths']):
            self.args.trusted_paths = [x for x in data['trusted_paths'] if x.strip()]

    def current_runtime_options(self):
        return {
            'enable_file_writes': bool(getattr(self.args, 'enable_file_writes', False)),
            'enable_code_run': bool(getattr(self.args, 'enable_code_run', True)),
            'enable_web': bool(getattr(self.args, 'enable_web', False)),
            'enable_gui': bool(getattr(self.args, 'enable_gui', False)),
            'subagent_host_execute': bool(getattr(self.args, 'subagent_host_execute', True)),
            'auto_project_rules': bool(getattr(self.args, 'auto_project_rules', True)),
            'enable_automation': bool(getattr(self.args, 'enable_automation', False)),
            'enable_workbench': bool(getattr(self.args, 'enable_workbench', False)),
            'enable_projects': bool(getattr(self.args, 'enable_projects', False)),
            'enable_skills': bool(getattr(self.args, 'enable_skills', False)),
            'enable_codegraph_plugin': bool(getattr(self.args, 'enable_codegraph_plugin', False)),
            'default_approval_mode': self.default_approval_mode(),
            'default_subagent_mode': self._default_subagent_mode(),
            'default_subagent_model': getattr(self.args, 'default_subagent_model', None),
            'file_scope': getattr(self.args, 'file_scope', 'workspace') or 'workspace',
            'trusted_paths': [str(p) for p in (getattr(self.args, 'trusted_paths', ()) or ())],
        }

    _current_runtime_options = current_runtime_options

    def features(self):
        return {
            'automation': bool(getattr(self.args, 'enable_automation', False)),
            'workbench': bool(getattr(self.args, 'enable_workbench', False)),
            'projects': bool(getattr(self.args, 'enable_projects', False)),
            'skills': bool(getattr(self.args, 'enable_skills', False)),
            'codegraph': bool(getattr(self.args, 'enable_codegraph_plugin', False)),
        }

    _features = features

    def _on_codegraph_run_finished(self, session):
        cg = self.codegraph
        if cg is not None:
            cg.notify_run_finished(session)

    def retention_policy(self) -> dict:
        from nova.model.schema import normalize_retention_config
        cfg_dir = getattr(self.args, 'config_dir', None)
        if cfg_dir is not None:
            settings_path = Path(cfg_dir) / 'settings.toml'
            if settings_path.is_file():
                try:
                    from nova.model.settings import read_config
                    cfg = read_config(cfg_dir)
                    return normalize_retention_config(cfg.get('settings', {}).get('retention'))
                except Exception:
                    pass
        return normalize_retention_config(getattr(self.args, 'retention', None))

    def _has_active_work(self) -> bool:
        return bool(self._compacting_sessions) or any(self.busy(sid) for sid in list(self.controllers))

    def run_idle_maintenance(self, *, force_watermark_only: bool = False) -> dict | None:
        """Run bounded deterministic storage maintenance when idle (no LLM, owner thread)."""
        if self.demo or self._has_active_work():
            return None
        policy = self.retention_policy()
        if not policy.get('enabled', True):
            return None
        from nova.store.lifecycle import run_maintenance, storage_status
        data_dir = getattr(self.args, 'data_dir', None)
        temp_dir = getattr(self.args, 'temp_dir', None)
        if force_watermark_only:
            cap_mib = int(policy.get('max_storage_mib') or 0)
            if cap_mib <= 0:
                return None
            cur_bytes = storage_status(self.store, data_dir=data_dir, temp_dir=temp_dir)['managed_state_bytes']
            if cur_bytes <= cap_mib * 1024 * 1024:
                return None
        try:
            report = run_maintenance(
                self.store,
                policy,
                data_dir=data_dir,
                temp_dir=temp_dir,
                apply=True,
            )
        except Exception as exc:
            with contextlib.suppress(OSError):
                sys.stderr.write(f'[nova.desktop] idle maintenance failed: {type(exc).__name__}: {exc}\n')
                sys.stderr.flush()
            return None
        changed = bool(
            report.get('total_reclaimed_bytes', 0) > 0
            or report.get('trash', {}).get('purged_roots', 0) > 0
            or report.get('warm', {}).get('sessions', 0) > 0
            or report.get('checkpoints', {}).get('released_checkpoints', 0) > 0
        )
        if changed:
            self.event_bus.publish(
                'storage', 'updated',
                {'reason': 'idle_maintenance', 'reclaimed_bytes': int(report.get('total_reclaimed_bytes', 0))},
                defer_if_in_transaction=False,
            )
            if report.get('trash', {}).get('purged_roots', 0) > 0 or report.get('cold', {}).get('archived'):
                self.event_bus.publish(
                    'sessions.list', 'updated',
                    {'reason': 'maintenance'},
                    defer_if_in_transaction=False,
                )
        return report

    def _on_retention_run_finished(self, _session):
        import time as _time
        if self.demo or not self._serving:
            return
        now_m = _time.monotonic()
        if now_m - self._last_watermark_check < 600.0:
            return
        self._last_watermark_check = now_m
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            loop.call_soon(lambda: self.run_idle_maintenance(force_watermark_only=True))

    def _init_codegraph(self):
        from nova.project.codegraph import ProjectCodeGraph

        self.codegraph = ProjectCodeGraph(self.store, self.args)
        self._codegraph_host_unsub = self.host.subscribe(self._on_codegraph_run_finished)

    async def sync_codegraph(self):
        if getattr(self.args, 'enable_codegraph_plugin', False):
            if self.codegraph is None:
                self._init_codegraph()
        elif self.codegraph is not None:
            unsub, self._codegraph_host_unsub = self._codegraph_host_unsub, None
            if callable(unsub):
                unsub()
            cg, self.codegraph = self.codegraph, None
            await cg.close()

    _sync_codegraph = sync_codegraph

    async def sync_workbench(self):
        if not getattr(self.args, 'enable_workbench', False) and self.workbench is not None:
            wb, self.workbench = self.workbench, None
            await wb.close()
        if self.novalink is not None and hasattr(self.novalink, 'sync_workloads'):
            await self.novalink.sync_workloads()

    _sync_workbench = sync_workbench

    async def sync_automation(self):
        if getattr(self.args, 'enable_automation', False):
            if self.automation is None:
                from nova.automation.service import AutomationHost

                self.automation = AutomationHost(self)
                if self._serving:
                    self.automation.start()
        elif self.automation is not None:
            host, self.automation = self.automation, None
            await host.close()

    _sync_automation = sync_automation

    async def _discard_idle_controllers(self):
        self._config_generation += 1
        for sid in list(self.controllers):
            if not self.busy(sid) and sid not in self._compacting_sessions:
                await self.host.discard(sid)
        await self.prune_idle_background_managers()

    async def invalidate_idle_controllers(self):
        """Increment config generation and discard all idle controllers (delegates to _discard_idle_controllers)."""
        await self._discard_idle_controllers()

    def detach_idle_overflow(self, *, exclude=()) -> list:
        """Detach oldest idle controllers above the host's idle cache cap without yielding."""
        if self._max_idle_controllers is None:
            return []
        protected = set(self._compacting_sessions)
        protected.update(exclude)
        return self.host.detach_idle_overflow(self._max_idle_controllers, exclude=protected)

    def _on_host_settled(self, _session: str) -> None:
        """Trigger post-idle overflow trimming when a busy run finishes above the idle cap."""
        if (
            self._max_idle_controllers is None
            or getattr(self.host, '_closed', False)
            or len(self.controllers) <= self._max_idle_controllers
        ):
            return
        if self._idle_trim_task is not None and not self._idle_trim_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._trim_idle_controllers())
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        self._idle_trim_task = task

    async def _trim_idle_controllers(self) -> None:
        try:
            while self._max_idle_controllers is not None and not getattr(self.host, '_closed', False):
                async with self.mutation_lock():
                    if getattr(self.host, '_closed', False):
                        return
                    evicted = self.detach_idle_overflow()
                if not evicted:
                    return
                await self.release_detached_controllers(evicted, best_effort=True)
        finally:
            self._idle_trim_task = None

    async def discard_controller(self, session: str) -> None:
        """Discard one idle controller and prune its empty session BackgroundJobManager."""
        try:
            await self.host.discard(session)
        finally:
            await self.prune_idle_background_managers([session])

    async def release_detached_controllers(self, controllers, *, best_effort: bool = False) -> None:
        """Release detached controllers and prune any empty background managers they no longer reference."""
        items = [ctrl for ctrl in controllers if ctrl is not None]
        if not items:
            return
        sessions = [getattr(ctrl, 'session', None) for ctrl in items]
        try:
            await self.host.release_many(items)
        except Exception as exc:
            if not best_effort:
                raise
            try:
                sys.stderr.write(
                    f'[nova.desktop] idle controller eviction cleanup failed: {type(exc).__name__}: {exc}\n'
                )
                sys.stderr.flush()
            except OSError:
                pass
        finally:
            await self.prune_idle_background_managers([sid for sid in sessions if sid is not None])

    def sync_idle_session_models(self, request: dict) -> tuple[int, list[str]]:
        """Refresh idle session model bindings and return ``(updated_count, affected_session_ids)``."""
        count = self._sync_idle_session_models(request)
        affected = list(getattr(self, '_last_synced_session_ids', ()) or ())
        return count, affected

    def capture_receipt_checkpoint(self) -> tuple[dict, dict, dict, dict]:
        """Snapshot in-memory host state so rolled-back idempotent DB transactions restore cleanly in place."""
        before_errors = dict(self.errors)
        before_tasks = dict(self.tasks)
        before_controllers = dict(self.controllers)
        states = {
            key: (
                ctrl.receipt_checkpoint() if hasattr(ctrl, 'receipt_checkpoint') else None,
                ctrl.model.receipt_checkpoint()
                if (self.demo and hasattr(getattr(ctrl, 'model', None), 'receipt_checkpoint'))
                else None,
            )
            for key, ctrl in before_controllers.items()
        }
        return before_errors, before_tasks, before_controllers, states

    def restore_receipt_checkpoint(self, snap: tuple[dict, dict, dict, dict]) -> None:
        """Restore in-memory host dictionaries in place (preserving ExecutionHost dict identity)."""
        before_errors, before_tasks, before_controllers, states = snap
        for sid, task in tuple(self.tasks.items()):
            if task is not before_tasks.get(sid):
                task.cancel()
        self.errors.clear()
        self.errors.update(before_errors)
        self.tasks.clear()
        self.tasks.update(before_tasks)
        self.controllers.clear()
        self.controllers.update(before_controllers)
        for key, (checkpoint, replies) in states.items():
            ctrl = self.controllers.get(key)
            if ctrl is None:
                continue
            if checkpoint is not None:
                ctrl.restore_receipt_checkpoint(checkpoint)
            if self.demo and replies is not None:
                ctrl.model.restore_receipt_checkpoint(replies)

    def busy(self, session):
        return self.host.busy(session)

    def background_manager(self, session):
        """Session-owned background job manager surviving idle Controller rebuilds."""
        from nova.tools.background import BackgroundJobManager

        mgr = self._background_managers.get(session)
        if mgr is None or getattr(mgr, '_closed', False):
            mgr = BackgroundJobManager(session=session)
            self._background_managers[session] = mgr
        return mgr

    def running_background_jobs(self, session=None) -> int:
        if session is not None:
            mgr = self._background_managers.get(session)
            return mgr.active_count() if mgr is not None else 0
        return sum(mgr.active_count() for mgr in self._background_managers.values())

    async def close_session_background_jobs(self, session) -> None:
        mgr = self._background_managers.pop(session, None)
        if mgr is not None:
            await mgr.aclose()

    async def prune_idle_background_managers(self, sessions=None) -> None:
        """Drop empty BackgroundJobManagers whose session has no active controller and no tracked jobs."""
        targets = list(self._background_managers) if sessions is None else list(dict.fromkeys(sessions))
        for sid in targets:
            if sid in self.controllers:
                continue
            mgr = self._background_managers.get(sid)
            if mgr is None:
                continue
            has_jobs = getattr(mgr, 'has_jobs', None)
            if callable(has_jobs) and has_jobs():
                continue
            if not callable(has_jobs) and (getattr(mgr, '_jobs', None) or getattr(mgr, '_reserved', 0)):
                continue
            self._background_managers.pop(sid, None)
            try:
                await mgr.aclose()
            except Exception:
                pass

    async def close_all_background_jobs(self) -> None:
        managers = list(self._background_managers.values())
        self._background_managers.clear()
        failures = []
        for mgr in managers:
            try:
                await mgr.aclose()
            except Exception as exc:
                failures.append(exc)
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup('Background job shutdown failed', failures)

    def _make_model(self, *args, **kwargs):
        return make_model(*args, **kwargs)

    def _make_controller(self, *args, **kwargs):
        if 'background_manager' not in kwargs and len(args) >= 4:
            session_id = args[1]
            run_args = args[3]
            if getattr(run_args, 'enable_code_run', True):
                kwargs['background_manager'] = self.background_manager(session_id)
        return make_controller(*args, **kwargs)

    # Thin read/helper facades preserved for DesktopPortal, NovaLinkPlugin, and legacy test callers.
    _attachment_service = session_ops.attachment_service
    _require_active_session = session_ops.require_active_session
    _other_active_session = session_ops.other_active_session
    _sync_idle_session_models = session_ops.sync_idle_session_models
    sidebar_status = session_ops.sidebar_status
    model_settings = session_ops.model_settings
    selection_spec = session_ops.selection_spec
    select_model = session_ops.select_model
    page_limit = staticmethod(session_ops.page_limit)
    event_cursor = staticmethod(session_ops.event_cursor)
    workspace_path = staticmethod(session_ops.workspace_path)
    maintenance_warning = session_ops.maintenance_warning
    controls = session_ops.controls
    message_rows = session_ops.message_rows
    projection = session_ops.projection
    history = session_ops.history
    snapshot = session_ops.snapshot
    sync = session_ops.sync
    sidebar_data = session_ops.sidebar_data

    async def handle(self, request, *, staged_uploads=None, require_globally_idle=False, receipt_scope=None):
        op = request.get('op')
        if isinstance(op, str) and op in self.bridge_registry.ops:
            owner = receipt_scope if isinstance(receipt_scope, str) else None
            surface = 'remote' if owner is not None else 'desktop'
            raw_args = request.get('args')
            if raw_args is None:
                raw_args = {k: v for k, v in request.items() if k not in ('op', 'submission_id', 'idempotency_key')}
            idem = request.get('idempotency_key') or request.get('submission_id')
            extras = {
                'staged_uploads': staged_uploads,
                'require_globally_idle': require_globally_idle,
            }
            return await self.bridge_runtime.call(
                op,
                raw_args,
                principal=Principal(surface=surface, owner=owner, client=surface),
                idempotency_key=idem,
                extras=extras,
            )
        if isinstance(op, str) and self.legacy_compat.has(op):
            handled, result = await self.legacy_compat.dispatch(
                self.bridge_runtime,
                op,
                request,
                staged_uploads=staged_uploads,
                require_globally_idle=require_globally_idle,
                receipt_scope=receipt_scope,
            )
            if handled:
                return result
        if isinstance(op, str) and op.startswith('credentials_'):
            from nova.credential_vault import VaultError

            raise VaultError('Unknown credential operation')
        raise ValueError('Unknown desktop operation')

    async def start_novalink_if_enabled(self):
        if self.demo or getattr(self.args, 'home', None) is None:
            return False
        path = Path(self.args.home) / 'novalink_identity.json'
        if not path.is_file():
            return False
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(raw, dict) or raw.get('enabled') is not True or raw.get('auto_connect') is not True:
            return False
        if self.novalink is None:
            try:
                from nova.novalink_plugin import NovaLinkPlugin
            except ImportError:
                return False
            self.novalink = NovaLinkPlugin(self)
        return await self.novalink.auto_connect_on_startup()

    async def close(self):
        async def _safe_close(label, fn):
            try:
                res = fn()
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                try:
                    sys.stderr.write(f'[nova.desktop] close {label} failed: {type(exc).__name__}: {exc}\n')
                    sys.stderr.flush()
                except OSError:
                    pass

        def _close_browser():
            from nova.tools.web import close_browser_bridge

            return close_browser_bridge()

        await _safe_close('bridge_runtime', self.bridge_runtime.close_all)
        if self._idle_trim_host_unsub is not None:
            unsub, self._idle_trim_host_unsub = self._idle_trim_host_unsub, None
            unsub()
        if self._idle_trim_task is not None:
            trim_task = self._idle_trim_task
            await _safe_close('idle_trim', lambda: trim_task)
        if self.workbench is not None:
            await _safe_close('workbench', self.workbench.close)
        if self.novalink is not None:
            await _safe_close('novalink', self.novalink.close)
        if self._codegraph_host_unsub is not None:
            unsub, self._codegraph_host_unsub = self._codegraph_host_unsub, None
            unsub()
        if self.codegraph is not None:
            await _safe_close('codegraph', self.codegraph.close)
        if self.automation is not None:
            await _safe_close('automation', self.automation.close)
        if self.credential_vault is not None:
            await _safe_close('credential_vault', self.credential_vault.lock)
        await _safe_close('browser_bridge', _close_browser)
        await _safe_close('host', lambda: self.host.aclose(grace=8))
        await _safe_close('background_jobs', self.close_all_background_jobs)


def event_notifications(store, bridge, write_packet):
    """Coalesce committed changes and in-memory control transitions; zero polling for idle sessions."""
    dirty = {}
    child_dirty_parents = set()
    changed = asyncio.Event()
    parent_cache = DelegationParentCache(store)

    def committed(session, seq):
        parent_id = parent_cache.parent_for(session)
        if parent_id is not None:
            child_dirty_parents.add(parent_id)
            changed.set()
            return
        dirty[session] = max(seq, dirty.get(session, 0))
        changed.set()

    def host_settled(session):
        dirty[session] = max(store.latest_event_seq(session), dirty.get(session, 0))
        changed.set()

    unsub_store = store.subscribe_events(committed)
    host_sub = getattr(getattr(bridge, 'host', None), 'subscribe', None)
    unsub_host = host_sub(host_settled) if callable(host_sub) else (lambda: None)

    def unsubscribe():
        unsub_store()
        unsub_host()

    async def watch():
        revisions = {}
        control_sigs = {}
        child_revisions = {}
        child_sets = {}
        busy_fn = getattr(bridge, 'busy', None)
        while True:
            any_busy = True if busy_fn is None else any(busy_fn(s) for s in tuple(bridge.controllers))
            if any_busy:
                try:
                    await asyncio.wait_for(changed.wait(), 0.20)
                except TimeoutError:
                    pass
            else:
                await changed.wait()
            changed.clear()
            pending = dict(dirty)
            dirty.clear()
            parent_pings = set(child_dirty_parents)
            child_dirty_parents.clear()
            revisions = {s: rev for s, rev in revisions.items() if s in bridge.controllers}
            control_sigs = {s: sig for s, sig in control_sigs.items() if s in bridge.controllers}
            child_revisions = {s: rev for s, rev in child_revisions.items() if s in bridge.controllers}
            child_sets = {s: ids for s, ids in child_sets.items() if s in bridge.controllers}
            live_updates = {}
            subagent_live_updates = {}
            for session, ctrl in tuple(bridge.controllers.items()):
                sig = (
                    bool(busy_fn(session)) if busy_fn else False,
                    id(getattr(ctrl, 'approval', None)),
                    id(getattr(ctrl, 'question', None)),
                    getattr(bridge, 'errors', {}).get(session),
                )
                if session in control_sigs and control_sigs[session] != sig:
                    parent_pings.add(session)
                control_sigs[session] = sig

                revision = getattr(ctrl, 'live_revision', 0)
                if revision != revisions.get(session, 0):
                    if session not in pending and session not in parent_pings:
                        live_updates[session] = (
                            dict(ctrl.live) if isinstance(getattr(ctrl, 'live', None), dict) else None
                        )
                revisions[session] = revision
                delegate = ctrl.plugins.get('subagents') if hasattr(ctrl, 'plugins') else None
                host = getattr(delegate, 'host', None)
                controllers = getattr(host, 'controllers', None) if host is not None else None
                c_ids = tuple(controllers.keys()) if controllers else ()
                c_rev = (
                    tuple((ident, getattr(c, 'live_revision', 0)) for ident, c in controllers.items())
                    if controllers
                    else ()
                )
                if c_ids != child_sets.get(session, ()):
                    parent_pings.add(session)
                elif c_rev != child_revisions.get(session, ()):
                    if session not in pending and session not in parent_pings:
                        subagent_live_updates[session] = {
                            ident: (dict(c.live) if isinstance(getattr(c, 'live', None), dict) else None)
                            for ident, c in controllers.items()
                        }
                child_sets[session] = c_ids
                child_revisions[session] = c_rev
            for session in parent_pings:
                if session not in pending:
                    pending[session] = store.latest_event_seq(session)
                live_updates.pop(session, None)
                subagent_live_updates.pop(session, None)
            for session, seq in pending.items():
                await write_packet({'type': 'event', 'session': session, 'cursor': seq})
            for session in sorted(set(live_updates) | set(subagent_live_updates)):
                seq = store.latest_event_seq(session)
                packet = {'type': 'event', 'session': session, 'cursor': seq, 'live_only': True}
                if session in live_updates:
                    packet['live'] = live_updates[session]
                if session in subagent_live_updates:
                    packet['subagent_live'] = subagent_live_updates[session]
                await write_packet(packet)

    return unsubscribe, watch


async def serve(args, demo, protocol):
    from nova.bridge.cancel import CancelToken
    from nova.bridge.errors import (
        BRIDGE_CANCELLED,
        BRIDGE_DUPLICATE_INFLIGHT,
        BRIDGE_INVALID_ARGS,
        NovaError,
        normalize_error,
    )
    from nova.bridge.protocol import (
        is_v2_envelope,
        make_hello_ack,
        make_res_err,
        make_res_ok,
        make_resync_required,
        make_stream_chunk,
        make_stream_end_err,
        make_stream_end_ok,
        parse_v2_frame,
    )

    with HomeLock(args.home):
        if getattr(args, 'config_dir', None) is not None:
            from nova.model.settings import recover_pending_config_txn

            with contextlib.suppress(OSError):
                recover_pending_config_txn(args.config_dir)
        store = Store(state_database(args.home))
        recover_application(store)
        bridge = DesktopBridge(store, args, demo)
        bridge._serving = True
        await bridge.bridge_runtime.startup_all()
        if bridge.automation is not None:
            bridge.automation.start()
        await bridge.start_novalink_if_enabled()
        write_lock = asyncio.Lock()
        conn_cancel = CancelToken()
        active_cancels: dict[str, CancelToken] = {}
        event_queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=512)

        async def write_packet(packet):
            async with write_lock:
                protocol.write(json.dumps(packet, ensure_ascii=False) + '\n')
                protocol.flush()

        def _on_bus_event(domain_event):
            frame = domain_event.to_wire()
            try:
                event_queue.put_nowait(frame)
            except asyncio.QueueFull:
                while not event_queue.empty():
                    try:
                        event_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                resync_frame = make_resync_required(
                    epoch=bridge.event_bus.epoch,
                    seq=bridge.event_bus.seq,
                    topics=['*'],
                    reason='queue_overflow',
                )
                try:
                    event_queue.put_nowait(resync_frame)
                except asyncio.QueueFull:
                    pass

        unsub_bus = bridge.event_bus.subscribe(_on_bus_event)

        async def drain_bus_events():
            while True:
                frame = await event_queue.get()
                await write_packet(frame)

        async def write_session_event(packet):
            sid = packet.get('session')
            if not isinstance(sid, str) or not sid:
                return
            ev_name = 'live_updated' if packet.get('live_only') else 'updated'
            payload = {
                'session': sid,
                'cursor': packet.get('cursor', 0),
                'live_only': bool(packet.get('live_only', False)),
            }
            if 'live' in packet:
                payload['live'] = packet['live']
            if 'subagent_live' in packet:
                payload['subagent_live'] = packet['subagent_live']
            bridge.event_bus.publish(f'session.{sid}', ev_name, payload, defer_if_in_transaction=False)

        unsubscribe, watch = event_notifications(store, bridge, write_session_event)
        watcher = asyncio.create_task(watch())
        event_drainer = asyncio.create_task(drain_bus_events())

        async def maintenance_loop():
            await asyncio.sleep(15.0)
            while True:
                bridge.run_idle_maintenance()
                await asyncio.sleep(21600.0)

        maint_task = asyncio.create_task(maintenance_loop())
        inflight = set()
        inflight_by_op: dict[str, int] = {}
        inline_queue: asyncio.Queue[tuple | None] = asyncio.Queue()

        def _resolve_deadline(spec_timeout_ms: int, raw_timeout_ms: Any) -> float:
            eff_ms = spec_timeout_ms if raw_timeout_ms is None else max(1000, min(int(raw_timeout_ms), 300_000))
            return asyncio.get_running_loop().time() + (eff_ms / 1000.0)

        def _register_cancel(req_id: str) -> CancelToken:
            if req_id in active_cancels:
                raise NovaError(BRIDGE_DUPLICATE_INFLIGHT, f'重复请求编号：{req_id}', retryable=False)
            tok = CancelToken(conn_cancel)
            active_cancels[req_id] = tok
            return tok

        def _finish_cancel(req_id: str, tok: CancelToken) -> None:
            if active_cancels.get(req_id) is tok:
                active_cancels.pop(req_id, None)
            tok.dispose()

        def _track_task(task: asyncio.Task, op_name: str | None = None) -> None:
            inflight.add(task)
            if op_name is not None:
                inflight_by_op[op_name] = inflight_by_op.get(op_name, 0) + 1

            def _done(done_task: asyncio.Task) -> None:
                inflight.discard(done_task)
                if op_name is not None:
                    rem = inflight_by_op.get(op_name, 1) - 1
                    if rem <= 0:
                        inflight_by_op.pop(op_name, None)
                    else:
                        inflight_by_op[op_name] = rem

            task.add_done_callback(_done)

        async def _write_if_alive(packet: dict) -> None:
            with contextlib.suppress(OSError):
                await write_packet(packet)

        async def finish_v2_call(
            req_id: str,
            op: str,
            raw_args: dict,
            idempotency_key,
            timeout_ms,
            tok: CancelToken,
            deadline: float,
        ):
            task = asyncio.current_task()
            if task is not None and not tok.is_cancelled:
                tok.bind_task(task)
            try:
                data = await bridge.bridge_runtime.call(
                    op,
                    raw_args,
                    principal=Principal(surface='desktop', owner=None, client='desktop'),
                    idempotency_key=idempotency_key,
                    cancel_token=tok,
                    timeout_ms=timeout_ms,
                    deadline=deadline,
                )
                await _write_if_alive(make_res_ok(req_id, data))
            except asyncio.CancelledError:
                await _write_if_alive(
                    make_res_err(req_id, NovaError(BRIDGE_CANCELLED, '操作已取消', retryable=False))
                )
            except Exception as exc:
                await _write_if_alive(make_res_err(req_id, normalize_error(exc)))
            finally:
                _finish_cancel(req_id, tok)

        async def finish_v2_stream(
            req_id: str,
            op: str,
            raw_args: dict,
            timeout_ms,
            tok: CancelToken,
            deadline: float,
        ):
            task = asyncio.current_task()
            if task is not None and not tok.is_cancelled:
                tok.bind_task(task)
            chunk_seq = 0
            try:
                async for chunk in bridge.bridge_runtime.stream(
                    op,
                    raw_args,
                    principal=Principal(surface='desktop', owner=None, client='desktop'),
                    cancel_token=tok,
                    timeout_ms=timeout_ms,
                    deadline=deadline,
                ):
                    chunk_seq += 1
                    await _write_if_alive(make_stream_chunk(req_id, chunk_seq, chunk))
                await _write_if_alive(make_stream_end_ok(req_id))
            except asyncio.CancelledError:
                await _write_if_alive(
                    make_stream_end_err(req_id, NovaError(BRIDGE_CANCELLED, '流式操作已取消', retryable=False))
                )
            except Exception as exc:
                await _write_if_alive(make_stream_end_err(req_id, normalize_error(exc)))
            finally:
                _finish_cancel(req_id, tok)

        async def inline_worker():
            while not conn_cancel.is_cancelled:
                item = await inline_queue.get()
                if item is None:
                    return
                req_id, op, raw_args, idempotency_key, timeout_ms, tok, deadline = item
                # Run each inline call in its own short-lived Task so tok.bind_task() never
                # leaks callbacks onto serve() or inline_worker() and cancel only kills this call.
                child = asyncio.create_task(
                    finish_v2_call(req_id, op, raw_args, idempotency_key, timeout_ms, tok, deadline)
                )
                _track_task(child, op)
                try:
                    await child
                except asyncio.CancelledError:
                    cur = asyncio.current_task()
                    if conn_cancel.is_cancelled or (cur is not None and cur.cancelling() > 0):
                        if not child.done():
                            child.cancel()
                        raise

        inline_runner = asyncio.create_task(inline_worker())

        try:
            while line := await asyncio.to_thread(sys.stdin.readline):
                envelope = {}
                try:
                    envelope = json.loads(line)
                    if not isinstance(envelope, dict):
                        raise NovaError(BRIDGE_INVALID_ARGS, '请求信封必须是对象', retryable=False)
                    if not is_v2_envelope(envelope):
                        raise NovaError(BRIDGE_INVALID_ARGS, '仅支持 nova-bridge-2 协议帧（v=2）', retryable=False)

                    kind, frame = parse_v2_frame(envelope)
                    if kind == 'shutdown':
                        break
                    if kind == 'hello':
                        desc = bridge.bridge_registry.describe(surface='desktop')
                        await write_packet(
                            make_hello_ack(
                                epoch=bridge.event_bus.epoch,
                                seq=bridge.event_bus.seq,
                                features=bridge._features(),
                                plugins=desc['plugins'],
                                ops=desc['ops'],
                            )
                        )
                        continue
                    if kind == 'cancel':
                        tok = active_cancels.get(frame['id'])
                        if tok is not None:
                            tok.cancel(str(frame.get('reason') or 'client_cancelled'))
                        continue
                    if kind == 'host_res':
                        continue
                    req_id = frame['id']
                    op = frame['op']
                    raw_args = frame.get('args') if isinstance(frame.get('args'), dict) else {}
                    timeout_ms = frame.get('timeout_ms')
                    idempotency_key = frame.get('idempotency_key')

                    reg_entry = bridge.bridge_registry.get_op(op)
                    if reg_entry is None:
                        await write_packet(
                            make_res_err(req_id, NovaError('bridge/unknown_op', f'未知操作：{op}', retryable=False))
                        )
                        continue
                    _, spec, _ = reg_entry
                    deadline = _resolve_deadline(spec.timeout_ms, timeout_ms)
                    if spec.kind == 'stream':
                        if len(inflight) >= 64:
                            await write_packet(
                                make_stream_end_err(
                                    req_id,
                                    NovaError('bridge/concurrency_limit', '并发流请求过多，请稍后重试', retryable=True),
                                )
                            )
                            continue
                        tok = _register_cancel(req_id)
                        task = asyncio.create_task(
                            finish_v2_stream(req_id, op, raw_args, timeout_ms, tok, deadline)
                        )
                        _track_task(task, op)
                        await asyncio.sleep(0)
                        continue
                    if spec.execution == 'concurrent' and len(inflight) < 64 and inflight_by_op.get(op, 0) < spec.max_concurrency:
                        tok = _register_cancel(req_id)
                        task = asyncio.create_task(
                            finish_v2_call(req_id, op, raw_args, idempotency_key, timeout_ms, tok, deadline)
                        )
                        _track_task(task, op)
                        await asyncio.sleep(0)
                        continue
                    tok = _register_cancel(req_id)
                    inline_queue.put_nowait((req_id, op, raw_args, idempotency_key, timeout_ms, tok, deadline))
                    await asyncio.sleep(0)
                except Exception as exc:
                    req_id = envelope.get('id') if isinstance(envelope, dict) else None
                    await _write_if_alive(make_res_err(req_id, normalize_error(exc)))
        finally:
            conn_cancel.cancel('shutdown')
            conn_cancel.dispose()
            unsub_bus()
            unsubscribe()
            watcher.cancel()
            event_drainer.cancel()
            maint_task.cancel()
            inline_runner.cancel()
            await asyncio.gather(watcher, event_drainer, maint_task, inline_runner, return_exceptions=True)
            for req_id, tok in list(active_cancels.items()):
                _finish_cancel(req_id, tok)
            try:
                for task in tuple(inflight):
                    task.cancel()
                await bridge.close()
            finally:
                try:
                    await asyncio.gather(*tuple(inflight), return_exceptions=True)
                finally:
                    store.close()


def main():
    argv = sys.argv[1:]
    demo = '--desktop-demo' in argv
    argv = [arg for arg in argv if arg != '--desktop-demo']
    parser, model_parsers = build_parser()
    explicit_approval = any(a == '--approval-mode' or a.startswith('--approval-mode=') for a in argv)
    defaults = ['--enable-file-writes', '--subagent-host-execute', '--prompt', '']
    if not explicit_approval:
        defaults = ['--approval-mode', 'trusted', *defaults]
    args = parse_args(parser, model_parsers, [*argv, 'run', *defaults])
    args.home.mkdir(parents=True, exist_ok=True)
    protocol = sys.stdout
    sys.stdout = sys.stderr
    try:
        asyncio.run(serve(args, demo, protocol))
    except HomeLockedError:
        # Deliver a fixed code on stdout before EOF, independent of stderr scheduling.
        print(json.dumps({'v': 2, 'kind': 'startup_error', 'code': 'home_locked'}), file=protocol, flush=True)
        raise


if __name__ == '__main__':
    main()
