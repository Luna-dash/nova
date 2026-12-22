"""Bounded workspace reads for trusted local filesystems, NOT an OS sandbox.

Reject links/reparse points, credentials and paths outside session roots. Concurrent hostile
filesystem mutation is outside this path-check boundary; use an OS sandbox for it.
"""
import asyncio
import codecs
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import threading
import time

from nova.tools.trust import bind_tools
from nova.core.types import ToolResult
from nova.tools.registry import Tool

MAX_ENTRIES = 25000
MAX_OUTPUT = 16000
MAX_FILE = 1_000_000
MAX_SEARCH_BYTES = 64 * MAX_FILE
MAX_LARGE_READ_FILE = 32 * 1024 * 1024
MAX_LARGE_LINE_CHARS = MAX_FILE
SECONDS = 5.0
SEARCH_IGNORED = {
    '.git', '.hg', '.svn', '__pycache__', 'node_modules', '.venv', 'venv',
    'dist', 'build', 'target', '.next', '.nuxt', '.pytest_cache', '.mypy_cache',
    '.ruff_cache', '.tox', 'coverage', '.cache',
}
SEARCH_BINARY_EXTS = frozenset({
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico', '.tif', '.tiff',
    '.pdf', '.zip', '.gz', '.bz2', '.xz', '.tar', '.7z', '.rar', '.whl', '.jar',
    '.exe', '.dll', '.so', '.dylib', '.pyd', '.pyc', '.pyo', '.o', '.a', '.lib',
    '.woff', '.woff2', '.ttf', '.otf', '.eot',
    '.mp3', '.wav', '.ogg', '.flac', '.mp4', '.mov', '.avi', '.mkv', '.webm',
    '.sqlite', '.sqlite3', '.db', '.bin', '.wasm', '.parquet', '.arrow',
})

_WIN_RESERVED = frozenset({
    'con', 'prn', 'aux', 'nul',
    *(f'com{i}' for i in range(1, 10)),
    *(f'lpt{i}' for i in range(1, 10)),
})

_LINE_BREAK_CHARS = frozenset('\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029')
_STREAM_CHUNK_BYTES = 65536


def _detect_stream_encoding(probe: bytes, *, is_eof: bool) -> str:
    """Detect streaming text encoding from initial probe bytes consistently with `_decode_text_bytes`."""
    if probe.startswith((b'\xff\xfe', b'\xfe\xff')):
        return 'utf-16'
    if b'\x00' in probe:
        raise ReadError('binary_file')
    for enc in ('utf-8-sig', 'gb18030'):
        try:
            codecs.getincrementaldecoder(enc)(errors='strict').decode(probe, final=is_eof)
            return enc
        except UnicodeDecodeError:
            continue
    raise ReadError('unsupported_encoding')


def _large_file_size_error(max_bytes: int = MAX_LARGE_READ_FILE) -> 'ReadError':
    return ReadError(
        'file_too_large',
        reason='file_size_limit',
        max_bytes=max_bytes,
        hint=f'File exceeds the {max_bytes}-byte (32 MiB) streaming read limit.',
    )


def _large_line_length_error(max_line_chars: int = MAX_LARGE_LINE_CHARS) -> 'ReadError':
    return ReadError(
        'file_too_large',
        reason='line_too_long',
        max_line_chars=max_line_chars,
        hint=(
            f'A logical line exceeds the {max_line_chars}-character streaming line limit '
            '(measured in decoded characters excluding line terminators). Large-file file_read '
            'scans all lines to compute total_lines and line_endings, so an oversized line anywhere '
            'in the file rejects even partial slice reads.'
        ),
    )


def _iter_stream_lines(
    stream,
    encoding: str,
    check_fn,
    *,
    max_bytes: int = MAX_LARGE_READ_FILE,
    max_line_chars: int = MAX_LARGE_LINE_CHARS,
):
    """Yield `(line_text, ending_kind)` matching `str.splitlines()` while streaming binary chunks.

    `ending_kind` is one of `'crlf' | 'lf' | 'cr' | 'other' | None`.
    Enforces `max_line_chars` decoded content characters per logical line (excluding line terminators),
    `max_bytes` total bytes, and calls `check_fn()` every chunk.
    """
    decoder = codecs.getincrementaldecoder(encoding)(errors='strict')
    pending = ''
    bytes_read = 0
    while True:
        check_fn()
        chunk = stream.read(_STREAM_CHUNK_BYTES)
        eof = not chunk
        if not eof:
            bytes_read += len(chunk)
            if bytes_read > max_bytes:
                raise _large_file_size_error(max_bytes)
            if encoding != 'utf-16' and b'\x00' in chunk:
                raise ReadError('binary_file')
        try:
            piece = decoder.decode(chunk, final=eof)
        except UnicodeDecodeError:
            raise ReadError('unsupported_encoding') from None
        buf = (pending + piece) if piece else pending
        pending = ''
        carry = ''
        if not eof and buf.endswith('\r'):
            # Hold trailing CR across chunk boundary so split CRLF is never broken into two lines.
            carry = '\r'
            buf = buf[:-1]
        if buf:
            parts = buf.splitlines(keepends=True)
            if not eof and parts and parts[-1][-1] not in _LINE_BREAK_CHARS:
                pending = parts.pop() + carry
            else:
                pending = carry
            # Allow +1 char in pending while a trailing '\r' awaits possible '\n' in next chunk.
            if len(pending) > max_line_chars + (1 if carry else 0):
                raise _large_line_length_error(max_line_chars)
            for part in parts:
                if part.endswith('\r\n'):
                    text_line, ending = part[:-2], 'crlf'
                elif part.endswith('\n'):
                    text_line, ending = part[:-1], 'lf'
                elif part.endswith('\r'):
                    text_line, ending = part[:-1], 'cr'
                elif part and part[-1] in _LINE_BREAK_CHARS:
                    text_line, ending = part[:-1], 'other'
                else:
                    text_line, ending = part, None
                if len(text_line) > max_line_chars:
                    raise _large_line_length_error(max_line_chars)
                yield text_line, ending
        else:
            pending = carry
            if len(pending) > max_line_chars + (1 if carry else 0):
                raise _large_line_length_error(max_line_chars)
        if eof:
            break


def _decode_text_bytes(data: bytes) -> tuple[str, str]:
    """Decode UTF-8-sig first, falling back to UTF-16 (BOM) or GB18030 for Windows logs/files."""
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return data.decode('utf-16'), 'utf-16'
        except UnicodeDecodeError:
            raise ReadError('unsupported_encoding') from None
    if b'\x00' in data:
        raise ReadError('binary_file')
    try:
        return data.decode('utf-8-sig'), 'utf-8'
    except UnicodeDecodeError:
        pass
    try:
        return data.decode('gb18030'), 'gb18030'
    except UnicodeDecodeError:
        raise ReadError('unsupported_encoding') from None


def _compile_gitignore_pattern(pat: str, *, anchored: bool) -> 're.Pattern[str]':
    import re

    # Convert gitignore glob (including '**', '*', '?') into a regex over POSIX relative paths.
    out: list[str] = ['^'] if anchored else ['(?:^|/)']
    i = 0
    n = len(pat)
    while i < n:
        ch = pat[i]
        if ch == '*':
            if i + 1 < n and pat[i + 1] == '*':
                if i + 2 < n and pat[i + 2] == '/':
                    out.append('(?:.*/)?')
                    i += 3
                else:
                    out.append('.*')
                    i += 2
            else:
                out.append('[^/]*')
                i += 1
        elif ch == '?':
            out.append('[^/]')
            i += 1
        elif ch == '[':
            j = i + 1
            if j < n and pat[j] in ('!', '^'):
                j += 1
            if j < n and pat[j] == ']':
                j += 1
            while j < n and pat[j] != ']':
                j += 1
            if j >= n:
                out.append(re.escape(ch))
                i += 1
            else:
                inner = pat[i + 1:j]
                if inner.startswith('!'):
                    inner = '^' + inner[1:]
                out.append(f'[{inner}]')
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append('$')
    return re.compile(''.join(out))


def _load_gitignore_rules(directory: Path) -> list[tuple['re.Pattern[str]', bool, bool, bool]]:
    """Parse .gitignore in `directory` into (regex, dir_only, negated, has_slash) rules."""
    ignore_file = directory / '.gitignore'
    try:
        info = ignore_file.lstat()
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                or not stat.S_ISREG(info.st_mode) or info.st_size > 128_000):
            return []
        raw = ignore_file.read_text(encoding='utf-8-sig', errors='ignore')
    except OSError:
        return []
    rules: list[tuple['re.Pattern[str]', bool, bool, bool]] = []
    for line in raw.splitlines():
        entry = line.strip()
        if not entry or entry.startswith('#'):
            continue
        negated = entry.startswith('!')
        if negated:
            entry = entry[1:].strip()
        if not entry:
            continue
        dir_only = entry.endswith('/')
        anchored = entry.startswith('/')
        pat = entry.rstrip('/').lstrip('/')
        if not pat:
            continue
        has_slash = '/' in pat
        rules.append((_compile_gitignore_pattern(pat, anchored=anchored or has_slash), dir_only, negated, has_slash))
    return rules


class ReadError(Exception):
    def __init__(self, code, **details):
        super().__init__(code)
        self.details = details


PATH_HINTS = {
    'invalid_path': 'Use a path relative to the workspace root (e.g. src/app.py or .). '
                    'Absolute paths are accepted within the workspace, task files, memory or explicit '
                    'access grants. Access grants retain their read/write mode.',
}


def error_payload(exc):
    """Stable error code plus an actionable hint for model-facing tool results."""
    code = str(exc)
    payload = {'code': code, **getattr(exc, 'details', {})}
    if code in PATH_HINTS:
        payload['hint'] = PATH_HINTS[code]
    return payload


from nova.directories import has_extended_or_device_prefix


def _canonicalize_link_free_prefix(absolute: Path) -> Path:
    """Resolve Windows 8.3 short names/case in the longest existing link-free prefix without following links or '..'."""
    parts = absolute.parts
    if len(parts) <= 1:
        return absolute
    walked = Path(parts[0])
    last_safe_idx = 0
    for idx, part in enumerate(parts[1:], start=1):
        if part in ('', '.'):
            last_safe_idx = idx
            continue
        if part == '..':
            break
        candidate = walked / part
        try:
            info = candidate.lstat()
        except OSError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            break
        walked = candidate
        last_safe_idx = idx
    if last_safe_idx == 0:
        return absolute
    try:
        resolved_prefix = walked.resolve(strict=True)
    except OSError:
        return absolute
    if has_extended_or_device_prefix(resolved_prefix):
        return absolute
    tail = parts[last_safe_idx + 1:]
    return resolved_prefix.joinpath(*tail) if tail else resolved_prefix


def checked_access_path(raw):
    """Validate an explicit existing grant without following links."""
    if has_extended_or_device_prefix(raw):
        raise ValueError(f'Access path prefix is not allowed: {raw}')
    path = Path(raw).absolute()
    for item in (*reversed(path.parents), path):
        if item == Path(item.anchor):
            continue
        if (any(c in item.name for c in ':<>"|?*') or item.name.endswith((' ', '.'))):
            raise ValueError(f'Access path is invalid: {item}')
        try:
            info = item.lstat()
        except OSError as exc:
            raise ValueError(f'Access path is missing or inaccessible: {item}') from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError(f'Access path must not contain links: {item}')
    resolved = path.resolve(strict=True)
    if has_extended_or_device_prefix(resolved):
        raise ValueError(f'Access path prefix is not allowed: {raw}')
    return resolved


def validate_trusted_paths(raw_paths, *, protected_paths=(), denied_paths=()):
    """Validate persistent user-configured trusted directories/files (read+write)."""
    if raw_paths is None:
        return []
    if not isinstance(raw_paths, (list, tuple)):
        raise ValueError('trusted_paths must be a list of paths')
    if len(raw_paths) > 32:
        raise ValueError('trusted_paths exceeds maximum of 32 entries')
    protected = tuple(Path(p).resolve() for p in protected_paths if p)
    denied = tuple(Path(p).resolve() for p in denied_paths if p)
    result = []
    seen = set()
    for item in raw_paths:
        if not isinstance(item, (str, Path)):
            raise ValueError('trusted_paths entries must be path strings')
        text = str(item).strip()
        if not text:
            continue
        candidate = Path(text)
        if not candidate.is_absolute():
            raise ValueError(f'信任路径必须为绝对路径: {text}')
        resolved = checked_access_path(candidate)
        if resolved == Path(resolved.anchor):
            raise ValueError(f'不能将磁盘根目录设为信任路径（如需全盘访问请切换为“本机全放行”）: {text}')
        if any(resolved == p or resolved.is_relative_to(p) for p in protected):
            raise ValueError(f'不能将 NOVA 受保护目录设为信任路径: {text}')
        if any(resolved == p or resolved.is_relative_to(p) for p in denied):
            raise ValueError(f'不能将显式禁止目录设为信任路径: {text}')
        canonical = str(resolved)
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result


def resolve_effective_access_paths(store_grants, *, file_scope='workspace', trusted_paths=(),
                                   protected_paths=(), readonly_paths=()):
    """Merge persisted per-session access grants with user-configured trusted_paths and host read-only roots."""
    grants = list(store_grants)
    has_trusted = file_scope == 'trusted_paths' and bool(trusted_paths)
    if not has_trusted and not readonly_paths:
        return tuple(grants)
    protected = tuple(Path(p).resolve() for p in protected_paths if p)
    by_path = {g['path']: dict(g) for g in grants}
    if has_trusted:
        for raw in trusted_paths:
            try:
                resolved = checked_access_path(raw)
            except (ValueError, OSError):
                continue
            if resolved == Path(resolved.anchor):
                continue
            if any(resolved == p or resolved.is_relative_to(p) for p in protected):
                continue
            by_path[str(resolved)] = {'path': str(resolved), 'mode': 'write'}
    for raw in readonly_paths:
        try:
            resolved = checked_access_path(raw)
        except (ValueError, OSError):
            continue
        if resolved == Path(resolved.anchor):
            continue
        if any(resolved == p or resolved.is_relative_to(p) for p in protected):
            continue
        key = str(resolved)
        if key not in by_path:
            by_path[key] = {'path': key, 'mode': 'read'}
    return tuple(by_path.values())


class Workspace:
    def __init__(self, context, denied_paths, stopped):
        from nova.directories import checked_directory
        try:
            self.root = checked_directory(context.workspace)
            self.extra = checked_directory(context.files_dir) if getattr(context, 'files_dir', None) else None
            self.memory = checked_directory(context.memory_dir) if getattr(context, 'memory_dir', None) else None
        except ValueError as exc:
            raise ReadError('invalid_root') from exc
        self.denied = tuple(Path(p).resolve() if Path(p).is_absolute()
                            else (self.root / p).resolve() for p in denied_paths)
        self.protected = tuple(Path(p).resolve() for p in getattr(context, 'protected_paths', ()) if p)
        try:
            self.access = tuple((checked_access_path(g['path']), g['mode'])
                                for g in getattr(context, 'access_paths', ()))
        except ValueError as exc:
            raise ReadError('invalid_grant') from exc
        self.file_scope = getattr(context, 'file_scope', 'workspace')
        if self.file_scope not in ('workspace', 'trusted_paths', 'full'):
            raise ReadError('invalid_scope')
        self.context = context
        requested = getattr(context, 'output_limit', None)
        self.output_limit = MAX_OUTPUT if requested is None else min(MAX_OUTPUT, max(0, requested))
        self.stopped = stopped
        self.deadline = time.monotonic() + SECONDS
        self.last_encoding = 'utf-8'

    def check(self):
        if self.stopped.is_set() or self.context.cancelled.is_set():
            raise ReadError('cancelled')
        if time.monotonic() > self.deadline:
            raise ReadError('time_limit')

    def _check_restricted_path(self, candidate: Path, *, with_hints: bool = True) -> None:
        """Pure containment check on an already-normalized path against memory, protected, and denied roots."""
        if self.memory is not None and (candidate == self.memory or candidate.is_relative_to(self.memory)):
            raise ReadError('memory_tool_required')
        if any(candidate == p or candidate.is_relative_to(p) for p in self.protected):
            if with_hints:
                raise ReadError('denied_path', reason='protected_path', path=str(candidate),
                                hint='Protected runtime/config paths cannot be authorized by this tool.')
            raise ReadError('denied_path', reason='protected_path', path=str(candidate))
        if any(candidate == p or candidate.is_relative_to(p) for p in self.denied):
            if with_hints:
                raise ReadError('denied_path', reason='explicit_deny', path=str(candidate),
                                hint='This path is explicitly denied; do not bypass with code_run.')
            raise ReadError('denied_path', reason='explicit_deny', path=str(candidate))

    def target(self, raw='.', *, allow_missing=False, write=False):
        self.check()
        if not isinstance(raw, str) or not raw or len(raw) > 512:
            raise ReadError('invalid_path')
        if has_extended_or_device_prefix(raw):
            raise ReadError('denied_path', reason='extended_path_prefix', path=raw)
        win = PureWindowsPath(raw)
        root = self.root
        if win.drive or win.root or raw.startswith('/'):
            absolute = Path(raw)
            if not absolute.is_absolute():
                raise ReadError('invalid_path')
            absolute = _canonicalize_link_free_prefix(absolute)
            self._check_restricted_path(absolute, with_hints=True)
            if self.file_scope == 'full':
                walked = Path(absolute.anchor)
                for part in absolute.parts[1:]:
                    lower = part.casefold()
                    if part == '..':
                        raise ReadError('denied_path', reason='parent_traversal')
                    if (any(c in part for c in ':<>"|?*') or
                            any(ord(c) < 32 for c in part) or part.endswith((' ', '.')) or
                            lower.split('.')[0] in _WIN_RESERVED):
                        raise ReadError('denied_path')
                    walked = walked / part
                    try:
                        info = walked.lstat()
                    except FileNotFoundError:
                        if allow_missing:
                            continue
                        raise
                    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                        raise ReadError('link_denied')
                resolved = absolute.resolve(strict=not allow_missing)
                if has_extended_or_device_prefix(resolved):
                    raise ReadError('denied_path', reason='extended_path_prefix', path=str(resolved))
                self._check_restricted_path(resolved, with_hints=True)
                return resolved
            # Absolute and relative spelling share the same authorized roots.
            # Read grants never authorize writes or an execution cwd.
            roots = tuple(p for p in (self.extra, self.root) if p is not None)
            root = next((p for p in roots if absolute.is_relative_to(p)), None)
            if root is None:
                grant = next((p for p, mode in self.access
                              if (not write or mode == 'write') and
                              (absolute == p or (p.is_dir() and absolute.is_relative_to(p)))), None)
                if grant is None:
                    read_only = any(absolute == p or (p.is_dir() and absolute.is_relative_to(p))
                                    for p, mode in self.access if mode == 'read')
                    raise ReadError('denied_path', reason='read_only_grant' if write and read_only
                                    else 'missing_access_grant', path=str(absolute),
                                    hint='Read grants do not permit writes or execution cwd.' if write else
                                    'Activate/use request_read_access (activate_tools(tools=["request_read_access"])) '
                                    'for the smallest necessary file/directory; wait for user approval, then retry. Do not bypass with code_run.')
                root = grant if grant.is_dir() else grant.parent
            raw = absolute.relative_to(root).as_posix()
        parts = raw.replace('\\', '/').split('/')
        path = root
        for part in parts:
            if part in ('', '.'):
                continue
            lower = part.casefold()
            if part == '..':
                raise ReadError('denied_path', reason='parent_traversal',
                                hint='Relative paths stay inside the workspace; do not use .. to reach shared directories. '
                                     'Use the host-provided absolute path for an authorized results_dir or access_paths entry. '
                                     'If not authorized, ask the parent task to adjust the directory binding.')
            if (any(c in part for c in ':<>"|?*') or
                    any(ord(c) < 32 for c in part) or part.endswith((' ', '.')) or
                    lower.split('.')[0] in _WIN_RESERVED):
                raise ReadError('denied_path')
            path = path / part
            try:
                info = path.lstat()
            except FileNotFoundError:
                if allow_missing:
                    continue
                raise
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ReadError('link_denied')
        resolved = path.resolve(strict=not allow_missing)
        if not resolved.is_relative_to(root):
            raise ReadError('outside_workspace')
        self._check_restricted_path(resolved, with_hints=True)
        return resolved

    def relative(self, path):
        return (path.relative_to(self.root).as_posix() if path.is_relative_to(self.root)
                else str(path))

    def _validate_child_entry(self, entry, parent_resolved: Path) -> tuple[Path, os.stat_result]:
        """Single-step lstat & boundary validation for a scandir child under an already-verified parent."""
        self.check()
        name = entry.name
        lower = name.casefold()
        if (name in ('', '.', '..')
                or any(c in name for c in ':<>"|?*')
                or any(ord(c) < 32 for c in name)
                or name.endswith((' ', '.'))
                or lower.split('.')[0] in _WIN_RESERVED):
            raise ReadError('denied_path')
        info = entry.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ReadError('link_denied')
        child = parent_resolved / name
        self._check_restricted_path(child, with_hints=False)
        return child, info

    def text_file(self, path, *, max_bytes=None, compute_hash=True, allow_non_utf8=False):
        self.check()
        limit = MAX_FILE if max_bytes is None else max_bytes
        if not stat.S_ISREG(path.stat().st_mode):
            raise ReadError('not_regular_file')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
        flags |= getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ReadError('not_regular_file')
            if info.st_size > limit:
                raise ReadError('file_too_large')
            data = stream.read(limit + 1)
        self.check()
        if len(data) > limit:
            raise ReadError('file_too_large')
        if compute_hash:
            self.last_sha256 = hashlib.sha256(data).hexdigest()
        else:
            self.last_sha256 = None
        self.last_bytes = len(data)
        if allow_non_utf8:
            text, encoding = _decode_text_bytes(data)
            self.last_encoding = encoding
            return text
        if b'\x00' in data:
            raise ReadError('binary_file')
        try:
            self.last_encoding = 'utf-8'
            return data.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ReadError('unsupported_encoding') from None

    def _reading_large(self, path: Path, args: dict, file_size: int) -> dict:
        """Stream line slice from a >1MB (<=32MB) text file with identical logical line semantics."""
        from collections import deque
        if file_size > MAX_LARGE_READ_FILE:
            raise _large_file_size_error(MAX_LARGE_READ_FILE)
        start = args.get('start', 1)
        count = args.get('count', 200)
        column = args.get('column', 0)
        tail = bool(args.get('tail', False))
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
        flags |= getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            finfo = os.fstat(stream.fileno())
            if not stat.S_ISREG(finfo.st_mode):
                raise ReadError('not_regular_file')
            if finfo.st_size > MAX_LARGE_READ_FILE:
                raise _large_file_size_error(MAX_LARGE_READ_FILE)
            file_size = finfo.st_size
            probe = stream.read(8192)
            if not probe:
                return {'path': self.relative(path), 'start_line': None, 'end_line': None,
                        'total_lines': 0, 'sha256': None, 'content': '',
                        'line_endings': {'crlf': 0, 'lf': 0, 'cr': 0},
                        'read_only_large_file': True, 'bytes': file_size,
                        'truncated': False, 'next_start': None, 'next_read': None, 'reason': []}
            encoding = _detect_stream_encoding(probe, is_eof=len(probe) < 8192)
            candidate_encodings = (encoding, 'gb18030') if encoding == 'utf-8-sig' else (encoding,)
            selected: list[tuple[int, str]] = []
            tail_buf: deque[tuple[int, str]] = deque(maxlen=count) if tail else deque()
            total_lines = 0
            line_endings = {'crlf': 0, 'lf': 0, 'cr': 0}
            used_encoding = encoding
            for idx_enc, enc in enumerate(candidate_encodings):
                stream.seek(0)
                selected = []
                tail_buf = deque(maxlen=count) if tail else deque()
                total_lines = 0
                line_endings = {'crlf': 0, 'lf': 0, 'cr': 0}
                try:
                    for text_line, ending in _iter_stream_lines(stream, enc, self.check):
                        total_lines += 1
                        if ending in line_endings:
                            line_endings[ending] += 1
                        if tail:
                            tail_buf.append((total_lines, text_line))
                        elif start <= total_lines < start + count:
                            selected.append((total_lines, text_line))
                    used_encoding = enc
                    break
                except ReadError as exc:
                    if str(exc) == 'unsupported_encoding' and idx_enc + 1 < len(candidate_encodings):
                        continue
                    raise
        if tail:
            selected = list(tail_buf)
        if selected and column > len(selected[0][1]):
            raise ReadError('invalid_column')
        formatted_lines, size, reason, continuation = [], 0, [], None
        start_line = end_line = None
        for idx, (line_no, raw_text) in enumerate(selected):
            self.check()
            offset = column if idx == 0 else 0
            line = raw_text[offset:]
            prefix = f'{line_no}: '
            entry = prefix + line
            cost = len(json.dumps(entry, ensure_ascii=False))
            clipped = False
            if size + cost > self.output_limit:
                continuation = {'path': args['path'], 'start': line_no}
                if offset:
                    continuation['column'] = offset
                if formatted_lines:
                    reason.append('output_limit')
                    break
                lo, hi = 0, len(line)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if len(json.dumps(prefix + line[:mid], ensure_ascii=False)) <= self.output_limit:
                        lo = mid
                    else:
                        hi = mid - 1
                if lo == 0:
                    reason.append('output_limit')
                    break
                line = line[:lo]
                entry = prefix + line
                cost = len(json.dumps(entry, ensure_ascii=False))
                clipped = True
            formatted_lines.append(entry)
            if start_line is None:
                start_line = line_no
            end_line = line_no
            size += cost
            continuation = None
            if clipped:
                reason.append('line_too_long')
                continuation = {'path': args['path'], 'start': line_no, 'column': offset + len(line)}
                break
        next_start = (end_line + 1) if end_line is not None else None
        more = next_start is not None and next_start <= total_lines
        if continuation is None and more:
            continuation = {'path': args['path'], 'start': next_start}
        if more and not reason:
            reason.append('line_limit')
        res = {
            'path': self.relative(path),
            'start_line': start_line, 'end_line': end_line,
            'total_lines': total_lines,
            'sha256': None,
            'line_endings': line_endings,
            'read_only_large_file': True,
            'bytes': file_size,
            'content': '\n'.join(formatted_lines),
            'truncated': more or bool(reason),
            'next_start': next_start if more else None, 'next_read': continuation,
            'reason': reason,
        }
        norm_enc = 'utf-8' if used_encoding == 'utf-8-sig' else used_encoding
        if norm_enc != 'utf-8':
            res['encoding'] = norm_enc
        return res

    def reading(self, args):
        path = self.target(args['path'])
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ReadError('not_regular_file')
        if info.st_size > MAX_FILE:
            return self._reading_large(path, args, info.st_size)
        text = self.text_file(path, allow_non_utf8=True)
        lines = text.splitlines()
        count = args.get('count', 200)
        if args.get('tail'):
            start = max(1, len(lines) - count + 1) if lines else 1
        else:
            start = args.get('start', 1)
        column = args.get('column', 0)
        if start <= len(lines) and column > len(lines[start - 1]):
            raise ReadError('invalid_column')
        formatted_lines, size, reason, continuation = [], 0, [], None
        start_line = end_line = None
        for index in range(start - 1, min(len(lines), start - 1 + count)):
            self.check()
            offset = column if index == start - 1 else 0
            line = lines[index][offset:]
            prefix = f'{index + 1}: '
            entry = prefix + line
            # Count actual JSON string payload cost (including escaped chars + newline separator).
            sep = 2 if formatted_lines else 2  # quotes on first line, '\\n' on subsequent lines
            cost = len(json.dumps(entry, ensure_ascii=False)) - 2 + sep
            clipped = False
            if size + cost > self.output_limit:
                continuation = {'path': args['path'], 'start': index + 1}
                if offset:
                    continuation['column'] = offset
                if formatted_lines:
                    reason.append('output_limit')
                    break
                lo, hi = 0, len(line)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    candidate_entry = prefix + line[:mid]
                    if len(json.dumps(candidate_entry, ensure_ascii=False)) <= self.output_limit:
                        lo = mid
                    else:
                        hi = mid - 1
                if lo == 0:
                    reason.append('output_limit')
                    break
                line = line[:lo]
                entry = prefix + line
                cost = len(json.dumps(entry, ensure_ascii=False))
                clipped = True
            formatted_lines.append(entry)
            if start_line is None:
                start_line = index + 1
            end_line = index + 1
            size += cost
            continuation = None
            if clipped:
                reason.append('line_too_long')
                continuation = {'path': args['path'], 'start': index + 1,
                                'column': offset + len(line)}
                break
        next_start = start + len(formatted_lines)
        more = next_start <= len(lines)
        if continuation is None and more:
            continuation = {'path': args['path'], 'start': next_start}
        if more and not reason:
            reason.append('line_limit')
        crlf = text.count('\r\n')
        res = {'path': self.relative(path),
               'start_line': start_line, 'end_line': end_line,
               'total_lines': len(lines),
               'sha256': self.last_sha256,
               'content': '\n'.join(formatted_lines),
               'line_endings': {'crlf': crlf, 'lf': text.count('\n') - crlf,
                                'cr': text.count('\r') - crlf},
               'truncated': more or bool(reason),
               'next_start': next_start if more else None, 'next_read': continuation,
               'reason': reason}
        observed = getattr(self.context, 'observed_file_hashes', None)
        if observed is not None and self.last_sha256 is not None:
            observed[str(path)] = self.last_sha256
        if self.last_encoding != 'utf-8':
            res['encoding'] = self.last_encoding
        return res

    def searching(self, args):
        import fnmatch
        import re

        root = self.target(args.get('path', '.'))
        case_sensitive = bool(args.get('case_sensitive', True))
        flags = 0 if case_sensitive else re.IGNORECASE
        use_regex = bool(args.get('regex', False))
        whole_word = bool(args.get('whole_word', False))
        raw_query = args['query']
        expr = raw_query if use_regex else re.escape(raw_query)
        if whole_word:
            expr = rf'(?<![0-9A-Za-z_])(?:{expr})(?![0-9A-Za-z_])'
        try:
            pattern = re.compile(expr, flags)
        except re.error as exc:
            raise ReadError('invalid_regex', reason=str(exc)) from None
        literal_single_line = not use_regex and not any(ch in raw_query for ch in _LINE_BREAK_CHARS)
        ascii_lower_query = raw_query.lower() if (not use_regex and not case_sensitive and raw_query.isascii()) else None
        glob_pattern = str(args.get('glob') or '').strip()
        context_lines = max(0, min(20, int(args.get('context_lines', 0) or 0)))
        respect_gitignore = args.get('respect_gitignore', True)
        use_gitignore = respect_gitignore and root.is_relative_to(self.root)
        # Stack of (base_dir, rules) scoped to nested .gitignore files encountered on walk.
        initial_gi_stack: list[tuple[Path, list[tuple[re.Pattern[str], bool, bool, bool]]]] = []
        if use_gitignore:
            # Load root and any intermediate ancestor .gitignore files between self.root and root.
            ancestors = [self.root]
            if root != self.root:
                rel_parts = root.relative_to(self.root).parts
                cur = self.root
                for part in rel_parts[:-1] if root.is_file() else rel_parts:
                    cur = cur / part
                    ancestors.append(cur)
            for anc in ancestors:
                loaded = _load_gitignore_rules(anc)
                if loaded:
                    initial_gi_stack.append((anc, loaded))
        matches, files_matched, file_counts, reasons = [], [], [], []
        total_matches = 0
        scanned = skipped = used = output_size = 0
        limit = args.get('limit', 100)
        output_mode = args.get('output_mode', 'matches')
        if output_mode not in ('matches', 'files', 'counts'):
            raise ReadError('invalid_output_mode')

        def _is_gitignored(path: Path, is_dir: bool, gi_stack) -> bool:
            if not gi_stack:
                return False
            ignored = False
            name = path.name
            for base_dir, rules in gi_stack:
                try:
                    rel = path.relative_to(base_dir).as_posix()
                except ValueError:
                    continue
                for regex, dir_only, negated, has_slash in rules:
                    if dir_only and not is_dir:
                        continue
                    matched = bool(regex.search(rel if has_slash else name) or (not has_slash and regex.search(rel)))
                    if matched:
                        ignored = not negated
            return ignored

        def _matches_glob(path):
            if not glob_pattern:
                return True
            rel = self.relative(path).replace('\\', '/')
            return (fnmatch.fnmatch(rel, glob_pattern)
                    or fnmatch.fnmatch(path.name, glob_pattern))

        def files(path, depth=0, gi_stack=()):
            nonlocal scanned, skipped
            self.check()
            if path.is_file():
                yield path, path.stat()
                return
            if not path.is_dir():
                raise ReadError('not_regular_file')
            if depth >= 32:
                reasons.append('depth_limit')
                return
            local_stack = gi_stack
            if use_gitignore and depth > 0:
                nested = _load_gitignore_rules(path)
                if nested:
                    local_stack = (*gi_stack, (path, nested))
            try:
                with os.scandir(path) as entries:
                    for entry in entries:
                        self.check()
                        scanned += 1
                        if scanned > MAX_ENTRIES:
                            raise ReadError('scan_limit')
                        if entry.name.casefold() in SEARCH_IGNORED:
                            skipped += 1
                            continue
                        try:
                            target, info = self._validate_child_entry(entry, path)
                        except ReadError as exc:
                            if str(exc) in ('cancelled', 'time_limit'):
                                raise
                            skipped += 1
                            continue
                        except OSError:
                            skipped += 1
                            reasons.append('unreadable_paths')
                            continue
                        is_dir = stat.S_ISDIR(info.st_mode)
                        if _is_gitignored(target, is_dir, local_stack):
                            skipped += 1
                            continue
                        if is_dir:
                            yield from files(target, depth + 1, local_stack)
                        elif stat.S_ISREG(info.st_mode):
                            yield target, info
            except OSError:
                skipped += 1
                reasons.append('unreadable_paths')

        iterator = files(root, 0, tuple(initial_gi_stack))
        try:
            for path, info in iterator:
                self.check()
                if not _matches_glob(path):
                    continue
                if path.suffix.casefold() in SEARCH_BINARY_EXTS:
                    skipped += 1
                    continue
                # Account for rejected binary/encoding files too. A growing file
                # can exceed this aggregate budget by at most one bounded read.
                size = info.st_size
                if size <= MAX_FILE and used + size > MAX_SEARCH_BYTES:
                    raise ReadError('byte_limit')
                if size <= MAX_FILE:
                    used += size
                try:
                    text = self.text_file(path, compute_hash=False, allow_non_utf8=True)
                except ReadError as exc:
                    code = str(exc)
                    if code in ('cancelled', 'time_limit'):
                        raise
                    skipped += 1
                    # Surface inspection gaps on authorized candidate files without leaking denied/ignored entries.
                    if code in ('unsupported_encoding', 'file_too_large'):
                        reasons.append(code)
                    continue
                except OSError:
                    skipped += 1
                    reasons.append('unreadable_files')
                    continue
                if not use_regex:
                    if case_sensitive:
                        if raw_query not in text:
                            continue
                    elif ascii_lower_query is not None and text.isascii():
                        if ascii_lower_query not in text.lower():
                            continue
                rel_path = self.relative(path)
                if output_mode == 'files':
                    if literal_single_line and not whole_word and (case_sensitive or (ascii_lower_query is not None and text.isascii())):
                        cost = len(rel_path) + 4
                        if output_size + cost > self.output_limit:
                            raise ReadError('output_limit')
                        files_matched.append(rel_path)
                        output_size += cost
                        if len(files_matched) >= limit:
                            raise ReadError('match_limit')
                        continue
                    file_lines = text.splitlines()
                    for idx, line in enumerate(file_lines):
                        if idx & 63 == 0:
                            self.check()
                        if pattern.search(line) is not None:
                            cost = len(rel_path) + 4
                            if output_size + cost > self.output_limit:
                                raise ReadError('output_limit')
                            files_matched.append(rel_path)
                            output_size += cost
                            if len(files_matched) >= limit:
                                raise ReadError('match_limit')
                            break
                    continue
                file_lines = text.splitlines()
                if output_mode == 'counts':
                    file_hits = 0
                    for idx, line in enumerate(file_lines):
                        if idx & 63 == 0:
                            self.check()
                        if pattern.search(line) is not None:
                            file_hits += 1
                    if file_hits > 0:
                        cost = len(rel_path) + 24
                        if output_size + cost > self.output_limit:
                            raise ReadError('output_limit')
                        file_counts.append({'path': rel_path, 'count': file_hits})
                        total_matches += file_hits
                        output_size += cost
                        if len(file_counts) >= limit:
                            raise ReadError('match_limit')
                    continue
                for idx, line in enumerate(file_lines):
                    self.check()
                    found = pattern.search(line)
                    if found is None:
                        continue
                    number = idx + 1
                    start_pos = max(0, found.start() - 100)
                    snippet = line[start_pos:start_pos + 500]
                    prefix_ell = '…' if start_pos > 0 else ''
                    suffix_ell = '…' if len(line) > start_pos + len(snippet) else ''
                    if context_lines > 0:
                        lo_idx = max(0, idx - context_lines)
                        hi_idx = min(len(file_lines), idx + context_lines + 1)
                        ctx_rows = []
                        for c_idx in range(lo_idx, hi_idx):
                            marker = ':' if c_idx == idx else '-'
                            c_line = file_lines[c_idx][:400]
                            ctx_rows.append(f'{rel_path}{marker}{c_idx + 1}{marker} {c_line}')
                        entry_str = '\n'.join(ctx_rows)
                    else:
                        entry_str = f'{rel_path}:{number}:{found.start() + 1}: {prefix_ell}{snippet}{suffix_ell}'
                    cost = len(entry_str) + 8
                    if output_size + cost > self.output_limit:
                        raise ReadError('output_limit')
                    matches.append(entry_str)
                    output_size += cost
                    if len(matches) >= limit:
                        raise ReadError('match_limit')
        except ReadError as exc:
            if str(exc) == 'cancelled':
                raise
            reasons.append(str(exc))
        finally:
            iterator.close()
        common = {'truncated': bool(reasons), 'reason': sorted(set(reasons)),
                  'scanned': min(scanned, MAX_ENTRIES), 'skipped': skipped, 'bytes_considered': used}
        if output_mode == 'files':
            return {'output_mode': 'files', 'files': files_matched,
                    'file_count': len(files_matched), **common}
        if output_mode == 'counts':
            file_counts.sort(key=lambda r: (-r['count'], r['path']))
            return {'output_mode': 'counts', 'counts': file_counts,
                    'file_count': len(file_counts), 'match_count': total_matches, **common}
        return {'matches': matches, 'match_count': len(matches), **common}

    def listing(self, args):
        import fnmatch

        root = self.target(args.get('path', '.'))
        if not root.is_dir():
            raise ReadError('not_directory')
        max_depth = max(1, min(5, int(args.get('max_depth', 1))))
        glob_pattern = str(args.get('glob') or '').strip()
        limit = args.get('limit', 200)
        entries, scanned, size, truncated = [], 0, 0, False

        def walk_dir(path, depth):
            nonlocal scanned, size, truncated
            with os.scandir(path) as iterator:
                for entry in iterator:
                    self.check()
                    scanned += 1
                    if scanned > MAX_ENTRIES:
                        truncated = True
                        return
                    try:
                        child, info = self._validate_child_entry(entry, path)
                    except ReadError as exc:
                        if str(exc) in ('cancelled', 'time_limit'):
                            raise
                        continue
                    except OSError:
                        continue
                    is_dir = stat.S_ISDIR(info.st_mode)
                    if not (is_dir or stat.S_ISREG(info.st_mode)):
                        continue
                    relative = self.relative(child)
                    matched = (not glob_pattern
                               or fnmatch.fnmatch(relative.replace('\\', '/'), glob_pattern)
                               or fnmatch.fnmatch(child.name, glob_pattern))
                    if matched:
                        if len(entries) >= limit or size + len(relative) + 100 > self.output_limit:
                            truncated = True
                            return
                        entries.append({'path': relative, 'type': 'directory' if is_dir else 'file'})
                        size += len(relative) + 100
                    if is_dir and depth < max_depth and child.name.casefold() not in SEARCH_IGNORED:
                        walk_dir(child, depth + 1)
                        if truncated:
                            return

        walk_dir(root, 1)
        return {'entries': sorted(entries, key=lambda e: e['path']),
                'truncated': truncated, 'scanned': min(scanned, MAX_ENTRIES)}


def workspace_tools(*, denied_paths=()):
    """Explicit trusted configuration; models cannot remove deny entries."""
    denied_paths = tuple(denied_paths)

    def wrap(method):
        async def execute(args, context):
            stopped = threading.Event()

            def work():
                try:
                    workspace = Workspace(context, denied_paths, stopped)
                    content = getattr(workspace, method)(args)
                    if method == 'reading':
                        used = len(json.dumps(content['content'], ensure_ascii=False)) if content['content'] else 0
                    elif method == 'searching':
                        if 'files' in content:
                            used = sum(len(row) + 4 for row in content['files'])
                        elif 'counts' in content:
                            used = sum(len(row['path']) + 24 for row in content['counts'])
                        else:
                            used = sum(len(row) + 8 for row in content['matches'])
                    else:
                        used = sum(len(row['path']) + 100 for row in content['entries'])
                    return ToolResult(content, output_chars=used)
                except ReadError as exc:
                    return ToolResult(error_payload(exc), success=False, output_chars=0)
                except (OSError, ValueError):
                    return ToolResult({'code': 'io_error'}, success=False, output_chars=0)
            try:
                return await asyncio.to_thread(work)
            finally:
                stopped.set()
        return execute

    tools = [Tool('list_files', wrap('listing'), may_have_effect=False, concurrent_safe=True,
                 output_limit=8000,
                 description='List directory entries in workspace or authorized roots (optional glob, max_depth 1..5, limit).',
                 schema={'type': 'object', 'properties': {
                     'path': {'type': 'string', 'maxLength': 512},
                     'glob': {'type': 'string', 'maxLength': 128},
                     'max_depth': {'type': 'integer', 'minimum': 1, 'maximum': 5},
                     'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200}},
                         'additionalProperties': False}),
            Tool('file_read', wrap('reading'), may_have_effect=False, concurrent_safe=True,
                 description='Read text lines (UTF-8/UTF-16/GB18030; 1-based; defaults start=1, count=200, max 1000; tail=true reads last lines; >1MB up to 32MiB streams read-only with a 1,000,000-char/line limit across the whole file). Use next_read to continue truncated slices.',
                 guidance=('读代码先 search_text 定位再按需读完整函数/块（避免十来行碎读）；读大日志末尾可用 tail=true；独立片段合批，截断用 next_read 续读。',),
                 schema={'type': 'object', 'properties': {
                     'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                     'start': {'type': 'integer', 'minimum': 1, 'maximum': 10000000},
                     'count': {'type': 'integer', 'minimum': 1, 'maximum': 1000},
                     'column': {'type': 'integer', 'minimum': 0, 'maximum': 1000000},
                     'tail': {'type': 'boolean'}},
                         'required': ['path'], 'additionalProperties': False}),
            Tool('search_text', wrap('searching'), may_have_effect=False, concurrent_safe=True,
                 output_limit=8000,
                 description='Search text in files (literal by default; optional regex, whole_word, glob, case_sensitive, context_lines 0..20, output_mode="matches"|"files"|"counts", respect_gitignore, limit). Bounded results.',
                 guidance=('宽泛定位先用 output_mode="files" 或 "counts" 免被单文件刷屏截断，查精确标识符引用加 whole_word=true，锁定文件后再查 "matches" 或 file_read。',),
                 schema={'type': 'object', 'properties': {
                     'query': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                     'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                     'glob': {'type': 'string', 'maxLength': 128},
                     'regex': {'type': 'boolean'},
                     'whole_word': {'type': 'boolean'},
                     'case_sensitive': {'type': 'boolean'},
                     'context_lines': {'type': 'integer', 'minimum': 0, 'maximum': 20},
                     'output_mode': {'type': 'string', 'enum': ['matches', 'files', 'counts']},
                     'respect_gitignore': {'type': 'boolean'},
                     'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200}},
                         'required': ['query'], 'additionalProperties': False})]

    return bind_tools(tools, 'workspace_read')
