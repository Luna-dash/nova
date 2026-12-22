"""Single authoritative post-commit coordinator for all 3-TOML model configuration writes.

Every mutation path that modifies ``channels.toml``, ``models.toml``, or ``settings.toml``
(local model editing, legacy save_model_config, manual/auto cloud sync, external TOML edits,
credential vault migration, and runtime execution settings) funnels through
:func:`commit_model_config_change` so watcher echo suppression, idle session model syncing,
idle controller invalidation, and domain event propagation stay 100% consistent.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any

from nova.bridge.runtime import BridgeHostContext


@dataclass(frozen=True, slots=True)
class ModelConfigChangeResult:
    revision: str
    reason: str
    synced_sessions: int
    affected_sessions: tuple[str, ...]


def note_model_config_written(host: BridgeHostContext, revision: str) -> None:
    """Suppress echo events from the background 3-TOML watcher for our own writes."""
    if not revision:
        return
    watcher = host.plugin_state('models').get('toml_watcher')
    if watcher is not None:
        watcher.note_written(revision)


def sync_runtime_execution_args(
    args: Any,
    saved_settings: dict[str, Any] | None,
    requested_values: dict[str, Any] | None = None,
) -> None:
    """Apply persisted ``settings.toml`` execution limits/context fields to live ``bridge.args``.

    When ``requested_values`` is ``None`` (full replacement via cloud sync or external TOML edit),
    every non-CLI execution key absent from ``saved_settings`` is reset back to its canonical
    default while preserving explicit ``args.cli_options`` overrides.
    """
    from nova.core.limits import RunLimits

    defaults = RunLimits()
    reset_defaults: dict[str, Any] = {
        'tool_result_view': 'compact',
        'context_plugins': None,
        'max_steps': defaults.max_steps,
        'run_timeout': defaults.timeout,
        'question_timeout': defaults.question_timeout,
        'model_retries': defaults.model_retries,
        'model_retry_timeout': defaults.model_retry_timeout,
        'tool_batch_chars': defaults.tool_batch_chars,
        'file_read_chars': defaults.file_read_chars,
        'code_run_chars': defaults.code_run_chars,
        'context_profile': None,
        'context_offset': None,
        'context_prepare': None,
        'context_trigger': None,
        'context_target': None,
        'context_note': None,
        'no_context_notes': False,
    }
    settings = saved_settings if isinstance(saved_settings, dict) else {}
    full_sync = requested_values is None
    req_vals = requested_values if isinstance(requested_values, dict) else {}
    cli_options = frozenset(getattr(args, 'cli_options', ()) or ())
    sources = getattr(args, 'config_sources', None)
    has_sources = isinstance(sources, dict)

    for key, default in reset_defaults.items():
        if full_sync and key in cli_options:
            continue
        if key in settings:
            setattr(args, key, settings[key])
            if has_sources:
                sources[key] = 'config'
        elif (full_sync or (key in req_vals and req_vals.get(key) is None)) and hasattr(args, key):
            setattr(args, key, default)
            if has_sources:
                sources[key] = 'default'


async def commit_model_config_change(
    host: BridgeHostContext,
    *,
    revision: str,
    reason: str,
    raw_request: dict[str, Any] | None = None,
    sync_idle_sessions: bool = True,
    notify_sessions: bool = False,
    note_watcher: bool = True,
    emit_models: bool = True,
    models_event: str = 'updated',
    emit_runtime: bool = True,
    runtime_reason: str | None = None,
    sync_execution_args: bool = False,
    saved_settings: dict[str, Any] | None = None,
    requested_values: dict[str, Any] | None = None,
) -> ModelConfigChangeResult:
    """Propagate a committed 3-TOML model configuration change across the entire host."""
    if sync_execution_args:
        settings_map = saved_settings
        if settings_map is None:
            cfg_dir = getattr(host.args, 'config_dir', None)
            if cfg_dir is not None:
                with contextlib.suppress(Exception):
                    from nova.model.settings import read_config

                    settings_map = read_config(cfg_dir).get('settings')
        sync_runtime_execution_args(host.args, settings_map, requested_values)

    if note_watcher and revision:
        note_model_config_written(host, revision)

    synced = 0
    affected: list[str] = []
    if sync_idle_sessions:
        synced, affected = host.sync_idle_session_models(raw_request or {'kind': 'models'})

    await host.invalidate_idle_controllers()

    if emit_models:
        host.publish_event(
            'models',
            models_event,
            {'revision': revision, 'reason': reason, 'affected_sessions': affected},
            invalidate=('models',),
        )
    if emit_runtime:
        host.publish_event(
            'runtime',
            'updated',
            {
                'revision': revision,
                'reason': runtime_reason or reason,
                'features': host.features(),
            },
            invalidate=('runtime',),
        )

    if affected or notify_sessions:
        host.publish_event(
            'sessions.list',
            'updated',
            {'reason': reason, 'session_ids': affected},
            invalidate=('sessions',),
        )
        # Notify affected sessions AND idle active sessions following global default so their Snapshot refreshes.
        notify_ids = set(affected)
        store = host.store
        if store is not None:
            with contextlib.suppress(Exception):
                notify_ids.update(store.active_sessions_without_main_model())
            for sid in notify_ids:
                with contextlib.suppress(Exception):
                    cursor = store.latest_event_seq(sid)
                    host.publish_event(
                        f'session.{sid}',
                        'controls_changed',
                        {'session': sid, 'cursor': cursor, 'live_only': False, 'reason': 'model_synced'},
                    )

    return ModelConfigChangeResult(
        revision=revision,
        reason=reason,
        synced_sessions=synced,
        affected_sessions=tuple(affected),
    )
