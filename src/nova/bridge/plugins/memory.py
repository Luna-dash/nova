"""NOVA Bridge v2 plugin: personal memory CRUD, history, undo, migration, and collaborative tidy."""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Literal

from nova.bridge.legacy_compat import LegacyCompatTable, legacy_receipt_fingerprint
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.session_ops import memory_warning, memory_workspace


@dataclass(frozen=True, slots=True)
class MemoryListInput:
    session: str | None = None
    query: str | None = None
    kind: str | None = None
    scope: str | None = None
    include_archived: bool = False
    limit: int = 50
    allow_cross_project: bool = False


@dataclass(frozen=True, slots=True)
class MemoryListOutput:
    entries: list[dict[str, Any]]
    health: dict[str, Any] | None
    workspace: str | None
    warning: str


@dataclass(frozen=True, slots=True)
class MemoryGetInput:
    id: str
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryGetOutput:
    entry: dict[str, Any]


@dataclass(frozen=True, slots=True)
class MemorySimilarInput:
    title: str = ''
    summary: str = ''
    tags: list[str] | None = None
    aliases: list[str] | None = None
    exclude_id: str | None = None
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemorySimilarOutput:
    similar: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class MemorySaveInput:
    action: Literal['create', 'update']
    id: str | None = None
    expected_sha256: str | None = None
    kind: str | None = None
    scope: str | None = None
    title: str | None = None
    summary: str | None = None
    tags: list[str] | None = None
    aliases: list[str] | None = None
    pinned: bool | None = None
    basis: str | None = None
    basis_note: str | None = None
    validity_check: str | None = None
    valid_until: str | None = None
    workspace_name: str | None = None
    body: str | None = None
    reason: str | None = None
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryEntryWriteOutput:
    result: dict[str, Any]
    entry: dict[str, Any]
    health: dict[str, Any]


@dataclass(frozen=True, slots=True)
class MemoryArchiveInput:
    id: str
    expected_sha256: str | None = None
    reason: str | None = None
    superseded_by: str | None = None
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryRestoreInput:
    id: str
    expected_sha256: str | None = None
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryDeleteInput:
    id: str
    confirmed: bool
    expected_sha256: str = ''
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryWriteOutput:
    result: dict[str, Any]
    health: dict[str, Any]


@dataclass(frozen=True, slots=True)
class MemoryHistoryInput:
    id: str | None = None
    limit: int = 30
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryHistoryOutput:
    history: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class MemoryUndoInput:
    op_id: str
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryTidyInput:
    session: str


@dataclass(frozen=True, slots=True)
class MemoryTidyOutput:
    accepted: bool
    input_id: str | None = None
    attachments: list[str] | None = None


@dataclass(frozen=True, slots=True)
class MemoryMigrateInput:
    apply: bool = False
    session: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryMigrateOutput:
    migration: dict[str, Any]
    health: dict[str, Any]


@dataclass(frozen=True, slots=True)
class MemoryChangedPayload:
    action: str
    entry_id: str | None = None


def memory_tidy_prompt(bridge: Any, session: str | None) -> str:
    from nova.memory import Memory

    workspace = memory_workspace(bridge, session)
    mem = Memory.for_runtime(bridge.args, bridge.store, initialize=False)
    health = mem.health(workspace=workspace)
    return (
        '请执行一次交互式长期记忆整理（/memory tidy）：\n'
        '1. 先用 memory_search 浏览现有记忆，并对需要核对的条目用 memory_get 读取完整正文；\n'
        '2. 重点检查重复/近重复条目、超出软目标或接近上限的冗长条目、混入通用常识/可自愈小坑/过程流水账的低信噪比内容、已过期（expired）或长期未命中（stale_unused）条目、以及置顶（pinned）条目是否足够精简；\n'
        '3. 仅对确有必要合并、精简、更新或归档的条目调用 memory_write（归档被替代条目时附 superseded_by；沿用正常审批与归档人工确认流程，不凭空编造事实，不静默批量删除）；\n'
        '4. 整理完成后简明汇报保留、更新与归档情况。\n'
        f'当前零模型健康体检快照：{json.dumps(health, ensure_ascii=False)}'
    )


async def _handle_list(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    workspace = memory_workspace(ctx.bridge, args.get('session'))
    req_scope = args.get('scope')
    cross = req_scope in ('all', 'projects') or bool(args.get('allow_cross_project', False))
    try:
        mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
        health = mem.health(workspace=workspace, allow_cross_project=cross)
        found = mem.search(
            query=args.get('query'),
            kind=args.get('kind'),
            scope=req_scope,
            workspace=workspace,
            include_archived=bool(args.get('include_archived', False)),
            limit=args.get('limit', 50),
            allow_cross_project=cross,
        )
        return {
            'entries': found['entries'],
            'health': health,
            'workspace': workspace,
            'warning': memory_warning(health),
        }
    except (OSError, ValueError) as exc:
        return {'entries': [], 'health': None, 'workspace': workspace, 'warning': str(exc)}


async def _handle_get(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    entry_id = args.get('id')
    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError('invalid_id')
    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    item = mem.get(
        [entry_id], workspace=workspace, record_usage=False, allow_cross_project=True,
    )['entries'][0]
    if not item.get('found'):
        raise ValueError(item.get('error') or 'not_found')
    return {'entry': item}


async def _handle_similar(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    workspace = memory_workspace(ctx.bridge, args.get('session'))
    try:
        mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
        search_tags = [*(args.get('tags') or ()), *(args.get('aliases') or ())]
        similar = mem.find_similar(
            str(args.get('title') or ''),
            str(args.get('summary') or ''),
            search_tags,
            exclude_id=args.get('exclude_id') or None,
            workspace=workspace,
            allow_cross_project=True,
            limit=3,
        )
        return {'similar': similar}
    except (OSError, ValueError):
        return {'similar': []}


async def _handle_save(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    action = args.get('action')
    if action not in ('create', 'update'):
        raise ValueError('invalid_action')
    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=True)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    payload = {
        k: args[k]
        for k in (
            'action', 'id', 'expected_sha256', 'kind', 'scope',
            'title', 'summary', 'tags', 'aliases', 'pinned',
            'basis', 'basis_note', 'validity_check', 'valid_until',
            'workspace_name', 'body', 'reason',
        )
        if k in args and args[k] is not None
    }
    result = mem.apply_write(payload, workspace=workspace, actor='user', allow_cross_project=True)
    entry = mem.get([result['id']], workspace=workspace, record_usage=False, allow_cross_project=True)['entries'][0]
    health = mem.health(workspace=workspace)
    ctx.emit_event('memory', 'updated', {'action': action, 'entry_id': result.get('id')})
    return {'result': result, 'entry': entry, 'health': health}


async def _handle_archive(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    entry_id = args.get('id')
    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError('invalid_id')
    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    payload: dict[str, Any] = {'action': 'archive', 'id': entry_id}
    for k in ('expected_sha256', 'reason', 'superseded_by'):
        if args.get(k):
            payload[k] = args[k]
    result = mem.apply_write(payload, workspace=workspace, actor='user', allow_cross_project=True)
    health = mem.health(workspace=workspace)
    ctx.emit_event('memory', 'updated', {'action': 'archive', 'entry_id': entry_id})
    return {'result': result, 'health': health}


async def _handle_restore(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    entry_id = args.get('id')
    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError('invalid_id')
    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    payload: dict[str, Any] = {'action': 'restore', 'id': entry_id}
    if args.get('expected_sha256'):
        payload['expected_sha256'] = args['expected_sha256']
    result = mem.apply_write(payload, workspace=workspace, actor='user', allow_cross_project=True)
    entry = mem.get([result['id']], workspace=workspace, record_usage=False, allow_cross_project=True)['entries'][0]
    health = mem.health(workspace=workspace)
    ctx.emit_event('memory', 'updated', {'action': 'restore', 'entry_id': entry_id})
    return {'result': result, 'entry': entry, 'health': health}


async def _handle_delete(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    entry_id = args.get('id')
    if not isinstance(entry_id, str) or not entry_id:
        raise ValueError('invalid_id')
    if args.get('confirmed') is not True:
        raise ValueError('delete_requires_confirmation')
    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    result = mem.delete_permanently(
        entry_id,
        args.get('expected_sha256', ''),
        workspace=workspace,
        actor='user',
        allow_cross_project=True,
    )
    health = mem.health(workspace=workspace)
    ctx.emit_event('memory', 'updated', {'action': 'delete', 'entry_id': entry_id})
    return {'result': result, 'health': health}


async def _handle_history(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    try:
        mem = Memory.for_runtime(ctx.args, ctx.store, initialize=False)
        limit = int(args.get('limit', 30))
        items = mem.history(
            entry_id=args.get('id') or None,
            limit=max(1, min(limit, 100)),
            allow_cross_project=True,
        )
        return {'history': items}
    except (OSError, ValueError):
        return {'history': []}


async def _handle_undo(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    op_id = args.get('op_id')
    if not isinstance(op_id, str) or not op_id:
        raise ValueError('invalid_op_id')
    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=True)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    result = mem.undo_operation(op_id, workspace=workspace, actor='user', allow_cross_project=True)
    health = mem.health(workspace=workspace)
    ctx.emit_event('memory', 'updated', {'action': 'undo', 'entry_id': result.get('id')})
    return {'result': result, 'health': health}


async def _handle_tidy(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.bridge.session_ops import execute_send_like

    session = args.get('session')
    if not session:
        raise ValueError('请先选择或新建一个会话后再发起协同整理')
    if ctx.bridge.busy(session):
        raise ValueError('当前会话正在执行任务，请等待空闲后再发起整理')
    text = memory_tidy_prompt(ctx.bridge, session)
    return await execute_send_like(
        ctx,
        op='send',
        session=session,
        text=text,
        mode='send',
        attachments=[],
        submission_id=ctx.idempotency_key,
    )


async def _handle_migrate(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.memory import Memory

    mem = Memory.for_runtime(ctx.args, ctx.store, initialize=True)
    workspace = memory_workspace(ctx.bridge, args.get('session'))
    migration = mem.migrate_legacy(apply=bool(args.get('apply', False)))
    health = mem.health(workspace=workspace)
    if migration.get('applied'):
        ctx.emit_event('memory', 'updated', {'action': 'migrate'})
    return {'migration': migration, 'health': health}


def build_memory_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='memory',
        ops=(
            OpSpec(name='memory.list', handler=_handle_list, input_schema=MemoryListInput, output_schema=MemoryListOutput, kind='query', access=desktop_only),
            OpSpec(name='memory.get', handler=_handle_get, input_schema=MemoryGetInput, output_schema=MemoryGetOutput, kind='query', access=desktop_only),
            OpSpec(name='memory.similar', handler=_handle_similar, input_schema=MemorySimilarInput, output_schema=MemorySimilarOutput, kind='query', access=desktop_only),
            OpSpec(name='memory.save', handler=_handle_save, input_schema=MemorySaveInput, output_schema=MemoryEntryWriteOutput, kind='mutation', access=desktop_only, emits=('memory',)),
            OpSpec(name='memory.archive', handler=_handle_archive, input_schema=MemoryArchiveInput, output_schema=MemoryWriteOutput, kind='mutation', access=desktop_only, emits=('memory',)),
            OpSpec(name='memory.restore', handler=_handle_restore, input_schema=MemoryRestoreInput, output_schema=MemoryEntryWriteOutput, kind='mutation', access=desktop_only, emits=('memory',)),
            OpSpec(name='memory.delete', handler=_handle_delete, input_schema=MemoryDeleteInput, output_schema=MemoryWriteOutput, kind='mutation', access=desktop_only, emits=('memory',)),
            OpSpec(name='memory.history', handler=_handle_history, input_schema=MemoryHistoryInput, output_schema=MemoryHistoryOutput, kind='query', access=desktop_only),
            OpSpec(name='memory.undo', handler=_handle_undo, input_schema=MemoryUndoInput, output_schema=MemoryWriteOutput, kind='mutation', access=desktop_only, emits=('memory',)),
            OpSpec(
                name='memory.tidy',
                handler=_handle_tidy,
                input_schema=MemoryTidyInput,
                output_schema=MemoryTidyOutput,
                kind='mutation',
                lock='mutation',
                idempotent=True,
                access=desktop_only,
            ),
            OpSpec(name='memory.migrate', handler=_handle_migrate, input_schema=MemoryMigrateInput, output_schema=MemoryMigrateOutput, kind='mutation', access=desktop_only, emits=('memory',)),
        ),
        topics=(
            TopicSpec(pattern='memory', payload_schema=MemoryChangedPayload, surfaces=frozenset({'desktop'})),
        ),
    )


def register_memory_legacy_compat(table: LegacyCompatTable) -> None:
    def _clean(req: dict[str, Any], allowed: tuple[str, ...]) -> dict[str, Any]:
        return {k: req[k] for k in allowed if k in req and req[k] is not None}

    async def _list(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'memory.list',
            _clean(req, ('session', 'query', 'kind', 'scope', 'include_archived', 'limit', 'allow_cross_project')),
        )

    async def _get(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not isinstance(req.get('id'), str) or not req.get('id'):
            raise ValueError('invalid_id')
        return True, await runtime.call('memory.get', _clean(req, ('id', 'session')))

    async def _similar(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('memory.similar', _clean(req, ('title', 'summary', 'tags', 'aliases', 'exclude_id', 'session')))

    async def _save(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if req.get('action') not in ('create', 'update'):
            raise ValueError('invalid_action')
        return True, await runtime.call(
            'memory.save',
            _clean(
                req,
                (
                    'action', 'id', 'expected_sha256', 'kind', 'scope', 'title', 'summary',
                    'tags', 'aliases', 'pinned', 'basis', 'basis_note', 'validity_check',
                    'valid_until', 'workspace_name', 'body', 'reason', 'session',
                ),
            ),
        )

    async def _archive(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not isinstance(req.get('id'), str) or not req.get('id'):
            raise ValueError('invalid_id')
        return True, await runtime.call('memory.archive', _clean(req, ('id', 'expected_sha256', 'reason', 'superseded_by', 'session')))

    async def _restore(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not isinstance(req.get('id'), str) or not req.get('id'):
            raise ValueError('invalid_id')
        return True, await runtime.call('memory.restore', _clean(req, ('id', 'expected_sha256', 'session')))

    async def _delete(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not isinstance(req.get('id'), str) or not req.get('id'):
            raise ValueError('invalid_id')
        if req.get('confirmed') is not True:
            raise ValueError('delete_requires_confirmation')
        payload = {'id': req['id'], 'confirmed': True, 'expected_sha256': req.get('expected_sha256', '')}
        if req.get('session'):
            payload['session'] = req['session']
        return True, await runtime.call('memory.delete', payload)

    async def _history(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {}
        if req.get('id'):
            payload['id'] = str(req['id'])
        if 'limit' in req and req['limit'] is not None:
            payload['limit'] = int(req['limit'])
        if req.get('session'):
            payload['session'] = req['session']
        return True, await runtime.call('memory.history', payload)

    async def _undo(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not isinstance(req.get('op_id'), str) or not req.get('op_id'):
            raise ValueError('invalid_op_id')
        return True, await runtime.call('memory.undo', _clean(req, ('op_id', 'session')))

    async def _tidy(runtime: Any, req: dict[str, Any], *, receipt_scope: Any = None, **_kw: Any) -> tuple[bool, Any]:
        if not req.get('session'):
            raise ValueError('请先选择或新建一个会话后再发起协同整理')
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        return True, await runtime.call(
            'memory.tidy',
            {'session': req['session']},
            idempotency_key=idem,
            fingerprint_override=fp,
        )

    async def _migrate(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('memory.migrate', _clean(req, ('apply', 'session')))

    table.register('memory_list', _list)
    table.register('memory_get', _get)
    table.register('memory_similar', _similar)
    table.register('memory_save', _save)
    table.register('memory_archive', _archive)
    table.register('memory_restore', _restore)
    table.register('memory_delete', _delete)
    table.register('memory_history', _history)
    table.register('memory_undo', _undo)
    table.register('memory_tidy', _tidy)
    table.register('memory_migrate', _migrate)
