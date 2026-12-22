"""Native bounded file edits, adapted from GA's exact replacement/write tools.

Trusted local filesystem only: path checks are not a hostile-race sandbox.
No GA handler, result adapter, prompt injection or inline file-reference expansion.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import difflib
import errno
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import uuid
import weakref

from nova.tools.trust import bind_tools
from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.workspace import Workspace, ReadError, MAX_FILE, error_payload


class _PathLock:
    __slots__ = ('lock', '__weakref__')

    def __init__(self) -> None:
        self.lock = threading.Lock()


_LOCK_TABLE_GUARD = threading.Lock()
_PROCESS_PATH_LOCKS: weakref.WeakValueDictionary[str, _PathLock] = weakref.WeakValueDictionary()

if os.name == 'nt':
    import msvcrt

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ('Internal', ctypes.c_void_p),
            ('InternalHigh', ctypes.c_void_p),
            ('Offset', ctypes.c_uint32),
            ('OffsetHigh', ctypes.c_uint32),
            ('hEvent', ctypes.c_void_p),
        ]

    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel32.LockFileEx.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.LockFileEx.restype = ctypes.c_bool
    _kernel32.UnlockFileEx.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.UnlockFileEx.restype = ctypes.c_bool
    _kernel32.ReplaceFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
        ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
    ]
    _kernel32.ReplaceFileW.restype = ctypes.c_bool
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _REPLACEFILE_IGNORE_MERGE_ERRORS = 0x00000002
    _REPLACEFILE_IGNORE_ACL_ERRORS = 0x00000004
    _ERROR_LOCK_VIOLATION = 33
    _ERROR_INVALID_FUNCTION = 1
    _ERROR_NOT_SUPPORTED = 50
    _ERROR_INVALID_PARAMETER = 87
    _ERROR_UNABLE_TO_MOVE_REPLACEMENT_2 = 1177
else:
    import fcntl

    _libc = None
    _renameat2 = None
    _renamex_np = None
    _AT_FDCWD = -100
    _RENAME_EXCHANGE = 2
    _RENAME_SWAP = 0x00000002
    try:
        if sys.platform.startswith('linux'):
            _libc = ctypes.CDLL('libc.so.6', use_errno=True)
            _renameat2 = getattr(_libc, 'renameat2', None)
            if _renameat2 is not None:
                _renameat2.argtypes = [
                    ctypes.c_int, ctypes.c_char_p,
                    ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
                ]
                _renameat2.restype = ctypes.c_int
        elif sys.platform == 'darwin':
            _libc = ctypes.CDLL('libSystem.B.dylib', use_errno=True)
            _renamex_np = getattr(_libc, 'renamex_np', None)
            if _renamex_np is not None:
                _renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
                _renamex_np.restype = ctypes.c_int
    except OSError:
        _libc = None
        _renameat2 = None
        _renamex_np = None


class _UncertainPublishError(OSError):
    """Raised when an OS replace call fails after potentially moving/modifying the target."""

    def __init__(self, exc: OSError, backup_path: Path | None = None) -> None:
        super().__init__(exc.errno, str(exc))
        self.cause = exc
        self.backup_path = backup_path


def _get_process_lock(key: str) -> _PathLock:
    with _LOCK_TABLE_GUARD:
        entry = _PROCESS_PATH_LOCKS.get(key)
        if entry is None:
            entry = _PathLock()
            _PROCESS_PATH_LOCKS[key] = entry
        return entry


def _lock_file_for_key(key: str) -> Path:
    lock_dir = Path(tempfile.gettempdir()) / 'nova-file-locks'
    lock_dir.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(key.encode('utf-8')).hexdigest()[:32] + '.lock'
    return lock_dir / name


@contextmanager
def _target_commit_lock(path: Path, ws: Workspace):
    """Serialize commits to the same canonical target across threads and NOVA processes.

    Lock files live in the system temp directory so user workspaces are never polluted.
    Wait loops poll with `ws.check()` so cancellation and time limits remain responsive.
    """
    key = os.path.normcase(str(path))
    entry = _get_process_lock(key)
    delay = 0.002
    while not entry.lock.acquire(timeout=delay):
        ws.check()
        delay = min(0.02, delay * 1.5)
    lock_fd = None
    os_locked = False
    overlapped = None
    handle = None
    try:
        lock_path = _lock_file_for_key(key)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0)
        lock_fd = os.open(lock_path, flags, 0o600)
        delay = 0.002
        if os.name == 'nt':
            handle = msvcrt.get_osfhandle(lock_fd)
            overlapped = _OVERLAPPED()
            while True:
                ws.check()
                ok = _kernel32.LockFileEx(
                    ctypes.c_void_p(handle),
                    _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY,
                    0, 1, 0, ctypes.byref(overlapped),
                )
                if ok:
                    os_locked = True
                    break
                err = ctypes.get_last_error()
                if err != _ERROR_LOCK_VIOLATION:
                    raise ctypes.WinError(err)
                time.sleep(delay)
                delay = min(0.02, delay * 1.5)
        else:
            while True:
                ws.check()
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    os_locked = True
                    break
                except BlockingIOError:
                    time.sleep(delay)
                    delay = min(0.02, delay * 1.5)
                except OSError as exc:
                    if exc.errno in (errno.EACCES, errno.EAGAIN):
                        time.sleep(delay)
                        delay = min(0.02, delay * 1.5)
                    else:
                        raise
        yield
    finally:
        if lock_fd is not None:
            if os_locked:
                try:
                    if os.name == 'nt':
                        _kernel32.UnlockFileEx(
                            ctypes.c_void_p(handle), 0, 1, 0, ctypes.byref(overlapped),
                        )
                    else:
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(lock_fd)
            except OSError:
                pass
        entry.lock.release()


@dataclass(frozen=True)
class _PublishResult:
    """Explicit outcome of replacing an existing file at the OS/FS boundary."""

    status: str  # 'captured' | 'unsafe_replaced' | 'unsupported'
    displaced: Path | None = None


class _CapturedFiles:
    """Ownership scope for files displaced from the target path.

    Invariant: a displaced file is preserved by default and may ONLY be unlinked
    via `discard_verified()` after byte-for-byte inspection proves it disposable.
    """

    def __init__(self, target: Path) -> None:
        self._target = target
        self._retained: list[Path] = []

    def track(self, path: Path | None) -> None:
        if path is not None and path not in self._retained:
            self._retained.append(path)

    def release_for_publish(self, path: Path) -> None:
        if path in self._retained:
            self._retained.remove(path)

    def discard_verified(self, path: Path) -> None:
        if path in self._retained:
            self._retained.remove(path)
        try:
            path.unlink()
        except OSError:
            pass

    def promote_all(self) -> list[Path]:
        promoted: list[Path] = []
        for path in list(self._retained):
            self._retained.remove(path)
            if not path.exists():
                continue
            promoted.append(_preserve_conflict_file(path, self._target))
        return promoted


def _publish_replace(src: Path, dst: Path, *, allow_unsafe_replace: bool = False) -> _PublishResult:
    """Atomically replace `dst` with `src`, capturing the displaced file when OS/FS supports it.

    - Windows NTFS: `ReplaceFileW` moves the displaced `dst` to a sibling backup path.
    - Linux native FS: `renameat2(..., RENAME_EXCHANGE)` swaps `src` and `dst` atomically.
    - macOS native FS: `renamex_np(..., RENAME_SWAP)` swaps `src` and `dst` atomically.
    - Unsupported filesystems (e.g. WSL DrvFs/9p returning EINVAL): fail-closed by default
      (`status='unsupported'`, target untouched). Falls back to `os.replace` ONLY when
      the host explicitly passes `allow_unsafe_replace=True`.
    """
    if os.name == 'nt':
        backup = dst.parent / f'.nova-prev-{uuid.uuid4().hex[:10]}.tmp'
        ok = _kernel32.ReplaceFileW(
            str(dst),
            str(src),
            str(backup),
            _REPLACEFILE_IGNORE_MERGE_ERRORS | _REPLACEFILE_IGNORE_ACL_ERRORS,
            None,
            None,
        )
        if ok:
            return _PublishResult('captured', backup)
        err = ctypes.get_last_error()
        if err in (_ERROR_INVALID_FUNCTION, _ERROR_NOT_SUPPORTED, _ERROR_INVALID_PARAMETER):
            try:
                if backup.exists():
                    backup.unlink()
            except OSError:
                pass
            if not allow_unsafe_replace:
                return _PublishResult('unsupported')
            os.replace(src, dst)
            return _PublishResult('unsafe_replaced')
        exc = ctypes.WinError(err)
        if err == _ERROR_UNABLE_TO_MOVE_REPLACEMENT_2:
            raise _UncertainPublishError(exc, backup if backup.exists() else None) from exc
        try:
            if backup.exists():
                backup.unlink()
        except OSError:
            pass
        raise exc

    if _renameat2 is not None:
        rc = _renameat2(
            _AT_FDCWD, os.fsencode(src),
            _AT_FDCWD, os.fsencode(dst),
            _RENAME_EXCHANGE,
        )
        if rc == 0:
            return _PublishResult('captured', src)
        err = ctypes.get_errno()
        unsupported = {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP}
        if hasattr(errno, 'ENOTSUP'):
            unsupported.add(errno.ENOTSUP)
        if err in unsupported:
            if not allow_unsafe_replace:
                return _PublishResult('unsupported')
            os.replace(src, dst)
            return _PublishResult('unsafe_replaced')
        raise OSError(err, os.strerror(err), str(dst))

    if _renamex_np is not None:
        rc = _renamex_np(os.fsencode(src), os.fsencode(dst), _RENAME_SWAP)
        if rc == 0:
            return _PublishResult('captured', src)
        err = ctypes.get_errno()
        unsupported = {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP}
        if hasattr(errno, 'ENOTSUP'):
            unsupported.add(errno.ENOTSUP)
        if err in unsupported:
            if not allow_unsafe_replace:
                return _PublishResult('unsupported')
            os.replace(src, dst)
            return _PublishResult('unsafe_replaced')
        raise OSError(err, os.strerror(err), str(dst))

    if not allow_unsafe_replace:
        return _PublishResult('unsupported')
    os.replace(src, dst)
    return _PublishResult('unsafe_replaced')


def _preserve_conflict_file(source: Path, target: Path) -> Path:
    """Move a displaced external version to a visible conflict backup file if possible."""
    dest = target.parent / f'{target.name}.nova-conflict-{uuid.uuid4().hex[:8]}.bak'
    try:
        os.replace(source, dest)
        return dest
    except OSError:
        return source


def digest(data):
    return hashlib.sha256(data).hexdigest()


def preview_diff(before, after, path):
    """Bound diff display to 16KB while computing real hunk context even on large files."""
    marker = '\n[diff truncated; full content is bound by sha256]\n'
    if len(before) + len(after) > 2 * MAX_FILE:
        return '[diff omitted: preview input exceeds size limit]' + marker
    before_lines = before.decode('utf-8', errors='replace').splitlines(keepends=True)
    after_lines = after.decode('utf-8', errors='replace').splitlines(keepends=True)
    chunks = []
    used = 0
    truncated = False
    budget = 16000 - len(marker)
    for line in difflib.unified_diff(
        before_lines, after_lines,
        fromfile='before/' + path, tofile='after/' + path, n=3,
    ):
        if used + len(line) > budget:
            chunks.append(line[:max(0, budget - used)])
            truncated = True
            break
        chunks.append(line)
        used += len(line)
    diff = ''.join(chunks)
    return diff + marker if truncated else diff


def _near_matches(text: str, old: str, *, limit: int = 2, max_seconds: float = 0.2) -> list[dict]:
    """Find up to `limit` close line-window candidates when an exact patch fails (time-bounded)."""
    if not old or not text:
        return []
    file_lines = text.splitlines()
    old_lines = old.splitlines()
    if not file_lines or not old_lines or len(file_lines) > 2000:
        return []
    win = len(old_lines)
    target_norm = '\n'.join(line.strip() for line in old_lines)
    if not target_norm:
        return []
    deadline = time.monotonic() + max_seconds
    candidates: list[tuple[float, int, int, str]] = []
    max_start = max(1, len(file_lines) - win + 1)
    matcher = difflib.SequenceMatcher(None, target_norm, '')
    for start in range(max_start):
        if (start & 15) == 0 and time.monotonic() > deadline:
            break
        chunk = file_lines[start:start + win]
        chunk_norm = '\n'.join(line.strip() for line in chunk)
        matcher.set_seq2(chunk_norm)
        if matcher.real_quick_ratio() < 0.55 or matcher.quick_ratio() < 0.55:
            continue
        ratio = matcher.ratio()
        if ratio >= 0.55:
            excerpt = '\n'.join(f'{start + idx + 1}: {ln}' for idx, ln in enumerate(chunk))
            if len(excerpt) > 600:
                excerpt = excerpt[:597] + '...'
            candidates.append((ratio, start + 1, start + len(chunk), excerpt))
    candidates.sort(key=lambda item: item[0], reverse=True)
    picked: list[dict] = []
    for ratio, s_line, e_line, excerpt in candidates:
        if any(not (e_line < p['start_line'] or s_line > p['end_line']) for p in picked):
            continue
        picked.append({
            'start_line': s_line,
            'end_line': e_line,
            'similarity': round(ratio, 3),
            'excerpt': excerpt,
        })
        if len(picked) >= limit:
            break
    return picked


def _count_matches(text: str, needle: str) -> int:
    if not needle:
        return 0
    matches = text.count(needle)
    if matches == 1:
        # str.count skips overlapping candidates; stop at the second one.
        first = text.find(needle)
        if text.find(needle, first + 1) >= 0:
            return 2
    return matches


@dataclass(frozen=True)
class _PreparedEdit:
    path: Path
    exists: bool
    create_parents: bool
    original: bytes
    data: bytes
    newline_adapted: str | None
    replacements_count: int | None


def _prepare_edit(
    ws: Workspace,
    args: dict,
    ctx,
    *,
    patch: bool,
    _defer_near_matches=None,
) -> _PreparedEdit | ToolResult:
    """Validate path/version and compute candidate bytes without mutating the filesystem."""
    path = ws.target(args['path'], allow_missing=True, write=True)
    create_parents = bool(args.get('create_parents', False)) and not patch
    if not path.parent.is_dir():
        if not create_parents or path.parent.exists():
            raise ReadError('parent_not_found')
    exists = path.exists()
    original = b''
    if exists:
        ws.text_file(ws.target(args['path'], write=True))
        if path.stat().st_nlink != 1:
            raise ReadError('hardlink_denied')
        original = path.read_bytes()
        if digest(original) != ws.last_sha256:
            raise ReadError('file_changed')
    observed = getattr(ctx, 'observed_file_hashes', None)
    mode = args.get('mode', 'create')
    if patch or mode != 'create':
        if not exists:
            raise ReadError('file_not_found')
        actual_hash = digest(original)
        expected_hash = args.get('expected_hash')
        if expected_hash is None:
            expected_hash = observed.get(str(path)) if observed is not None else None
            if expected_hash is None:
                raise ReadError(
                    'file_not_read',
                    hint='Read the file with file_read first (or pass expected_hash) before modifying an existing file.',
                )
        if expected_hash != actual_hash:
            raise ReadError(
                'hash_conflict',
                current_sha256=actual_hash,
                current_bytes=len(original),
                hint='File has changed since last read. Re-read with file_read and merge your edit against the current content.',
            )
    elif exists:
        raise ReadError('already_exists')

    newline_adapted = None
    replacements_count = None
    if patch:
        edits = args.get('edits')
        replace_all = bool(args.get('replace_all', False))
        if edits is None:
            edits = [{'old_content': args['old_content'], 'new_content': args['new_content']}]
        text = original.decode('utf-8-sig')
        crlf_count = text.count('\r\n')
        lf_only_count = text.count('\n') - crlf_count
        cr_only_count = text.count('\r') - crlf_count
        is_pure_crlf = crlf_count > 0 and lf_only_count == 0 and cr_only_count == 0
        working = text
        for edit_idx, item in enumerate(edits):
            old = item['old_content']
            new = item['new_content']
            # Unique mode detects overlapping candidates as ambiguous; replace_all counts actual non-overlapping replacements.
            matches = (working.count(old) if replace_all else _count_matches(working, old)) if old else 0
            # Pure CRLF files: transparently adapt LF-only patch text when unambiguous,
            # preserving the file's original CRLF line endings. Mixed-newline files stay strict.
            if matches == 0 and old and is_pure_crlf and '\n' in old and '\r' not in old:
                adapted_old = old.replace('\n', '\r\n')
                adapted_matches = working.count(adapted_old) if replace_all else _count_matches(working, adapted_old)
                if (replace_all and adapted_matches >= 1) or (not replace_all and adapted_matches == 1):
                    old = adapted_old
                    new = new.replace('\n', '\r\n') if '\r' not in new else new
                    matches = adapted_matches
                    newline_adapted = 'crlf'
            elif is_pure_crlf and '\n' in new and '\r' not in new and ((replace_all and matches >= 1) or (not replace_all and matches == 1)):
                new = new.replace('\n', '\r\n')
                newline_adapted = 'crlf'
            if replace_all:
                if not old or matches < 1:
                    payload = {
                        'code': 'replacement_not_unique',
                        'changed': False,
                        'matches': matches,
                        'hint': 'No occurrences found for replace_all. Check exact text, whitespace and line endings.',
                    }
                    if 'edits' in args:
                        payload['edit_index'] = edit_idx
                    if _defer_near_matches is not None:
                        _defer_near_matches.append((working, old))
                    else:
                        near = _near_matches(working, old)
                        if near:
                            payload['near_matches'] = near
                    return ToolResult(payload, success=False, effect='none')
                replacements_count = (replacements_count or 0) + matches
                working = working.replace(old, new)
            else:
                if not old or matches != 1:
                    payload = {
                        'code': 'replacement_not_unique',
                        'changed': False,
                        'matches': matches,
                        'hint': 'Use exact unique text, including whitespace and line endings. '
                                'file_read line_endings counts describe the raw file; '
                                'line text omits terminators. Mixed-newline files require exact terminators.',
                    }
                    if 'edits' in args:
                        payload['edit_index'] = edit_idx
                    if matches == 0:
                        if _defer_near_matches is not None:
                            _defer_near_matches.append((working, old))
                        else:
                            near = _near_matches(working, old)
                            if near:
                                payload['near_matches'] = near
                    return ToolResult(payload, success=False, effect='none')
                working = working.replace(old, new, 1)
        replacement = working.encode('utf-8')
        data = (b'\xef\xbb\xbf' if original.startswith(b'\xef\xbb\xbf') else b'') + replacement
    else:
        text = args['content']
        if '\x00' in text:
            raise ReadError('binary_content')
        data = text.encode('utf-8')
        if mode == 'append':
            data = original + data
        elif mode == 'prepend':
            bom = b'\xef\xbb\xbf' if original.startswith(b'\xef\xbb\xbf') else b''
            data = bom + data + original[len(bom):]
    if len(data) > MAX_FILE or b'\x00' in data:
        raise ReadError('invalid_content_size_or_type')
    ws.check()
    return _PreparedEdit(
        path=path,
        exists=exists,
        create_parents=create_parents,
        original=original,
        data=data,
        newline_adapted=newline_adapted,
        replacements_count=replacements_count,
    )


def _conflict_result(
    ws: Workspace,
    *,
    displaced_bytes: bytes,
    verified_current: bytes | None,
    preserved: list[Path],
    restored_ok: bool,
) -> ToolResult:
    """Build a truthful concurrent_modification receipt from observed disk facts."""
    payload: dict[str, object] = {
        'code': 'concurrent_modification',
        'changed': False if restored_ok and not preserved else None,
        'restored_previous': restored_ok,
        'displaced_sha256': digest(displaced_bytes),
        'displaced_bytes': len(displaced_bytes),
    }
    if verified_current is not None:
        payload['current_sha256'] = digest(verified_current)
        payload['current_bytes'] = len(verified_current)
    if preserved:
        payload['conflict_backup'] = ws.relative(preserved[0])
        if len(preserved) > 1:
            payload['preserved_files'] = [ws.relative(p) for p in preserved]

    if restored_ok and not preserved:
        payload['hint'] = (
            'File was modified externally during commit; the external version was restored. '
            'Re-read with file_read before retrying.'
        )
    elif preserved:
        payload['hint'] = (
            'File was modified externally during commit and could not be cleanly verified/rolled back; '
            'inspect disk and conflict_backup before retrying.'
        )
    elif verified_current is not None:
        payload['hint'] = (
            'File was modified externally during commit and changed again after rollback; '
            're-read with file_read before retrying.'
        )
    else:
        payload['hint'] = (
            'File was modified externally during commit and the final disk state could not be confirmed; '
            're-read with file_read before retrying.'
        )
    return ToolResult(payload, success=False, effect='unknown')


def _commit_edit(
    ws: Workspace,
    args: dict,
    ctx,
    prepared: _PreparedEdit,
    *,
    allow_unsafe_replace: bool = False,
) -> ToolResult:
    """Publish prepared candidate bytes under cross-process target lock with staged side-effect reporting."""
    path = prepared.path
    observed = getattr(ctx, 'observed_file_hashes', None)
    # Two orthogonal dimensions:
    # 1. Disk side-effect stage: 'none' | 'parents_created' | 'file_touched' | 'confirmed'
    # 2. Displaced-file ownership (`captured`): default-preserved until verified disposable.
    stage = 'none'
    parents_created = False
    external_race_protection = True
    temporary: Path | None = None
    captured = _CapturedFiles(path)
    try:
        if prepared.exists and prepared.data == prepared.original:
            new_hash = digest(prepared.data)
            if observed is not None:
                observed[str(path)] = new_hash
            return ToolResult({'path': ws.relative(path), 'sha256': new_hash,
                               'bytes': len(prepared.data), 'changed': False})

        if prepared.exists:
            fd, temp_name = tempfile.mkstemp(prefix='.nova-write-', dir=path.parent)
            temporary = Path(temp_name)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(prepared.data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, path.stat().st_mode & 0o777)

            with _target_commit_lock(path, ws):
                ws.target(args['path'], write=True)
                if path.stat().st_nlink != 1:
                    raise ReadError('hardlink_denied')
                current = path.read_bytes()
                if current != prepared.original:
                    raise ReadError(
                        'file_changed',
                        current_sha256=digest(current),
                        current_bytes=len(current),
                        hint='File changed on disk before commit. Re-read with file_read and re-apply changes.',
                    )
                ws.check()
                try:
                    pub = _publish_replace(
                        temporary,
                        path,
                        allow_unsafe_replace=allow_unsafe_replace,
                    )
                except _UncertainPublishError as exc:
                    stage = 'file_touched'
                    captured.track(exc.backup_path)
                    raise
                if pub.status == 'unsupported':
                    raise ReadError(
                        'atomic_capture_unsupported',
                        hint=(
                            'This filesystem does not support atomic displaced-file capture to protect '
                            'against concurrent external edits (e.g. WSL DrvFs/9p or network mounts). '
                            'The target file was not modified. Edit on a native local filesystem '
                            '(Windows NTFS, Linux ext4/xfs/btrfs, macOS APFS) or explicitly enable '
                            'host weak-replace mode.'
                        ),
                    )
                temporary = None
                stage = 'file_touched'
                if pub.status == 'unsafe_replaced':
                    external_race_protection = False
                elif pub.status == 'captured' and pub.displaced is not None:
                    displaced = pub.displaced
                    captured.track(displaced)
                    displaced_bytes = displaced.read_bytes()
                    if displaced_bytes != prepared.original:
                        # An external writer raced between recheck and publish; restore or preserve its bytes.
                        restored_ok = False
                        verified_current: bytes | None = None
                        try:
                            rb = _publish_replace(displaced, path, allow_unsafe_replace=False)
                            if rb.status == 'captured' and rb.displaced is not None:
                                captured.release_for_publish(displaced)
                                captured.track(rb.displaced)
                                swapped_out = rb.displaced.read_bytes()
                                if swapped_out == prepared.data:
                                    captured.discard_verified(rb.displaced)
                                    verified_current = path.read_bytes()
                                    restored_ok = verified_current == displaced_bytes
                        except _UncertainPublishError as exc:
                            captured.track(exc.backup_path)
                        except OSError:
                            pass
                        preserved = captured.promote_all()
                        return _conflict_result(
                            ws,
                            displaced_bytes=displaced_bytes,
                            verified_current=verified_current,
                            preserved=preserved,
                            restored_ok=restored_ok,
                        )
                    captured.discard_verified(displaced)

                if path.read_bytes() != prepared.data:
                    raise ReadError('verification_failed')
        else:
            with _target_commit_lock(path, ws):
                ws.target(args['path'], allow_missing=True, write=True)
                ws.check()
                if path.exists():
                    raise ReadError('already_exists')
                if prepared.create_parents and not path.parent.is_dir():
                    first_missing = path.parent
                    while not first_missing.parent.exists() and first_missing.parent != first_missing:
                        first_missing = first_missing.parent
                    try:
                        path.parent.mkdir(parents=True, exist_ok=True)
                    except OSError:
                        if first_missing.exists():
                            parents_created = True
                            stage = 'parents_created'
                        raise
                    if first_missing.exists():
                        parents_created = True
                        stage = 'parents_created'
                    ws.target(args['path'], allow_missing=True, write=True)
                    ws.check()
                fd = os.open(
                    path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0),
                    0o600,
                )
                stage = 'file_touched'
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(prepared.data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if path.read_bytes() != prepared.data:
                    raise ReadError('verification_failed')

        stage = 'confirmed'
        new_hash = digest(prepared.data)
        if observed is not None:
            observed[str(path)] = new_hash
        res_payload = {
            'path': ws.relative(path),
            'sha256': new_hash,
            'bytes': len(prepared.data),
            'changed': True,
        }
        if not external_race_protection:
            res_payload['external_race_protection'] = False
        if parents_created:
            res_payload['parents_created'] = True
        if prepared.newline_adapted:
            res_payload['newline_adapted'] = prepared.newline_adapted
        if prepared.replacements_count is not None:
            res_payload['replacements'] = prepared.replacements_count
        return ToolResult(res_payload, effect='confirmed')
    except (ReadError, OSError, UnicodeError) as exc:
        if isinstance(exc, _UncertainPublishError):
            captured.track(exc.backup_path)
            payload = {'code': type(exc.cause).__name__}
        elif isinstance(exc, ReadError):
            payload = error_payload(exc)
        else:
            payload = {'code': type(exc).__name__}
        preserved = captured.promote_all()
        if preserved:
            payload['conflict_backup'] = ws.relative(preserved[0])
            if len(preserved) > 1:
                payload['preserved_files'] = [ws.relative(p) for p in preserved]
            if 'hint' not in payload:
                payload['hint'] = (
                    'Displaced file could not be verified and was preserved on disk; '
                    'inspect disk and conflict_backup before retrying.'
                )
        if stage == 'file_touched':
            payload['changed'] = None
            if parents_created:
                payload['parents_created'] = True
            effect = 'unknown'
        elif stage == 'parents_created':
            payload['changed'] = False
            payload['parents_created'] = True
            effect = 'unknown'
        else:
            payload['changed'] = False
            effect = 'none'
        return ToolResult(payload, success=False, effect=effect)
    finally:
        # Only unpublished self-created staging files may be deleted here.
        # Displaced/captured files are never unlinked on abnormal unwind.
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass


def edit(
    args,
    ctx,
    denied_paths,
    *,
    patch=False,
    preview=False,
    _defer_near_matches=None,
    allow_unsafe_replace: bool = False,
):
    ws = Workspace(ctx, denied_paths, threading.Event())
    try:
        prepared = _prepare_edit(
            ws, args, ctx, patch=patch, _defer_near_matches=_defer_near_matches,
        )
        if isinstance(prepared, ToolResult):
            return prepared
        if preview:
            info = {
                'path': ws.relative(prepared.path),
                'before_sha256': digest(prepared.original) if prepared.exists else None,
                'after_sha256': digest(prepared.data),
                'bytes': len(prepared.data),
                'diff': preview_diff(prepared.original, prepared.data, ws.relative(prepared.path)),
            }
            if prepared.create_parents and not prepared.path.parent.is_dir():
                info['create_parents'] = True
            return info
    except (ReadError, OSError, UnicodeError) as exc:
        payload = error_payload(exc) if isinstance(exc, ReadError) else {'code': type(exc).__name__}
        return ToolResult({**payload, 'changed': False}, success=False, effect='none')
    return _commit_edit(ws, args, ctx, prepared, allow_unsafe_replace=allow_unsafe_replace)


def file_tools(*, denied_paths=(), access_check=None, allow_unsafe_replace: bool = False):
    # Small bounded synchronous edits deliberately have no await between validation
    # and publication: no unowned background thread can write after cancellation.
    async def file_write(args, ctx):
        if access_check:
            try:
                access_check(args, ctx)
            except ReadError as exc:
                return ToolResult(error_payload(exc), success=False, effect='none')
        ctx.emit('Writing file')
        return edit(args, ctx, denied_paths, allow_unsafe_replace=allow_unsafe_replace)

    async def file_patch(args, ctx):
        if access_check:
            try:
                access_check(args, ctx)
            except ReadError as exc:
                return ToolResult(error_payload(exc), success=False, effect='none')
        ctx.emit('Applying exact replacement')
        deferred: list[tuple[str, str]] = []
        result = edit(
            args,
            ctx,
            denied_paths,
            patch=True,
            _defer_near_matches=deferred,
            allow_unsafe_replace=allow_unsafe_replace,
        )
        if deferred and not result.success and isinstance(result.content, dict):
            working, old = deferred[0]
            near = await asyncio.to_thread(_near_matches, working, old)
            if near:
                result.content['near_matches'] = near
        return result

    def file_preview(args, ctx, *, patch=False):
        if access_check:
            access_check(args, ctx)
        return edit(args, ctx, denied_paths, patch=patch, preview=True)

    path = {'type': 'string', 'minLength': 1, 'maxLength': 512}
    text = {'type': 'string', 'maxLength': 60000}
    hash_schema = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
    common = {'path': path, 'expected_hash': hash_schema}
    guidance = (
        '创建新文件无需先读（缺父目录传 create_parents=true）；改旧文件须先 file_read'
        '（宿主自动校验变更，无需手填 expected_hash，也可通过 expected_hash 显式传 sha256）；'
        '同一文件多处修改尽量合入单次 file_patch(edits=[...])。',
    )
    edit_item = {
        'type': 'object',
        'properties': {
            'old_content': {**text, 'minLength': 1},
            'new_content': text,
        },
        'required': ['old_content', 'new_content'],
        'additionalProperties': False,
    }
    tools = [
        Tool('file_write', file_write, description='Write UTF-8. Default mode=create refuses existing files; overwrite/append/prepend need prior file_read or expected_hash.',
             schema={'type': 'object', 'properties': {**common, 'content': text,
                     'mode': {'enum': ['create', 'overwrite', 'append', 'prepend']},
                     'create_parents': {'type': 'boolean'}},
                     'required': ['path', 'content'], 'additionalProperties': False}, guidance=guidance,
             requires_approval=True, preview=file_preview),
        Tool('file_patch', file_patch, description='Exact atomic replacement via old_content/new_content (or edits list); preserves BOM/CRLF. Needs prior file_read or expected_hash.',
             schema={'type': 'object', 'properties': {**common,
                     'old_content': {**text, 'minLength': 1}, 'new_content': text,
                     'replace_all': {'type': 'boolean'},
                     'edits': {'type': 'array', 'items': edit_item, 'minItems': 1, 'maxItems': 32}},
                     'required': ['path'],
                     'oneOf': [{'required': ['old_content', 'new_content']}, {'required': ['edits']}],
                     'additionalProperties': False}, guidance=guidance,
             requires_approval=True, preview=lambda args, ctx: file_preview(args, ctx, patch=True)),
    ]

    return bind_tools(tools, 'local_file')
