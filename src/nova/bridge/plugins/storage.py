"""NOVA Bridge v2 plugin: storage usage diagnostics, retention policy, maintenance, vacuum, and eval cleanup."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nova.bridge.errors import BRIDGE_INVALID_ARGS, NovaError
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput
from nova.model.schema import normalize_retention_config


@dataclass(frozen=True, slots=True)
class RetentionPolicyView:
    enabled: bool
    warm_after_days: int
    trash_retention_days: int
    checkpoint_max_turns: int
    checkpoint_retention_days: int
    cold_archive_after_days: int
    max_storage_mib: int


@dataclass(frozen=True, slots=True)
class StorageStatusView:
    db_bytes: int
    wal_bytes: int
    free_page_bytes: int
    auto_vacuum_mode: int
    l4_bytes: int
    blob_bytes: int
    checkpoint_bytes: int
    attachment_bytes: int
    tasks_bytes: int
    managed_state_bytes: int
    active_sessions_count: int
    warm_sessions_count: int
    pinned_sessions_count: int
    trash_sessions_count: int
    trash_estimated_bytes: int
    cold_archives_count: int
    cold_archives_bytes: int
    usage_rollups_count: int
    evals_runs_count: int
    evals_bytes: int
    sqlite_logical_bytes: int = 0
    pending_checkpoint_bytes: int = 0
    logical_managed_bytes: int = 0


@dataclass(frozen=True, slots=True)
class StorageStateOutput:
    status: StorageStatusView
    policy: RetentionPolicyView
    settings_revision: str


@dataclass(frozen=True, slots=True)
class StorageUpdatePolicyInput:
    revision: str
    policy: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StorageMaintainOutput:
    report: dict[str, Any]
    state: StorageStateOutput


@dataclass(frozen=True, slots=True)
class StorageVacuumOutput:
    status: dict[str, Any]
    state: StorageStateOutput


@dataclass(frozen=True, slots=True)
class StorageCleanEvalsInput:
    apply: bool = False
    keep_latest: int = 0
    older_than_days: int = 0


@dataclass(frozen=True, slots=True)
class StorageCleanEvalsOutput:
    report: dict[str, Any]
    state: StorageStateOutput


@dataclass(frozen=True, slots=True)
class StorageChangedPayload:
    reason: str
    reclaimed_bytes: int = 0


def _read_policy_and_revision(bridge: Any) -> tuple[dict[str, Any], str]:
    revision = ''
    raw_retention = None
    cfg_dir = getattr(bridge.args, 'config_dir', None)
    if cfg_dir is not None:
        try:
            from nova.model.settings import read_config
            cfg = read_config(cfg_dir)
            revision = str(cfg.get('revision') or '')
            raw_retention = (cfg.get('settings') or {}).get('retention')
        except Exception:
            pass
    if raw_retention is None:
        raw_retention = getattr(bridge.args, 'retention', None)
    return normalize_retention_config(raw_retention), revision


def build_storage_state(bridge: Any) -> dict[str, Any]:
    policy, revision = _read_policy_and_revision(bridge)
    status = bridge.store.storage_status(
        data_dir=getattr(bridge.args, 'data_dir', None),
        temp_dir=getattr(bridge.args, 'temp_dir', None),
    )
    return {
        'status': status,
        'policy': policy,
        'settings_revision': revision,
    }


def _require_globally_idle(bridge: Any) -> None:
    if getattr(bridge, 'compacting_sessions', None):
        raise NovaError(BRIDGE_INVALID_ARGS, '正在整理上下文，请稍后再执行存储维护', retryable=True)
    for sid in list(getattr(bridge, 'controllers', ())):
        if bridge.busy(sid):
            raise NovaError(BRIDGE_INVALID_ARGS, '存在运行中的任务，请先等待或停止后再执行维护', retryable=True)


async def _handle_get_state(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return build_storage_state(ctx.bridge)


async def _handle_update_policy(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config
    raw_policy = args.get('policy')
    if not isinstance(raw_policy, dict):
        raise NovaError(BRIDGE_INVALID_ARGS, 'policy 必须是对象', retryable=False)
    current_policy, _ = _read_policy_and_revision(ctx.bridge)
    merged = {**current_policy, **raw_policy}
    validated = normalize_retention_config(merged)
    save_config(
        ctx.args.config_dir,
        {'revision': args['revision'], 'kind': 'settings', 'values': {'retention': validated}},
    )
    ctx.args.retention = validated
    state = build_storage_state(ctx.bridge)
    ctx.emit_event('storage', 'updated', {'reason': 'policy_updated', 'reclaimed_bytes': 0}, invalidate=('storage',))
    return state


async def _handle_preview_maintain(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    policy, _ = _read_policy_and_revision(ctx.bridge)
    report = ctx.store.run_maintenance(
        policy,
        data_dir=getattr(ctx.args, 'data_dir', None),
        temp_dir=getattr(ctx.args, 'temp_dir', None),
        apply=False,
    )
    return {'report': report, 'state': build_storage_state(ctx.bridge)}


async def _handle_apply_maintain(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    _require_globally_idle(ctx.bridge)
    policy, _ = _read_policy_and_revision(ctx.bridge)
    report = ctx.store.run_maintenance(
        policy,
        data_dir=getattr(ctx.args, 'data_dir', None),
        temp_dir=getattr(ctx.args, 'temp_dir', None),
        apply=True,
    )
    reclaimed = int(report.get('total_reclaimed_bytes') or 0)
    ctx.emit_event(
        'storage', 'updated',
        {'reason': 'maintain_applied', 'reclaimed_bytes': reclaimed},
        invalidate=('storage', 'sessions'),
    )
    if report.get('trash', {}).get('purged_roots', 0) > 0 or report.get('cold', {}).get('archived'):
        ctx.emit_event('sessions.list', 'updated', {'reason': 'maintain'}, invalidate=('sessions',))
    return {'report': report, 'state': build_storage_state(ctx.bridge)}


async def _handle_vacuum(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    _require_globally_idle(ctx.bridge)
    from nova.store import archive
    status = archive.vacuum(ctx.store)
    ctx.emit_event(
        'storage', 'updated',
        {'reason': 'vacuum_applied', 'reclaimed_bytes': 0},
        invalidate=('storage',),
    )
    return {'status': status, 'state': build_storage_state(ctx.bridge)}


async def _handle_clean_evals(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.store.lifecycle import clean_eval_artifacts
    data_dir = getattr(ctx.args, 'data_dir', None)
    if data_dir is None:
        raise NovaError(BRIDGE_INVALID_ARGS, '无法定位数据目录', retryable=False)
    apply = bool(args.get('apply', False))
    keep_latest = max(0, int(args.get('keep_latest', 0) or 0))
    older_than_days = max(0, int(args.get('older_than_days', 0) or 0))
    report = clean_eval_artifacts(
        data_dir,
        keep_latest=keep_latest,
        older_than_days=older_than_days,
        apply=apply,
    )
    if apply and report.get('removed_bytes', 0) > 0:
        ctx.emit_event(
            'storage', 'updated',
            {'reason': 'evals_cleaned', 'reclaimed_bytes': int(report['removed_bytes'])},
            invalidate=('storage',),
        )
    return {'report': report, 'state': build_storage_state(ctx.bridge)}


def build_storage_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='storage',
        ops=(
            OpSpec(
                name='storage.get_state',
                handler=_handle_get_state,
                input_schema=EmptyInput,
                output_schema=StorageStateOutput,
                kind='query',
                access=desktop_only,
                cache_scope='storage',
            ),
            OpSpec(
                name='storage.update_policy',
                handler=_handle_update_policy,
                input_schema=StorageUpdatePolicyInput,
                output_schema=StorageStateOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                invalidates=('storage',),
                emits=('storage',),
            ),
            OpSpec(
                name='storage.preview_maintain',
                handler=_handle_preview_maintain,
                input_schema=EmptyInput,
                output_schema=StorageMaintainOutput,
                kind='query',
                access=desktop_only,
            ),
            OpSpec(
                name='storage.apply_maintain',
                handler=_handle_apply_maintain,
                input_schema=EmptyInput,
                output_schema=StorageMaintainOutput,
                kind='mutation',
                lock='mutation',
                timeout_ms=120_000,
                access=desktop_only,
                invalidates=('storage', 'sessions'),
                emits=('storage', 'sessions.list'),
            ),
            OpSpec(
                name='storage.vacuum',
                handler=_handle_vacuum,
                input_schema=EmptyInput,
                output_schema=StorageVacuumOutput,
                kind='mutation',
                lock='mutation',
                timeout_ms=120_000,
                access=desktop_only,
                invalidates=('storage',),
                emits=('storage',),
            ),
            OpSpec(
                name='storage.clean_evals',
                handler=_handle_clean_evals,
                input_schema=StorageCleanEvalsInput,
                output_schema=StorageCleanEvalsOutput,
                kind='mutation',
                lock='mutation',
                timeout_ms=120_000,
                access=desktop_only,
                invalidates=('storage',),
                emits=('storage',),
            ),
        ),
        topics=(
            TopicSpec(
                pattern='storage',
                payload_schema=StorageChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
    )
