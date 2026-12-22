"""Declarative specifications and structured errors for NOVA managed external extensions."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
import platform
import re
import sys
from typing import Any

EXTENSION_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,47}$')
SAFE_VERSION_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$')
_SEMVER_RE = re.compile(r'(?:^|\bv?)(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?\b')


class ExtensionError(Exception):
    """Structured error raised by the external extension public service."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code or 'extension/error')
        self.message = str(message or '扩展操作失败')
        self.retryable = bool(retryable)
        self.details = dict(details) if details else None


@dataclass(frozen=True, order=True, slots=True)
class SemVer:
    major: int
    minor: int
    patch: int

    def as_tuple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def __str__(self) -> str:
        return f'{self.major}.{self.minor}.{self.patch}'


def parse_semver(raw: str | None) -> SemVer | None:
    """Extract major.minor.patch from version output or release tag (e.g. 'v1.6.7')."""
    if not raw:
        return None
    match = _SEMVER_RE.search(str(raw).strip())
    if not match:
        return None
    return SemVer(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def sanitize_version_dir(raw: str) -> str:
    """Validate a version identifier for safe use as a single subdirectory name."""
    cleaned = str(raw or '').strip()
    if cleaned.startswith('v') and len(cleaned) > 1 and cleaned[1].isdigit():
        cleaned = cleaned[1:]
    if not SAFE_VERSION_RE.match(cleaned) or cleaned in ('.', '..') or '/' in cleaned or '\\' in cleaned:
        raise ExtensionError('extension/invalid_version', f'无效的扩展版本号：{raw!r}')
    return cleaned


@dataclass(frozen=True, slots=True)
class PlatformTarget:
    os_name: str  # 'win32' | 'darwin' | 'linux' | raw lowercase
    arch: str     # 'x64' | 'arm64' | raw lowercase

    @property
    def slug(self) -> str:
        return f'{self.os_name}-{self.arch}'


def current_platform() -> PlatformTarget:
    """Normalize the current host OS and CPU architecture to standard release target names."""
    if sys.platform.startswith('win'):
        os_name = 'win32'
    elif sys.platform == 'darwin':
        os_name = 'darwin'
    elif sys.platform.startswith('linux'):
        os_name = 'linux'
    else:
        os_name = sys.platform.lower()

    machine = platform.machine().strip().lower()
    arch_map = {
        'amd64': 'x64',
        'x86_64': 'x64',
        'x64': 'x64',
        'arm64': 'arm64',
        'aarch64': 'arm64',
    }
    arch = arch_map.get(machine, machine or 'unknown')
    return PlatformTarget(os_name=os_name, arch=arch)


@dataclass(frozen=True, slots=True)
class ReleaseAsset:
    name: str
    download_url: str
    size: int | None = None
    checksum_url: str | None = None


@dataclass(frozen=True, slots=True)
class ReleaseCandidate:
    version: str
    tag: str
    release_url: str
    asset: ReleaseAsset
    published_at: str | None = None


@dataclass(frozen=True, slots=True)
class VerificationResult:
    version: str
    protocol_label: str = ''
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExtensionSpec:
    """Static declarative specification for a NOVA-managed external tool/extension."""

    id: str
    name: str
    description: str
    homepage_url: str
    github_repo: str
    asset_matcher: Callable[[PlatformTarget, str], str | None]
    resolve_command: Callable[[Path, PlatformTarget], tuple[str, ...]]
    verify_install: Callable[[Path, PlatformTarget], Awaitable[VerificationResult]]
    detect_system: Callable[[PlatformTarget], dict[str, Any] | None] | None = None
    runtime_flag: str | None = None
    protocol_label: str = ''
    min_version: tuple[int, int, int] = (0, 0, 0)
    max_major: int | None = None
    max_download_bytes: int = 150 * 1024 * 1024
    max_extract_bytes: int = 300 * 1024 * 1024
    max_extract_files: int = 10_000
    keep_rollback_versions: int = 1
    strip_top_dir: bool = True
    checksum_asset_names: tuple[str, ...] = ('SHA256SUMS', 'SHA256SUMS.txt', 'checksums.txt')
    archive_extensions: tuple[str, ...] = ('.zip', '.tar.gz', '.tgz')

    def __post_init__(self) -> None:
        if not EXTENSION_ID_RE.match(self.id):
            raise ValueError(f'Invalid extension id: {self.id!r}')
        if self.keep_rollback_versions < 0:
            raise ValueError('keep_rollback_versions must be >= 0')

    def version_compatible(self, raw: str | None) -> bool:
        parsed = parse_semver(raw)
        if parsed is None:
            return False
        if parsed.as_tuple() < self.min_version:
            return False
        if self.max_major is not None and parsed.major > self.max_major:
            return False
        return True
