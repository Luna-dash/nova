"""NOVA Bridge v2 plugin: AGY + NOVA collaborative workbench (gated by enable_workbench)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext, BridgeHostContext


@dataclass(frozen=True, slots=True)
class WorkbenchStateInput:
    room: str | None = None
    cursor: int | None = None


@dataclass(frozen=True, slots=True)
class WorkbenchStateOutput:
    rooms: list[dict[str, Any]]
    room: dict[str, Any] | None = None
    status: str | None = None
    handoff_pending: bool | None = None
    events: list[dict[str, Any]] | None = None
    tasks: list[dict[str, Any]] | None = None
    permissions: list[dict[str, Any]] | None = None


@dataclass(frozen=True, slots=True)
class WorkbenchCreateInput:
    workspace: str
    title: str = ''
    assistant: bool = False


@dataclass(frozen=True, slots=True)
class WorkbenchCreateOutput:
    room: str


@dataclass(frozen=True, slots=True)
class WorkbenchConnectInput:
    room: str
    binary: str
    auth_method: str


@dataclass(frozen=True, slots=True)
class WorkbenchNewSessionInput:
    room: str
    binary: str
    auth_method: str
    handoff: str = ''


@dataclass(frozen=True, slots=True)
class WorkbenchRoomInput:
    room: str


@dataclass(frozen=True, slots=True)
class WorkbenchSendInput:
    room: str
    text: str


@dataclass(frozen=True, slots=True)
class WorkbenchPermissionInput:
    room: str
    permission: str
    option: str | None = None


@dataclass(frozen=True, slots=True)
class WorkbenchTaskInput:
    room: str
    task: str
    action: Literal['approve', 'reject', 'cancel']


@dataclass(frozen=True, slots=True)
class WorkbenchAcceptedOutput:
    accepted: bool


@dataclass(frozen=True, slots=True)
class WorkbenchChangedPayload:
    room: str | None = None
    kind: str = 'updated'
    seq: int | None = None


def _attach_listener(host: BridgeHostContext, wb: Any) -> None:
    state = host.plugin_state('workbench')
    if state.get('bus_target') is wb:
        return
    prev_unsub = state.pop('bus_unsub', None)
    if callable(prev_unsub):
        prev_unsub()
    state['bus_target'] = None
    if wb is None or not hasattr(wb, 'subscribe'):
        return

    def _on_wb_event(room: str | None, kind: str, seq: int | None) -> None:
        host.publish_event('workbench', 'updated', {'room': room, 'kind': str(kind or 'updated'), 'seq': seq})

    state['bus_unsub'] = wb.subscribe(_on_wb_event)
    state['bus_target'] = wb


def _detach_listener(host: BridgeHostContext) -> None:
    state = host.plugin_state('workbench')
    unsub = state.pop('bus_unsub', None)
    if callable(unsub):
        unsub()
    state.pop('bus_target', None)


def _on_runtime_change(host: BridgeHostContext, changed: dict[str, Any]) -> None:
    if 'enable_workbench' in changed:
        if not changed['enable_workbench']:
            _detach_listener(host)
        host.publish_event('workbench', 'updated', {'room': None, 'kind': 'runtime_toggle', 'seq': None})


def _ensure_workbench(ctx: BridgeCallContext) -> Any:
    bridge = ctx.bridge
    if bridge.workbench is None:
        from nova.workbench.native import DesktopNativeAgent
        from nova.workbench.service import Workbench

        home = getattr(bridge.args, 'home', None)
        if home is None:
            raise ValueError('Workbench requires an application home')
        bridge.workbench = Workbench(Path(home) / 'workbench.sqlite', DesktopNativeAgent(bridge))
        if bridge.novalink is not None and hasattr(bridge.novalink, 'notify_workbench_ready'):
            bridge.novalink.notify_workbench_ready()
    _attach_listener(ctx.host, bridge.workbench)
    return bridge.workbench


async def _handle_state(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    return wb.state(args.get('room'), args.get('cursor'))


async def _handle_create(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    room_id = wb.create(args.get('title', ''), args['workspace'], args.get('assistant') is True)
    ctx.emit_event('workbench', 'updated', {'room': room_id, 'kind': 'room_created', 'seq': None})
    return {'room': room_id}


async def _handle_connect(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    return wb.submit(args['room'], 'connect', binary=args['binary'], auth_method=args['auth_method'], handoff='')


async def _handle_new_session(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    return wb.submit(
        args['room'],
        'new_session',
        binary=args['binary'],
        auth_method=args['auth_method'],
        handoff=args.get('handoff', ''),
    )


async def _handle_disconnect(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    return wb.submit(args['room'], 'disconnect')


async def _handle_send(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    await wb.send(args['room'], args['text'])
    return {'accepted': True}


async def _handle_stop(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    await wb.stop(args['room'])
    return {'accepted': True}


async def _handle_permission(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    wb.approve(args['room'], args['permission'], args.get('option'))
    return {'accepted': True}


async def _handle_task(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    wb = _ensure_workbench(ctx)
    await wb.task_action(args['room'], args['task'], args['action'])
    return {'accepted': True}


def build_workbench_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='workbench',
        feature_flag='enable_workbench',
        ops=(
            OpSpec(name='workbench.state', handler=_handle_state, input_schema=WorkbenchStateInput, output_schema=WorkbenchStateOutput, kind='query', access=desktop_only),
            OpSpec(name='workbench.create', handler=_handle_create, input_schema=WorkbenchCreateInput, output_schema=WorkbenchCreateOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.connect', handler=_handle_connect, input_schema=WorkbenchConnectInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.new_session', handler=_handle_new_session, input_schema=WorkbenchNewSessionInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.disconnect', handler=_handle_disconnect, input_schema=WorkbenchRoomInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.send', handler=_handle_send, input_schema=WorkbenchSendInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.stop', handler=_handle_stop, input_schema=WorkbenchRoomInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.permission', handler=_handle_permission, input_schema=WorkbenchPermissionInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
            OpSpec(name='workbench.task', handler=_handle_task, input_schema=WorkbenchTaskInput, output_schema=WorkbenchAcceptedOutput, kind='mutation', access=desktop_only, emits=('workbench',)),
        ),
        topics=(
            TopicSpec(pattern='workbench', payload_schema=WorkbenchChangedPayload, surfaces=frozenset({'desktop'})),
        ),
        on_runtime_change=_on_runtime_change,
        close=_detach_listener,
    )


def register_workbench_legacy_compat(table: LegacyCompatTable) -> None:
    async def _state(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {}
        if req.get('room') is not None:
            payload['room'] = req['room']
        if req.get('cursor') is not None:
            payload['cursor'] = req['cursor']
        return True, await runtime.call('workbench.state', payload)

    table.register('workbench_state', _state)
