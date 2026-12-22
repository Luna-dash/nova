"""NOVA Bridge v2 plugin: NovaLink remote host pairing, connection, and status push."""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import json
from typing import Any

from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext, BridgeHostContext


@dataclass(frozen=True, slots=True)
class NovaLinkCommandInput:
    action: str = 'status'
    enabled: bool | None = None
    origin: str | None = None
    open_browser: bool | None = None


@dataclass(frozen=True, slots=True)
class NovaLinkStatusOutput:
    enabled: bool
    state: str
    portal: str | None
    code: str | None
    device: str | None
    paired: bool
    workloads: list[dict[str, Any]]
    capabilities: list[str]
    auto_connect: bool
    error: str | None
    confirm_url: str | None = None
    protocol: int | None = None
    connector_version: str | None = None
    reconnect_count: int | None = None


@dataclass(frozen=True, slots=True)
class NovaLinkChangedPayload:
    state: str
    reason: str = 'updated'


def _unavailable_status(error: str | None = None) -> dict[str, Any]:
    return {
        'enabled': False,
        'state': 'unavailable',
        'code': None,
        'portal': None,
        'device': None,
        'paired': False,
        'workloads': [],
        'capabilities': [],
        'auto_connect': False,
        'error': error,
    }


def _project_status(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        'enabled': bool(raw.get('enabled', False)),
        'state': str(raw.get('state', 'unavailable')),
        'portal': raw.get('portal'),
        'code': raw.get('code'),
        'device': raw.get('device'),
        'paired': bool(raw.get('paired', False)),
        'workloads': list(raw.get('workloads') or []),
        'capabilities': [str(c) for c in (raw.get('capabilities') or [])],
        'auto_connect': bool(raw.get('auto_connect', False)),
        'error': raw.get('error'),
    }
    for key in ('confirm_url', 'protocol', 'connector_version', 'reconnect_count'):
        if key in raw:
            out[key] = raw[key]
    return out


def _status_digest(status: dict[str, Any]) -> str:
    return json.dumps(status, sort_keys=True, ensure_ascii=False, default=str)


async def _status_watch_loop(host: BridgeHostContext) -> None:
    """In-memory status change observer (zero network/IPC traffic unless state changed)."""
    last_digest: str | None = None
    while True:
        nl = getattr(host.bridge, 'novalink', None)
        if nl is not None:
            try:
                cur = _project_status(nl.status())
                digest = _status_digest(cur)
                if last_digest is not None and digest != last_digest:
                    host.publish_event('novalink', 'updated', {'state': cur['state'], 'reason': 'state_changed'})
                last_digest = digest
                sleep_s = 0.75 if cur['state'] in ('pairing', 'connecting', 'reconnecting') else 2.5
            except Exception:
                sleep_s = 2.5
        else:
            last_digest = None
            sleep_s = 2.5
        await asyncio.sleep(sleep_s)


async def _startup(host: BridgeHostContext) -> None:
    if not host.is_serving:
        return
    state = host.plugin_state('novalink')
    if state.get('watch_task') is None:
        state['watch_task'] = asyncio.create_task(_status_watch_loop(host))


async def _close(host: BridgeHostContext) -> None:
    task = host.plugin_state('novalink').pop('watch_task', None)
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _handle_command(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    if bridge.demo or getattr(bridge.args, 'home', None) is None:
        return _unavailable_status()
    if bridge.novalink is None:
        try:
            from nova.novalink_plugin import NovaLinkPlugin
        except ImportError:
            return _unavailable_status('未安装 NovaLink 依赖（请安装 nova-agent[novalink]）')
        bridge.novalink = NovaLinkPlugin(bridge)
    action = args.get('action') or 'status'
    res = await bridge.novalink.command(
        action,
        enabled=args.get('enabled'),
        origin=args.get('origin'),
        open_browser=args.get('open_browser'),
    )
    projected = _project_status(res)
    if action != 'status':
        ctx.emit_event('novalink', 'updated', {'state': projected['state'], 'reason': str(action)})
    return projected


def build_novalink_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='novalink',
        ops=(
            OpSpec(
                name='novalink.command',
                handler=_handle_command,
                input_schema=NovaLinkCommandInput,
                output_schema=NovaLinkStatusOutput,
                kind='mutation',
                execution='concurrent',
                timeout_ms=60_000,
                access=desktop_only,
                emits=('novalink',),
            ),
        ),
        topics=(
            TopicSpec(pattern='novalink', payload_schema=NovaLinkChangedPayload, surfaces=frozenset({'desktop'})),
        ),
        startup=_startup,
        close=_close,
    )


def register_novalink_legacy_compat(table: LegacyCompatTable) -> None:
    async def _cmd(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'action': req.get('action') or 'status'}
        for key in ('enabled', 'origin', 'open_browser'):
            if key in req and req[key] is not None:
                payload[key] = req[key]
        return True, await runtime.call('novalink.command', payload)

    table.register('novalink_command', _cmd)
