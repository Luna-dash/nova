"""NOVA Bridge v2 plugin: font catalog, download, removal, and CSS delivery."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput


@dataclass(frozen=True, slots=True)
class FontCatalogOutput:
    fonts: list[dict[str, Any]]
    cache_bytes: int


@dataclass(frozen=True, slots=True)
class FontIdInput:
    id: str


@dataclass(frozen=True, slots=True)
class FontDownloadOutput:
    id: str
    family: str
    bytes: int
    files: int
    catalog: FontCatalogOutput


@dataclass(frozen=True, slots=True)
class FontRemoveOutput:
    id: str
    removed: bool
    catalog: FontCatalogOutput


@dataclass(frozen=True, slots=True)
class FontCssInput:
    id: str
    inline: bool = False


@dataclass(frozen=True, slots=True)
class FontCssOutput:
    id: str
    family: str
    css: str
    cached: bool | None = None
    bundled: bool | None = None


@dataclass(frozen=True, slots=True)
class FontsChangedPayload:
    action: str
    font_id: str = ''


async def _handle_catalog(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    from nova.fonts import fonts_root, list_catalog

    return list_catalog(fonts_root(ctx.args))


async def _handle_download(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.fonts import download_font, fonts_root

    font_id = str(args.get('id', ''))
    res = await asyncio.to_thread(download_font, fonts_root(ctx.args), font_id)
    ctx.emit_event('fonts', 'updated', {'action': 'download', 'font_id': font_id})
    return res


async def _handle_remove(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.fonts import fonts_root, remove_font

    font_id = str(args.get('id', ''))
    res = remove_font(fonts_root(ctx.args), font_id)
    ctx.emit_event('fonts', 'updated', {'action': 'remove', 'font_id': font_id})
    return res


async def _handle_css(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.fonts import fonts_root, get_font_css

    return get_font_css(
        fonts_root(ctx.args),
        str(args.get('id', '')),
        inline=bool(args.get('inline', False)),
    )


def build_fonts_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='fonts',
        ops=(
            OpSpec(
                name='fonts.catalog',
                handler=_handle_catalog,
                input_schema=EmptyInput,
                output_schema=FontCatalogOutput,
                kind='query',
                execution='concurrent',
                access=desktop_only,
            ),
            OpSpec(
                name='fonts.download',
                handler=_handle_download,
                input_schema=FontIdInput,
                output_schema=FontDownloadOutput,
                kind='mutation',
                execution='concurrent',
                timeout_ms=120_000,
                access=desktop_only,
                emits=('fonts',),
            ),
            OpSpec(
                name='fonts.remove',
                handler=_handle_remove,
                input_schema=FontIdInput,
                output_schema=FontRemoveOutput,
                kind='mutation',
                access=desktop_only,
                emits=('fonts',),
            ),
            OpSpec(
                name='fonts.css',
                handler=_handle_css,
                input_schema=FontCssInput,
                output_schema=FontCssOutput,
                kind='query',
                execution='concurrent',
                access=desktop_only,
            ),
        ),
        topics=(
            TopicSpec(
                pattern='fonts',
                payload_schema=FontsChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
    )


def register_fonts_legacy_compat(table: LegacyCompatTable) -> None:
    async def _catalog(runtime: Any, _req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('fonts.catalog', {})

    async def _css(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'fonts.css',
            {'id': str(req.get('id', '')), 'inline': bool(req.get('inline', False))},
        )

    table.register('font_catalog', _catalog)
    table.register('font_css', _css)
