"""Hash-verified reconciliation of host-observed workspace files across non-file tools and restarts."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import stat

from nova.core.types import ToolResult

INVALIDATED_HASH = 'invalidated'
MAX_VERIFY_BYTES = 32 * 1024 * 1024
MAX_TRACKED_FILES = 512
_HEX_CHARS = frozenset('0123456789abcdef')
OBSERVATION_NOTICE = (
    'Previously read files changed on disk; re-read with file_read before editing '
    'or relying on prior line numbers.'
)


def is_valid_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in _HEX_CHARS for ch in value)
    )


def file_sha256(path: Path, *, max_bytes: int = MAX_VERIFY_BYTES) -> str | None:
    """Return lowercase hex sha256 of a regular file within size cap, or None if missing/oversized."""
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        digest = sha256()
        with path.open('rb') as stream:
            while chunk := stream.read(65536):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _display_path(path_str: str, ws_resolved: Path | None) -> str:
    p = Path(path_str)
    if ws_resolved is not None:
        for candidate in (p,):
            try:
                resolved = candidate.resolve()
                if resolved.is_relative_to(ws_resolved):
                    return resolved.relative_to(ws_resolved).as_posix()
            except OSError:
                pass
        try:
            if p.is_relative_to(ws_resolved):
                return p.relative_to(ws_resolved).as_posix()
        except ValueError:
            pass
    return p.as_posix()


def reconcile_observed_files(
    observed: dict[str, str] | None,
    workspace: Path | None = None,
) -> list[str]:
    """Verify recorded sha256 entries against disk; mark mutated/deleted paths 'invalidated'."""
    if not isinstance(observed, dict) or not observed:
        return []
    ws_resolved = None
    if workspace is not None:
        try:
            ws_resolved = Path(workspace).resolve()
        except OSError:
            ws_resolved = None

    # Bound dictionary growth on very long sessions by dropping oldest keys beyond cap.
    if len(observed) > MAX_TRACKED_FILES:
        excess = len(observed) - MAX_TRACKED_FILES
        for old_key in list(observed.keys())[:excess]:
            observed.pop(old_key, None)

    invalidated: set[str] = set()
    for path_str, recorded in list(observed.items()):
        if not is_valid_sha256(recorded):
            continue
        actual = file_sha256(Path(path_str))
        if actual != recorded:
            observed[path_str] = INVALIDATED_HASH
            invalidated.add(_display_path(path_str, ws_resolved))
    return sorted(invalidated)


def attach_invalidated_observations(result: ToolResult, invalidated: list[str]) -> ToolResult:
    """Attach sorted invalidated_observations to a mutating/succeeded ToolResult dict payload."""
    if not invalidated:
        return result
    if not (result.success or result.effect != 'none'):
        return result
    if not isinstance(result.content, dict):
        return result
    existing = result.content.get('invalidated_observations')
    merged_set = {p for p in invalidated if isinstance(p, str) and p}
    if isinstance(existing, list):
        merged_set.update(p for p in existing if isinstance(p, str) and p)
    if not merged_set:
        return result
    updated = dict(result.content)
    updated['invalidated_observations'] = sorted(merged_set)
    updated.setdefault('observation_notice', OBSERVATION_NOTICE)
    return replace(result, content=updated)
