"""Cross-layer behavioral invariant and governance regression tests for NOVA Bridge v2.

Covers:
1. Model cloud sync CAS protection (manual + auto) against mid-flight local config edits.
2. Lock-free cloud sync HTTP download (never blocks concurrent Bridge mutations).
3. Unified model config post-commit propagation & idle Controller invalidation across all write paths.
4. Crash-safe 3-TOML synced bundle recovery (zero channels.toml secrets in .config_txn.json).
5. BridgeRuntime zero-suspend SQLite transaction guardrail + host checkpoint rollback.
6. Repeated plugin startup/close lifecycle leak checks.
7. AST isolation gate (zero private `bridge._*` accesses in bridge plugins) & legacy compat freeze gate.
"""
from __future__ import annotations

import ast
import asyncio
import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest

import httpx

from nova.bridge import (
    AccessPolicy,
    BridgePluginSpec,
    EmptyInput,
    EmptyOutput,
    NovaError,
    OpSpec,
)
from nova.bridge.errors import BRIDGE_INTERNAL
from nova.bridge.plugins.model_sync import _run_auto_sync_once
from nova.desktop import DesktopBridge
from nova.model.settings import (
    _TXN_FILENAME,
    ModelConfigConflictError,
    apply_synced_bundle,
    read_disk_snapshot,
    read_revision,
    recover_pending_config_txn,
)
from nova.model.sync_client import ModelSyncError, ModelSyncService, SyncSecretStore, sha256_hex
from nova.store.sqlite import Store


class _MemorySecretStore(SyncSecretStore):
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def supported(self) -> bool:
        return True

    def backend_source(self) -> str:
        return 'wincred'

    def read(self, slot: str) -> str | None:
        return self._data.get(slot)

    def write(self, slot: str, value: str) -> None:
        self._data[slot] = value

    def delete(self, slot: str) -> None:
        self._data.pop(slot, None)


def _write_cfg(cfg_dir: Path, model_id: str, *, max_steps: int | None = None) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'channels.toml').write_text(
        '[channels.axonhub]\nbase_url = "https://api.example.invalid/v1"\napi_key = "sk-secret-key"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'models.toml').write_text(
        '[defaults]\ncontext_window = 128000\n\n'
        f'[models.primary]\nchannel = "axonhub"\nmodel_id = "{model_id}"\nprotocol = "oai_chat"\n',
        encoding='utf-8',
    )
    extra = f'max_steps = {max_steps}\n' if max_steps is not None else ''
    (cfg_dir / 'settings.toml').write_text(
        f'session_models = ["primary"]\n{extra}\n[selection]\nmain = "primary"\n',
        encoding='utf-8',
    )


class _ClosableModel:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _DummyController:
    def __init__(self, session_id: str, config_gen: int) -> None:
        self.session = session_id
        self._config_generation = config_gen
        self.halted = False
        self.context_manager = None
        self.model = _ClosableModel()

    @property
    def closed(self) -> bool:
        return self.model.closed


class BridgeArchitecturalInvariantsTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_cas_protects_midflight_local_edits_for_manual_and_auto_sync(self):
        blobs: dict[str, tuple[bytes, str]] = {}
        on_get_hook = {'fn': None}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                hook = on_get_hook['fn']
                if callable(hook):
                    on_get_hook['fn'] = None
                    hook()
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                inm = request.headers.get('if-none-match', '').strip().strip('"')
                if inm and inm == etag:
                    return httpx.Response(304, headers={'ETag': f'"{etag}"'})
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_home, a_cfg = root / 'a_home', root / 'a_cfg'
            b_home, b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(a_cfg, 'cloud-v2')
            _write_cfg(b_cfg, 'local-v1')

            svc_a = ModelSyncService(a_home, a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('passphrase-cas-1')
            svc_a.save_write_token('write-tok-1')
            svc_a.upload()

            now_noon = dt.datetime(2026, 12, 14, 12, 30, tzinfo=dt.timezone(dt.timedelta(hours=8)))
            svc_b = ModelSyncService(
                b_home, b_cfg,
                secret_store=_MemorySecretStore(),
                http_client_factory=factory,
                now_fn=lambda: now_noon,
            )
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('passphrase-cas-1')
            svc_b.configure_auto_sync(enabled=True, mode='auto')

            with Store(b_home / 'state.db') as store:
                bridge = DesktopBridge(store, SimpleNamespace(home=b_home, config_dir=b_cfg), demo=True)
                bridge._model_sync_service = svc_b
                try:
                    # 1. Manual fetch: simulate a local edit committed during the HTTP download.
                    on_get_hook['fn'] = lambda: _write_cfg(b_cfg, 'midflight-local-edit')
                    with self.assertRaises(NovaError) as cm:
                        await bridge.bridge_runtime.call('model_sync.fetch', {})
                    self.assertEqual(cm.exception.code, 'model_sync/sync_local_conflict')
                    self.assertEqual(cm.exception.resolved_http_status(), 409)
                    # Active config MUST keep the user's mid-flight edit!
                    self.assertIn('midflight-local-edit', (b_cfg / 'models.toml').read_text(encoding='utf-8'))

                    # 2. Auto-sync: mid-flight local edit turns into 'update_available' notification, never overwrites!
                    on_get_hook['fn'] = lambda: _write_cfg(b_cfg, 'midflight-auto-edit')
                    events: list[tuple[str, str, dict]] = []
                    bridge.event_bus.subscribe(lambda ev: events.append((ev.topic, ev.event, ev.payload)))

                    outcome = await _run_auto_sync_once(bridge.bridge_runtime.host)
                    self.assertIsNotNone(outcome)
                    self.assertFalse(outcome['changed'])
                    self.assertEqual(outcome['outcome'], 'update_available')
                    self.assertIn('midflight-auto-edit', (b_cfg / 'models.toml').read_text(encoding='utf-8'))
                    self.assertTrue(
                        any(t == 'model_sync' and e == 'auto_tick' and p.get('auto_result') == 'update_available'
                            for t, e, p in events)
                    )
                finally:
                    await bridge.close()

    async def test_cloud_sync_http_download_does_not_block_bridge_mutation_lock(self):
        blobs: dict[str, tuple[bytes, str]] = {}
        get_entered = threading.Event()
        release_get = threading.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                get_entered.set()
                release_get.wait(timeout=5.0)
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_home, a_cfg = root / 'a_home', root / 'a_cfg'
            b_home, b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(a_cfg, 'cloud-v2')
            _write_cfg(b_cfg, 'local-v1')

            svc_a = ModelSyncService(a_home, a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('passphrase-lock-1')
            svc_a.save_write_token('write-tok-1')
            release_get.set()
            svc_a.upload()
            release_get.clear()
            get_entered.clear()

            svc_b = ModelSyncService(b_home, b_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('passphrase-lock-1')

            with Store(b_home / 'state.db') as store:
                bridge = DesktopBridge(store, SimpleNamespace(home=b_home, config_dir=b_cfg), demo=True)
                bridge._model_sync_service = svc_b
                try:
                    created = await bridge.bridge_runtime.call('sessions.create', {'workspace': ''})
                    sid = created['session']['id']

                    # Start cloud fetch; it blocks inside HTTP GET.
                    fetch_task = asyncio.create_task(bridge.bridge_runtime.call('model_sync.fetch', {}))
                    await asyncio.to_thread(get_entered.wait, 3.0)
                    self.assertTrue(get_entered.is_set())

                    # Concurrent mutation (sessions.rename acquires mutation_lock) MUST complete immediately!
                    renamed = await asyncio.wait_for(
                        bridge.bridge_runtime.call('sessions.rename', {'session': sid, 'title': 'Not Blocked'}),
                        timeout=1.5,
                    )
                    self.assertEqual(renamed['session']['title'], 'Not Blocked')

                    release_get.set()
                    fetched = await asyncio.wait_for(fetch_task, timeout=3.0)
                    self.assertTrue(fetched['changed'])
                finally:
                    release_get.set()
                    await bridge.close()

    async def test_cloud_sync_and_external_edit_invalidate_idle_controllers_and_propagate_uniformly(self):
        blobs: dict[str, tuple[bytes, str]] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_home, a_cfg = root / 'a_home', root / 'a_cfg'
            b_home, b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(a_cfg, 'cloud-model-v2', max_steps=95)
            _write_cfg(b_cfg, 'local-model-v1', max_steps=180)

            svc_a = ModelSyncService(a_home, a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('passphrase-ctrl-1')
            svc_a.save_write_token('write-tok-1')
            svc_a.upload()

            svc_b = ModelSyncService(b_home, b_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('passphrase-ctrl-1')

            with Store(b_home / 'state.db') as store:
                bridge = DesktopBridge(store, SimpleNamespace(home=b_home, config_dir=b_cfg, max_steps=180), demo=True)
                bridge._model_sync_service = svc_b
                try:
                    # Create an idle session explicitly bound to 'primary' AND register a live idle controller.
                    created = await bridge.bridge_runtime.call('sessions.create', {'workspace': '', 'profile': 'primary'})
                    sid = created['session']['id']
                    gen_before = bridge._config_generation
                    idle_ctrl = _DummyController(sid, gen_before)
                    bridge.host.register(idle_ctrl)
                    self.assertIn(sid, bridge.controllers)

                    seen_topics: list[str] = []
                    bridge.event_bus.subscribe(lambda ev: seen_topics.append(ev.topic))

                    res = await bridge.bridge_runtime.call('model_sync.fetch', {})
                    self.assertTrue(res['changed'])

                    # 1. Idle controller MUST be invalidated & discarded so next turn builds with cloud-model-v2!
                    self.assertGreater(bridge._config_generation, gen_before)
                    self.assertNotIn(sid, bridge.controllers)
                    self.assertTrue(idle_ctrl.closed)

                    # 2. Idle session binding updated to cloud-model-v2 and live bridge.args.max_steps synced to 95!
                    info = store.session_info(sid)
                    saved_model = json.loads(info['main_model_json'])
                    self.assertEqual(saved_model['spec']['model_id'], 'cloud-model-v2')
                    self.assertEqual(bridge.args.max_steps, 95)

                    # 3. Canonical events emitted across models, runtime, sessions.list, and session.<sid>.
                    for expected_topic in ('models', 'runtime', 'sessions.list', f'session.{sid}', 'model_sync'):
                        self.assertIn(expected_topic, seen_topics)

                    # 4. External TOML edit goes through the exact same unified coordinator:
                    #    discards idle controllers, updates idle session bindings, syncs args, and emits events!
                    idle_ctrl_2 = _DummyController(sid, bridge._config_generation)
                    bridge.host.register(idle_ctrl_2)
                    gen_before_ext = bridge._config_generation
                    seen_topics.clear()

                    _write_cfg(b_cfg, 'external-edit-v3', max_steps=77)
                    new_rev = read_revision(b_cfg)
                    from nova.bridge.model_config import commit_model_config_change

                    await commit_model_config_change(
                        bridge.bridge_runtime.host,
                        revision=new_rev,
                        reason='external_toml_edit',
                        raw_request={'kind': 'models'},
                        note_watcher=False,
                        notify_sessions=True,
                        models_event='external_changed',
                        sync_execution_args=True,
                    )
                    self.assertGreater(bridge._config_generation, gen_before_ext)
                    self.assertNotIn(sid, bridge.controllers)
                    self.assertTrue(idle_ctrl_2.closed)
                    self.assertEqual(json.loads(store.session_info(sid)['main_model_json'])['spec']['model_id'], 'external-edit-v3')
                    self.assertEqual(bridge.args.max_steps, 77)
                    for expected_topic in ('models', 'runtime', 'sessions.list', f'session.{sid}'):
                        self.assertIn(expected_topic, seen_topics)
                finally:
                    await bridge.close()

    def test_apply_synced_bundle_crash_recovery_never_stores_channel_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / 'cfg'
            _write_cfg(cfg_dir, 'base-v1')
            base_rev = read_revision(cfg_dir)

            # Prepare target bundle with new channel + model.
            target_dir = Path(tmp) / 'target'
            _write_cfg(target_dir, 'cloud-v2')
            target_files = {name: (target_dir / name).read_text(encoding='utf-8') for name in ('channels.toml', 'models.toml', 'settings.toml')}
            target_files['channels.toml'] = target_files['channels.toml'].replace('sk-secret-key', 'sk-super-secret-cloud-token')

            # Simulate crash AFTER channels.toml was swapped while models.toml & settings.toml still hold base.
            base_raw = {name: (cfg_dir / name).read_text(encoding='utf-8') for name in ('channels.toml', 'models.toml', 'settings.toml')}
            txn = {
                'version': 1,
                'write_order': ['channels.toml', 'models.toml', 'settings.toml'],
                'require_channels_final': True,
                'files': {
                    'channels.toml': {
                        'base_sha256': sha256_hex(base_raw['channels.toml'].encode()),
                        'final_sha256': sha256_hex(target_files['channels.toml'].encode()),
                    },
                    'models.toml': {
                        'base_sha256': sha256_hex(base_raw['models.toml'].encode()),
                        'final_sha256': sha256_hex(target_files['models.toml'].encode()),
                        'final_text': target_files['models.toml'],
                    },
                    'settings.toml': {
                        'base_sha256': sha256_hex(base_raw['settings.toml'].encode()),
                        'final_sha256': sha256_hex(target_files['settings.toml'].encode()),
                        'final_text': target_files['settings.toml'],
                    },
                },
            }
            txn_path = cfg_dir / _TXN_FILENAME
            txn_text = json.dumps(txn, ensure_ascii=False)
            self.assertNotIn('sk-super-secret-cloud-token', txn_text)

            # Crash BEFORE channels.toml swap -> journal dropped cleanly, base intact.
            txn_path.write_text(txn_text, encoding='utf-8')
            self.assertFalse(recover_pending_config_txn(cfg_dir))
            self.assertFalse(txn_path.exists())
            self.assertEqual(read_revision(cfg_dir), base_rev)

            # Crash AFTER channels.toml swap -> rolls forward models.toml + settings.toml cleanly.
            txn_path.write_text(txn_text, encoding='utf-8')
            (cfg_dir / 'channels.toml').write_text(target_files['channels.toml'], encoding='utf-8')
            self.assertTrue(recover_pending_config_txn(cfg_dir))
            self.assertFalse(txn_path.exists())
            self.assertIn('cloud-v2', (cfg_dir / 'models.toml').read_text(encoding='utf-8'))

            # Idempotent apply_synced_bundle with same files returns changed=False without conflict!
            res = apply_synced_bundle(cfg_dir, target_files, expected_revision='stale-rev')
            self.assertFalse(res['changed'])

    async def test_idempotent_handler_suspending_inside_sqlite_txn_is_rejected_and_rolled_back(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            bridge = DesktopBridge(store, SimpleNamespace(home=Path(tmp)), demo=True)
            try:
                async def _bad_suspending_handler(ctx, _args):
                    ctx.bridge.errors['temp-err'] = 'dirty'
                    ctx.store.create_session('')
                    await asyncio.sleep(0)  # Illegal real suspension inside SQLite transaction!
                    return {}

                bridge.bridge_registry.register(BridgePluginSpec(
                    id='bad_txn',
                    ops=(OpSpec(
                        name='bad_txn.write',
                        handler=_bad_suspending_handler,
                        input_schema=EmptyInput,
                        output_schema=EmptyOutput,
                        kind='mutation',
                        lock='mutation',
                        execution='inline',
                        idempotent=True,
                        access=AccessPolicy(surfaces=frozenset({'desktop'})),
                    ),),
                ))

                before_sessions = len(store.desktop_sessions())
                with self.assertRaises(NovaError) as cm:
                    await bridge.bridge_runtime.call('bad_txn.write', {}, idempotency_key='idem-bad-1')
                self.assertEqual(cm.exception.code, BRIDGE_INTERNAL)
                self.assertIn('suspended inside SQLite transaction', cm.exception.message)

                # Both SQLite transaction AND host in-memory checkpoint MUST be rolled back!
                self.assertEqual(len(store.desktop_sessions()), before_sessions)
                self.assertNotIn('temp-err', bridge.errors)
                receipt = await bridge.bridge_runtime.call('bridge.receipt', {'idempotency_key': 'idem-bad-1'})
                self.assertFalse(receipt['found'])
            finally:
                await bridge.close()

    async def test_plugin_repeated_startup_and_close_leaves_zero_dangling_tasks_or_watchers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'cfg'
            _write_cfg(cfg_dir, 'model-v1')
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, SimpleNamespace(home=root, config_dir=cfg_dir), demo=True)
                bridge._serving = True
                try:
                    for _ in range(2):
                        await bridge.bridge_runtime.startup_all()
                        # Background tasks and watchers live in host.plugin_state, never on bridge._*
                        self.assertIsNotNone(bridge.bridge_runtime.host.plugin_state('models').get('toml_watcher'))
                        self.assertIsNotNone(bridge.bridge_runtime.host.plugin_state('model_sync').get('task'))
                        self.assertIsNotNone(bridge.bridge_runtime.host.plugin_state('novalink').get('watch_task'))

                        await bridge.bridge_runtime.close_all()
                        self.assertIsNone(bridge.bridge_runtime.host.plugin_state('models').get('toml_watcher'))
                        self.assertIsNone(bridge.bridge_runtime.host.plugin_state('model_sync').get('task'))
                        self.assertIsNone(bridge.bridge_runtime.host.plugin_state('novalink').get('watch_task'))
                finally:
                    await bridge.close()

    def test_plugins_zero_private_bridge_attribute_access_and_legacy_compat_frozen(self):
        repo_root = Path(__file__).resolve().parents[1]
        bridge_dir = repo_root / 'src' / 'nova' / 'bridge'
        plugins_dir = bridge_dir / 'plugins'
        private_violations: list[tuple[str, int, str]] = []
        raw_sql_violations: list[tuple[str, int]] = []
        for py in sorted(plugins_dir.glob('*.py')):
            tree = ast.parse(py.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr.startswith('_') and not node.attr.startswith('__'):
                    v = node.value
                    if isinstance(v, ast.Name) and v.id in ('self', 'cls'):
                        continue
                    private_violations.append((py.name, node.lineno, node.attr))
        # Every module in src/nova/bridge/ except runtime.py (which owns desktop_receipts) must use Store narrow methods.
        allowed_raw_sql_bridge = frozenset({'src/nova/bridge/runtime.py'})
        for py in sorted(bridge_dir.rglob('*.py')):
            rel = py.relative_to(repo_root).as_posix()
            if rel in allowed_raw_sql_bridge:
                continue
            tree = ast.parse(py.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == 'execute'
                    and isinstance(node.value, ast.Attribute)
                    and node.value.attr == 'db'
                ):
                    raw_sql_violations.append((rel, node.lineno))
        self.assertEqual(
            private_violations,
            [],
            f'Bridge plugins must use public domain/host APIs, not cross-object private ._* access: {private_violations}',
        )
        self.assertEqual(
            raw_sql_violations,
            [],
            f'Bridge layer must call Store narrow methods instead of raw store.db.execute: {raw_sql_violations}',
        )

        # Freeze the exact legacy compat allowlist (monotonic shrink-only; new features may never add legacy ops).
        frozen_legacy_ops = frozenset({
            'answer', 'approve', 'artifact_info', 'attach', 'attachment_preview',
            'automation_cancel', 'automation_delete', 'automation_enable', 'automation_list',
            'automation_retry_callback', 'automation_save', 'automation_start',
            'compact', 'continue', 'create', 'credentials_audit', 'credentials_backup',
            'credentials_configure', 'credentials_lock', 'credentials_migrate_channel',
            'credentials_rollback', 'credentials_save', 'credentials_unlock',
            'delete', 'events.after', 'file_checkpoints_configure', 'file_restore',
            'file_restore_preview', 'font_catalog', 'font_css', 'history', 'list',
            'memory_archive', 'memory_delete', 'memory_get', 'memory_history', 'memory_list',
            'memory_migrate', 'memory_restore', 'memory_save', 'memory_similar', 'memory_tidy',
            'memory_undo', 'model_config', 'models', 'novalink_command', 'project_bind',
            'project_codegraph_status', 'project_continue', 'project_create', 'project_list',
            'receipt', 'refresh_model_channel', 'rename', 'reset_subagent_scenarios',
            'resolve_review', 'resume_queue', 'runtime_options', 'save_model_config',
            'save_runtime_options', 'save_subagent_scenarios', 'save_web_search_config',
            'select_approval_mode', 'select_model', 'select_subagent_mode',
            'select_subagent_model', 'send', 'sidebar', 'snapshot', 'source_preview', 'stop',
            'subagent_answer', 'subagent_message', 'subagent_scenarios', 'subagent_stop',
            'sync', 'test_web_search_provider', 'validate_workspace', 'workbench_state',
            'workspace_options',
        })
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            bridge = DesktopBridge(store, SimpleNamespace(home=Path(tmp)), demo=True)
            actual = set(bridge.legacy_compat._adapters.keys())
            unexpected = sorted(actual - frozen_legacy_ops)
            self.assertEqual(unexpected, [], f'Unexpected new legacy compat ops registered: {unexpected}')
            self.assertEqual(actual, frozen_legacy_ops)
            self.assertEqual(len(actual), 80)

        # Production code must call bridge_runtime.call(), not legacy bridge.handle()
        # (only mock-bridge test fallbacks in automation/service.py & workbench/native.py remain).
        allowed_handle_fallbacks = frozenset({
            'src/nova/automation/service.py',
            'src/nova/workbench/native.py',
        })
        handle_violations: list[tuple[str, int]] = []
        for py in sorted((repo_root / 'src' / 'nova').rglob('*.py')):
            rel = py.relative_to(repo_root).as_posix()
            if rel in allowed_handle_fallbacks:
                continue
            tree = ast.parse(py.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == 'handle'
                    and (
                        (isinstance(node.func.value, ast.Name) and node.func.value.id == 'bridge')
                        or (isinstance(node.func.value, ast.Attribute) and node.func.value.attr == 'bridge')
                    )
                ):
                    handle_violations.append((rel, node.lineno))
        self.assertEqual(
            handle_violations,
            [],
            f'Production modules must use bridge_runtime.call(...) instead of legacy bridge.handle(...): {handle_violations}',
        )

    async def test_sync_cas_covers_partial_missing_and_corrupt_local_configs_and_fails_safe_on_unreadable(self):
        blobs: dict[str, tuple[bytes, str]] = {}
        on_get_hook = {'fn': None}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                hook = on_get_hook['fn']
                if callable(hook):
                    on_get_hook['fn'] = None
                    hook()
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_home, a_cfg = root / 'a_home', root / 'a_cfg'
            b_home, b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(a_cfg, 'cloud-valid-v2')
            _write_cfg(b_cfg, 'local-partial-v1')
            # Remove settings.toml so local dir is in a partial-file state.
            (b_cfg / 'settings.toml').unlink()

            svc_a = ModelSyncService(a_home, a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('passphrase-partial-1')
            svc_a.save_write_token('write-tok-1')
            svc_a.upload()

            svc_b = ModelSyncService(b_home, b_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('passphrase-partial-1')

            # 1. Partial local dir (missing settings.toml): editing models.toml mid-flight MUST trigger CAS conflict!
            def _edit_models_only() -> None:
                text = (b_cfg / 'models.toml').read_text(encoding='utf-8').replace('local-partial-v1', 'user-edited-partial')
                (b_cfg / 'models.toml').write_text(text, encoding='utf-8')

            on_get_hook['fn'] = _edit_models_only
            with self.assertRaises(ModelSyncError) as cm:
                svc_b.fetch()
            self.assertEqual(cm.exception.code, 'sync_local_conflict')
            self.assertIn('user-edited-partial', (b_cfg / 'models.toml').read_text(encoding='utf-8'))

            # 2. Syntactically corrupt local TOML: editing it mid-flight MUST also trigger CAS conflict!
            _write_cfg(b_cfg, 'local-corrupt-v1')
            (b_cfg / 'models.toml').write_text('[[broken_toml', encoding='utf-8')

            on_get_hook['fn'] = lambda: (b_cfg / 'models.toml').write_text('# user manually fixing\n[[broken_toml', encoding='utf-8')
            with self.assertRaises(ModelSyncError) as cm2:
                svc_b.fetch()
            self.assertEqual(cm2.exception.code, 'sync_local_conflict')
            self.assertIn('user manually fixing', (b_cfg / 'models.toml').read_text(encoding='utf-8'))

            # 3. Unchanged corrupt local TOML (no concurrent edit) CAN still be healed by cloud sync.
            res = svc_b.fetch()
            self.assertTrue(res['changed'])
            self.assertIn('cloud-valid-v2', (b_cfg / 'models.toml').read_text(encoding='utf-8'))

            # 4. Unreadable local file (OSError / directory instead of file) MUST fail-safe, never degrade CAS to None!
            (b_cfg / 'models.toml').unlink()
            (b_cfg / 'models.toml').mkdir()
            with self.assertRaises(ModelSyncError) as cm3:
                svc_b.prepare_fetch()
            self.assertEqual(cm3.exception.code, 'sync_local_unreadable')

    def test_apply_synced_bundle_crash_recovery_from_missing_or_partial_initial_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_dir = root / 'target'
            _write_cfg(target_dir, 'cloud-recovered-v2')
            target_files = {
                name: (target_dir / name).read_text(encoding='utf-8')
                for name in ('channels.toml', 'models.toml', 'settings.toml')
            }
            target_files['channels.toml'] = target_files['channels.toml'].replace('sk-secret-key', 'sk-never-in-txn')

            # Start with settings.toml missing (partial directory).
            cfg_dir = root / 'partial_cfg'
            _write_cfg(cfg_dir, 'partial-base-v1')
            (cfg_dir / 'settings.toml').unlink()
            base_texts, base_fp = read_disk_snapshot(cfg_dir)
            self.assertIsNone(base_texts['settings.toml'])
            self.assertTrue(base_fp.startswith('partial:'))

            # Verify apply_synced_bundle rejects wrong expected_revision even on partial dirs.
            with self.assertRaises(ModelConfigConflictError):
                apply_synced_bundle(cfg_dir, target_files, expected_revision='wrong-fp')

            # Inject a real crash inside apply_synced_bundle right after channels.toml is written
            # (before models.toml & settings.toml are written) so we test the REAL .config_txn.json!
            from unittest.mock import patch
            import nova.model.settings as settings_mod

            real_atomic_text = settings_mod.atomic_text

            def _crash_before_models(path, content, *args, **kwargs):
                if Path(path).name == 'models.toml':
                    raise RuntimeError('simulated power loss after channels.toml swap')
                return real_atomic_text(path, content, *args, **kwargs)

            with patch.object(settings_mod, 'atomic_text', side_effect=_crash_before_models):
                with self.assertRaisesRegex(RuntimeError, 'simulated power loss'):
                    apply_synced_bundle(cfg_dir, target_files, expected_revision=base_fp)

            txn_path = cfg_dir / _TXN_FILENAME
            self.assertTrue(txn_path.is_file(), 'apply_synced_bundle must write .config_txn.json even when settings.toml was missing')
            txn_text = txn_path.read_text(encoding='utf-8')
            self.assertNotIn('sk-never-in-txn', txn_text)
            txn_doc = json.loads(txn_text)
            self.assertIsNone(txn_doc['files']['settings.toml']['base_sha256'])
            self.assertFalse((cfg_dir / 'settings.toml').exists())

            # Roll forward from the real interrupted txn -> settings.toml is created and models.toml updated!
            self.assertTrue(recover_pending_config_txn(cfg_dir))
            self.assertFalse(txn_path.exists())
            self.assertTrue((cfg_dir / 'settings.toml').is_file())
            self.assertIn('cloud-recovered-v2', (cfg_dir / 'models.toml').read_text(encoding='utf-8'))

            # If a user manually writes an unexpected settings.toml after crash, recovery MUST quarantine instead of overwrite!
            cfg_dir2 = root / 'partial_cfg_manual'
            _write_cfg(cfg_dir2, 'partial-base-v1')
            (cfg_dir2 / 'settings.toml').unlink()
            (cfg_dir2 / _TXN_FILENAME).write_text(txn_text, encoding='utf-8')
            (cfg_dir2 / 'channels.toml').write_text(target_files['channels.toml'], encoding='utf-8')
            (cfg_dir2 / 'settings.toml').write_text('# manual user file\n', encoding='utf-8')
            self.assertFalse(recover_pending_config_txn(cfg_dir2))
            self.assertIn('manual user file', (cfg_dir2 / 'settings.toml').read_text(encoding='utf-8'))

    async def test_cancellation_during_commit_fetch_still_holds_lock_and_completes_propagation(self):
        blobs: dict[str, tuple[bytes, str]] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_home, a_cfg = root / 'a_home', root / 'a_cfg'
            b_home, b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(a_cfg, 'cloud-commit-v2', max_steps=64)
            _write_cfg(b_cfg, 'local-v1', max_steps=180)

            svc_a = ModelSyncService(a_home, a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('passphrase-cancel-1')
            svc_a.save_write_token('write-tok-1')
            svc_a.upload()

            svc_b = ModelSyncService(b_home, b_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('passphrase-cancel-1')

            commit_entered = threading.Event()
            release_commit = threading.Event()
            orig_commit = svc_b.commit_fetch

            def _blocking_commit(prepared):
                commit_entered.set()
                release_commit.wait(timeout=5.0)
                return orig_commit(prepared)

            svc_b.commit_fetch = _blocking_commit  # type: ignore[method-assign]

            with Store(b_home / 'state.db') as store:
                bridge = DesktopBridge(store, SimpleNamespace(home=b_home, config_dir=b_cfg, max_steps=180), demo=True)
                bridge._model_sync_service = svc_b
                try:
                    created = await bridge.bridge_runtime.call('sessions.create', {'workspace': '', 'profile': 'primary'})
                    sid = created['session']['id']
                    idle_ctrl = _DummyController(sid, bridge._config_generation)
                    bridge.host.register(idle_ctrl)

                    seen_topics: list[str] = []
                    bridge.event_bus.subscribe(lambda ev: seen_topics.append(ev.topic))

                    fetch_task = asyncio.create_task(bridge.bridge_runtime.call('model_sync.fetch', {}))
                    await asyncio.to_thread(commit_entered.wait, 3.0)
                    self.assertTrue(commit_entered.is_set())

                    # Cancel caller while commit_fetch is inside the uninterruptible commit boundary!
                    fetch_task.cancel()
                    with self.assertRaises((asyncio.CancelledError, NovaError)):
                        await fetch_task

                    # Mutation lock MUST remain held by the background commit task until commit + propagation finish!
                    self.assertTrue(bridge.mutation_lock().locked())
                    rename_task = asyncio.create_task(
                        bridge.bridge_runtime.call('sessions.rename', {'session': sid, 'title': 'After Commit'})
                    )
                    await asyncio.sleep(0.05)
                    self.assertFalse(rename_task.done())

                    # Release commit worker -> disk write, controller invalidation, args sync, and events ALL complete!
                    release_commit.set()
                    renamed = await asyncio.wait_for(rename_task, timeout=3.0)
                    self.assertEqual(renamed['session']['title'], 'After Commit')
                    await bridge.bridge_runtime.host.drain_pending_commits()

                    self.assertIn('cloud-commit-v2', (b_cfg / 'models.toml').read_text(encoding='utf-8'))
                    self.assertTrue(idle_ctrl.closed)
                    self.assertNotIn(sid, bridge.controllers)
                    self.assertEqual(bridge.args.max_steps, 64)
                    self.assertEqual(
                        json.loads(store.session_info(sid)['main_model_json'])['spec']['model_id'],
                        'cloud-commit-v2',
                    )
                    for expected_topic in ('models', 'runtime', 'sessions.list', f'session.{sid}', 'model_sync'):
                        self.assertIn(expected_topic, seen_topics)
                finally:
                    release_commit.set()
                    await bridge.close()

    async def test_full_sync_resets_deleted_execution_settings_while_preserving_cli_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'cfg'
            # Cloud/external settings.toml omits BOTH max_steps and run_timeout!
            _write_cfg(cfg_dir, 'cloud-defaults-v2', max_steps=None)
            args = SimpleNamespace(
                home=root,
                config_dir=cfg_dir,
                max_steps=77,
                run_timeout=30.0,
                cli_options=frozenset({'run_timeout'}),
                config_sources={'max_steps': 'config', 'run_timeout': 'cli'},
            )
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    from nova.bridge.model_config import commit_model_config_change

                    await commit_model_config_change(
                        bridge.bridge_runtime.host,
                        revision=read_revision(cfg_dir),
                        reason='cloud_sync_fetch',
                        raw_request={'kind': 'models'},
                        notify_sessions=True,
                        sync_execution_args=True,
                    )
                    # Deleted config key resets to canonical RunLimits default (180)...
                    self.assertEqual(bridge.args.max_steps, 180)
                    self.assertEqual(bridge.args.config_sources['max_steps'], 'default')
                    # ...while explicit CLI override remains strictly protected!
                    self.assertEqual(bridge.args.run_timeout, 30.0)
                    self.assertEqual(bridge.args.config_sources['run_timeout'], 'cli')
                finally:
                    await bridge.close()

    async def test_auto_sync_rechecks_enabled_and_mode_before_committing_to_disk(self):
        blobs: dict[str, tuple[bytes, str]] = {}
        on_get_hook = {'fn': None}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                hook = on_get_hook['fn']
                if callable(hook):
                    on_get_hook['fn'] = None
                    hook()
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a_home, a_cfg = root / 'a_home', root / 'a_cfg'
            b_home, b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(a_cfg, 'cloud-auto-v2')
            _write_cfg(b_cfg, 'local-auto-v1')

            svc_a = ModelSyncService(a_home, a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('passphrase-auto-policy-1')
            svc_a.save_write_token('write-tok-1')
            svc_a.upload()

            day_clock = {'day': 14}
            svc_b = ModelSyncService(
                b_home, b_cfg,
                secret_store=_MemorySecretStore(),
                http_client_factory=factory,
                now_fn=lambda: dt.datetime(2026, 12, day_clock['day'], 12, 30, tzinfo=dt.timezone(dt.timedelta(hours=8))),
            )
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('passphrase-auto-policy-1')

            with Store(b_home / 'state.db') as store:
                bridge = DesktopBridge(store, SimpleNamespace(home=b_home, config_dir=b_cfg), demo=True)
                bridge._model_sync_service = svc_b
                try:
                    # 1. Disable auto-sync mid-download -> MUST NOT overwrite disk!
                    svc_b.configure_auto_sync(enabled=True, mode='auto')
                    on_get_hook['fn'] = lambda: svc_b.configure_auto_sync(enabled=False)
                    outcome1 = await _run_auto_sync_once(bridge.bridge_runtime.host)
                    self.assertIsNotNone(outcome1)
                    self.assertFalse(outcome1['changed'])
                    self.assertEqual(outcome1['outcome'], 'unchanged')
                    self.assertIn('local-auto-v1', (b_cfg / 'models.toml').read_text(encoding='utf-8'))

                    # 2. Switch auto-sync to mode='notify' mid-download -> MUST NOT overwrite disk, emits update_available!
                    day_clock['day'] = 15
                    svc_b.configure_auto_sync(enabled=True, mode='auto')
                    on_get_hook['fn'] = lambda: svc_b.configure_auto_sync(enabled=True, mode='notify')
                    outcome2 = await _run_auto_sync_once(bridge.bridge_runtime.host)
                    self.assertIsNotNone(outcome2)
                    self.assertFalse(outcome2['changed'])
                    self.assertEqual(outcome2['outcome'], 'update_available')
                    self.assertIn('local-auto-v1', (b_cfg / 'models.toml').read_text(encoding='utf-8'))
                finally:
                    await bridge.close()

    async def test_busy_controller_survives_config_update_and_rebuilds_with_new_config_on_next_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'cfg'
            _write_cfg(cfg_dir, 'model-v1', max_steps=180)
            args = SimpleNamespace(home=root, config_dir=cfg_dir, max_steps=180, approval_mode='trusted')
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    created = await bridge.bridge_runtime.call('sessions.create', {'workspace': ''})
                    sid = created['session']['id']

                    # Register a busy controller on config generation 0.
                    busy_ctrl = _DummyController(sid, bridge._config_generation)
                    bridge.host.register(busy_ctrl)
                    release_run = asyncio.Event()
                    running_task = asyncio.create_task(release_run.wait())
                    bridge.tasks[sid] = running_task
                    self.assertTrue(bridge.busy(sid))

                    # Apply new model config with max_steps=42 while session is busy.
                    _write_cfg(cfg_dir, 'model-v2', max_steps=42)
                    from nova.bridge.model_config import commit_model_config_change

                    await commit_model_config_change(
                        bridge.bridge_runtime.host,
                        revision=read_revision(cfg_dir),
                        reason='cloud_sync_fetch',
                        raw_request={'kind': 'models'},
                        notify_sessions=True,
                        sync_execution_args=True,
                    )
                    # Running controller MUST NOT be killed mid-turn, though generation advanced!
                    self.assertFalse(busy_ctrl.closed)
                    self.assertIs(bridge.controllers.get(sid), busy_ctrl)
                    self.assertEqual(bridge._config_generation, 1)
                    self.assertEqual(bridge.args.max_steps, 42)

                    # Finish the active turn -> session becomes idle.
                    release_run.set()
                    await running_task
                    bridge.tasks.pop(sid, None)
                    self.assertFalse(bridge.busy(sid))

                    # Next turn MUST discard stale generation-0 controller and construct a fresh one with max_steps=42!
                    await bridge.bridge_runtime.call(
                        'sessions.send',
                        {'session': sid, 'text': 'hello after config update', 'mode': 'send', 'attachments': []},
                        idempotency_key='idem-busy-rebuild-1',
                    )
                    new_ctrl = bridge.controllers.get(sid)
                    self.assertIsNotNone(new_ctrl)
                    self.assertIsNot(new_ctrl, busy_ctrl)
                    self.assertTrue(busy_ctrl.closed)
                    self.assertEqual(getattr(new_ctrl, '_config_generation', None), bridge._config_generation)
                    self.assertEqual(new_ctrl.limits.max_steps, 42)
                finally:
                    await bridge.close()

    def test_store_narrow_helpers_for_bridge_plugins(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            sid = store.create_session(ws)
            self.assertIsNone(store.latest_owned_unresolved_review(sid))
            self.assertFalse(store.is_child_delegation_session(sid))
            self.assertFalse(store.is_child_delegation_session(''))

            # session_events_page returns decoded payloads with accurate has_more pagination.
            events, has_more = store.session_events_page(sid, after_seq=0, limit=1)
            self.assertEqual(len(events), 1)
            self.assertIsInstance(events[0]['payload'], dict)
            self.assertFalse(has_more)

            # Create a run marked needs_review and verify latest_owned_unresolved_review returns it.
            from nova.core.types import ModelReply, ToolCall

            store.enqueue(sid, 'trigger review')
            run_id = store.claim(sid)
            step = store.start_step(run_id, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('launch', 'subagent_run', {}),)), {'subagent_run': '1'})
            call_id = store.calls(run_id)[0]['id']
            del_id = store.create_delegation(
                origin_run_id=run_id,
                origin_call_id=call_id,
                task='inspect',
                profile_snapshot={'role': 'research'},
                effective_policy={'mode': 'readonly'},
                budget_scope_id=run_id,
            )
            child_sid = store.delegation(del_id)['child_session_id']
            self.assertTrue(store.is_child_delegation_session(child_sid))

            store.skip_planned(run_id, 'test')
            store.finish(run_id, 'needs_review', 'uncertain_effect')
            self.assertEqual(store.latest_owned_unresolved_review(sid), run_id)

            # Verify read_snapshot() (including nested calls) and session_reads/model_config Store helpers.
            self.assertFalse(store.db.in_transaction)
            with store.read_snapshot():
                self.assertTrue(store.db.in_transaction)
                with store.read_snapshot():
                    self.assertTrue(store.db.in_transaction)
                    self.assertEqual(store.latest_run_brief(sid)['id'], run_id)
                    self.assertEqual(store.run_brief(run_id)['status'], 'needs_review')
                self.assertTrue(store.db.in_transaction)
            self.assertFalse(store.db.in_transaction)

            self.assertEqual(store.queued_task_count(sid), 0)
            self.assertIn(sid, store.active_sessions_without_main_model())
            self.assertEqual(store.active_sessions_with_main_model(), [])
            self.assertIsNone(store.other_active_root_session(sid))
            self.assertIsNone(store.latest_context_note_failure(sid))
            self.assertTrue(len(store.sync_event_cursor_page(sid, 0, limit=10)) >= 1)
            self.assertTrue(len(store.usage_history_rows()) >= 1)

            # resolve_channel_secret_value validates ASCII keys and rejects invalid credential refs.
            from nova.credential_vault import VaultError
            from nova.model.credentials import resolve_channel_secret_value

            self.assertEqual(
                resolve_channel_secret_value('  sk-valid-key-123  ', config_path=Path(tmp) / 'channels.toml'),
                'sk-valid-key-123',
            )
            with self.assertRaises(ValueError):
                resolve_channel_secret_value('sk-bad key with space', config_path=Path(tmp) / 'channels.toml')
            with self.assertRaises(VaultError) as cm:
                resolve_channel_secret_value('credential://badref', config_path=Path(tmp) / 'channels.toml')
            self.assertEqual(cm.exception.code, 'invalid_ref')


if __name__ == '__main__':
    unittest.main()
