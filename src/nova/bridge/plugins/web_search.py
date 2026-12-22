"""NOVA Bridge v2 plugin: web search provider configuration, diagnostics, and browser bridge status."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput


@dataclass(frozen=True, slots=True)
class WebSearchConfigOutput:
    enabled: bool
    search_order: list[str]
    fetch_order: list[str]
    map_order: list[str]
    allow_firecrawl_fallback: bool
    tavily: dict[str, Any]
    tinyfish: dict[str, Any]
    firecrawl: dict[str, Any]
    proxy: str | None = None
    proxy_has_auth: bool | None = None
    revision: str | None = None


@dataclass(frozen=True, slots=True)
class SaveWebSearchConfigInput:
    config: dict[str, Any]
    revision: str | None = None


@dataclass(frozen=True, slots=True)
class TestWebSearchProviderInput:
    provider: str
    account_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class WebSearchTestOutput:
    ok: bool
    provider: str
    mode: str
    elapsed_ms: int
    account_id: str | None = None
    account_used: str | None = None
    count: int | None = None
    chars: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserBridgeStatusOutput:
    dependencies_ok: bool
    missing_dependencies: list[str]
    driver_started: bool
    connected: bool
    tabs_count: int
    extension_dir: str
    port: int | None = None
    ws_secret_path: str | None = None
    ws_secret_exists: bool | None = None
    extension_version: str | None = None
    expected_extension_version: str | None = None
    extension_update_required: bool | None = None
    last_auth_error: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserBridgePairingTokenOutput:
    port: int
    token: str
    ws_secret_path: str


@dataclass(frozen=True, slots=True)
class WebSearchChangedPayload:
    reason: str


def _project_web_search_config(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        'enabled': bool(raw.get('enabled', False)),
        'search_order': list(raw.get('search_order') or []),
        'fetch_order': list(raw.get('fetch_order') or []),
        'map_order': list(raw.get('map_order') or []),
        'allow_firecrawl_fallback': bool(raw.get('allow_firecrawl_fallback', False)),
        'tavily': dict(raw.get('tavily') or {}),
        'tinyfish': dict(raw.get('tinyfish') or {}),
        'firecrawl': dict(raw.get('firecrawl') or {}),
    }
    if 'proxy' in raw:
        out['proxy'] = raw['proxy']
    if 'proxy_has_auth' in raw:
        out['proxy_has_auth'] = bool(raw['proxy_has_auth'])
    if raw.get('revision') is not None:
        out['revision'] = str(raw['revision'])
    return out


async def _handle_get_config(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    from nova.tools.web_research import read_web_search_config

    raw = await asyncio.to_thread(read_web_search_config, ctx.args.config_dir)
    return _project_web_search_config(raw)


async def _handle_save_config(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.tools.web_research import save_web_search_config

    saved = await asyncio.to_thread(
        save_web_search_config,
        ctx.args.config_dir,
        args['config'],
        expected_revision=args.get('revision'),
    )
    await ctx.host.invalidate_idle_controllers()
    ctx.emit_event('web_search', 'updated', {'reason': 'save_config'})
    return _project_web_search_config(saved)


async def _handle_test_provider(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.tools.web_research import test_web_search_provider

    raw = await asyncio.to_thread(
        test_web_search_provider,
        ctx.args.config_dir,
        str(args.get('provider', '')),
        account_id=(str(args['account_id']) if args.get('account_id') else None),
        mode=(str(args['mode']) if args.get('mode') else None),
    )
    ctx.emit_event('web_search', 'updated', {'reason': 'test_provider'})
    out: dict[str, Any] = {
        'ok': bool(raw.get('ok', False)),
        'provider': str(raw.get('provider', '')),
        'mode': str(raw.get('mode', 'search')),
        'elapsed_ms': int(raw.get('elapsed_ms', 0)),
    }
    for opt_key in ('account_id', 'account_used', 'count', 'chars', 'error'):
        if opt_key in raw:
            out[opt_key] = raw[opt_key]
    return out


async def _handle_browser_bridge_status(_ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    from nova.tools.web import browser_bridge_status

    raw = await asyncio.to_thread(browser_bridge_status)
    out: dict[str, Any] = {
        'dependencies_ok': bool(raw.get('dependencies_ok', False)),
        'missing_dependencies': list(raw.get('missing_dependencies') or []),
        'driver_started': bool(raw.get('driver_started', False)),
        'connected': bool(raw.get('connected', False)),
        'tabs_count': int(raw.get('tabs_count', 0)),
        'extension_dir': str(raw.get('extension_dir', '')),
    }
    for opt_key in (
        'port',
        'ws_secret_path',
        'ws_secret_exists',
        'extension_version',
        'expected_extension_version',
        'extension_update_required',
        'last_auth_error',
    ):
        if opt_key in raw:
            out[opt_key] = raw[opt_key]
    return out


async def _handle_browser_bridge_pairing_token(_ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    from nova.tools.web import browser_bridge_pairing_token

    raw = await asyncio.to_thread(browser_bridge_pairing_token)
    return {
        'port': int(raw.get('port', 18765)),
        'token': str(raw.get('token', '')),
        'ws_secret_path': str(raw.get('ws_secret_path', '')),
    }


def build_web_search_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='web_search',
        ops=(
            OpSpec(
                name='web_search.get_config',
                handler=_handle_get_config,
                input_schema=EmptyInput,
                output_schema=WebSearchConfigOutput,
                kind='query',
                lock='mutation',
                execution='inline',
                access=desktop_only,
            ),
            OpSpec(
                name='web_search.save_config',
                handler=_handle_save_config,
                input_schema=SaveWebSearchConfigInput,
                output_schema=WebSearchConfigOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('web_search',),
            ),
            OpSpec(
                name='web_search.test_provider',
                handler=_handle_test_provider,
                input_schema=TestWebSearchProviderInput,
                output_schema=WebSearchTestOutput,
                kind='query',
                execution='concurrent',
                timeout_ms=90_000,
                access=desktop_only,
                emits=('web_search',),
            ),
            OpSpec(
                name='web_search.browser_bridge_status',
                handler=_handle_browser_bridge_status,
                input_schema=EmptyInput,
                output_schema=BrowserBridgeStatusOutput,
                kind='query',
                execution='concurrent',
                access=desktop_only,
            ),
            OpSpec(
                name='web_search.browser_bridge_pairing_token',
                handler=_handle_browser_bridge_pairing_token,
                input_schema=EmptyInput,
                output_schema=BrowserBridgePairingTokenOutput,
                kind='query',
                execution='concurrent',
                access=desktop_only,
            ),
        ),
        topics=(
            TopicSpec(
                pattern='web_search',
                payload_schema=WebSearchChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
    )


def register_web_search_legacy_compat(table: LegacyCompatTable) -> None:
    async def _save(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        cfg = (
            req.get('config')
            if isinstance(req.get('config'), dict)
            else {k: v for k, v in req.items() if k not in ('op', 'revision')}
        )
        payload: dict[str, Any] = {'config': cfg}
        if req.get('revision') is not None:
            payload['revision'] = str(req['revision'])
        return True, await runtime.call('web_search.save_config', payload)

    async def _test(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'provider': str(req.get('provider', ''))}
        if req.get('account_id'):
            payload['account_id'] = str(req['account_id'])
        if req.get('mode'):
            payload['mode'] = str(req['mode'])
        return True, await runtime.call('web_search.test_provider', payload)

    table.register('save_web_search_config', _save)
    table.register('test_web_search_provider', _test)
