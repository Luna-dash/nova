"""NOVA Bridge v2 plugin: shared external extensions lifecycle (list, status, update, install, rollback, uninstall)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from nova.bridge.errors import NovaError
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput
from nova.extensions import ExtensionError


@dataclass(frozen=True, slots=True)
class ExtensionIdInput:
    id: str


@dataclass(frozen=True, slots=True)
class ExtensionInstallInput:
    id: str
    version: str | None = None
    archive_path: str | None = None


@dataclass(frozen=True, slots=True)
class ExtensionStatusView:
    id: str
    name: str
    description: str
    homepage_url: str
    runtime_flag: str | None
    platform: str
    platform_supported: bool
    installed: bool
    managed_installed: bool
    source: Literal['managed', 'system', 'none']
    install_origin: str | None
    version: str | None
    protocol_label: str
    compatible: bool
    installed_at: str | None
    managed_bytes: int
    rollback_version: str | None
    system_version: str | None
    system_compatible: bool
    busy: bool
    busy_action: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class ExtensionsListOutput:
    extensions: list[ExtensionStatusView]
    total_managed_bytes: int
    platform: str


@dataclass(frozen=True, slots=True)
class ExtensionStatusOutput:
    extension: ExtensionStatusView


@dataclass(frozen=True, slots=True)
class ExtensionCheckUpdateOutput:
    id: str
    platform: str
    current_version: str | None
    managed_installed: bool
    latest_compatible_version: str | None
    latest_upstream_version: str | None
    update_available: bool
    asset_available: bool
    asset_name: str | None
    asset_size: int | None
    release_url: str
    published_at: str | None


@dataclass(frozen=True, slots=True)
class ExtensionActionOutput:
    extension: ExtensionStatusView
    action: str
    changed: bool


@dataclass(frozen=True, slots=True)
class ExtensionChangedPayload:
    extension_id: str
    action: str


_ERROR_HTTP_STATUS: dict[str, int] = {
    'extension/not_found': 404,
    'extension/busy': 409,
    'extension/uninstall_locked': 409,
    'extension/network_error': 502,
    'extension/download_failed': 502,
    'extension/verify_timeout': 504,
}


def _to_nova_error(exc: ExtensionError) -> NovaError:
    status = _ERROR_HTTP_STATUS.get(exc.code, 400)
    return NovaError(
        exc.code,
        exc.message,
        retryable=exc.retryable,
        details=exc.details,
        http_status=status,
    )


def _require_extensions(ctx: BridgeCallContext) -> Any:
    mgr = getattr(ctx.bridge, 'extensions', None)
    if mgr is None:
        raise NovaError('extension/unavailable', '外置扩展服务未初始化', retryable=False, http_status=503)
    return mgr


async def _handle_list(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    try:
        return await mgr.list_extensions()
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None


async def _handle_status(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    try:
        return {'extension': await mgr.status(str(args['id']), refresh_system=True)}
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None


async def _handle_check_update(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    try:
        return await mgr.check_update(str(args['id']))
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None


async def _handle_install(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    ext_id = str(args['id'])
    try:
        res = await mgr.install(
            ext_id,
            version=args.get('version'),
            archive_path=args.get('archive_path'),
        )
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None
    ctx.emit_event('extensions', 'updated', {'extension_id': ext_id, 'action': res['action']})
    return res


async def _handle_update(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    ext_id = str(args['id'])
    try:
        res = await mgr.update(ext_id)
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None
    if res.get('changed'):
        ctx.emit_event('extensions', 'updated', {'extension_id': ext_id, 'action': res['action']})
    return res


async def _handle_rollback(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    ext_id = str(args['id'])
    try:
        res = await mgr.rollback(ext_id)
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None
    ctx.emit_event('extensions', 'updated', {'extension_id': ext_id, 'action': res['action']})
    return res


async def _handle_uninstall(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mgr = _require_extensions(ctx)
    ext_id = str(args['id'])
    try:
        res = await mgr.uninstall(ext_id)
    except ExtensionError as exc:
        raise _to_nova_error(exc) from None
    ctx.emit_event('extensions', 'updated', {'extension_id': ext_id, 'action': res['action']})
    return res


def build_extensions_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='extensions',
        ops=(
            OpSpec(
                name='extensions.list',
                handler=_handle_list,
                input_schema=EmptyInput,
                output_schema=ExtensionsListOutput,
                kind='query',
                execution='concurrent',
                timeout_ms=30_000,
                access=desktop_only,
                description='List all registered managed external extensions and their status',
            ),
            OpSpec(
                name='extensions.status',
                handler=_handle_status,
                input_schema=ExtensionIdInput,
                output_schema=ExtensionStatusOutput,
                kind='query',
                execution='concurrent',
                timeout_ms=30_000,
                access=desktop_only,
                description='Inspect status of one registered external extension',
            ),
            OpSpec(
                name='extensions.check_update',
                handler=_handle_check_update,
                input_schema=ExtensionIdInput,
                output_schema=ExtensionCheckUpdateOutput,
                kind='query',
                execution='concurrent',
                timeout_ms=30_000,
                access=desktop_only,
                description='Check official releases for the latest compatible version of an extension',
            ),
            OpSpec(
                name='extensions.install',
                handler=_handle_install,
                input_schema=ExtensionInstallInput,
                output_schema=ExtensionActionOutput,
                kind='mutation',
                lock='none',
                execution='concurrent',
                timeout_ms=180_000,
                access=desktop_only,
                emits=('extensions',),
                description='Download (or import locally), smoke-verify, and activate an external extension',
            ),
            OpSpec(
                name='extensions.update',
                handler=_handle_update,
                input_schema=ExtensionIdInput,
                output_schema=ExtensionActionOutput,
                kind='mutation',
                lock='none',
                execution='concurrent',
                timeout_ms=180_000,
                access=desktop_only,
                emits=('extensions',),
                description='Upgrade a managed extension to the latest compatible official release',
            ),
            OpSpec(
                name='extensions.rollback',
                handler=_handle_rollback,
                input_schema=ExtensionIdInput,
                output_schema=ExtensionActionOutput,
                kind='mutation',
                lock='none',
                execution='concurrent',
                timeout_ms=60_000,
                access=desktop_only,
                emits=('extensions',),
                description='Roll back a managed extension to the previously retained version',
            ),
            OpSpec(
                name='extensions.uninstall',
                handler=_handle_uninstall,
                input_schema=ExtensionIdInput,
                output_schema=ExtensionActionOutput,
                kind='mutation',
                lock='none',
                execution='concurrent',
                timeout_ms=30_000,
                access=desktop_only,
                emits=('extensions',),
                description='Remove NOVA managed files for an external extension without touching workspaces',
            ),
        ),
        topics=(
            TopicSpec(
                pattern='extensions',
                payload_schema=ExtensionChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
    )
