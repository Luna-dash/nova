"""Crash-safe atomic file publication primitives (stdlib-only, zero domain dependencies)."""
from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import tempfile


def fsync_parent(path: Path) -> None:
    """Best-effort directory entry flush on POSIX filesystems."""
    if os.name == 'nt':
        return
    try:
        descriptor = os.open(path.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def atomic_write_bytes(
    path: Path | str,
    data: bytes,
    *,
    prefix: str | None = None,
    suffix: str = '.tmp',
    mode: int | None = None,
    replace_fn: Callable[[str | Path, str | Path], None] | None = None,
) -> Path:
    """Write bytes to a sibling temp file, fsync, and atomically publish into place."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = f'.{target.name}.' if prefix is None else prefix
    swap = os.replace if replace_fn is None else replace_fn
    fd, tmp_name = tempfile.mkstemp(prefix=tmp_prefix, suffix=suffix, dir=str(target.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        swap(tmp_name, target)
        tmp_name = None
        fsync_parent(target)
        return target
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def atomic_text(path: Path | str, text: str, *, prefix: str | None = None) -> Path:
    """Atomically write UTF-8 text without platform newline translation."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = f'.{target.name}.' if prefix is None else prefix
    fd, tmp_name = tempfile.mkstemp(prefix=tmp_prefix, suffix='.tmp', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
        fsync_parent(target)
        return target
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
