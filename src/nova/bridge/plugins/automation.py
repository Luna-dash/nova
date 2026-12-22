"""NOVA Bridge v2 plugin: scheduled automation & reflect tasks (gated by enable_automation)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from nova.bridge.errors import FEATURE_DISABLED, NovaError
from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext, BridgeHostContext


@dataclass(frozen=True, slots=True)
class AutomationListInput:
    actionable_limit: int = 200
    actionable_before: float | None = None
    actionable_before_id: str | None = None
    history_limit: int = 100
    history_before: float | None = None
    history_before_id: str | None = None


@dataclass(frozen=True, slots=True)
class AutomationListOutput:
    tasks: list[dict[str, Any]]
    instances: list[dict[str, Any]]
    error: str
    actionable: list[dict[str, Any]] = field(default_factory=list)
    actionable_total: int = 0
    actionable_has_more: bool = False
    history: list[dict[str, Any]] = field(default_factory=list)
    history_has_more: bool = False
    max_concurrent: int = 1
    unseen_count: int = 0


@dataclass(frozen=True, slots=True)
class AutomationMarkSeenInput:
    instance: str | None = None


@dataclass(frozen=True, slots=True)
class AutomationMarkSeenOutput:
    ok: bool
    unseen_count: int = 0


@dataclass(frozen=True, slots=True)
class AutomationPreviewInput:
    spec: dict[str, Any]
    count: int = 3
    after: float | None = None


@dataclass(frozen=True, slots=True)
class AutomationPreviewOutput:
    valid: bool
    next_runs: list[float] = field(default_factory=list)
    error: str = ''


@dataclass(frozen=True, slots=True)
class AutomationRunNowInput:
    task: str
    revision: int


@dataclass(frozen=True, slots=True)
class AutomationRunNowOutput:
    ok: bool
    instance: str


@dataclass(frozen=True, slots=True)
class AutomationSaveInput:
    session: str
    spec: dict[str, Any]
    task: str | None = None
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class AutomationTaskOutput:
    task: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AutomationEnableInput:
    task: str
    revision: int
    enabled: bool


@dataclass(frozen=True, slots=True)
class AutomationInstanceInput:
    instance: str


@dataclass(frozen=True, slots=True)
class AutomationOkOutput:
    ok: bool


@dataclass(frozen=True, slots=True)
class AutomationDeleteInput:
    task: str
    revision: int


@dataclass(frozen=True, slots=True)
class AutomationDeletedOutput:
    deleted: bool


@dataclass(frozen=True, slots=True)
class AutomationChangedPayload:
    reason: str = 'updated'
    task: str | None = None
    instance: str | None = None
    session: str | None = None
    title: str | None = None
    status: str | None = None
    summary: str | None = None


def _attach_listener(host: BridgeHostContext) -> None:
    auto = getattr(host.bridge, 'automation', None)
    state = host.plugin_state('automation')
    if state.get('bus_target') is auto:
        return
    for key in ('bus_unsub', 'notify_unsub'):
        prev_unsub = state.pop(key, None)
        if callable(prev_unsub):
            prev_unsub()
    state['bus_target'] = None
    if auto is None or not hasattr(auto, 'subscribe'):
        return

    def _on_change(reason: str) -> None:
        host.publish_event('automation', 'updated', {'reason': str(reason or 'updated')})

    state['bus_unsub'] = auto.subscribe(_on_change)
    if hasattr(auto, 'subscribe_notifications'):
        def _on_notify(payload: dict[str, Any]) -> None:
            host.publish_event('automation', 'notify', dict(payload))

        state['notify_unsub'] = auto.subscribe_notifications(_on_notify)
    state['bus_target'] = auto


def _detach_listener(host: BridgeHostContext) -> None:
    state = host.plugin_state('automation')
    for key in ('bus_unsub', 'notify_unsub'):
        unsub = state.pop(key, None)
        if callable(unsub):
            unsub()
    state.pop('bus_target', None)


def _on_runtime_change(host: BridgeHostContext, changed: dict[str, Any]) -> None:
    if 'enable_automation' in changed:
        _attach_listener(host)
        host.publish_event('automation', 'updated', {'reason': 'runtime_toggle'})


def _require_automation(ctx: BridgeCallContext) -> Any:
    auto = getattr(ctx.bridge, 'automation', None)
    if auto is None:
        raise NovaError(
            FEATURE_DISABLED,
            'automation_disabled: 自动化功能默认关闭，请在设置中开启',
            retryable=False,
            details={'feature_flag': 'enable_automation'},
        )
    _attach_listener(ctx.host)
    return auto


async def _handle_list(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    req: dict[str, Any] = {'op': 'automation_list'}
    for key in (
        'actionable_limit',
        'actionable_before',
        'actionable_before_id',
        'history_limit',
        'history_before',
        'history_before_id',
    ):
        if args.get(key) is not None:
            req[key] = args[key]
    return await auto.handle(req)


async def _handle_preview(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    req: dict[str, Any] = {'op': 'automation_preview', 'spec': args['spec']}
    if args.get('count') is not None:
        req['count'] = args['count']
    if args.get('after') is not None:
        req['after'] = args['after']
    return await auto.handle(req)


async def _handle_run_now(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({
        'op': 'automation_run_now',
        'task': args['task'],
        'revision': args['revision'],
    })


async def _handle_save(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    req: dict[str, Any] = {'op': 'automation_save', 'session': args['session'], 'spec': args['spec']}
    if args.get('task') is not None:
        req['task'] = args['task']
    if args.get('revision') is not None:
        req['revision'] = args['revision']
    return await auto.handle(req)


async def _handle_enable(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({
        'op': 'automation_enable',
        'task': args['task'],
        'revision': args['revision'],
        'enabled': args['enabled'],
    })


async def _handle_start(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({'op': 'automation_start', 'instance': args['instance']})


async def _handle_cancel(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({'op': 'automation_cancel', 'instance': args['instance']})


async def _handle_retry_callback(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({'op': 'automation_retry_callback', 'instance': args['instance']})


async def _handle_dismiss_callback(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({'op': 'automation_dismiss_callback', 'instance': args['instance']})


async def _handle_mark_seen(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    req: dict[str, Any] = {'op': 'automation_mark_seen'}
    if args.get('instance') is not None:
        req['instance'] = args['instance']
    return await auto.handle(req)


async def _handle_delete(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    auto = _require_automation(ctx)
    return await auto.handle({'op': 'automation_delete', 'task': args['task'], 'revision': args['revision']})


def build_automation_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='automation',
        feature_flag='enable_automation',
        ops=(
            OpSpec(name='automation.list', handler=_handle_list, input_schema=AutomationListInput, output_schema=AutomationListOutput, kind='query', access=desktop_only),
            OpSpec(name='automation.preview', handler=_handle_preview, input_schema=AutomationPreviewInput, output_schema=AutomationPreviewOutput, kind='query', access=desktop_only),
            OpSpec(name='automation.save', handler=_handle_save, input_schema=AutomationSaveInput, output_schema=AutomationTaskOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.enable', handler=_handle_enable, input_schema=AutomationEnableInput, output_schema=AutomationTaskOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.run_now', handler=_handle_run_now, input_schema=AutomationRunNowInput, output_schema=AutomationRunNowOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.start', handler=_handle_start, input_schema=AutomationInstanceInput, output_schema=AutomationOkOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.cancel', handler=_handle_cancel, input_schema=AutomationInstanceInput, output_schema=AutomationOkOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.retry_callback', handler=_handle_retry_callback, input_schema=AutomationInstanceInput, output_schema=AutomationOkOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.dismiss_callback', handler=_handle_dismiss_callback, input_schema=AutomationInstanceInput, output_schema=AutomationOkOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.mark_seen', handler=_handle_mark_seen, input_schema=AutomationMarkSeenInput, output_schema=AutomationMarkSeenOutput, kind='mutation', access=desktop_only, emits=('automation',)),
            OpSpec(name='automation.delete', handler=_handle_delete, input_schema=AutomationDeleteInput, output_schema=AutomationDeletedOutput, kind='mutation', access=desktop_only, emits=('automation',)),
        ),
        topics=(
            TopicSpec(pattern='automation', payload_schema=AutomationChangedPayload, surfaces=frozenset({'desktop'})),
        ),
        startup=_attach_listener,
        on_runtime_change=_on_runtime_change,
        close=_detach_listener,
    )


def register_automation_legacy_compat(table: LegacyCompatTable) -> None:
    async def _list(runtime: Any, _req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('automation.list', {})

    async def _save(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'session': req['session'], 'spec': req['spec']}
        if req.get('task') is not None:
            payload['task'] = req['task']
        if req.get('revision') is not None:
            payload['revision'] = req['revision']
        return True, await runtime.call('automation.save', payload)

    async def _enable(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('automation.enable', {'task': req['task'], 'revision': req['revision'], 'enabled': req['enabled']})

    async def _start(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('automation.start', {'instance': req['instance']})

    async def _cancel(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('automation.cancel', {'instance': req['instance']})

    async def _retry(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('automation.retry_callback', {'instance': req['instance']})

    async def _delete(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('automation.delete', {'task': req['task'], 'revision': req['revision']})

    table.register('automation_list', _list)
    table.register('automation_save', _save)
    table.register('automation_enable', _enable)
    table.register('automation_start', _start)
    table.register('automation_cancel', _cancel)
    table.register('automation_retry_callback', _retry)
    table.register('automation_delete', _delete)
