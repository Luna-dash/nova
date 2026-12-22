"""Read-only web search, fetch, and site-map tools with multi-account pools and proxy support.

Configuration lives in `<config-dir>/web_search.toml` (protected alongside `channels.toml`).
Never exposes API keys or proxy credentials to the model.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from nova.core.plugins import PluginSpec, PromptContribution, ToolGroupSpec
from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.trust import bind_approval
from nova.tools.web_research.config import (
    ACCOUNT_PROVIDERS,
    CONFIG_FILENAME,
    DEFAULT_FETCH_ORDER,
    DEFAULT_FIRECRAWL_BASE,
    DEFAULT_MAP_ORDER,
    DEFAULT_SEARCH_ORDER,
    DEFAULT_TAVILY_BASE,
    DEFAULT_TINYFISH_FETCH,
    DEFAULT_TINYFISH_SEARCH,
    FETCH_MODES,
    FETCH_PROVIDERS,
    MAP_PROVIDERS,
    MAX_ACCOUNTS_PER_PROVIDER,
    MAX_CONFIG_BYTES,
    MAX_HTTP_BYTES,
    MAX_PROVIDER_HTTP_BYTES,
    MAX_REDIRECTS,
    MIN_DIRECT_TEXT_CHARS,
    SEARCH_PROVIDERS,
    USER_AGENT,
    SSRFBlockedError,
    WebSearchConfigConflictError,
    _COOLDOWNS,
    _CURRENT_PROXY,
    _clear_cooldown,
    _collect_secrets,
    _cooldown_info,
    _cooldown_reason,
    _mask_key,
    _mask_proxy_url,
    _normalize_proxy,
    _redact_secrets,
    _resolve_proxy,
    _set_cooldown,
    _use_proxy,
    _validate_fetch_url,
    _validate_https_endpoint,
    clear_cooldowns,
    is_web_map_enabled,
    is_web_search_enabled,
    load_web_search_config,
    read_web_search_config,
    save_web_search_config,
    web_search_config_revision,
)
from nova.tools.web_research.extract import (
    _ArticleExtractor,
    _DDGParser,
    _classify_content_type,
    _decode_bytes,
    _looks_like_captcha,
    _looks_like_js_shell,
    _sanitize_result_url,
)
from nova.tools.web_research.http_client import RequestCancelledError, _encode_http_target, _http_request
from nova.tools.web_research.providers import (
    _fetch_direct_http,
    _fetch_firecrawl,
    _fetch_tavily,
    _fetch_tinyfish,
    _handle_provider_http_status,
    _map_firecrawl,
    _map_tavily,
    _search_ddg,
    _search_firecrawl,
    _search_tavily,
    _search_tinyfish,
    _select_accounts,
)
from nova.tools.web_research.service import (
    _archive_fetch_content,
    run_web_fetch,
    run_web_map,
    run_web_search,
    test_web_search_provider,
)

__all__ = [
    'ACCOUNT_PROVIDERS',
    'CONFIG_FILENAME',
    'DEFAULT_FETCH_ORDER',
    'DEFAULT_FIRECRAWL_BASE',
    'DEFAULT_MAP_ORDER',
    'DEFAULT_SEARCH_ORDER',
    'DEFAULT_TAVILY_BASE',
    'DEFAULT_TINYFISH_FETCH',
    'DEFAULT_TINYFISH_SEARCH',
    'FETCH_MODES',
    'FETCH_PROVIDERS',
    'MAP_PROVIDERS',
    'MAX_ACCOUNTS_PER_PROVIDER',
    'MAX_CONFIG_BYTES',
    'MAX_HTTP_BYTES',
    'MAX_PROVIDER_HTTP_BYTES',
    'MAX_REDIRECTS',
    'MIN_DIRECT_TEXT_CHARS',
    'SEARCH_PROVIDERS',
    'USER_AGENT',
    'RequestCancelledError',
    'SSRFBlockedError',
    'WebSearchConfigConflictError',
    '_ArticleExtractor',
    '_COOLDOWNS',
    '_CURRENT_PROXY',
    '_DDGParser',
    '_classify_content_type',
    '_clear_cooldown',
    '_collect_secrets',
    '_cooldown_info',
    '_cooldown_reason',
    '_decode_bytes',
    '_encode_http_target',
    '_fetch_direct_http',
    '_fetch_firecrawl',
    '_fetch_tavily',
    '_fetch_tinyfish',
    '_handle_provider_http_status',
    '_http_request',
    '_looks_like_captcha',
    '_looks_like_js_shell',
    '_map_firecrawl',
    '_map_tavily',
    '_mask_key',
    '_mask_proxy_url',
    '_normalize_proxy',
    '_redact_secrets',
    '_resolve_proxy',
    '_sanitize_result_url',
    '_search_ddg',
    '_search_firecrawl',
    '_search_tavily',
    '_search_tinyfish',
    '_select_accounts',
    '_set_cooldown',
    '_use_proxy',
    '_validate_fetch_url',
    '_validate_https_endpoint',
    'clear_cooldowns',
    'is_web_map_enabled',
    'is_web_search_enabled',
    'load_web_search_config',
    'read_web_search_config',
    'run_web_fetch',
    'run_web_map',
    'run_web_search',
    'save_web_search_config',
    'test_web_search_provider',
    'web_search_config_revision',
    'web_search_plugin',
    'web_search_tools',
]


def _body_chars(res: dict, body_key: str) -> int:
    val = res.get(body_key)
    if isinstance(val, str):
        return len(val)
    if val is not None:
        return len(json.dumps(val, ensure_ascii=False, default=str))
    return len(json.dumps(res, ensure_ascii=False, default=str))


def web_search_tools(
    config_dir: Path | str | None,
    *,
    capture_factory=None,
    available=None,
    map_available=None,
) -> list[Tool]:
    """Read-only web_search, web_fetch, and web_map tools (safe for main agent and readonly workers)."""
    async def search_exec(args, ctx):
        if ctx.cancelled.is_set():
            return ToolResult({'status': 'cancelled'}, success=False, effect='none', output_chars=0)
        res = await asyncio.to_thread(run_web_search, config_dir, args, cancel_event=ctx.cancelled)
        return ToolResult(res, success=res.get('status') == 'success', effect='none',
                          output_chars=_body_chars(res, 'results'))

    async def fetch_exec(args, ctx):
        if ctx.cancelled.is_set():
            return ToolResult({'status': 'cancelled'}, success=False, effect='none', output_chars=0)
        res = await asyncio.to_thread(
            run_web_fetch,
            config_dir,
            args,
            cancel_event=ctx.cancelled,
            output_limit=ctx.output_limit,
            defer_archive=capture_factory is not None,
        )
        full_text = res.pop('__full_content', None) if isinstance(res, dict) else None
        if isinstance(full_text, str) and capture_factory is not None and ctx.call_id:
            # Archive on the event-loop thread to preserve SQLite single-thread ownership.
            archive_meta = _archive_fetch_content(
                full_text, len(res.get('content') or ''),
                capture_factory=capture_factory, call_id=ctx.call_id,
            )
            if archive_meta:
                res.update(archive_meta)
        return ToolResult(res, success=res.get('status') == 'success', effect='none',
                          output_chars=_body_chars(res, 'content'))

    async def map_exec(args, ctx):
        if ctx.cancelled.is_set():
            return ToolResult({'status': 'cancelled'}, success=False, effect='none', output_chars=0)
        res = await asyncio.to_thread(run_web_map, config_dir, args, cancel_event=ctx.cancelled)
        return ToolResult(res, success=res.get('status') == 'success', effect='none',
                          output_chars=_body_chars(res, 'links'))

    search_tool = bind_approval(
        Tool(
            'web_search',
            search_exec,
            may_have_effect=False,
            concurrent_safe=True,
            requires_approval=False,
            available=available,
            output_limit=8000,
            description='Read-only public web search (does not touch user browser). Verify key claims via web_fetch and cite URLs.',
            schema={
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'minLength': 1, 'maxLength': 500},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10},
                    'provider': {'type': 'string', 'enum': ['auto', *SEARCH_PROVIDERS]},
                    'topic': {'type': 'string', 'enum': ['general', 'news']},
                    'days': {'type': 'integer', 'minimum': 1, 'maximum': 365},
                    'include_domains': {'type': 'array', 'items': {'type': 'string', 'minLength': 1, 'maxLength': 128}, 'maxItems': 10},
                    'exclude_domains': {'type': 'array', 'items': {'type': 'string', 'minLength': 1, 'maxLength': 128}, 'maxItems': 10},
                },
                'required': ['query'],
                'additionalProperties': False,
            },
        ),
        'workspace_read',
    )

    fetch_tool = bind_approval(
        Tool(
            'web_fetch',
            fetch_exec,
            may_have_effect=False,
            concurrent_safe=True,
            requires_approval=False,
            available=available,
            output_limit=12000,
            description='Read-only public URL fetcher (mode: auto/fast/rendered). Use output_read if archived; skip CAPTCHA/login pages.',
            schema={
                'type': 'object',
                'properties': {
                    'url': {'type': 'string', 'minLength': 8, 'maxLength': 2048},
                    'mode': {'type': 'string', 'enum': list(FETCH_MODES)},
                    'provider': {'type': 'string', 'enum': ['auto', *FETCH_PROVIDERS]},
                    'max_chars': {'type': 'integer', 'minimum': 500, 'maximum': 32000},
                },
                'required': ['url'],
                'additionalProperties': False,
            },
        ),
        'workspace_read',
    )

    map_tool = bind_approval(
        Tool(
            'web_map',
            map_exec,
            may_have_effect=False,
            concurrent_safe=True,
            requires_approval=False,
            available=map_available if map_available is not None else available,
            output_limit=8000,
            description='Discover site URLs/sitemap before reading selected pages with web_fetch.',
            schema={
                'type': 'object',
                'properties': {
                    'url': {'type': 'string', 'minLength': 8, 'maxLength': 2048},
                    'search': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200},
                    'provider': {'type': 'string', 'enum': ['auto', *MAP_PROVIDERS]},
                },
                'required': ['url'],
                'additionalProperties': False,
            },
        ),
        'workspace_read',
    )
    return [search_tool, fetch_tool, map_tool]


def web_search_plugin(
    config_dir: Path | str | None,
    *,
    capture_factory=None,
    has_browser: bool = False,
    allowed_tools=None,
) -> PluginSpec:
    allowed = frozenset(allowed_tools) if allowed_tools is not None else None

    avail = (lambda: is_web_search_enabled(config_dir)) if config_dir is not None else None
    map_avail = (lambda: is_web_map_enabled(config_dir)) if config_dir is not None else None

    def _guidance(view) -> str:
        names = view.tool_names
        if not ({'web_search', 'web_fetch'} <= names):
            return ''
        map_ready = True if map_avail is None else bool(map_avail())
        if 'web_map' in names:
            map_hint = '（整站摸底可用 web_map）'
        elif 'activate_tools' in names and map_ready:
            map_hint = '（整站摸底可激活 web_extra 用 web_map）'
        else:
            map_hint = ''
        archive_hint = (
            '返回 output_archive 时用 output_read 续读完整正文；'
            if ('output_read' in names or 'activate_tools' in names) else ''
        )
        if has_browser or ('web_scan' in names or 'web_execute_js' in names):
            if 'web_scan' in names or 'web_execute_js' in names:
                browser_hint = '若页面需用户登录态或交互操作，优先用免批 web_scan 查看页面，再按需 web_execute_js。'
            elif 'activate_tools' in names:
                browser_hint = '若页面需用户登录态或交互操作，可激活 browser 组（优先免批 web_scan 查看页面，再按需 web_execute_js）。'
            else:
                browser_hint = '若页面需用户登录态或交互操作，优先用免批 web_scan 查看页面，再按需 web_execute_js。'
        else:
            no_bypass = '，勿用 code_run 绕过限制' if 'code_run' in names else ''
            browser_hint = f'若页面需登录态且当前未启用浏览器桥接，诚实汇报受限原因{no_bypass}。'
        return (
            f'联网调研优先用 web_search 查线索、web_fetch 核实正文{map_hint}；'
            f'若静态抓取为空或为 SPA 可用 mode="rendered"；{archive_hint}'
            f'遇明确验证码或登录墙勿反复重试。{browser_hint}'
        )

    tools = tuple(
        t for t in web_search_tools(
            config_dir,
            capture_factory=capture_factory,
            available=avail,
            map_available=map_avail,
        )
        if allowed is None or t.name in allowed
    )
    return PluginSpec(
        'web.research',
        tools=tools,
        prompts=(
            PromptContribution(
                id='web.research',
                text=_guidance,
                slot='guidance',
                required_tools={'web_search', 'web_fetch'},
            ),
        ),
        tool_groups=(
            ToolGroupSpec('web_extra', '整站URL目录树/站点地图发现', ('web_map',)),
        ),
    )
