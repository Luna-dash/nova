"""NOVA Bridge v2 plugin: encrypted cloud model settings sync (NVMS1, desktop-only)."""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import Any, Literal

from nova.bridge.model_config import commit_model_config_change
from nova.bridge.plugins.models import ModelsState, build_models_state
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext, BridgeHostContext
from nova.bridge.schema import EmptyInput
from nova.model.sync_client import ModelSyncService


# ---------------------------------------------------------------------------
# Strongly typed wire schemas (single source of truth for codegen)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class RemoteSyncMetaView:
    version: int
    ts: str | None = None
    size: int | None = None
    device: str | None = None
    client: str | None = None
    sha256_short: str | None = None
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class AutoSyncStatusView:
    enabled: bool
    mode: Literal['auto', 'notify']
    running: bool
    schedule: str
    next_check: str | None = None
    last_attempt_day: str | None = None
    last_checked: str | None = None
    last_updated: str | None = None
    result: str = 'never'
    message: str = '尚未检查'


@dataclass(frozen=True, slots=True)
class ModelSyncConfigView:
    sync_url: str
    effective_url: str
    env_url_override: bool
    credential_storage_supported: bool
    key_configured: bool
    key_source: str
    key_preview: str
    write_key_configured: bool
    write_key_source: str
    write_key_preview: str
    can_upload: bool
    configured: bool
    auto_sync: AutoSyncStatusView
    last_remote_meta: RemoteSyncMetaView | None = None


@dataclass(frozen=True, slots=True)
class SaveSyncConfigInput:
    sync_url: str


@dataclass(frozen=True, slots=True)
class SaveSyncKeyInput:
    sync_key: str | None = None
    clear: bool = False


@dataclass(frozen=True, slots=True)
class SaveWriteTokenInput:
    write_token: str | None = None
    clear: bool = False


@dataclass(frozen=True, slots=True)
class ExportOnboardingOutput:
    code: str


@dataclass(frozen=True, slots=True)
class ImportOnboardingInput:
    code: str


@dataclass(frozen=True, slots=True)
class ConfigureAutoSyncInput:
    enabled: bool
    mode: Literal['auto', 'notify'] | None = None


@dataclass(frozen=True, slots=True)
class SyncTestStepView:
    id: str
    label: str
    ok: bool
    detail: str
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class TestConnectionOutput:
    ok: bool
    remote_exists: bool
    can_upload: bool
    steps: list[SyncTestStepView]
    remote_meta: RemoteSyncMetaView | None = None
    latency_ms: int | None = None
    origin: str | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class SyncChannelDiffItem:
    id: str
    detail: str | None = None
    changed_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SyncModelDiffItem:
    id: str
    channel: str = ''
    model_id: str = ''
    changed_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SyncBundleDiffView:
    channels_added: list[SyncChannelDiffItem]
    channels_removed: list[SyncChannelDiffItem]
    channels_modified: list[SyncChannelDiffItem]
    models_added: list[SyncModelDiffItem]
    models_removed: list[SyncModelDiffItem]
    models_modified: list[SyncModelDiffItem]
    unchanged_models: int
    order_changed: bool
    routing_changed: list[str]


@dataclass(frozen=True, slots=True)
class InspectSyncStatusOutput:
    state: Literal['in_sync', 'remote_newer', 'local_ahead', 'diverged', 'remote_empty', 'local_missing']
    in_sync: bool
    local_exists: bool
    remote_exists: bool
    can_upload: bool
    latency_ms: int
    local_sha256_short: str | None = None
    remote_meta: RemoteSyncMetaView | None = None
    origin: str | None = None
    request_id: str | None = None
    fetch_diff: SyncBundleDiffView | None = None
    upload_diff: SyncBundleDiffView | None = None
    vault_ref_warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class UploadSyncInput:
    expected_etag: str | None = None
    force: bool = False


@dataclass(frozen=True, slots=True)
class UploadSyncOutput:
    uploaded: bool
    pending_confirmation: bool
    version: int
    sha256_short: str
    size: int
    message: str
    vault_ref_warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class FetchSyncOutput:
    changed: bool
    version: int
    message: str
    sha256_short: str | None = None
    backup_path: str | None = None
    vault_ref_warnings: list[str] = field(default_factory=list)
    models_state: ModelsState | None = None


@dataclass(frozen=True, slots=True)
class ModelSyncChangedPayload:
    reason: str
    auto_result: str | None = None


# ---------------------------------------------------------------------------
# Service binding & handlers
# ---------------------------------------------------------------------------

def get_sync_service(host: BridgeHostContext) -> ModelSyncService:
    # Honor explicit test seam if a test injected a mock service directly onto bridge.
    injected = getattr(host.bridge, '_model_sync_service', None)
    if injected is not None:
        return injected
    state = host.plugin_state('model_sync')
    svc = state.get('service')
    if svc is None:
        svc = ModelSyncService(host.args.home, host.args.config_dir)
        state['service'] = svc
    return svc


def _emit_sync_changed(ctx: BridgeCallContext, reason: str, *, auto_result: str | None = None) -> None:
    payload: dict[str, Any] = {'reason': reason}
    if auto_result is not None:
        payload['auto_result'] = auto_result
    ctx.emit_event('model_sync', 'updated', payload)


async def _handle_get_config(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    return await asyncio.to_thread(svc.get_config_view)


async def _handle_save_config(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    view = await asyncio.to_thread(svc.save_url, str(args.get('sync_url', '')))
    _emit_sync_changed(ctx, 'save_config')
    return view


async def _handle_save_key(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    view = await asyncio.to_thread(
        svc.save_read_key,
        args.get('sync_key'),
        clear=bool(args.get('clear', False)),
    )
    _emit_sync_changed(ctx, 'save_key')
    return view


async def _handle_save_write_token(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    view = await asyncio.to_thread(
        svc.save_write_token,
        args.get('write_token'),
        clear=bool(args.get('clear', False)),
    )
    _emit_sync_changed(ctx, 'save_write_token')
    return view


async def _handle_export_onboarding(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    code = await asyncio.to_thread(svc.export_onboarding)
    return {'code': code}


async def _handle_import_onboarding(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    view = await asyncio.to_thread(svc.import_onboarding, str(args.get('code', '')))
    _emit_sync_changed(ctx, 'import_onboarding')
    return view


async def _handle_configure_auto(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    view = await asyncio.to_thread(
        svc.configure_auto_sync,
        enabled=bool(args.get('enabled', False)),
        mode=args.get('mode'),
    )
    _emit_sync_changed(ctx, 'configure_auto')
    return view


async def _handle_test_connection(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    result = await asyncio.to_thread(svc.test_connection)
    _emit_sync_changed(ctx, 'test_connection')
    return result


async def _handle_inspect_status(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    return await asyncio.to_thread(svc.inspect_status)


async def _handle_upload(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    result = await asyncio.to_thread(
        svc.upload,
        expected_etag=args.get('expected_etag'),
        force=bool(args.get('force', False)),
    )
    _emit_sync_changed(ctx, 'upload')
    return result


async def _handle_fetch(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    svc = get_sync_service(ctx.host)
    # Download and decrypt completely OUTSIDE mutation_lock so slow network I/O never stalls the bridge.
    prepared = await asyncio.to_thread(svc.prepare_fetch)
    ctx.cancel_token.raise_if_cancelled()
    models_state = None
    if prepared.status == 'ready':
        async def _commit_ready() -> tuple[dict[str, Any], dict[str, Any] | None]:
            res = await asyncio.to_thread(svc.commit_fetch, prepared)
            state = None
            if res.get('changed'):
                from nova.model.settings import read_revision

                revision = str(res.get('revision') or '') or read_revision(ctx.args.config_dir)
                change = await commit_model_config_change(
                    ctx.host,
                    revision=revision,
                    reason='cloud_sync_fetch',
                    raw_request={'kind': 'models'},
                    notify_sessions=True,
                    sync_execution_args=True,
                )
                state = build_models_state(ctx.bridge, synced_sessions=change.synced_sessions)
            ctx.host.publish_event('model_sync', 'updated', {'reason': 'fetch'})
            return res, state

        result, models_state = await ctx.host.run_uninterruptible_commit(_commit_ready)
    else:
        result = await asyncio.to_thread(svc.commit_fetch, prepared)
        _emit_sync_changed(ctx, 'fetch')
    return {
        'changed': bool(result.get('changed')),
        'version': int(result.get('version', 0)),
        'sha256_short': result.get('sha256_short'),
        'backup_path': result.get('backup_path'),
        'vault_ref_warnings': list(result.get('vault_ref_warnings') or ()),
        'message': str(result.get('message') or ''),
        'models_state': models_state,
    }


# ---------------------------------------------------------------------------
# Lifecycle hooks: daily auto-sync minute ticker
# ---------------------------------------------------------------------------

async def _run_auto_sync_once(host: BridgeHostContext) -> dict[str, Any] | None:
    svc = get_sync_service(host)
    if not svc.is_daily_auto_sync_due():
        return None
    # Perform network check/download OUTSIDE mutation_lock; acquire lock only for fast CAS disk apply + propagation.
    prep = await asyncio.to_thread(svc.prepare_daily_auto_sync_if_due)
    if prep is None:
        return None
    commit_started = False
    try:
        if prep.needs_commit:
            async def _commit_auto() -> dict[str, Any]:
                res = await asyncio.to_thread(svc.commit_daily_auto_sync, prep)
                if res.get('changed'):
                    from nova.model.settings import read_revision

                    rev = str(res.get('revision') or '') or read_revision(host.args.config_dir)
                    await commit_model_config_change(
                        host,
                        revision=rev,
                        reason='auto_sync_fetch',
                        raw_request={'kind': 'models'},
                        notify_sessions=True,
                        sync_execution_args=True,
                    )
                host.publish_event('model_sync', 'auto_tick', {
                    'reason': 'auto_sync',
                    'auto_result': str(res.get('outcome') or ''),
                })
                return res

            commit_started = True
            return await host.run_uninterruptible_commit(_commit_auto)

        outcome = await asyncio.to_thread(svc.commit_daily_auto_sync, prep)
    finally:
        if not commit_started and not prep.finalized:
            svc.abort_daily_auto_sync(prep)

    host.publish_event('model_sync', 'auto_tick', {
        'reason': 'auto_sync',
        'auto_result': str(outcome.get('outcome') or ''),
    })
    return outcome


async def _auto_sync_loop(host: BridgeHostContext) -> None:
    # Give desktop startup a brief grace period before checking if today's noon sync is due.
    await asyncio.sleep(5.0)
    while True:
        try:
            await _run_auto_sync_once(host)
        except asyncio.CancelledError:
            raise
        except Exception:
            import logging
            logging.getLogger(__name__).warning('model auto-sync loop tick failed', exc_info=True)
        await asyncio.sleep(60.0)


async def _startup_model_sync(host: BridgeHostContext) -> None:
    state = host.plugin_state('model_sync')
    if state.get('task') is not None:
        return
    # Only spawn background auto-sync loop when serving real desktop runtime (avoid noisy test tasks unless started).
    if host.is_serving:
        state['task'] = asyncio.create_task(_auto_sync_loop(host))


async def _close_model_sync(host: BridgeHostContext) -> None:
    task = host.plugin_state('model_sync').pop('task', None)
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def build_model_sync_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='model_sync',
        ops=(
            OpSpec(
                name='model_sync.get_config',
                handler=_handle_get_config,
                input_schema=EmptyInput,
                output_schema=ModelSyncConfigView,
                kind='query',
                timeout_ms=15_000,
                access=desktop_only,
                cache_scope='model_sync',
                description='Read NOVA model sync configuration, masked credential state, and auto-sync status',
            ),
            OpSpec(
                name='model_sync.save_config',
                handler=_handle_save_config,
                input_schema=SaveSyncConfigInput,
                output_schema=ModelSyncConfigView,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.save_key',
                handler=_handle_save_key,
                input_schema=SaveSyncKeyInput,
                output_schema=ModelSyncConfigView,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.save_write_token',
                handler=_handle_save_write_token,
                input_schema=SaveWriteTokenInput,
                output_schema=ModelSyncConfigView,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.export_onboarding',
                handler=_handle_export_onboarding,
                input_schema=EmptyInput,
                output_schema=ExportOnboardingOutput,
                kind='query',
                timeout_ms=15_000,
                access=desktop_only,
            ),
            OpSpec(
                name='model_sync.import_onboarding',
                handler=_handle_import_onboarding,
                input_schema=ImportOnboardingInput,
                output_schema=ModelSyncConfigView,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.configure_auto',
                handler=_handle_configure_auto,
                input_schema=ConfigureAutoSyncInput,
                output_schema=ModelSyncConfigView,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.test_connection',
                handler=_handle_test_connection,
                input_schema=EmptyInput,
                output_schema=TestConnectionOutput,
                kind='query',
                execution='concurrent',
                timeout_ms=30_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.inspect_status',
                handler=_handle_inspect_status,
                input_schema=EmptyInput,
                output_schema=InspectSyncStatusOutput,
                kind='query',
                execution='concurrent',
                timeout_ms=30_000,
                access=desktop_only,
            ),
            OpSpec(
                name='model_sync.upload',
                handler=_handle_upload,
                input_schema=UploadSyncInput,
                output_schema=UploadSyncOutput,
                kind='mutation',
                execution='concurrent',
                timeout_ms=60_000,
                access=desktop_only,
                emits=('model_sync',),
            ),
            OpSpec(
                name='model_sync.fetch',
                handler=_handle_fetch,
                input_schema=EmptyInput,
                output_schema=FetchSyncOutput,
                kind='mutation',
                lock='none',  # Acquires mutation_lock internally ONLY during short CAS disk commit.
                execution='concurrent',
                timeout_ms=60_000,
                access=desktop_only,
                emits=('models', 'runtime', 'model_sync', 'sessions.list'),
            ),
        ),
        topics=(
            TopicSpec(
                pattern='model_sync',
                payload_schema=ModelSyncChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
        startup=_startup_model_sync,
        close=_close_model_sync,
    )
