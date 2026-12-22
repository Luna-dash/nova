"""NOVA Bridge v2 plugin: workspace CodeGraph index status and refresh."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nova.bridge.errors import FEATURE_DISABLED, NovaError
from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext, BridgeHostContext


@dataclass(frozen=True, slots=True)
class CodeGraphStatusInput:
    session: str
    check: bool = False


@dataclass(frozen=True, slots=True)
class CodeGraphSetEnabledInput:
    session: str
    enabled: bool


@dataclass(frozen=True, slots=True)
class CodeGraphRefreshInput:
    session: str


@dataclass(frozen=True, slots=True)
class CodeGraphStatusOutput:
    status: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class CodeGraphChangedPayload:
    workspace: str | None = None
    reason: str = 'updated'


def _attach_listener(host: BridgeHostContext) -> None:
    cg = getattr(host.bridge, 'codegraph', None)
    state = host.plugin_state('codegraph')
    if cg is None or not hasattr(cg, 'subscribe'):
        _detach_listener(host)
        return
    if state.get('bus_cg') is cg and state.get('bus_unsub') is not None:
        return
    _detach_listener(host)

    def _on_change(workspace: str | None) -> None:
        host.publish_event('codegraph', 'updated', {'workspace': workspace, 'reason': 'state_changed'})

    state['bus_cg'] = cg
    state['bus_unsub'] = cg.subscribe(_on_change)


def _detach_listener(host: BridgeHostContext) -> None:
    state = host.plugin_state('codegraph')
    state.pop('bus_cg', None)
    unsub = state.pop('bus_unsub', None)
    if callable(unsub):
        unsub()


def _on_runtime_change(host: BridgeHostContext, changed: dict[str, Any]) -> None:
    if 'enable_codegraph_plugin' not in changed:
        return
    if changed['enable_codegraph_plugin']:
        _attach_listener(host)
    else:
        _detach_listener(host)
    host.publish_event('codegraph', 'updated', {'workspace': None, 'reason': 'plugin_toggled'})


def _require_codegraph(ctx: BridgeCallContext) -> Any:
    cg = getattr(ctx.bridge, 'codegraph', None)
    if cg is None:
        raise NovaError(
            FEATURE_DISABLED,
            '代码图扩展未启用（enable_codegraph_plugin），请在设置中开启',
            retryable=False,
            details={'feature_flag': 'enable_codegraph_plugin'},
        )
    return cg


async def _handle_status(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    cg = getattr(ctx.bridge, 'codegraph', None)
    if cg is None:
        return {'status': None}
    _attach_listener(ctx.host)
    session = args['session']
    await cg.ensure_probe_async(session)
    if args.get('check') is True:
        cg.enter(session)
    return {'status': cg.status(session)}


async def _handle_set_enabled(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    cg = _require_codegraph(ctx)
    _attach_listener(ctx.host)
    session = args['session']
    if args['enabled']:
        await cg.ensure_probe_async(session, refresh=True)
    status = cg.configure(session, args['enabled'], probe_refresh=False)
    return {'status': status}


async def _handle_refresh(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    cg = _require_codegraph(ctx)
    _attach_listener(ctx.host)
    session = args['session']
    await cg.ensure_probe_async(session, refresh=True)
    cg.enter(session, force=True)
    return {'status': cg.status(session)}


def build_codegraph_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='codegraph',
        ops=(
            OpSpec(
                name='codegraph.status',
                handler=_handle_status,
                input_schema=CodeGraphStatusInput,
                output_schema=CodeGraphStatusOutput,
                kind='query',
                session_guard='active',
                access=desktop_only,
            ),
            OpSpec(
                name='codegraph.set_enabled',
                handler=_handle_set_enabled,
                input_schema=CodeGraphSetEnabledInput,
                output_schema=CodeGraphStatusOutput,
                kind='mutation',
                session_guard='active',
                access=desktop_only,
                emits=('codegraph',),
            ),
            OpSpec(
                name='codegraph.refresh',
                handler=_handle_refresh,
                input_schema=CodeGraphRefreshInput,
                output_schema=CodeGraphStatusOutput,
                kind='mutation',
                session_guard='active',
                access=desktop_only,
                emits=('codegraph',),
            ),
        ),
        topics=(
            TopicSpec(pattern='codegraph', payload_schema=CodeGraphChangedPayload, surfaces=frozenset({'desktop'})),
        ),
        startup=_attach_listener,
        on_runtime_change=_on_runtime_change,
        close=_detach_listener,
    )


def register_codegraph_legacy_compat(table: LegacyCompatTable) -> None:
    async def _status(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        res = await runtime.call('codegraph.status', {'session': req['session'], 'check': req.get('check') is True})
        return True, res['status']

    table.register('project_codegraph_status', _status)
