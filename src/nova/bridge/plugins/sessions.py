"""NOVA Bridge v2 plugin: sessions, timeline sync, execution, subagents, attachments, deliverables, checkpoints."""
from __future__ import annotations

import asyncio
import base64
import binascii
import copy
from dataclasses import dataclass, field
from pathlib import Path
import sys
from typing import Any, Literal

from nova.attachments import DEFAULT_MAX_BYTES
from nova.bridge.errors import BRIDGE_ACCESS_DENIED, SESSION_NOT_FOUND, NovaError
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput
from nova.bridge import session_ops
from nova.bridge_policy import bridge_path_policy
from nova.directories import temp_root
from nova.runtime import make_controller, make_model
from nova.workspaces import open_session


# ── Schemas ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class SessionsListInput:
    limit: int | None = None
    cursor: str | None = None
    query: str | None = None
    include_session: str | None = None
    session_ids: list[str] | None = None


@dataclass(frozen=True, slots=True)
class SessionsListOutput:
    sessions: list[dict[str, Any]]
    demo: bool
    features: dict[str, bool]
    has_more: bool = False
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class SessionCreateInput:
    workspace: str = ''
    profile: str | None = None
    effort: str | None = None
    persona: str | None = None


@dataclass(frozen=True, slots=True)
class SessionSnapshotInput:
    session: str
    limit: int = 120


@dataclass(frozen=True, slots=True)
class SessionSnapshotOutput:
    session: dict[str, Any]
    messages: list[dict[str, Any]]
    calls: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    run_steps: dict[str, list[dict[str, Any]]]
    history: dict[str, Any]
    cursor: int
    busy: bool
    queued_count: int
    approval_mode: str
    file_scope: str
    trusted_paths_count: int
    model_selection: dict[str, Any] | None = None
    model_fallback: dict[str, Any] | None = None
    live: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    project: dict[str, Any] | None = None
    materials: dict[str, Any] | None = None
    recovery: dict[str, Any] | None = None
    maintenance_warning: dict[str, Any] | None = None
    subagents: dict[str, Any] | None = None
    question: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SessionSyncInput:
    session: str
    cursor: int = 0
    limit: int = 128


@dataclass(frozen=True, slots=True)
class SessionSyncOutput:
    reset: bool
    from_cursor: int | None = None
    next_cursor: int | None = None
    has_more: bool | None = None
    session: dict[str, Any] | None = None
    messages: list[dict[str, Any]] | None = None
    calls: list[dict[str, Any]] | None = None
    runs: list[dict[str, Any]] | None = None
    run_steps: dict[str, list[dict[str, Any]]] | None = None
    busy: bool | None = None
    queued_count: int | None = None
    approval_mode: str | None = None
    file_scope: str | None = None
    trusted_paths_count: int | None = None
    model_selection: dict[str, Any] | None = None
    model_fallback: dict[str, Any] | None = None
    live: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    project: dict[str, Any] | None = None
    materials: dict[str, Any] | None = None
    recovery: dict[str, Any] | None = None
    maintenance_warning: dict[str, Any] | None = None
    subagents: dict[str, Any] | None = None
    question: dict[str, Any] | None = None
    approval: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SessionHistoryInput:
    session: str
    before: int | None = None
    limit: int = 120


@dataclass(frozen=True, slots=True)
class SessionHistoryOutput:
    messages: list[dict[str, Any]]
    calls: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    run_steps: dict[str, list[dict[str, Any]]]
    history: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SessionEventsAfterInput:
    session: str
    cursor: int = 0
    limit: int = 128


@dataclass(frozen=True, slots=True)
class SessionEventsAfterOutput:
    events: list[dict[str, Any]]
    next_cursor: int
    has_more: bool


@dataclass(frozen=True, slots=True)
class SessionRenameInput:
    session: str
    title: str | None = None


@dataclass(frozen=True, slots=True)
class SessionIdInput:
    session: str


@dataclass(frozen=True, slots=True)
class SessionDeleteInput:
    session: str
    permanent: bool = False


@dataclass(frozen=True, slots=True)
class SessionDeleteOutput:
    deleted: bool
    permanent: bool = False
    reclaimed_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class SessionPinInput:
    session: str
    pinned: bool = True


@dataclass(frozen=True, slots=True)
class DeletedSessionItem:
    id: str
    workspace: str
    workspace_kind: str
    created_at: str
    deleted_at: str
    message_count: int
    child_session_count: int
    estimated_bytes: int
    title: str | None = None
    workspace_name: str | None = None
    task_preview: str | None = None
    skeletonized_at: str | None = None


@dataclass(frozen=True, slots=True)
class DeletedSessionsListOutput:
    deleted: list[DeletedSessionItem]


@dataclass(frozen=True, slots=True)
class SessionRestoreOutput:
    restored: bool
    session: str
    restored_sessions: int


@dataclass(frozen=True, slots=True)
class SessionPurgeInput:
    sessions: list[str] | None = None
    all_deleted: bool = False


@dataclass(frozen=True, slots=True)
class SessionPurgeOutput:
    purged_roots: int
    purged_sessions: int
    estimated_reclaimed_bytes: int
    sandbox_bytes_removed: int
    skipped_protected: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class SessionSendInput:
    session: str
    text: str = ''
    mode: Literal['send', 'queue', 'steer'] = 'send'
    attachments: list[str] | None = None


@dataclass(frozen=True, slots=True)
class SessionAcceptedOutput:
    accepted: bool
    input_id: str | None = None
    attachments: list[str] | None = None
    session: str | None = None
    text: str | None = None


@dataclass(frozen=True, slots=True)
class SessionAnswerInput:
    session: str
    id: str
    text: str | None = None
    option_id: str | None = None


@dataclass(frozen=True, slots=True)
class SessionApproveInput:
    session: str
    id: str
    decision: Literal['once', 'session', 'deny']


@dataclass(frozen=True, slots=True)
class SessionCompactInput:
    session: str
    retry: bool = False


@dataclass(frozen=True, slots=True)
class SessionCompactOutput:
    result: dict[str, Any]
    snapshot: SessionSnapshotOutput


@dataclass(frozen=True, slots=True)
class SessionResolveReviewInput:
    session: str
    run: str | None = None
    note: str = ''


@dataclass(frozen=True, slots=True)
class SessionResolveReviewOutput:
    resolved: str
    snapshot: SessionSnapshotOutput


@dataclass(frozen=True, slots=True)
class SessionSelectModelInput:
    session: str
    profile: str
    effort: str | None = None


@dataclass(frozen=True, slots=True)
class SessionSelectApprovalModeInput:
    session: str
    mode: str
    origin: str | None = None


@dataclass(frozen=True, slots=True)
class SessionSelectSubagentModeInput:
    session: str
    mode: str


@dataclass(frozen=True, slots=True)
class SessionSubagentModeOutput:
    mode: str


@dataclass(frozen=True, slots=True)
class SessionSelectSubagentModelInput:
    session: str
    profile: str | None = None
    inherit_global: bool = False


@dataclass(frozen=True, slots=True)
class SessionSubagentModelOutput:
    selection: dict[str, str] | None


@dataclass(frozen=True, slots=True)
class SessionSubagentMessageInput:
    session: str
    delegation_id: str
    text: str
    message_id: str


@dataclass(frozen=True, slots=True)
class SessionSubagentAnswerInput:
    session: str
    delegation_id: str
    question_id: str
    dedup_key: str
    text: str | None = None
    option_id: str | None = None


@dataclass(frozen=True, slots=True)
class SessionSubagentEnvelopeOutput:
    accepted: bool
    envelope_id: str | None = None
    session: str | None = None
    text: str | None = None


@dataclass(frozen=True, slots=True)
class SessionSubagentStopInput:
    session: str
    delegation_id: str


@dataclass(frozen=True, slots=True)
class WorkspaceOptionsOutput:
    scratch_root: str


@dataclass(frozen=True, slots=True)
class ValidateWorkspaceInput:
    workspace: str = ''


@dataclass(frozen=True, slots=True)
class ValidateWorkspaceOutput:
    workspace: str


@dataclass(frozen=True, slots=True)
class ClipboardFilesOutput:
    paths: list[str]


@dataclass(frozen=True, slots=True)
class SourcePreviewInput:
    path: str


@dataclass(frozen=True, slots=True)
class SourcePreviewOutput:
    kind: str
    name: str
    sha256: str
    media_type: str
    format: str
    byte_count: int
    url: str
    summary: str | None = None
    preview: str | None = None


@dataclass(frozen=True, slots=True)
class SessionAttachInput:
    session: str
    path: str | None = None
    sha256: str | None = None
    name: str | None = None
    data: str | None = None


@dataclass(frozen=True, slots=True)
class SessionAttachmentOutput:
    id: str
    name: str
    kind: str | None = None
    format: str | None = None
    media_type: str | None = None
    byte_count: int | None = None
    summary: str | None = None
    preview: str | None = None
    width: int | None = None
    height: int | None = None
    sha256: str | None = None
    relative_path: str | None = None
    source_path: str | None = None
    session_id: str | None = None
    call_id: str | None = None
    created_at: str | None = None
    extension: str | None = None
    pages: int | None = None
    lines: int | None = None
    rows: int | None = None
    columns: int | None = None
    sheets: list[str] | None = None
    sheet_count: int | None = None
    total_chars: int | None = None


@dataclass(frozen=True, slots=True)
class SessionAttachmentPreviewInput:
    session: str
    attachment: str


@dataclass(frozen=True, slots=True)
class SessionAttachmentPreviewOutput:
    kind: str
    name: str
    media_type: str
    format: str
    byte_count: int
    url: str
    summary: str | None = None
    preview: str | None = None
    modified_since_attach: bool | None = None


@dataclass(frozen=True, slots=True)
class ArtifactRefInput:
    session: str
    call: str
    index: int


@dataclass(frozen=True, slots=True)
class ArtifactActionInput:
    session: str
    call: str
    index: int
    action: str


@dataclass(frozen=True, slots=True)
class ArtifactInfoOutput:
    index: int
    path: str
    title: str
    role: str
    state: str
    kind: str
    openable: bool
    bytes: int | None = None


@dataclass(frozen=True, slots=True)
class ArtifactPreviewOutput:
    kind: str
    text: str | None = None
    url: str | None = None
    warnings: list[str] | None = None


@dataclass(frozen=True, slots=True)
class ArtifactActionOutput:
    ok: bool


@dataclass(frozen=True, slots=True)
class FileCheckpointsConfigureInput:
    session: str
    enabled: bool


@dataclass(frozen=True, slots=True)
class FileCheckpointsOutput:
    enabled: bool
    checkpoints: list[dict[str, Any]]
    scope: str


@dataclass(frozen=True, slots=True)
class FileRestorePreviewInput:
    session: str
    checkpoint: str


@dataclass(frozen=True, slots=True)
class FileRestorePreviewOutput:
    id: str
    target: str
    changes: list[dict[str, Any]]
    skipped_large: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class FileRestoreInput:
    session: str
    plan: str
    confirmed: bool
    confirm_conflicts: bool = False


@dataclass(frozen=True, slots=True)
class FileRestoreOutput:
    status: str
    error: str | None
    completed: list[str]
    undo: str
    target: str | None = None


@dataclass(frozen=True, slots=True)
class SessionBranchInput:
    session: str
    run: str
    request_key: str | None = None


@dataclass(frozen=True, slots=True)
class SessionBranchOutput:
    session: str
    draft: Any
    snapshot: SessionSnapshotOutput


@dataclass(frozen=True, slots=True)
class SidebarDataInput:
    section: Literal['memories', 'usage', 'capabilities']
    session: str | None = None


@dataclass(frozen=True, slots=True)
class SidebarDataOutput:
    text: str | None = None
    warning: str | None = None
    read_only: bool | None = None
    entries: list[dict[str, Any]] | None = None
    health: dict[str, Any] | None = None
    steps: int | None = None
    reported_steps: int | None = None
    cached_tokens: int | None = None
    cache_creation_tokens: int | None = None
    cache_input_tokens: int | None = None
    cache_reported_steps: int | None = None
    samples: list[dict[str, Any]] | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    history: list[dict[str, Any]] | None = None
    personas: list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None
    tools_loaded: bool | None = None
    session: str | None = None
    estimated_cost: float | None = None
    cost_currency: str | None = None
    cost_by_currency: dict[str, float] | None = None


@dataclass(frozen=True, slots=True)
class SessionsListChangedPayload:
    reason: str
    session: str | None = None


@dataclass(frozen=True, slots=True)
class SessionEventPayload:
    session: str
    cursor: int = 0
    live_only: bool = False
    live: dict[str, Any] | None = None
    subagent_live: dict[str, Any] | None = None


# ── Handlers ─────────────────────────────────────────────────────────────────


def _live_attention_session_ids(bridge: Any) -> list[str]:
    from nova.approvals import ApprovalFacade

    found: list[str] = []
    for sid, ctrl in tuple(getattr(bridge, 'controllers', {}).items()):
        if ctrl is None:
            continue
        if ctrl.approval or ApprovalFacade(ctrl).pending() or ctrl.question:
            found.append(sid)
            continue
        plugins = getattr(ctrl, 'plugins', None)
        delegate = plugins.get('subagents') if plugins is not None else None
        host = getattr(delegate, 'host', None)
        if host is not None and any(host.questions(ident) for ident in tuple(host.tasks)):
            found.append(sid)
    return found


async def _handle_list(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    raw_limit = args.get('limit')
    if raw_limit is None:
        limit = 50
    elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not 1 <= raw_limit <= 200:
        raise ValueError('invalid_session_list_limit')
    else:
        limit = raw_limit
    cursor = args.get('cursor')
    query = args.get('query')
    include_session = args.get('include_session')
    if hasattr(ctx.store, 'desktop_sessions_page'):
        page = ctx.store.desktop_sessions_page(
            limit=limit,
            cursor=cursor,
            query=query,
            include_session=include_session,
            session_ids=args.get('session_ids'),
            priority_session_ids=_live_attention_session_ids(ctx.bridge),
            search_workspace=(ctx.principal.surface != 'remote'),
        )
        sessions = page['sessions']
        has_more = bool(page['has_more'])
        next_cursor = page['next_cursor']
    else:
        sessions = ctx.store.desktop_sessions()
        has_more = False
        next_cursor = None
    for info in sessions:
        info.pop('main_model_json', None)
        info['status'] = session_ops.sidebar_status(ctx.bridge, info)
    return {
        'sessions': sessions,
        'demo': bool(ctx.bridge.demo),
        'features': ctx.host.features(),
        'has_more': has_more,
        'next_cursor': next_cursor,
    }


async def _handle_create(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    a = copy.copy(bridge.args)
    a.session = None
    ws = str(args.get('workspace') or '').strip()
    a.workspace = Path(session_ops.workspace_path(ws)) if ws else None
    if args.get('persona'):
        a.persona = str(args['persona']).strip()
    spec = (
        session_ops.selection_spec(bridge, args['profile'], args.get('effort'))
        if args.get('profile')
        else None
    )
    session = open_session(bridge.store, a)
    default_mode = ctx.host.default_approval_mode()
    if default_mode != 'trusted':
        bridge.store.set_approval_mode(session, default_mode)
    if spec:
        bridge.store.set_main_model(session, spec)
    ctx.emit_event('sessions.list', 'updated', {'reason': 'create', 'session': session}, invalidate=('sessions',))
    return session_ops.snapshot(bridge, session)


async def _handle_snapshot(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return session_ops.snapshot(ctx.bridge, args['session'], args.get('limit', 120))


async def _handle_sync(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return session_ops.sync(ctx.bridge, args['session'], args.get('cursor', 0), args.get('limit', 128))


async def _handle_history(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session_ops.require_active_session(ctx.bridge, args['session'])
    return session_ops.history(ctx.bridge, args['session'], args.get('before'), args.get('limit', 120))


async def _handle_events_after(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    session_ops.require_active_session(ctx.bridge, session)
    cursor = args.get('cursor', 0)
    limit = args.get('limit', 128)
    if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
        raise ValueError('invalid_event_cursor')
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError('invalid_event_limit')
    limit = min(limit, 256)
    events, has_more = ctx.store.session_events_page(session, after_seq=cursor, limit=limit)
    return {
        'events': events,
        'next_cursor': events[-1]['seq'] if events else cursor,
        'has_more': has_more,
    }


async def _handle_rename(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    session_ops.require_active_session(ctx.bridge, session)
    if session in ctx.host.compacting_sessions:
        raise ValueError('当前会话正在整理上下文，请稍后再重命名')
    ctx.store.rename_session(session, args.get('title'))
    ctx.emit_event('sessions.list', 'updated', {'reason': 'rename', 'session': session}, invalidate=('sessions',))
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return session_ops.snapshot(ctx.bridge, session)


async def _handle_delete(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    session = args['session']
    permanent = bool(args.get('permanent', False))
    if permanent and ctx.principal.surface == 'remote':
        raise NovaError(BRIDGE_ACCESS_DENIED, '远程会话仅支持移入回收站，请在桌面端彻底删除', retryable=False)
    if session in ctx.host.compacting_sessions:
        raise ValueError('当前会话正在整理上下文，请等待完成后再删除会话')
    if bridge.busy(session):
        raise ValueError('请先停止当前任务再删除会话')
    reclaimed = None
    if permanent:
        report = bridge.store.purge_sessions(
            [session],
            force_soft_delete_first=True,
            temp_dir=getattr(ctx.args, 'temp_dir', None),
            apply=True,
        )
        reclaimed = int(report.get('estimated_reclaimed_bytes', 0)) + int(report.get('sandbox_bytes_removed', 0))
        try:
            bridge.store.gc_storage(
                data_dir=getattr(ctx.args, 'data_dir', None),
                temp_dir=getattr(ctx.args, 'temp_dir', None),
                apply=True,
            )
        except ValueError as exc:
            try:
                sys.stderr.write(f'[nova.bridge.sessions] post-delete gc skipped: {exc}\n')
                sys.stderr.flush()
            except OSError:
                pass
    else:
        bridge.store.delete_session(session)
    await bridge.host.discard(session)
    if hasattr(bridge, 'close_session_background_jobs'):
        await bridge.close_session_background_jobs(session)
    bridge.errors.pop(session, None)
    if bridge.novalink is not None:
        bridge.novalink.notify_session_deleted(session)
    ctx.emit_event('sessions.list', 'updated', {'reason': 'delete', 'session': session}, invalidate=('sessions', 'storage'))
    if permanent:
        ctx.emit_event('storage', 'updated', {'reason': 'session_purged', 'reclaimed_bytes': reclaimed or 0}, invalidate=('storage',))
        return {'deleted': True, 'permanent': True, 'reclaimed_bytes': reclaimed}
    ctx.emit_event('storage', 'updated', {'reason': 'session_trashed', 'reclaimed_bytes': 0}, invalidate=('storage',))
    return {'deleted': True, 'permanent': False}


async def _handle_pin(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    pinned = bool(args.get('pinned', True))
    session_ops.require_active_session(ctx.bridge, session)
    ctx.store.pin_session(session, pinned=pinned)
    ctx.emit_event('sessions.list', 'updated', {'reason': 'pin', 'session': session}, invalidate=('sessions', 'storage'))
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return session_ops.snapshot(ctx.bridge, session)


async def _handle_list_deleted(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return {'deleted': ctx.store.deleted_sessions(limit=200)}


async def _handle_restore(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    res = ctx.store.restore_session(args['session'])
    ctx.emit_event('sessions.list', 'updated', {'reason': 'restore', 'session': args['session']}, invalidate=('sessions', 'storage'))
    ctx.emit_event('storage', 'updated', {'reason': 'session_restored', 'reclaimed_bytes': 0}, invalidate=('storage',))
    return res


async def _handle_purge(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    raw_sessions = args.get('sessions')
    all_deleted = bool(args.get('all_deleted', False))
    if raw_sessions is not None:
        if not isinstance(raw_sessions, list) or any(not isinstance(s, str) or not s for s in raw_sessions):
            raise ValueError('sessions must be a list of session IDs')
        for sid in raw_sessions:
            if sid in ctx.host.compacting_sessions or ctx.bridge.busy(sid):
                raise ValueError('请先停止运行中的会话再彻底删除')
    report = ctx.store.purge_sessions(
        raw_sessions,
        all_deleted=all_deleted,
        allow_active_trash_only=all_deleted,
        temp_dir=getattr(ctx.args, 'temp_dir', None),
        apply=True,
    )
    try:
        ctx.store.gc_storage(
            data_dir=getattr(ctx.args, 'data_dir', None),
            temp_dir=getattr(ctx.args, 'temp_dir', None),
            apply=True,
        )
    except ValueError as exc:
        try:
            sys.stderr.write(f'[nova.bridge.sessions] post-purge gc skipped: {exc}\n')
            sys.stderr.flush()
        except OSError:
            pass
    reclaimed = int(report.get('estimated_reclaimed_bytes', 0)) + int(report.get('sandbox_bytes_removed', 0))
    ctx.emit_event('sessions.list', 'updated', {'reason': 'purge'}, invalidate=('sessions', 'storage'))
    ctx.emit_event('storage', 'updated', {'reason': 'sessions_purged', 'reclaimed_bytes': reclaimed}, invalidate=('storage',))
    return {
        'purged_roots': int(report['purged_roots']),
        'purged_sessions': int(report['purged_sessions']),
        'estimated_reclaimed_bytes': int(report['estimated_reclaimed_bytes']),
        'sandbox_bytes_removed': int(report['sandbox_bytes_removed']),
        'skipped_protected': list(report['skipped_protected']),
    }


async def _handle_send(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return await session_ops.execute_send_like(
        ctx,
        op='send',
        session=args['session'],
        text=args.get('text', ''),
        mode=args.get('mode', 'send'),
        attachments=args.get('attachments') or (),
        submission_id=ctx.idempotency_key,
    )


async def _handle_continue(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return await session_ops.execute_send_like(
        ctx,
        op='continue',
        session=args['session'],
    )


async def _handle_resume_queue(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return await session_ops.execute_send_like(
        ctx,
        op='resume_queue',
        session=args['session'],
    )


async def _handle_stop(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    ctrl = ctx.bridge.controllers.get(session)
    if not ctrl or not ctx.bridge.busy(session):
        raise ValueError('没有正在执行的任务')
    ctrl.stop()
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    ctx.emit_event('sessions.list', 'updated', {'reason': 'stop', 'session': session}, invalidate=('sessions',))
    return {'accepted': True}


async def _handle_answer(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    ctrl = ctx.bridge.controllers.get(session)
    if not ctrl or not ctx.bridge.busy(session):
        raise ValueError('没有正在执行的任务')
    ctrl.answer(args['id'], args.get('text'), option_id=args.get('option_id'))
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return {'accepted': True, 'session': session, 'text': (args.get('text') or '').strip()}


async def _handle_approve(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    ctrl = ctx.bridge.controllers.get(session)
    if not ctrl or not ctx.bridge.busy(session):
        raise ValueError('没有正在执行的任务')
    decision = args['decision']
    if decision not in ('once', 'session', 'deny'):
        raise ValueError('Invalid approval decision')
    from nova.approvals import ApprovalFacade

    ApprovalFacade(ctrl).decide(args['id'], decision != 'deny', remember_session=(decision == 'session'))
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return {'accepted': True}


async def _handle_compact(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    session = args.get('session')
    if not session:
        raise ValueError('请先选择会话后再整理上下文')
    async with ctx.host.mutation_lock():
        session_ops.require_active_session(bridge, session)
        if session in ctx.host.compacting_sessions:
            raise ValueError('当前会话正在整理上下文，请等待完成')
        if bridge.busy(session):
            raise ValueError('当前会话正在执行任务，请等待空闲后再整理上下文')
        runs = bridge.store.runs(session)
        if not runs:
            return {'result': {'publication': 'nothing_to_compact'}, 'snapshot': session_ops.snapshot(bridge, session)}
        last_run_id = runs[-1]['id']
        retry = bool(args.get('retry'))
        ctrl = bridge.controllers.get(session)
        ctx.host.compacting_sessions.add(session)
    try:
        if ctrl is not None and getattr(ctrl, 'context_manager', None) is not None:
            frame = ctrl.request_frame()
            res = await ctrl.context_manager.compact(last_run_id, frame.tools, retry=retry, prefix=frame.prefix)
        elif bridge.demo:
            res = {'publication': 'nothing_to_compact'}
        else:
            a = copy.copy(bridge.args)
            a.session = session
            model_factory = getattr(bridge, '_make_model', make_model)
            ctrl_factory = getattr(bridge, '_make_controller', make_controller)
            model = model_factory(a, store=bridge.store, session=session)
            tmp_ctrl = None
            try:
                tmp_ctrl = ctrl_factory(
                    bridge.store,
                    session,
                    model,
                    a,
                    codegraph=bridge.codegraph,
                    credential_vault=bridge.credential_vault,
                )
                frame = tmp_ctrl.request_frame()
                res = await tmp_ctrl.context_manager.compact(
                    last_run_id, frame.tools, retry=retry, prefix=frame.prefix
                )
            finally:
                if tmp_ctrl is not None:
                    if hasattr(bridge, 'release_detached_controllers'):
                        await bridge.release_detached_controllers((tmp_ctrl,), best_effort=False)
                    else:
                        await bridge.host.release(tmp_ctrl)
                else:
                    try:
                        await model.aclose()
                    finally:
                        if hasattr(bridge, 'prune_idle_background_managers'):
                            await bridge.prune_idle_background_managers([session])
        snap = session_ops.snapshot(bridge, session)
        ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': snap['cursor']})
        return {'result': res, 'snapshot': snap}
    finally:
        ctx.host.compacting_sessions.discard(session)


async def _handle_resolve_review(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    session = args.get('session')
    if not session:
        raise ValueError('session_required')
    session_ops.require_active_session(bridge, session)
    if session in ctx.host.compacting_sessions:
        raise ValueError('当前会话正在整理上下文，请等待完成后再确认核查')
    if bridge.busy(session):
        raise ValueError('当前会话正在执行任务，请等待空闲后再确认核查')
    run_id = args.get('run')
    if not run_id:
        run_id = bridge.store.latest_owned_unresolved_review(session)
        if not run_id:
            raise ValueError('当前会话没有待核查的运行记录')
    note = str(args.get('note') or '').strip()
    bridge.store.resolve_review(session, run_id, note)
    snap = session_ops.snapshot(bridge, session)
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': snap['cursor']})
    ctx.emit_event('sessions.list', 'updated', {'reason': 'resolve_review', 'session': session}, invalidate=('sessions',))
    return {'resolved': run_id, 'snapshot': snap}


async def _handle_select_model(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    snap = await ctx.bridge.select_model(args['session'], args.get('profile'), args.get('effort'))
    ctx.emit_event(f"session.{args['session']}", 'updated', {'session': args['session'], 'cursor': snap['cursor']})
    ctx.emit_event('sessions.list', 'updated', {'reason': 'select_model', 'session': args['session']}, invalidate=('sessions',))
    return snap


async def _handle_select_approval_mode(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    session = args['session']
    session_ops.require_active_session(bridge, session)
    if session in ctx.host.compacting_sessions:
        raise ValueError('当前会话正在整理上下文，请等待完成后再切换审批模式')
    if bridge.busy(session):
        raise ValueError('请先停止当前任务再切换审批模式')
    origin = 'remote' if ctx.principal.surface == 'remote' else args.get('origin')
    bridge.store.set_approval_mode(session, args.get('mode'), origin=origin)
    if hasattr(bridge, 'discard_controller'):
        await bridge.discard_controller(session)
    else:
        await bridge.host.discard(session)
    snap = session_ops.snapshot(bridge, session)
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': snap['cursor']})
    ctx.emit_event('sessions.list', 'updated', {'reason': 'select_approval_mode', 'session': session}, invalidate=('sessions',))
    return snap


async def _handle_select_subagent_mode(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.delegation.policy import validate_mode
    from nova.desktop_delegation import select

    session = args['session']
    mode = validate_mode(args.get('mode'))
    await select(ctx.bridge, session, mode=mode)
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return {'mode': mode}


async def _handle_select_subagent_model(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.desktop_delegation import select

    session = args['session']
    sel = await select(
        ctx.bridge,
        session,
        args.get('profile'),
        inherit_global=bool(args.get('inherit_global', False)),
    )
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return {'selection': sel}


async def _handle_subagent_message(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.desktop_delegation import action

    session = args['session']
    res = await action(
        ctx.bridge,
        session,
        {
            'op': 'subagent_message',
            'session': session,
            'delegation_id': args['delegation_id'],
            'text': args['text'],
            'message_id': args['message_id'],
        },
    )
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return res


async def _handle_subagent_answer(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.desktop_delegation import action

    session = args['session']
    res = await action(
        ctx.bridge,
        session,
        {
            'op': 'subagent_answer',
            'session': session,
            'delegation_id': args['delegation_id'],
            'question_id': args['question_id'],
            'text': args.get('text'),
            'option_id': args.get('option_id'),
            'dedup_key': args['dedup_key'],
        },
    )
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return {
        **res,
        'session': session,
        'text': (args.get('text') or '').strip(),
    }


async def _handle_subagent_stop(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.desktop_delegation import action

    session = args['session']
    res = await action(
        ctx.bridge,
        session,
        {'op': 'subagent_stop', 'session': session, 'delegation_id': args['delegation_id']},
    )
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return res


async def _handle_workspace_options(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return {'scratch_root': str((temp_root(ctx.args, ctx.store) / 'tasks').absolute())}


async def _handle_validate_workspace(_ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return {'workspace': session_ops.workspace_path(args.get('workspace', ''))}


async def _handle_clipboard_files(_ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return {'paths': session_ops.clipboard_files()}


async def _handle_source_preview(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    service = session_ops.attachment_service(ctx.bridge)
    source, _, data, metadata = await asyncio.to_thread(service.inspect_source, args['path'])
    kind = metadata.get('kind', 'image')
    digest = metadata['sha256']
    byte_count = metadata['byte_count']
    if kind in ('document', 'file') or data is None:
        return dict(
            kind=kind,
            name=source.name,
            sha256=digest,
            media_type=metadata['media_type'],
            format=metadata['format'],
            byte_count=byte_count,
            summary=metadata.get('summary', ''),
            preview=metadata.get('preview', ''),
            url='',
        )
    return dict(
        kind='image',
        name=source.name,
        sha256=digest,
        media_type=metadata['media_type'],
        format=metadata['format'],
        byte_count=byte_count,
        url=f"data:{metadata['media_type']};base64,{base64.b64encode(data).decode('ascii')}",
    )


async def _prepare_attach(ctx: BridgeCallContext, args: dict[str, Any]) -> Any:
    if args.get('path'):
        service = session_ops.attachment_service(ctx.bridge)
        return await asyncio.to_thread(service.inspect_source, args['path'])
    return None


async def _handle_attach(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    session_ops.require_active_session(ctx.bridge, session)
    service = session_ops.attachment_service(ctx.bridge)
    if args.get('path'):
        inspected = (
            ctx.prepared
            if ctx.prepared is not None
            else await asyncio.to_thread(service.inspect_source, args['path'])
        )
        expected = args.get('sha256')
        if expected and inspected[3]['sha256'] != expected:
            auth_path = service.authorized_source_path(session, {'source_path': str(inspected[0])})
            if auth_path is not None:
                expected = None
        return service.reference_file(session, args['path'], expected_sha256=expected, inspected=inspected)
    encoded = args.get('data') or ''
    if not isinstance(encoded, str) or len(encoded) > ((DEFAULT_MAX_BYTES + 2) // 3) * 4:
        raise ValueError('image_bytes_limit')
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('invalid_image_encoding') from None
    return service.import_bytes(session, data, name=str(args.get('name') or 'image'))


async def _handle_attachment_preview(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    session_ops.require_active_session(ctx.bridge, session)
    service = session_ops.attachment_service(ctx.bridge)
    return await service.preview_payload(session, args['attachment'])


def _deliverables(ctx: BridgeCallContext) -> Any:
    from nova.deliverables import Deliverables

    protected, denied, file_scope, trusted_paths = bridge_path_policy(ctx.args)
    return Deliverables(
        ctx.store,
        denied_paths=denied,
        protected_paths=protected,
        file_scope=file_scope,
        trusted_paths=trusted_paths,
    )


async def _handle_artifact_info(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return _deliverables(ctx).inspect(args['session'], args['call'], args['index'])


async def _handle_artifact_preview(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return _deliverables(ctx).preview(args['session'], args['call'], args['index'])


async def _handle_artifact_action(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session_ops.require_active_session(ctx.bridge, args['session'])
    return _deliverables(ctx).action(args['session'], args['call'], args['index'], args.get('action'))


def _checkpoints(ctx: BridgeCallContext) -> Any:
    from nova.file_checkpoints import FileCheckpoints

    _, denied, _, _ = bridge_path_policy(ctx.args)
    return FileCheckpoints(ctx.store, protected=denied)


async def _handle_file_checkpoints(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return _checkpoints(ctx).list(args['session'])


async def _handle_file_checkpoints_configure(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    if type(args.get('enabled')) is not bool:
        raise ValueError('enabled_must_be_boolean')
    return _checkpoints(ctx).configure(session, args['enabled'])


async def _handle_file_restore_preview(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    svc = _checkpoints(ctx)
    svc.idle(args['session'])
    return await svc.preview_async(args['session'], args['checkpoint'])


async def _handle_file_restore(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    svc = _checkpoints(ctx)
    svc.idle(session)
    if args.get('confirmed') is not True:
        raise ValueError('restore_requires_confirmation')
    restored_root = svc.root(session)
    result = svc.apply(session, args['plan'], confirm_conflicts=args.get('confirm_conflicts') is True)
    to_discard = {session}
    for sid in list(getattr(ctx.bridge.host, 'controllers', ())):
        if sid in to_discard:
            continue
        try:
            other_root = svc.root(sid)
        except (ValueError, OSError):
            continue
        if (
            restored_root == other_root
            or restored_root.is_relative_to(other_root)
            or other_root.is_relative_to(restored_root)
        ):
            to_discard.add(sid)
    for sid in to_discard:
        if hasattr(ctx.bridge, 'discard_controller'):
            await ctx.bridge.discard_controller(sid)
        else:
            await ctx.bridge.host.discard(sid)
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return result


async def _handle_branch(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    session = args['session']
    result = ctx.store.branch_session(
        session,
        args['run'],
        args.get('request_key'),
        attachment_service=session_ops.attachment_service(ctx.bridge),
    )
    snap = session_ops.snapshot(ctx.bridge, result['session'])
    ctx.emit_event('sessions.list', 'updated', {'reason': 'branch', 'session': result['session']}, invalidate=('sessions',))
    return {**result, 'snapshot': snap}


async def _handle_sidebar(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return session_ops.sidebar_data(ctx.bridge, args['section'], args.get('session'))


# ── Remote Surface Security Adapters ─────────────────────────────────────────


def _is_child_delegation_session(store: Any, sid: str) -> bool:
    if not sid or store is None:
        return False
    check = getattr(store, 'is_child_delegation_session', None)
    return bool(check(sid)) if callable(check) else False


def _guard_remote_session_input(args: dict[str, Any], ctx: BridgeCallContext) -> dict[str, Any]:
    sid = args.get('session')
    if isinstance(sid, str) and sid and _is_child_delegation_session(ctx.store, sid):
        raise NovaError(SESSION_NOT_FOUND, '会话不存在', retryable=False)
    return args


def _guard_remote_create_input(args: dict[str, Any], _ctx: BridgeCallContext) -> dict[str, Any]:
    raw_ws = args.get('workspace')
    if isinstance(raw_ws, str) and raw_ws.strip():
        raise NovaError(
            BRIDGE_ACCESS_DENIED,
            '远程会话不支持直接指定宿主机工作区路径',
            retryable=False,
        )
    out = dict(args)
    out['workspace'] = ''
    return out


def _redact_workspace_label(row: dict[str, Any]) -> str:
    kind = row.get('workspace_kind') or 'directory'
    if kind == 'scratch':
        return ''
    if kind == 'retained':
        name = str(row.get('workspace_name') or '').strip()
        if name:
            return name
    raw = str(row.get('workspace') or '').strip()
    if not raw:
        return ''
    return Path(raw).name or ''


def _redact_remote_session_row(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    out = dict(row)
    if 'workspace' in out:
        out['workspace'] = _redact_workspace_label(out)
    return out


def _redact_remote_list_output(res: dict[str, Any], _ctx: BridgeCallContext) -> dict[str, Any]:
    out = dict(res)
    if isinstance(out.get('sessions'), list):
        out['sessions'] = [_redact_remote_session_row(item) for item in out['sessions']]
    return out


def _redact_remote_snapshot_dict(snap: Any) -> Any:
    if not isinstance(snap, dict):
        return snap
    out = dict(snap)
    if isinstance(out.get('session'), dict):
        out['session'] = _redact_remote_session_row(out['session'])
    proj = out.get('project')
    if isinstance(proj, dict) and isinstance(proj.get('project'), dict):
        proj_copy = dict(proj)
        inner = dict(proj['project'])
        if isinstance(inner.get('workspace'), str) and inner['workspace']:
            inner['workspace'] = Path(inner['workspace']).name or ''
        proj_copy['project'] = inner
        out['project'] = proj_copy
    return out


def _redact_remote_snapshot_output(res: dict[str, Any], _ctx: BridgeCallContext) -> dict[str, Any]:
    if not isinstance(res, dict):
        return res
    out = _redact_remote_snapshot_dict(res)
    if isinstance(out.get('snapshot'), dict):
        out['snapshot'] = _redact_remote_snapshot_dict(out['snapshot'])
    return out


# ── Plugin Assembly ──────────────────────────────────────────────────────────


def build_sessions_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    remote_list = AccessPolicy(
        surfaces=frozenset({'desktop', 'remote'}),
        remote_output_adapter=_redact_remote_list_output,
    )
    remote_create = AccessPolicy(
        surfaces=frozenset({'desktop', 'remote'}),
        require_owner_on_remote=True,
        remote_input_adapter=_guard_remote_create_input,
        remote_output_adapter=_redact_remote_snapshot_output,
    )
    remote_session_read = AccessPolicy(
        surfaces=frozenset({'desktop', 'remote'}),
        remote_input_adapter=_guard_remote_session_input,
        remote_output_adapter=_redact_remote_snapshot_output,
    )
    remote_session_write = AccessPolicy(
        surfaces=frozenset({'desktop', 'remote'}),
        require_owner_on_remote=True,
        remote_input_adapter=_guard_remote_session_input,
        remote_output_adapter=_redact_remote_snapshot_output,
    )
    remote_send = AccessPolicy(
        surfaces=frozenset({'desktop', 'remote'}),
        require_owner_on_remote=True,
        require_globally_idle_on_remote=True,
        remote_input_adapter=_guard_remote_session_input,
    )

    return BridgePluginSpec(
        id='sessions',
        ops=(
            OpSpec(name='sessions.list', handler=_handle_list, input_schema=SessionsListInput, output_schema=SessionsListOutput, kind='query', access=remote_list, cache_scope='sessions'),
            OpSpec(name='sessions.create', handler=_handle_create, input_schema=SessionCreateInput, output_schema=SessionSnapshotOutput, kind='mutation', lock='mutation', idempotent=True, access=remote_create, invalidates=('sessions',), emits=('sessions.list',)),
            OpSpec(name='sessions.snapshot', handler=_handle_snapshot, input_schema=SessionSnapshotInput, output_schema=SessionSnapshotOutput, kind='query', access=remote_session_read),
            OpSpec(name='sessions.sync', handler=_handle_sync, input_schema=SessionSyncInput, output_schema=SessionSyncOutput, kind='query', access=remote_session_read),
            OpSpec(name='sessions.history', handler=_handle_history, input_schema=SessionHistoryInput, output_schema=SessionHistoryOutput, kind='query', access=remote_session_read, cache_scope='session:{session}', cache_ttl=300),
            OpSpec(name='sessions.events_after', handler=_handle_events_after, input_schema=SessionEventsAfterInput, output_schema=SessionEventsAfterOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.rename', handler=_handle_rename, input_schema=SessionRenameInput, output_schema=SessionSnapshotOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.delete', handler=_handle_delete, input_schema=SessionDeleteInput, output_schema=SessionDeleteOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}', 'storage'), emits=('sessions.list', 'storage')),
            OpSpec(name='sessions.pin', handler=_handle_pin, input_schema=SessionPinInput, output_schema=SessionSnapshotOutput, kind='mutation', lock='mutation', access=desktop_only, invalidates=('sessions', 'session:{session}', 'storage'), emits=('sessions.list',)),
            OpSpec(name='sessions.list_deleted', handler=_handle_list_deleted, input_schema=EmptyInput, output_schema=DeletedSessionsListOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.restore', handler=_handle_restore, input_schema=SessionIdInput, output_schema=SessionRestoreOutput, kind='mutation', lock='mutation', access=desktop_only, invalidates=('sessions', 'storage'), emits=('sessions.list', 'storage')),
            OpSpec(name='sessions.purge', handler=_handle_purge, input_schema=SessionPurgeInput, output_schema=SessionPurgeOutput, kind='mutation', lock='mutation', timeout_ms=120_000, access=desktop_only, invalidates=('sessions', 'storage'), emits=('sessions.list', 'storage')),
            OpSpec(name='sessions.send', handler=_handle_send, input_schema=SessionSendInput, output_schema=SessionAcceptedOutput, kind='mutation', lock='mutation', idempotent=True, access=remote_send, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.continue_run', handler=_handle_continue, input_schema=SessionIdInput, output_schema=SessionAcceptedOutput, kind='mutation', lock='mutation', access=remote_send, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.resume_queue', handler=_handle_resume_queue, input_schema=SessionIdInput, output_schema=SessionAcceptedOutput, kind='mutation', lock='mutation', access=remote_send, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.stop', handler=_handle_stop, input_schema=SessionIdInput, output_schema=SessionAcceptedOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.answer', handler=_handle_answer, input_schema=SessionAnswerInput, output_schema=SessionAcceptedOutput, kind='mutation', lock='mutation', idempotent=True, access=remote_session_write, invalidates=('sessions', 'session:{session}')),
            OpSpec(name='sessions.approve', handler=_handle_approve, input_schema=SessionApproveInput, output_schema=SessionAcceptedOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}')),
            OpSpec(name='sessions.compact', handler=_handle_compact, input_schema=SessionCompactInput, output_schema=SessionCompactOutput, kind='mutation', execution='concurrent', timeout_ms=90_000, access=remote_session_write, invalidates=('sessions', 'session:{session}')),
            OpSpec(name='sessions.resolve_review', handler=_handle_resolve_review, input_schema=SessionResolveReviewInput, output_schema=SessionResolveReviewOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.select_model', handler=_handle_select_model, input_schema=SessionSelectModelInput, output_schema=SessionSnapshotOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.select_approval_mode', handler=_handle_select_approval_mode, input_schema=SessionSelectApprovalModeInput, output_schema=SessionSnapshotOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}'), emits=('sessions.list',)),
            OpSpec(name='sessions.select_subagent_mode', handler=_handle_select_subagent_mode, input_schema=SessionSelectSubagentModeInput, output_schema=SessionSubagentModeOutput, kind='mutation', lock='mutation', access=remote_session_write, invalidates=('sessions', 'session:{session}')),
            OpSpec(name='sessions.select_subagent_model', handler=_handle_select_subagent_model, input_schema=SessionSelectSubagentModelInput, output_schema=SessionSubagentModelOutput, kind='mutation', lock='mutation', access=desktop_only),
            OpSpec(name='sessions.subagent_message', handler=_handle_subagent_message, input_schema=SessionSubagentMessageInput, output_schema=SessionSubagentEnvelopeOutput, kind='mutation', access=desktop_only),
            OpSpec(name='sessions.subagent_answer', handler=_handle_subagent_answer, input_schema=SessionSubagentAnswerInput, output_schema=SessionSubagentEnvelopeOutput, kind='mutation', lock='mutation', idempotent=True, access=remote_session_write, invalidates=('sessions', 'session:{session}')),
            OpSpec(
                name='sessions.subagent_stop',
                handler=_handle_subagent_stop,
                input_schema=SessionSubagentStopInput,
                output_schema=SessionAcceptedOutput,
                kind='mutation',
                execution='concurrent',
                max_concurrency=64,
                dedupe_key=lambda a: f"{a.get('session')}:{a.get('delegation_id')}",
                access=desktop_only,
            ),
            OpSpec(name='sessions.workspace_options', handler=_handle_workspace_options, input_schema=EmptyInput, output_schema=WorkspaceOptionsOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.validate_workspace', handler=_handle_validate_workspace, input_schema=ValidateWorkspaceInput, output_schema=ValidateWorkspaceOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.clipboard_files', handler=_handle_clipboard_files, input_schema=EmptyInput, output_schema=ClipboardFilesOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.source_preview', handler=_handle_source_preview, input_schema=SourcePreviewInput, output_schema=SourcePreviewOutput, kind='query', execution='concurrent', timeout_ms=60_000, access=desktop_only),
            OpSpec(name='sessions.attach', handler=_handle_attach, input_schema=SessionAttachInput, output_schema=SessionAttachmentOutput, kind='mutation', lock='mutation', idempotent=True, prepare=_prepare_attach, timeout_ms=60_000, access=desktop_only),
            OpSpec(name='sessions.attachment_preview', handler=_handle_attachment_preview, input_schema=SessionAttachmentPreviewInput, output_schema=SessionAttachmentPreviewOutput, kind='query', execution='concurrent', timeout_ms=60_000, access=desktop_only),
            OpSpec(name='sessions.artifact_info', handler=_handle_artifact_info, input_schema=ArtifactRefInput, output_schema=ArtifactInfoOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.artifact_preview', handler=_handle_artifact_preview, input_schema=ArtifactRefInput, output_schema=ArtifactPreviewOutput, kind='query', execution='concurrent', timeout_ms=60_000, access=remote_session_read),
            OpSpec(name='sessions.artifact_action', handler=_handle_artifact_action, input_schema=ArtifactActionInput, output_schema=ArtifactActionOutput, kind='mutation', access=desktop_only),
            OpSpec(name='sessions.file_checkpoints', handler=_handle_file_checkpoints, input_schema=SessionIdInput, output_schema=FileCheckpointsOutput, kind='query', access=desktop_only),
            OpSpec(name='sessions.file_checkpoints_configure', handler=_handle_file_checkpoints_configure, input_schema=FileCheckpointsConfigureInput, output_schema=FileCheckpointsOutput, kind='mutation', session_guard='idle', access=desktop_only),
            OpSpec(name='sessions.file_restore_preview', handler=_handle_file_restore_preview, input_schema=FileRestorePreviewInput, output_schema=FileRestorePreviewOutput, kind='query', execution='concurrent', session_guard='idle', access=desktop_only),
            OpSpec(name='sessions.file_restore', handler=_handle_file_restore, input_schema=FileRestoreInput, output_schema=FileRestoreOutput, kind='mutation', lock='mutation', session_guard='idle', access=desktop_only),
            OpSpec(name='sessions.branch', handler=_handle_branch, input_schema=SessionBranchInput, output_schema=SessionBranchOutput, kind='mutation', lock='mutation', session_guard='idle', access=desktop_only, emits=('sessions.list',)),
            OpSpec(name='sessions.sidebar', handler=_handle_sidebar, input_schema=SidebarDataInput, output_schema=SidebarDataOutput, kind='query', access=desktop_only),
        ),
        topics=(
            TopicSpec(pattern='sessions.list', payload_schema=SessionsListChangedPayload, surfaces=frozenset({'desktop', 'remote'}), novalink_topic='sessions'),
            TopicSpec(pattern='session.*', payload_schema=SessionEventPayload, surfaces=frozenset({'desktop', 'remote'}), novalink_topic='session'),
        ),
    )
