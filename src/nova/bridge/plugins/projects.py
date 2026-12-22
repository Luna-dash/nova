"""NOVA Bridge v2 plugin: workspace project ledger (gated by enable_projects)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nova.bridge.legacy_compat import LegacyCompatTable, legacy_receipt_fingerprint
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext


@dataclass(frozen=True, slots=True)
class ProjectsListInput:
    session: str


@dataclass(frozen=True, slots=True)
class ProjectsListOutput:
    projects: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class ProjectsCreateInput:
    session: str
    goal: str
    criteria: list[str]
    constraints: str = ''


@dataclass(frozen=True, slots=True)
class ProjectsBindInput:
    session: str
    project: str


@dataclass(frozen=True, slots=True)
class ProjectsSummaryOutput:
    project: dict[str, Any]
    ready: list[dict[str, Any]]
    active_attempts: list[dict[str, Any]]
    blocked: list[dict[str, Any]]
    awaiting_review: list[str]
    completed: list[str]
    unfinished: list[str]
    reviews: list[dict[str, Any]]
    delivery: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ProjectsContinueInput:
    session: str


@dataclass(frozen=True, slots=True)
class ProjectsContinueOutput:
    accepted: bool
    input_id: str | None = None
    attachments: list[str] | None = None


@dataclass(frozen=True, slots=True)
class ProjectsChangedPayload:
    session: str
    action: str


def _project_summary_out(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        'project': dict(raw.get('project') or {}),
        'ready': list(raw.get('ready') or []),
        'active_attempts': list(raw.get('active_attempts') or []),
        'blocked': list(raw.get('blocked') or []),
        'awaiting_review': list(raw.get('awaiting_review') or []),
        'completed': list(raw.get('completed') or []),
        'unfinished': list(raw.get('unfinished') or []),
        'reviews': list(raw.get('reviews') or []),
    }
    if 'delivery' in raw:
        out['delivery'] = raw['delivery']
    return out


async def _handle_list(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    info = ctx.store.session_info(args['session'])
    return {'projects': ctx.store.projects(info['workspace'])}


async def _handle_create(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.project.entry import bind_project

    session = args['session']
    with ctx.store.transaction():
        info = ctx.store.session_info(session)
        project_id = ctx.store.create_project(
            info['workspace'],
            args.get('goal'),
            args.get('criteria'),
            constraints=args.get('constraints', ''),
            source='user',
            reason='Explicit desktop project creation',
        )['id']
        result = bind_project(ctx.store, session, project_id)
    if hasattr(ctx.bridge, 'discard_controller'):
        await ctx.bridge.discard_controller(session)
    else:
        await ctx.bridge.host.discard(session)
    if ctx.bridge.codegraph is not None:
        ctx.bridge.codegraph.enter(session)
    ctx.emit_event('projects', 'updated', {'session': session, 'action': 'create'})
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return _project_summary_out(result)


async def _handle_bind(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.project.entry import bind_project

    session = args['session']
    with ctx.store.transaction():
        result = bind_project(ctx.store, session, args.get('project'))
    if hasattr(ctx.bridge, 'discard_controller'):
        await ctx.bridge.discard_controller(session)
    else:
        await ctx.bridge.host.discard(session)
    if ctx.bridge.codegraph is not None:
        ctx.bridge.codegraph.enter(session)
    ctx.emit_event('projects', 'updated', {'session': session, 'action': 'bind'})
    ctx.emit_event(f'session.{session}', 'updated', {'session': session, 'cursor': ctx.store.latest_event_seq(session)})
    return _project_summary_out(result)


async def _handle_continue_task(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.bridge.session_ops import execute_send_like
    from nova.project.entry import continuation_prompt

    session = args['session']
    if ctx.bridge.busy(session):
        raise ValueError('Session is already running')
    text = continuation_prompt(ctx.store, session)
    return await execute_send_like(
        ctx,
        op='send',
        session=session,
        text=text,
        mode='send',
        attachments=[],
        submission_id=ctx.idempotency_key,
    )


def build_projects_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='projects',
        feature_flag='enable_projects',
        ops=(
            OpSpec(
                name='projects.list',
                handler=_handle_list,
                input_schema=ProjectsListInput,
                output_schema=ProjectsListOutput,
                kind='query',
                access=desktop_only,
            ),
            OpSpec(
                name='projects.create',
                handler=_handle_create,
                input_schema=ProjectsCreateInput,
                output_schema=ProjectsSummaryOutput,
                kind='mutation',
                lock='mutation',
                session_guard='idle',
                access=desktop_only,
                emits=('projects',),
            ),
            OpSpec(
                name='projects.bind',
                handler=_handle_bind,
                input_schema=ProjectsBindInput,
                output_schema=ProjectsSummaryOutput,
                kind='mutation',
                lock='mutation',
                session_guard='idle',
                access=desktop_only,
                emits=('projects',),
            ),
            OpSpec(
                name='projects.continue_task',
                handler=_handle_continue_task,
                input_schema=ProjectsContinueInput,
                output_schema=ProjectsContinueOutput,
                kind='mutation',
                lock='mutation',
                idempotent=True,
                access=desktop_only,
            ),
        ),
        topics=(
            TopicSpec(pattern='projects', payload_schema=ProjectsChangedPayload, surfaces=frozenset({'desktop'})),
        ),
    )


def register_projects_legacy_compat(table: LegacyCompatTable) -> None:
    async def _list(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        res = await runtime.call('projects.list', {'session': req['session']})
        return True, res['projects']

    async def _create(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload = {
            'session': req['session'],
            'goal': req.get('goal'),
            'criteria': req.get('criteria'),
            'constraints': req.get('constraints', ''),
        }
        return True, await runtime.call('projects.create', payload)

    async def _bind(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('projects.bind', {'session': req['session'], 'project': req.get('project')})

    async def _continue(runtime: Any, req: dict[str, Any], *, receipt_scope: Any = None, **_kw: Any) -> tuple[bool, Any]:
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        return True, await runtime.call(
            'projects.continue_task',
            {'session': req['session']},
            idempotency_key=idem,
            fingerprint_override=fp,
        )

    table.register('project_list', _list)
    table.register('project_create', _create)
    table.register('project_bind', _bind)
    table.register('project_continue', _continue)
