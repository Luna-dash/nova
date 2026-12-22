"""Shared public service managing NOVA-hosted external extensions.

Provides uniform lifecycle operations for any registered ExtensionSpec:
- Isolated storage under <data_dir>/extensions/<id>/ (current.json + versions/ + staging/)
- Compatible-channel GitHub Releases discovery (with /releases/latest rate-limit fallback)
- Direct official archive download (no mirror prefix) with SHA256SUMS verification
- Offline local archive import (.zip / .tar.gz / .tgz)
- Mandatory isolated smoke verification before atomic activation
- 1-version rollback & safe uninstall (never touches user workspaces)
- Per-extension pre-mutate / post-change lifecycle hooks for host consumers
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import secrets
import stat
from time import monotonic
from typing import Any
from urllib.parse import urlparse

import httpx

from nova.directories import checked_directory, has_extended_or_device_prefix
from nova.extensions.archive import (
    directory_size_bytes,
    parse_sha256sums,
    safe_extract_archive,
    safe_rmtree,
    sha256_file,
)
from nova.extensions.registry import ExtensionRegistry, default_extension_registry
from nova.extensions.spec import (
    ExtensionError,
    ExtensionSpec,
    PlatformTarget,
    ReleaseAsset,
    ReleaseCandidate,
    SemVer,
    current_platform,
    parse_semver,
    sanitize_version_dir,
)

USER_AGENT = 'NOVA-Desktop-Extensions/1.0'
_SYSTEM_DETECT_TTL = 30.0
_DOWNLOAD_CHUNK = 65_536


def extensions_root(args: Any, *, create: bool = True) -> Path | None:
    """Resolve <data_dir>/extensions without migrating or creating directories when create=False."""
    if isinstance(args, (str, Path)):
        base = Path(args)
        target = base if base.name == 'extensions' else base / 'extensions'
    else:
        data_dir = getattr(args, 'data_dir', None)
        if data_dir is not None:
            base = Path(data_dir)
        else:
            home = Path(getattr(args, 'home', '.')).absolute()
            base = home.parent if home.name == 'state' else home
        target = base / 'extensions'
    if not create and not target.exists():
        return None
    return checked_directory(target, create=create)


def _read_pointer(ext_dir: Path) -> dict[str, Any] | None:
    pointer = ext_dir / 'current.json'
    if not pointer.is_file():
        return None
    try:
        info = pointer.lstat()
        if stat.S_ISLNK(info.st_mode):
            return None
        data = json.loads(pointer.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    raw_ver = data.get('version')
    if not isinstance(raw_ver, str) or not raw_ver.strip():
        return None
    try:
        safe_ver = sanitize_version_dir(raw_ver)
    except ExtensionError:
        return None
    ver_dir = ext_dir / 'versions' / safe_ver
    if not ver_dir.is_dir() or ver_dir.is_symlink():
        return None
    return {**data, 'version': safe_ver, '_version_dir': ver_dir}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f'.{path.name}.{secrets.token_hex(6)}.tmp'
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
    try:
        with tmp.open('w', encoding='utf-8') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def resolve_managed_command(
    args_or_root: Any,
    extension_id: str,
    *,
    registry: ExtensionRegistry | None = None,
    platform_target: PlatformTarget | None = None,
) -> tuple[str, ...] | None:
    """Fast synchronous lookup of the active NOVA-managed executable tuple (no network, no SQLite)."""
    root = extensions_root(args_or_root, create=False)
    if root is None:
        return None
    reg = registry or default_extension_registry()
    try:
        spec = reg.get(extension_id)
    except ExtensionError:
        return None
    ext_dir = root / spec.id
    pointer = _read_pointer(ext_dir)
    if pointer is None:
        return None
    target = platform_target or current_platform()
    try:
        return spec.resolve_command(pointer['_version_dir'], target)
    except ExtensionError:
        return None


@dataclass(slots=True)
class _ExtensionHooks:
    before_mutate: list[Callable[[], Awaitable[None] | None]]
    after_change: list[Callable[[str], Awaitable[None] | None]]


class ExtensionManager:
    """Public lifecycle manager for NOVA-hosted external extensions."""

    def __init__(
        self,
        args: Any,
        *,
        registry: ExtensionRegistry | None = None,
        platform_target: PlatformTarget | None = None,
        http_client_factory: Callable[[float], httpx.AsyncClient] | None = None,
    ) -> None:
        self.args = args
        self.registry = registry or default_extension_registry()
        self.platform_target = platform_target or current_platform()
        self._http_client_factory = http_client_factory
        self._busy: dict[str, str] = {}
        self._hooks: dict[str, _ExtensionHooks] = {}
        self._system_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}

    def _root(self, *, create: bool = True) -> Path | None:
        return extensions_root(self.args, create=create)

    def _ext_dir(self, spec: ExtensionSpec, *, create: bool = True) -> Path | None:
        root = self._root(create=create)
        if root is None:
            return None
        path = root / spec.id
        if not create and not path.exists():
            return None
        return checked_directory(path, create=create)

    def _make_http_client(self, timeout: float) -> httpx.AsyncClient:
        if self._http_client_factory is not None:
            return self._http_client_factory(timeout)
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            trust_env=True,
            headers={'User-Agent': USER_AGENT},
        )

    def _validate_remote_url(self, url: str) -> str:
        parsed = urlparse(str(url or '').strip())
        if parsed.scheme == 'https' and parsed.netloc:
            return url
        if self._http_client_factory is not None and parsed.scheme in ('http', 'https') and parsed.netloc:
            return url
        raise ExtensionError('extension/invalid_url', f'拒绝非 HTTPS 官方下载地址：{url}')

    def register_hooks(
        self,
        extension_id: str,
        *,
        before_mutate: Callable[[], Awaitable[None] | None] | None = None,
        after_change: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> Callable[[], None]:
        """Register lifecycle hooks around mutation boundaries (e.g. pause active jobs before upgrade)."""
        spec = self.registry.get(extension_id)
        bucket = self._hooks.setdefault(spec.id, _ExtensionHooks(before_mutate=[], after_change=[]))
        if before_mutate is not None:
            bucket.before_mutate.append(before_mutate)
        if after_change is not None:
            bucket.after_change.append(after_change)

        def _unregister() -> None:
            if before_mutate is not None and before_mutate in bucket.before_mutate:
                bucket.before_mutate.remove(before_mutate)
            if after_change is not None and after_change in bucket.after_change:
                bucket.after_change.remove(after_change)

        return _unregister

    async def _run_before_mutate(self, extension_id: str) -> None:
        bucket = self._hooks.get(extension_id)
        if bucket is None:
            return
        for cb in tuple(bucket.before_mutate):
            res = cb()
            if inspect.isawaitable(res):
                await res

    async def _run_after_change(self, extension_id: str, action: str) -> None:
        bucket = self._hooks.get(extension_id)
        if bucket is None:
            return
        for cb in tuple(bucket.after_change):
            try:
                res = cb(action)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass

    def _acquire_busy(self, extension_id: str, action: str) -> None:
        current = self._busy.get(extension_id)
        if current is not None:
            raise ExtensionError(
                'extension/busy',
                f'扩展 {extension_id} 正在执行操作（{current}），请稍候再试',
                retryable=True,
                details={'extension_id': extension_id, 'action': current},
            )
        self._busy[extension_id] = action

    def _release_busy(self, extension_id: str) -> None:
        self._busy.pop(extension_id, None)

    async def _detect_system_cached(self, spec: ExtensionSpec, *, refresh: bool = False) -> dict[str, Any] | None:
        if spec.detect_system is None:
            return None
        now = monotonic()
        cached = self._system_cache.get(spec.id)
        if not refresh and cached is not None and now < cached[0]:
            return cached[1]
        detected = await asyncio.to_thread(spec.detect_system, self.platform_target)
        self._system_cache[spec.id] = (monotonic() + _SYSTEM_DETECT_TTL, detected)
        return detected

    def _rollback_available(self, ext_dir: Path | None, pointer: dict[str, Any] | None) -> str | None:
        if ext_dir is None or pointer is None:
            return None
        prev = pointer.get('previous_version')
        if not isinstance(prev, str) or not prev.strip() or prev == pointer.get('version'):
            return None
        try:
            safe_prev = sanitize_version_dir(prev)
        except ExtensionError:
            return None
        prev_dir = ext_dir / 'versions' / safe_prev
        if prev_dir.is_dir() and not prev_dir.is_symlink():
            return safe_prev
        return None

    async def status(self, extension_id: str, *, refresh_system: bool = False) -> dict[str, Any]:
        """Return full status view for one registered extension (never touches network)."""
        spec = self.registry.get(extension_id)
        ext_dir = self._ext_dir(spec, create=False)
        pointer = _read_pointer(ext_dir) if ext_dir is not None else None
        managed_valid = False
        managed_command_error: str | None = None
        if pointer is not None:
            try:
                spec.resolve_command(pointer['_version_dir'], self.platform_target)
                managed_valid = True
            except ExtensionError as exc:
                managed_command_error = exc.message

        system_info = await self._detect_system_cached(spec, refresh=refresh_system)
        managed_bytes = await asyncio.to_thread(directory_size_bytes, ext_dir) if ext_dir is not None else 0
        rollback_version = self._rollback_available(ext_dir, pointer) if managed_valid else None

        if managed_valid and pointer is not None:
            source = 'managed'
            installed = True
            version = pointer['version']
            compatible = spec.version_compatible(version)
            protocol_label = str(pointer.get('protocol_label') or spec.protocol_label)
            installed_at = pointer.get('installed_at')
            install_origin = str(pointer.get('source') or 'release')
        elif system_info is not None:
            source = 'system'
            installed = True
            version = system_info.get('version')
            compatible = bool(system_info.get('compatible', False))
            protocol_label = spec.protocol_label
            installed_at = None
            install_origin = 'system'
        else:
            source = 'none'
            installed = False
            version = None
            compatible = False
            protocol_label = spec.protocol_label
            installed_at = None
            install_origin = None

        asset_name = spec.asset_matcher(self.platform_target, 'latest')
        return {
            'id': spec.id,
            'name': spec.name,
            'description': spec.description,
            'homepage_url': spec.homepage_url,
            'runtime_flag': spec.runtime_flag,
            'platform': self.platform_target.slug,
            'platform_supported': asset_name is not None,
            'installed': installed,
            'managed_installed': managed_valid,
            'source': source,
            'install_origin': install_origin,
            'version': version,
            'protocol_label': protocol_label,
            'compatible': compatible,
            'installed_at': installed_at,
            'managed_bytes': managed_bytes,
            'rollback_version': rollback_version,
            'system_version': system_info.get('version') if system_info else None,
            'system_compatible': bool(system_info.get('compatible', False)) if system_info else False,
            'busy': spec.id in self._busy,
            'busy_action': self._busy.get(spec.id),
            'error': managed_command_error,
        }

    async def list_extensions(self, *, refresh_system: bool = False) -> dict[str, Any]:
        """Return status list for every registered extension plus total managed disk usage."""
        items: list[dict[str, Any]] = []
        total_bytes = 0
        for spec in self.registry.all():
            item = await self.status(spec.id, refresh_system=refresh_system)
            items.append(item)
            total_bytes += int(item.get('managed_bytes') or 0)
        return {
            'extensions': items,
            'total_managed_bytes': total_bytes,
            'platform': self.platform_target.slug,
        }

    def _select_release_from_list(
        self,
        spec: ExtensionSpec,
        releases: list[Any],
        *,
        requested_version: str | None = None,
    ) -> tuple[ReleaseCandidate | None, str | None]:
        """Pick the highest compatible release (or exact requested version) with matching platform asset."""
        target_semver = parse_semver(requested_version) if requested_version else None
        if requested_version and target_semver is None:
            raise ExtensionError('extension/invalid_version', f'无效的目标版本号：{requested_version}')
        if target_semver is not None and not spec.version_compatible(str(target_semver)):
            raise ExtensionError(
                'extension/version_incompatible',
                f'指定版本 {target_semver} 不在当前 NOVA 兼容范围内',
            )

        best: tuple[SemVer, ReleaseCandidate] | None = None
        highest_seen: tuple[SemVer, str] | None = None

        for rel in releases:
            if not isinstance(rel, dict):
                continue
            if rel.get('draft') or rel.get('prerelease'):
                continue
            tag = str(rel.get('tag_name') or '').strip()
            ver = parse_semver(tag)
            if ver is None:
                continue
            if highest_seen is None or ver > highest_seen[0]:
                highest_seen = (ver, str(ver))
            if not spec.version_compatible(str(ver)):
                continue
            if target_semver is not None and ver != target_semver:
                continue

            expected_asset = spec.asset_matcher(self.platform_target, tag)
            if not expected_asset:
                continue
            assets = rel.get('assets')
            if not isinstance(assets, list):
                continue
            by_name = {
                str(a.get('name')): a
                for a in assets
                if isinstance(a, dict) and isinstance(a.get('name'), str)
            }
            matched = by_name.get(expected_asset)
            if matched is None:
                continue
            dl_url = str(matched.get('browser_download_url') or '').strip()
            if not dl_url:
                continue
            checksum_url = None
            for cname in spec.checksum_asset_names:
                c_asset = by_name.get(cname)
                if c_asset and isinstance(c_asset.get('browser_download_url'), str):
                    checksum_url = c_asset['browser_download_url'].strip()
                    break

            candidate = ReleaseCandidate(
                version=str(ver),
                tag=tag,
                release_url=str(rel.get('html_url') or f'{spec.homepage_url}/releases/tag/{tag}'),
                asset=ReleaseAsset(
                    name=expected_asset,
                    download_url=dl_url,
                    size=int(matched['size']) if isinstance(matched.get('size'), int) else None,
                    checksum_url=checksum_url,
                ),
                published_at=str(rel.get('published_at')) if rel.get('published_at') else None,
            )
            if best is None or ver > best[0]:
                best = (ver, candidate)

        return (best[1] if best is not None else None), (highest_seen[1] if highest_seen is not None else None)

    async def _discover_release_via_redirect(
        self,
        client: httpx.AsyncClient,
        spec: ExtensionSpec,
        *,
        requested_version: str | None = None,
    ) -> tuple[ReleaseCandidate | None, str | None]:
        """Fallback when GitHub REST API is rate-limited (403/429): resolve tag from /releases/latest."""
        if requested_version:
            parsed = parse_semver(requested_version)
            if parsed is None or not spec.version_compatible(str(parsed)):
                return None, None
            tag = requested_version if requested_version.startswith('v') else f'v{parsed}'
        else:
            latest_url = self._validate_remote_url(f'https://github.com/{spec.github_repo}/releases/latest')
            resp = await client.get(latest_url, follow_redirects=False)
            if 300 <= resp.status_code < 400 and resp.headers.get('location'):
                final_url = str(resp.headers['location'])
            elif resp.status_code < 400:
                final_url = str(resp.url)
            else:
                raise ExtensionError('extension/network_error', f'无法获取最新发行版（HTTP {resp.status_code}）', retryable=True)
            final_path = urlparse(final_url).path
            marker = '/releases/tag/'
            if marker not in final_path:
                return None, None
            tag = final_path.split(marker, 1)[1].strip('/')

        ver = parse_semver(tag)
        if ver is None:
            return None, None
        if not spec.version_compatible(str(ver)):
            return None, str(ver)
        expected_asset = spec.asset_matcher(self.platform_target, tag)
        if not expected_asset:
            return None, str(ver)
        base_dl = f'https://github.com/{spec.github_repo}/releases/download/{tag}'
        checksum_url = f'{base_dl}/{spec.checksum_asset_names[0]}' if spec.checksum_asset_names else None
        return (
            ReleaseCandidate(
                version=str(ver),
                tag=tag,
                release_url=f'https://github.com/{spec.github_repo}/releases/tag/{tag}',
                asset=ReleaseAsset(
                    name=expected_asset,
                    download_url=f'{base_dl}/{expected_asset}',
                    size=None,
                    checksum_url=checksum_url,
                ),
            ),
            str(ver),
        )

    async def _discover_compatible_release(
        self,
        spec: ExtensionSpec,
        *,
        requested_version: str | None = None,
    ) -> tuple[ReleaseCandidate | None, str | None]:
        if spec.asset_matcher(self.platform_target, 'latest') is None:
            raise ExtensionError(
                'extension/platform_unsupported',
                f'当前平台（{self.platform_target.slug}）暂不支持官方预编译扩展包，可尝试本地安装或导入归档。',
            )
        api_url = self._validate_remote_url(
            f'https://api.github.com/repos/{spec.github_repo}/releases?per_page=20'
        )
        try:
            async with self._make_http_client(timeout=20.0) as client:
                resp = await client.get(api_url, headers={'Accept': 'application/vnd.github+json'})
                if resp.status_code in (403, 429):
                    return await self._discover_release_via_redirect(
                        client, spec, requested_version=requested_version
                    )
                if resp.status_code >= 400:
                    raise ExtensionError(
                        'extension/network_error',
                        f'查询上游发行版失败（HTTP {resp.status_code}）',
                        retryable=True,
                    )
                data = resp.json()
                if not isinstance(data, list):
                    raise ExtensionError('extension/network_error', '上游发行版接口返回格式异常', retryable=True)
                return self._select_release_from_list(spec, data, requested_version=requested_version)
        except ExtensionError:
            raise
        except (httpx.HTTPError, ValueError, OSError) as exc:
            raise ExtensionError(
                'extension/network_error',
                f'连接官方发行仓库失败：{exc}',
                retryable=True,
            ) from None

    async def check_update(self, extension_id: str) -> dict[str, Any]:
        """Query official GitHub Releases for the latest compatible version."""
        spec = self.registry.get(extension_id)
        current = await self.status(spec.id)
        candidate, highest_upstream = await self._discover_compatible_release(spec)
        current_ver = parse_semver(current.get('version')) if current.get('managed_installed') else None
        cand_ver = parse_semver(candidate.version) if candidate is not None else None
        update_available = bool(
            candidate is not None
            and (current_ver is None or (cand_ver is not None and cand_ver > current_ver))
        )
        return {
            'id': spec.id,
            'platform': self.platform_target.slug,
            'current_version': current.get('version'),
            'managed_installed': bool(current.get('managed_installed')),
            'latest_compatible_version': candidate.version if candidate else None,
            'latest_upstream_version': highest_upstream,
            'update_available': update_available,
            'asset_available': candidate is not None,
            'asset_name': candidate.asset.name if candidate else None,
            'asset_size': candidate.asset.size if candidate else None,
            'release_url': candidate.release_url if candidate else spec.homepage_url,
            'published_at': candidate.published_at if candidate else None,
        }

    async def _download_release_archive(
        self,
        spec: ExtensionSpec,
        candidate: ReleaseCandidate,
        staging_dir: Path,
    ) -> tuple[Path, str]:
        archive_url = self._validate_remote_url(candidate.asset.download_url)
        archive_path = staging_dir / candidate.asset.name
        expected_sha: str | None = None

        try:
            async with self._make_http_client(timeout=150.0) as client:
                if candidate.asset.checksum_url:
                    cs_url = self._validate_remote_url(candidate.asset.checksum_url)
                    cs_resp = await client.get(cs_url)
                    if cs_resp.status_code == 200:
                        checksums = parse_sha256sums(cs_resp.text)
                        expected_sha = checksums.get(candidate.asset.name)

                digest = hashlib.sha256()
                total = 0
                async with client.stream('GET', archive_url) as resp:
                    if resp.status_code >= 400:
                        raise ExtensionError(
                            'extension/download_failed',
                            f'下载扩展包失败（HTTP {resp.status_code}）',
                            retryable=True,
                        )
                    with archive_path.open('wb') as handle:
                        async for chunk in resp.aiter_bytes(_DOWNLOAD_CHUNK):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > spec.max_download_bytes:
                                raise ExtensionError(
                                    'extension/download_too_large',
                                    f'下载体积超过上限（{spec.max_download_bytes // (1024 * 1024)} MiB）',
                                )
                            digest.update(chunk)
                            handle.write(chunk)
        except ExtensionError:
            raise
        except (httpx.HTTPError, OSError) as exc:
            raise ExtensionError('extension/download_failed', f'下载扩展包中断：{exc}', retryable=True) from None

        actual_sha = digest.hexdigest()
        if expected_sha is not None and actual_sha != expected_sha:
            raise ExtensionError(
                'extension/checksum_mismatch',
                '下载文件 SHA-256 校验不匹配，已中止安装并清理临时文件。',
                details={'expected': expected_sha, 'actual': actual_sha},
            )
        return archive_path, actual_sha

    def _validate_local_archive(self, spec: ExtensionSpec, raw_path: str) -> Path:
        text = str(raw_path or '').strip()
        if not text:
            raise ExtensionError('extension/invalid_archive', '请提供本地压缩包路径')
        if has_extended_or_device_prefix(text):
            raise ExtensionError('extension/invalid_archive', f'不允许的归档路径前缀：{text}')
        path = Path(text).expanduser()
        try:
            info = path.lstat()
        except OSError:
            raise ExtensionError('extension/archive_not_found', f'未找到本地压缩包：{text}') from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ExtensionError('extension/invalid_archive', '本地压缩包必须是常规文件（不接受符号链接或目录）')
        if not any(path.name.lower().endswith(ext) for ext in spec.archive_extensions):
            raise ExtensionError(
                'extension/unsupported_archive',
                f'不支持的归档后缀：{path.name}（仅支持 {", ".join(spec.archive_extensions)}）',
            )
        if info.st_size <= 0 or info.st_size > spec.max_download_bytes:
            raise ExtensionError(
                'extension/archive_too_large',
                f'本地归档大小无效或超过上限（{spec.max_download_bytes // (1024 * 1024)} MiB）',
            )
        return path.resolve(strict=True)

    def _prune_old_versions(
        self,
        versions_dir: Path,
        keep: set[str],
    ) -> None:
        if not versions_dir.is_dir():
            return
        for child in list(versions_dir.iterdir()):
            if child.name in keep:
                continue
            safe_rmtree(child)

    async def install(
        self,
        extension_id: str,
        *,
        version: str | None = None,
        archive_path: str | None = None,
        action_label: str = 'installing',
        _candidate: ReleaseCandidate | None = None,
    ) -> dict[str, Any]:
        """Download (or import locally), smoke-verify, and atomically activate an extension."""
        spec = self.registry.get(extension_id)
        self._acquire_busy(spec.id, action_label)
        staging_run: Path | None = None
        try:
            ext_dir = self._ext_dir(spec, create=True)
            assert ext_dir is not None
            versions_dir = checked_directory(ext_dir / 'versions', create=True)
            staging_root = checked_directory(ext_dir / 'staging', create=True)
            staging_run = checked_directory(staging_root / f'run-{secrets.token_hex(6)}', create=True)
            extracted_dir = staging_run / 'extracted'

            candidate: ReleaseCandidate | None = None
            if archive_path is not None and str(archive_path).strip():
                local_archive = self._validate_local_archive(spec, archive_path)
                archive_sha = await asyncio.to_thread(sha256_file, local_archive)
                extract_bytes, extract_files = await asyncio.to_thread(
                    safe_extract_archive,
                    local_archive,
                    extracted_dir,
                    strip_top_dir=spec.strip_top_dir,
                    max_bytes=spec.max_extract_bytes,
                    max_files=spec.max_extract_files,
                )
                install_source = 'archive'
                release_url = spec.homepage_url
            else:
                if _candidate is not None:
                    candidate = _candidate
                else:
                    candidate, _ = await self._discover_compatible_release(spec, requested_version=version)
                if candidate is None:
                    raise ExtensionError(
                        'extension/no_compatible_release',
                        f'未在官方仓库找到与当前 NOVA 和平台（{self.platform_target.slug}）兼容的发行版。',
                    )
                dl_path, archive_sha = await self._download_release_archive(spec, candidate, staging_run)
                extract_bytes, extract_files = await asyncio.to_thread(
                    safe_extract_archive,
                    dl_path,
                    extracted_dir,
                    strip_top_dir=spec.strip_top_dir,
                    max_bytes=spec.max_extract_bytes,
                    max_files=spec.max_extract_files,
                )
                install_source = 'release'
                release_url = candidate.release_url

            # 1. Verify layout & execute isolated smoke verification BEFORE touching live state.
            spec.resolve_command(extracted_dir, self.platform_target)
            verification = await spec.verify_install(extracted_dir, self.platform_target)
            final_version = sanitize_version_dir(verification.version or (candidate.version if candidate else ''))
            if not spec.version_compatible(final_version):
                raise ExtensionError(
                    'extension/version_incompatible',
                    f'扩展版本 {final_version} 不在当前 NOVA 兼容范围内，已拒绝激活。',
                )

            # 2. Pause active consumers (critical on Windows to release executable locks).
            await self._run_before_mutate(spec.id)

            old_pointer = _read_pointer(ext_dir)
            old_version = old_pointer['version'] if old_pointer is not None else None
            if old_version and old_version != final_version:
                previous_version = old_version
            else:
                prev_raw = old_pointer.get('previous_version') if old_pointer else None
                previous_version = prev_raw if (isinstance(prev_raw, str) and prev_raw != final_version) else None

            target_dir = versions_dir / final_version
            backup_dir: Path | None = None
            if target_dir.exists():
                backup_dir = versions_dir / f'.old-{final_version}-{secrets.token_hex(4)}'
                os.replace(target_dir, backup_dir)
            placed = False
            try:
                os.replace(extracted_dir, target_dir)
                placed = True
                pointer_payload = {
                    'extension_id': spec.id,
                    'version': final_version,
                    'tag': candidate.tag if candidate else f'v{final_version}',
                    'protocol_label': verification.protocol_label or spec.protocol_label,
                    'metadata': dict(verification.metadata),
                    'sha256': archive_sha,
                    'bytes': extract_bytes,
                    'files': extract_files,
                    'installed_at': datetime.now(timezone.utc).isoformat(),
                    'source': install_source,
                    'release_url': release_url,
                    'platform': self.platform_target.slug,
                    'previous_version': previous_version,
                }
                _atomic_write_json(ext_dir / 'current.json', pointer_payload)
            except BaseException:
                # Until current.json commits, return the new files to staging for cleanup.
                if placed:
                    os.replace(target_dir, extracted_dir)
                if backup_dir is not None:
                    os.replace(backup_dir, target_dir)
                raise
            if backup_dir is not None:
                safe_rmtree(backup_dir)

            keep_dirs = {final_version}
            if spec.keep_rollback_versions > 0 and previous_version:
                keep_dirs.add(previous_version)
            await asyncio.to_thread(self._prune_old_versions, versions_dir, keep_dirs)
            if staging_run is not None and staging_run.exists():
                await asyncio.to_thread(safe_rmtree, staging_run)
                staging_run = None
            self._system_cache.pop(spec.id, None)
            await self._run_after_change(spec.id, action_label)
            self._release_busy(spec.id)
            return {
                'extension': await self.status(spec.id),
                'action': action_label,
                'changed': True,
            }
        finally:
            if staging_run is not None and staging_run.exists():
                safe_rmtree(staging_run)
            self._release_busy(spec.id)

    async def update(self, extension_id: str) -> dict[str, Any]:
        """Upgrade a managed extension to the latest compatible official release."""
        spec = self.registry.get(extension_id)
        current = await self.status(spec.id)
        candidate, _ = await self._discover_compatible_release(spec)
        if candidate is None:
            raise ExtensionError(
                'extension/no_compatible_release',
                f'未找到适用于 {self.platform_target.slug} 的兼容新版本。',
            )
        current_ver = parse_semver(current.get('version')) if current.get('managed_installed') else None
        cand_ver = parse_semver(candidate.version)
        if current_ver is not None and cand_ver is not None and cand_ver <= current_ver:
            return {
                'extension': current,
                'action': 'up_to_date',
                'changed': False,
            }
        return await self.install(
            spec.id,
            action_label='updating',
            _candidate=candidate,
        )

    async def rollback(self, extension_id: str) -> dict[str, Any]:
        """Roll back a managed extension to the previously active retained version."""
        spec = self.registry.get(extension_id)
        self._acquire_busy(spec.id, 'rolling_back')
        try:
            ext_dir = self._ext_dir(spec, create=False)
            pointer = _read_pointer(ext_dir) if ext_dir is not None else None
            prev_ver = self._rollback_available(ext_dir, pointer)
            if ext_dir is None or pointer is None or prev_ver is None:
                raise ExtensionError('extension/no_rollback', '没有可回滚的上一版本')
            prev_dir = ext_dir / 'versions' / prev_ver
            spec.resolve_command(prev_dir, self.platform_target)
            verification = await spec.verify_install(prev_dir, self.platform_target)
            await self._run_before_mutate(spec.id)

            old_current = pointer['version']
            next_pointer = {
                'extension_id': spec.id,
                'version': prev_ver,
                'tag': f'v{prev_ver}',
                'protocol_label': verification.protocol_label or spec.protocol_label,
                'metadata': dict(verification.metadata),
                'sha256': '',
                'bytes': await asyncio.to_thread(directory_size_bytes, prev_dir),
                'files': 0,
                'installed_at': datetime.now(timezone.utc).isoformat(),
                'source': 'rollback',
                'release_url': spec.homepage_url,
                'platform': self.platform_target.slug,
                'previous_version': old_current if (ext_dir / 'versions' / old_current).is_dir() else None,
            }
            _atomic_write_json(ext_dir / 'current.json', next_pointer)
            self._system_cache.pop(spec.id, None)
            await self._run_after_change(spec.id, 'rollback')
            self._release_busy(spec.id)
            return {
                'extension': await self.status(spec.id),
                'action': 'rollback',
                'changed': True,
            }
        finally:
            self._release_busy(spec.id)

    async def uninstall(self, extension_id: str) -> dict[str, Any]:
        """Remove ONLY NOVA's managed copy (<data_dir>/extensions/<id>/); never touch user workspaces."""
        spec = self.registry.get(extension_id)
        self._acquire_busy(spec.id, 'uninstalling')
        try:
            await self._run_before_mutate(spec.id)
            ext_dir = self._ext_dir(spec, create=False)
            removed = False
            if ext_dir is not None and ext_dir.exists():
                ok = await asyncio.to_thread(safe_rmtree, ext_dir)
                if not ok and ext_dir.exists():
                    raise ExtensionError(
                        'extension/uninstall_locked',
                        f'无法完全删除托管目录（可能有进程占用文件），请关闭占用程序后重试：{ext_dir}',
                        retryable=True,
                    )
                removed = True
            self._system_cache.pop(spec.id, None)
            await self._run_after_change(spec.id, 'uninstall')
            self._release_busy(spec.id)
            return {
                'extension': await self.status(spec.id, refresh_system=True),
                'action': 'uninstall',
                'changed': removed,
            }
        finally:
            self._release_busy(spec.id)
