"""Shared NOVA public service for managed optional external extensions."""
from __future__ import annotations

from nova.extensions.archive import (
    directory_size_bytes,
    parse_sha256sums,
    safe_extract_archive,
    sha256_file,
)
from nova.extensions.codegraph import (
    CODEGRAPH_EXTENSION_ID,
    codegraph_extension_spec,
    resolve_codegraph_command,
    verify_codegraph_command,
)
from nova.extensions.manager import (
    ExtensionManager,
    extensions_root,
    resolve_managed_command,
)
from nova.extensions.registry import ExtensionRegistry, default_extension_registry
from nova.extensions.spec import (
    ExtensionError,
    ExtensionSpec,
    PlatformTarget,
    ReleaseAsset,
    ReleaseCandidate,
    SemVer,
    VerificationResult,
    current_platform,
    parse_semver,
    sanitize_version_dir,
)

__all__ = [
    'CODEGRAPH_EXTENSION_ID',
    'ExtensionError',
    'ExtensionManager',
    'ExtensionRegistry',
    'ExtensionSpec',
    'PlatformTarget',
    'ReleaseAsset',
    'ReleaseCandidate',
    'SemVer',
    'VerificationResult',
    'codegraph_extension_spec',
    'current_platform',
    'default_extension_registry',
    'directory_size_bytes',
    'extensions_root',
    'parse_semver',
    'parse_sha256sums',
    'resolve_codegraph_command',
    'resolve_managed_command',
    'safe_extract_archive',
    'sanitize_version_dir',
    'sha256_file',
    'verify_codegraph_command',
]
