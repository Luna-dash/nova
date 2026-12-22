"""Atomic TOML-frontmatter Markdown personal memory with rebuildable SQLite FTS5 index.

Files under `<data-dir>/memory/<id>.md` (and `_archive/<id>.md`) are the sole source
of truth. `<state-dir>/memory_index.db` is a disposable derived search cache that
rebuilds automatically from disk. Native file tools cannot write to memory; writes
go through host-validated `memory_write` with optimistic SHA-256 locking.
"""
from datetime import datetime, timezone
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
import tomllib
from uuid import uuid4

import tomlkit

from nova.directories import checked_directory, temp_root
from nova.fts import (
    _CJK_RE,
    centered_snippet,
    compile_fts_query,
    compile_fts_relaxed_query,
    index_text,
    relaxed_terms,
)
from nova.memory_maintenance import (
    HealthLimits,
    LegacyMigrationCodec,
    compute_health_report,
    run_legacy_migration,
)

KINDS = ('fact', 'preference', 'playbook', 'project')
BASES = ('user', 'verified', 'inferred')
BODY_LIMITS = {
    'fact': 3000,
    'preference': 2000,
    'playbook': 5000,
    'project': 5000,
}
SOFT_TOKEN_TARGETS = {
    'fact': 900,
    'preference': 600,
    'playbook': 1500,
    'project': 1500,
}
INDEX_SCHEMA_VERSION = 3
MAX_TITLE_CHARS = 120
MAX_SUMMARY_CHARS = 120
MAX_TAGS = 6
MAX_TAG_CHARS = 32
MAX_ALIASES = 6
MAX_ALIAS_CHARS = 32
MAX_NOTE_CHARS = 200
MAX_WORKSPACE_NAME_CHARS = 80
MAX_PINNED_ENTRIES = 6
MAX_PINNED_BODY_CHARS = 300
SOFT_PINNED_TOKEN_TARGET = 250
MAX_FILE_BYTES = 64 * 1024
SOFT_TIDY_THRESHOLD = 30
CATALOG_MAX_ENTRIES = 80
JOURNAL_MAX_OPS = 200
STALE_UNUSED_DAYS = 90
ARCHIVE_DIR = '_archive'
BACKUP_DIR = '_legacy_backup'

ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{1,63}$')
SCOPE_RE = re.compile(r'^(?:global|project:[0-9a-f]{12})$')
FRONTMATTER_RE = re.compile(r'^\+\+\+\r?\n(.*?)\r?\n\+\+\+\r?\n?(.*)$', re.S)

LEGACY_META_FILES = frozenset({'memory_management_sop.md', 'memory_cleanup_sop.md', 'global_mem_insight.txt'})
LEGACY_DATA_FILES = frozenset({'global_mem.txt'})
PROJECT_LEGACY_RE = re.compile(r'^project_([0-9a-f]{12})_(.+)\.(?:md|txt)$')

_SECRET_PATTERNS = (
    re.compile(r'-----BEGIN (?:[\w ]+ )?PRIVATE KEY-----'),
    re.compile(
        r'\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}'
        r'|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{35}|xox[baprs]-[A-Za-z0-9-]{10,})\b'
    ),
    re.compile(r'\bBearer\s+(?!<)(?!\$)(?!credential://)[A-Za-z0-9._-]{20,}\b', re.I),
    re.compile(r'\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b'),
    re.compile(r'\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^/\s:@]+:[^/\s@]{6,}@', re.I),
    re.compile(
        r'(?:\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|password)\b|密码)\s*[:：=]\s*["\']?'
        r'(?!credential://)(?!\$)(?!%)(?!<)(?!\[REDACTED\])[^\s"\'<>]{12,}',
        re.I,
    ),
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def _parse_iso_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError('invalid_valid_until')
    raw = value.strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw):
        raw = raw + 'T23:59:59Z'
    if raw.endswith(('Z', 'z')):
        raw = raw[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError('invalid_valid_until') from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_iso_utc(value: str | None) -> str:
    if value is None or not str(value).strip():
        return ''
    return _parse_iso_utc(str(value)).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def entry_applicability(
    validity_check: str = '',
    valid_until: str = '',
    *,
    now: datetime | None = None,
) -> str:
    """Deterministic applicability state: expired | recheck | active (never auto-deletes)."""
    if valid_until:
        try:
            until_dt = _parse_iso_utc(valid_until)
            current = now or datetime.now(timezone.utc)
            if until_dt <= current:
                return 'expired'
        except ValueError:
            pass
    if validity_check:
        return 'recheck'
    return 'active'


_SALIENCE_KIND_WEIGHT = {
    'preference': 1.35,
    'project': 1.25,
    'fact': 1.05,
    'playbook': 1.0,
}
_SALIENCE_APP_WEIGHT = {
    'active': 1.0,
    'recheck': 0.85,
    'expired': 0.25,
}
SALIENCE_HALF_LIFE_DAYS = 45.0


def compute_entry_salience(
    *,
    kind: str,
    scope: str,
    applicability: str,
    hit_count: int = 0,
    updated_at: str = '',
    last_used_at: str = '',
    now: datetime | None = None,
    half_life_days: float = SALIENCE_HALF_LIFE_DAYS,
) -> float:
    """ACT-R inspired salience score for derived catalog window ordering (never deletes files)."""
    current = now or datetime.now(timezone.utc)
    timestamps = []
    for raw in (updated_at, last_used_at):
        if raw:
            try:
                timestamps.append(_parse_iso_utc(raw))
            except ValueError:
                pass
    ref_dt = max(timestamps) if timestamps else current
    age_days = max(0.0, (current - ref_dt).total_seconds() / 86400.0)
    kind_w = _SALIENCE_KIND_WEIGHT.get(kind, 1.0)
    scope_w = 1.20 if scope.startswith('project:') else 1.0
    app_w = _SALIENCE_APP_WEIGHT.get(applicability, 1.0)
    freq_boost = 1.0 + 0.35 * math.log1p(max(0, int(hit_count)))
    decay = math.pow(2.0, -age_days / max(1.0, float(half_life_days)))
    return kind_w * scope_w * app_w * freq_boost * decay


def workspace_label(workspace: str | Path | None) -> str:
    """Human-readable display name derived from workspace path (informational only)."""
    if workspace is None:
        return ''
    path = Path(workspace)
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    label = resolved.name or str(resolved).rstrip('\\/').split('\\')[-1].split('/')[-1]
    return label.strip()[:MAX_WORKSPACE_NAME_CHARS]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def project_scope(workspace: str | Path) -> str:
    """Stable private project scope derived from resolved workspace realpath."""
    path = Path(workspace)
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    norm = resolved.rstrip('\\/')
    if sys.platform in ('win32', 'darwin'):
        norm = norm.casefold()
    return 'project:' + hashlib.sha256(norm.encode('utf-8')).hexdigest()[:12]


def slugify_id(kind: str, title: str, existing: set[str] | frozenset[str] = frozenset()) -> str:
    prefix = {'fact': 'fact', 'preference': 'pref', 'playbook': 'playbook', 'project': 'proj'}.get(kind, 'mem')
    ascii_part = re.sub(r'[^a-z0-9]+', '-', title.casefold()).strip('-')[:36].strip('-')
    if not ascii_part:
        ascii_part = hashlib.sha256(title.encode('utf-8')).hexdigest()[:10]
    base = f'{prefix}-{ascii_part}'[:60].rstrip('-')
    if len(base) < 2:
        base = f'{prefix}-{hashlib.sha256(title.encode("utf-8")).hexdigest()[:8]}'
    candidate = base
    suffix = 2
    while candidate in existing:
        tail = f'-{suffix}'
        candidate = base[:64 - len(tail)].rstrip('-') + tail
        suffix += 1
    return candidate


def estimate_body_tokens(text: str) -> int:
    """Lightweight CJK/ASCII-aware token estimate for memory soft targets.

    ASCII characters (paths, commands, URLs, API identifiers) average ~0.30 tokens/char,
    while non-ASCII characters (primarily CJK) average ~1.30 tokens/char.
    """
    if not text:
        return 0
    ascii_count = sum(1 for ch in text if ord(ch) < 128)
    non_ascii_count = len(text) - ascii_count
    return max(1, round(non_ascii_count * 1.3 + ascii_count * 0.3))


def contains_secret(text: str) -> bool:
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def validate_entry_fields(
    *,
    entry_id: str,
    kind: str,
    scope: str,
    title: str,
    summary: str,
    tags: list[str] | tuple[str, ...],
    basis: str,
    body: str,
    pinned: bool = False,
    aliases: list[str] | tuple[str, ...] = (),
    basis_note: str = '',
    validity_check: str = '',
    valid_until: str = '',
    workspace_name: str = '',
    superseded_by: str = '',
    check_secrets: bool = True,
) -> dict:
    if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
        raise ValueError('invalid_memory_id')
    if kind not in KINDS:
        raise ValueError('invalid_memory_kind')
    if not isinstance(scope, str) or not SCOPE_RE.fullmatch(scope):
        raise ValueError('invalid_memory_scope')
    if kind == 'project' and not scope.startswith('project:'):
        raise ValueError('project_kind_requires_project_scope')
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE_CHARS:
        raise ValueError('invalid_memory_title')
    if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > MAX_SUMMARY_CHARS:
        raise ValueError('invalid_memory_summary')
    if not isinstance(tags, (list, tuple)) or len(tags) > MAX_TAGS:
        raise ValueError('invalid_memory_tags')
    clean_tags = []
    seen_tags = set()
    for tag in tags:
        if not isinstance(tag, str) or not tag.strip() or len(tag.strip()) > MAX_TAG_CHARS:
            raise ValueError('invalid_memory_tags')
        norm = tag.strip()
        if '\x00' in norm:
            raise ValueError('invalid_memory_tags')
        key = norm.casefold()
        if key not in seen_tags:
            seen_tags.add(key)
            clean_tags.append(norm)
    if not isinstance(aliases, (list, tuple)) or len(aliases) > MAX_ALIASES:
        raise ValueError('invalid_memory_aliases')
    clean_aliases = []
    seen_aliases = set()
    for alias in aliases:
        if not isinstance(alias, str) or not alias.strip() or len(alias.strip()) > MAX_ALIAS_CHARS:
            raise ValueError('invalid_memory_aliases')
        norm = alias.strip()
        if '\x00' in norm:
            raise ValueError('invalid_memory_aliases')
        key = norm.casefold()
        if key not in seen_aliases:
            seen_aliases.add(key)
            clean_aliases.append(norm)
    if not isinstance(pinned, bool):
        raise ValueError('invalid_memory_pinned')
    if basis not in BASES:
        raise ValueError('invalid_memory_basis')
    if not isinstance(basis_note, str) or len(basis_note.strip()) > MAX_NOTE_CHARS or '\x00' in basis_note:
        raise ValueError('invalid_memory_basis_note')
    if not isinstance(validity_check, str) or len(validity_check.strip()) > MAX_NOTE_CHARS or '\x00' in validity_check:
        raise ValueError('invalid_memory_validity_check')
    norm_until = _normalize_iso_utc(valid_until)
    if not isinstance(workspace_name, str) or len(workspace_name.strip()) > MAX_WORKSPACE_NAME_CHARS or '\x00' in workspace_name:
        raise ValueError('invalid_memory_workspace_name')
    clean_superseded = (superseded_by or '').strip() if isinstance(superseded_by, str) else ''
    if clean_superseded and not ID_RE.fullmatch(clean_superseded):
        raise ValueError('invalid_superseded_by')
    if not isinstance(body, str) or not body.strip():
        raise ValueError('empty_memory_body')
    clean_body = body.replace('\r\n', '\n').replace('\r', '\n').strip()
    if '\x00' in clean_body or '\x00' in title or '\x00' in summary:
        raise ValueError('invalid_memory_content')
    if len(clean_body) > BODY_LIMITS[kind]:
        raise ValueError(f'memory_body_too_long:{len(clean_body)}>{BODY_LIMITS[kind]}')
    if pinned and len(clean_body) > MAX_PINNED_BODY_CHARS:
        raise ValueError(f'pinned_body_too_long:{len(clean_body)}>{MAX_PINNED_BODY_CHARS}')
    clean_basis_note = basis_note.strip()
    clean_validity_check = validity_check.strip()
    clean_workspace_name = workspace_name.strip() if scope.startswith('project:') else ''
    if check_secrets and contains_secret('\n'.join((
        title, summary, ' '.join(clean_tags), ' '.join(clean_aliases),
        clean_basis_note, clean_validity_check, clean_body,
    ))):
        raise ValueError('secret_detected')
    return {
        'id': entry_id,
        'kind': kind,
        'scope': scope,
        'title': title.strip(),
        'summary': summary.strip(),
        'tags': clean_tags,
        'aliases': clean_aliases,
        'pinned': pinned,
        'basis': basis,
        'basis_note': clean_basis_note,
        'validity_check': clean_validity_check,
        'valid_until': norm_until,
        'workspace_name': clean_workspace_name,
        'superseded_by': clean_superseded,
        'body': clean_body,
    }


def render_entry(meta: dict, body: str) -> bytes:
    doc = tomlkit.document()
    for key in ('id', 'kind', 'scope', 'title', 'summary', 'tags', 'basis', 'updated_at'):
        doc[key] = meta[key]
    if meta.get('pinned'):
        doc['pinned'] = True
    if meta.get('aliases'):
        doc['aliases'] = list(meta['aliases'])
    if meta.get('basis_note'):
        doc['basis_note'] = meta['basis_note']
    if meta.get('validity_check'):
        doc['validity_check'] = meta['validity_check']
    if meta.get('valid_until'):
        doc['valid_until'] = meta['valid_until']
    if meta.get('workspace_name'):
        doc['workspace_name'] = meta['workspace_name']
    if meta.get('archived_at'):
        doc['archived_at'] = meta['archived_at']
    if meta.get('archive_reason'):
        doc['archive_reason'] = meta['archive_reason']
    if meta.get('superseded_by'):
        doc['superseded_by'] = meta['superseded_by']
    front = tomlkit.dumps(doc).strip()
    clean_body = body.replace('\r\n', '\n').replace('\r', '\n').strip()
    raw = f'+++\n{front}\n+++\n{clean_body}\n'.encode('utf-8')
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('memory_file_too_large')
    return raw


def parse_entry(raw: bytes, *, expected_id: str | None = None, archived: bool = False) -> dict:
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('memory_file_too_large')
    text = raw.decode('utf-8-sig')
    if '\x00' in text:
        raise ValueError('invalid_memory_content')
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise ValueError('missing_frontmatter')
    meta = tomllib.loads(match.group(1))
    if not isinstance(meta, dict):
        raise ValueError('invalid_frontmatter')
    body = match.group(2)
    entry_id = meta.get('id')
    if expected_id is not None and entry_id != expected_id:
        raise ValueError('memory_id_mismatch')
    validated = validate_entry_fields(
        entry_id=entry_id,
        kind=meta.get('kind', ''),
        scope=meta.get('scope', ''),
        title=meta.get('title', ''),
        summary=meta.get('summary', ''),
        tags=meta.get('tags', []),
        aliases=meta.get('aliases', []),
        pinned=bool(meta.get('pinned', False)),
        basis=meta.get('basis', ''),
        basis_note=meta.get('basis_note', ''),
        validity_check=meta.get('validity_check', ''),
        valid_until=meta.get('valid_until', ''),
        workspace_name=meta.get('workspace_name', ''),
        superseded_by=meta.get('superseded_by', ''),
        body=body,
        check_secrets=False,
    )
    updated_at = meta.get('updated_at')
    if not isinstance(updated_at, str) or not updated_at.strip():
        raise ValueError('invalid_updated_at')
    result = {
        **validated,
        'updated_at': updated_at.strip(),
        'archived': bool(archived),
        'applicability': entry_applicability(validated['validity_check'], validated['valid_until']),
        'sha256': _sha256(raw),
    }
    if isinstance(meta.get('archived_at'), str):
        result['archived_at'] = meta['archived_at']
    if isinstance(meta.get('archive_reason'), str):
        result['archive_reason'] = meta['archive_reason']
    return result


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    from nova.atomic_io import atomic_write_bytes

    atomic_write_bytes(path, data)


def _extract_body_text(raw: bytes | None) -> str:
    if not raw:
        return ''
    match = FRONTMATTER_RE.match(raw.decode('utf-8-sig', errors='replace'))
    return match.group(2).strip() if match else ''


def _preview_diff(before: bytes, after: bytes, label: str) -> str:
    diff = ''.join(difflib.unified_diff(
        before.decode('utf-8', errors='replace').splitlines(keepends=True),
        after.decode('utf-8', errors='replace').splitlines(keepends=True),
        fromfile='before/' + label,
        tofile='after/' + label,
    ))
    return diff if len(diff) <= 12000 else diff[:11960] + '\n[diff truncated]\n'


class Memory:
    """Atomic Markdown durable memory store backed by a disposable SQLite FTS5 cache."""

    _LOCKS_GUARD = threading.Lock()
    _LOCKS: dict[Path, threading.RLock] = {}

    @classmethod
    def _shared_lock(cls, root: Path) -> threading.RLock:
        with cls._LOCKS_GUARD:
            lock = cls._LOCKS.get(root)
            if lock is None:
                lock = threading.RLock()
                cls._LOCKS[root] = lock
            return lock

    def __init__(self, root, *, index_path=None, initialize=True):
        self.root = checked_directory(root, create=initialize)
        self._lock = self._shared_lock(self.root)
        self._synced_signature: tuple | None = None
        if index_path is not None:
            idx = Path(index_path)
            if _is_link(idx) or _is_link(idx.parent):
                raise ValueError(f'Memory index path must not be a link: {idx}')
            self.index_path = idx
            self.journal_path = idx.parent / 'memory_journal.jsonl'
        else:
            self.index_path = self.root / '.memory_index.db'
            self.journal_path = self.root / '.memory_journal.jsonl'
        if _is_link(self.journal_path):
            raise ValueError(f'Memory journal path must not be a link: {self.journal_path}')
        self._last_warnings: list[str] = []
        self._legacy_files: list[str] = []

    @classmethod
    def for_runtime(cls, args, store, *, initialize=True):
        data = getattr(args, 'data_dir', None)
        root = Path(data) if data is not None else temp_root(args, store).parent
        index_path = store.path.parent / 'memory_index.db' if store is not None else None
        return cls(root / 'memory', index_path=index_path, initialize=initialize)

    def _archive_root(self, *, create=False) -> Path:
        target = self.root / ARCHIVE_DIR
        if _is_link(target):
            raise ValueError(f'Memory archive directory must not be a link: {target}')
        if create:
            target.mkdir(exist_ok=True)
            if _is_link(target):
                raise ValueError(f'Memory archive directory must not be a link: {target}')
        return target

    def _entry_path(self, entry_id: str, *, archived: bool = False, allow_missing: bool = False) -> Path:
        if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
            raise ValueError('invalid_memory_id')
        base = self._archive_root(create=False) if archived else self.root
        path = base / f'{entry_id}.md'
        if _is_link(path):
            raise ValueError('link_denied')
        if path.exists():
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('link_denied')
        elif not allow_missing:
            raise FileNotFoundError(entry_id)
        return path

    def _read_disk_entry(self, path: Path, *, expected_id: str | None = None, archived: bool = False) -> dict:
        if _is_link(path):
            raise ValueError('link_denied')
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('link_denied')
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError('memory_file_too_large')
        raw = path.read_bytes()
        return parse_entry(raw, expected_id=expected_id, archived=archived)

    def _open_index(self) -> sqlite3.Connection:
        if _is_link(self.index_path) or _is_link(self.index_path.parent):
            raise ValueError('link_denied')
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            db = sqlite3.connect(self.index_path, isolation_level=None)
            db.row_factory = sqlite3.Row
            self._init_index_schema(db)
            return db
        except sqlite3.DatabaseError:
            self._reset_index_file()
            db = sqlite3.connect(self.index_path, isolation_level=None)
            db.row_factory = sqlite3.Row
            self._init_index_schema(db)
            return db

    def _reset_index_file(self) -> None:
        for suffix in ('', '-wal', '-shm'):
            candidate = Path(str(self.index_path) + suffix)
            try:
                if candidate.exists() and not _is_link(candidate):
                    candidate.unlink()
            except OSError:
                pass

    @staticmethod
    def _init_index_schema(db: sqlite3.Connection) -> None:
        db.execute('PRAGMA busy_timeout=3000')
        db.execute('PRAGMA journal_mode=WAL')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version != INDEX_SCHEMA_VERSION:
            db.execute('DROP TABLE IF EXISTS entries_fts')
            db.execute('DROP TABLE IF EXISTS entries')
        db.execute('''
            CREATE TABLE IF NOT EXISTS entries (
              doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
              id TEXT NOT NULL UNIQUE,
              rel_path TEXT NOT NULL UNIQUE,
              archived INTEGER NOT NULL CHECK(archived IN (0, 1)),
              kind TEXT NOT NULL,
              scope TEXT NOT NULL,
              title TEXT NOT NULL,
              summary TEXT NOT NULL,
              tags_json TEXT NOT NULL,
              aliases_json TEXT NOT NULL DEFAULT '[]',
              pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0, 1)),
              basis TEXT NOT NULL,
              basis_note TEXT NOT NULL DEFAULT '',
              validity_check TEXT NOT NULL DEFAULT '',
              valid_until TEXT NOT NULL DEFAULT '',
              workspace_name TEXT NOT NULL DEFAULT '',
              superseded_by TEXT NOT NULL DEFAULT '',
              updated_at TEXT NOT NULL,
              body TEXT NOT NULL,
              sha256 TEXT NOT NULL,
              mtime_ns INTEGER NOT NULL,
              size INTEGER NOT NULL
            )
        ''')
        db.execute('''
            CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
              title,
              tags,
              summary,
              body,
              content='',
              contentless_delete=1,
              tokenize="unicode61 tokenchars '_-'"
            )
        ''')
        db.execute('''
            CREATE TABLE IF NOT EXISTS entry_stats (
              id TEXT PRIMARY KEY,
              hit_count INTEGER NOT NULL DEFAULT 0,
              last_used_at TEXT NOT NULL DEFAULT ''
            )
        ''')
        if version != INDEX_SCHEMA_VERSION:
            db.execute(f'PRAGMA user_version = {INDEX_SCHEMA_VERSION}')

    def _scan_disk(self) -> tuple[dict[str, tuple[Path, str, bool, int, int]], list[str], list[str]]:
        files: dict[str, tuple[Path, str, bool, int, int]] = {}
        warnings: list[str] = []
        legacy: list[str] = []
        if not self.root.is_dir():
            return files, warnings, legacy
        if _is_link(self.root):
            raise ValueError(f'Memory directory must not be a link: {self.root}')
        dirs: list[tuple[Path, bool]] = [(self.root, False)]
        archive_dir = self.root / ARCHIVE_DIR
        if archive_dir.exists():
            if _is_link(archive_dir):
                warnings.append('linked_archive_dir')
            elif archive_dir.is_dir():
                dirs.append((archive_dir, True))

        for directory, archived in dirs:
            with os.scandir(directory) as entries:
                for item in entries:
                    name = item.name
                    if name.startswith('.') or name == BACKUP_DIR or name == ARCHIVE_DIR:
                        continue
                    path = Path(item.path)
                    if _is_link(path):
                        warnings.append(f'link_denied:{name}')
                        continue
                    if not path.is_file():
                        continue
                    if not archived and (name in LEGACY_META_FILES or name in LEGACY_DATA_FILES):
                        legacy.append(name)
                        continue
                    if not name.endswith('.md'):
                        continue
                    stem = name[:-3]
                    if not ID_RE.fullmatch(stem):
                        if not archived and (name.endswith('_sop.md') or PROJECT_LEGACY_RE.match(name)):
                            legacy.append(name)
                        else:
                            warnings.append(f'invalid_filename:{name}')
                        continue
                    try:
                        info = path.stat()
                    except OSError:
                        warnings.append(f'unreadable:{name}')
                        continue
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        warnings.append(f'link_denied:{name}')
                        continue
                    rel = f'{ARCHIVE_DIR}/{name}' if archived else name
                    files[rel] = (path, stem, archived, info.st_mtime_ns, info.st_size)
        return files, warnings, sorted(legacy)

    def sync(self) -> dict:
        """Reconcile disposable FTS5 index with on-disk Markdown files."""
        with self._lock:
            disk_files, warnings, legacy = self._scan_disk()
            # Resolve duplicate active+archived files deterministically (active wins, warn once).
            active_ids = {stem for (_p, stem, archived, _m, _s) in disk_files.values() if not archived}
            for rel in list(disk_files):
                _path, stem, archived, _mtime, _size = disk_files[rel]
                if archived and stem in active_ids:
                    warnings.append(f'duplicate_active_archived:{stem}')
                    del disk_files[rel]
            try:
                idx_mtime = self.index_path.stat().st_mtime_ns if self.index_path.exists() else None
            except OSError:
                idx_mtime = None
            scan_sig = (
                tuple(sorted((rel, m, s) for rel, (_p, _st, _a, m, s) in disk_files.items())),
                tuple(sorted(set(warnings))),
                tuple(sorted(set(legacy))),
                idx_mtime,
            )
            if idx_mtime is not None and self._synced_signature == scan_sig:
                return {'warnings': list(self._last_warnings), 'legacy_files': list(self._legacy_files)}
            db = self._open_index()
            try:
                existing = {
                    row['rel_path']: (row['doc_id'], row['mtime_ns'], row['size'], row['id'])
                    for row in db.execute('SELECT doc_id, rel_path, mtime_ns, size, id FROM entries').fetchall()
                }
                to_delete = [doc_id for rel, (doc_id, *_rest) in existing.items() if rel not in disk_files]
                to_upsert = []
                for rel, (path, stem, archived, mtime_ns, size) in disk_files.items():
                    prev = existing.get(rel)
                    if prev is not None and prev[1] == mtime_ns and prev[2] == size:
                        continue
                    try:
                        parsed = self._read_disk_entry(path, expected_id=stem, archived=archived)
                    except (OSError, ValueError) as exc:
                        if str(exc) == 'missing_frontmatter' and not archived:
                            legacy.append(path.name)
                        else:
                            warnings.append(f'invalid_entry:{rel}:{exc}')
                        if prev is not None:
                            to_delete.append(prev[0])
                        continue
                    to_upsert.append((rel, parsed, mtime_ns, size))

                if to_delete or to_upsert:
                    db.execute('BEGIN IMMEDIATE')
                    try:
                        for doc_id in to_delete:
                            db.execute('DELETE FROM entries_fts WHERE rowid=?', (doc_id,))
                            db.execute('DELETE FROM entries WHERE doc_id=?', (doc_id,))
                        for rel, entry, mtime_ns, size in to_upsert:
                            # If the same id existed under another path (e.g., active <-> archive), remove old row first.
                            old_rows = db.execute(
                                'SELECT doc_id FROM entries WHERE id=? OR rel_path=?',
                                (entry['id'], rel),
                            ).fetchall()
                            for old in old_rows:
                                db.execute('DELETE FROM entries_fts WHERE rowid=?', (old['doc_id'],))
                                db.execute('DELETE FROM entries WHERE doc_id=?', (old['doc_id'],))
                            cur = db.execute(
                                '''INSERT INTO entries(
                                     id, rel_path, archived, kind, scope, title, summary,
                                     tags_json, aliases_json, pinned, basis, basis_note,
                                     validity_check, valid_until, workspace_name, superseded_by,
                                     updated_at, body, sha256, mtime_ns, size
                                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                                (
                                    entry['id'], rel, int(entry['archived']), entry['kind'], entry['scope'],
                                    entry['title'], entry['summary'],
                                    json.dumps(entry['tags'], ensure_ascii=False),
                                    json.dumps(entry['aliases'], ensure_ascii=False),
                                    int(entry['pinned']), entry['basis'], entry['basis_note'],
                                    entry['validity_check'], entry['valid_until'],
                                    entry['workspace_name'], entry['superseded_by'],
                                    entry['updated_at'], entry['body'], entry['sha256'],
                                    mtime_ns, size,
                                ),
                            )
                            doc_id = cur.lastrowid
                            meta_terms = (entry['id'], *entry['tags'], *entry['aliases'], entry['workspace_name'])
                            db.execute(
                                'INSERT INTO entries_fts(rowid, title, tags, summary, body) VALUES (?,?,?,?,?)',
                                (
                                    doc_id,
                                    index_text(entry['title']),
                                    index_text(' '.join(t for t in meta_terms if t)),
                                    index_text(entry['summary']),
                                    index_text(entry['body']),
                                ),
                            )
                        db.execute('COMMIT')
                    except BaseException:
                        if db.in_transaction:
                            db.execute('ROLLBACK')
                        raise
                self._last_warnings = sorted(set(warnings))
                self._legacy_files = sorted(set(legacy))
                try:
                    new_idx_mtime = self.index_path.stat().st_mtime_ns if self.index_path.exists() else None
                except OSError:
                    new_idx_mtime = None
                self._synced_signature = (
                    tuple(sorted((rel, m, s) for rel, (_p, _st, _a, m, s) in disk_files.items())),
                    tuple(self._last_warnings),
                    tuple(self._legacy_files),
                    new_idx_mtime,
                )
                return {'warnings': list(self._last_warnings), 'legacy_files': list(self._legacy_files)}
            finally:
                db.close()

    def _allowed_scopes(
        self,
        scope: str | None,
        workspace: str | Path | None,
        *,
        allow_cross_project: bool = False,
    ) -> tuple[str, ...] | None:
        if scope == 'all':
            if allow_cross_project or workspace is None:
                return None
            raise ValueError('memory_scope_mismatch')
        if scope == 'projects':
            if allow_cross_project or workspace is None:
                return ('__projects__',)
            raise ValueError('memory_scope_mismatch')
        if scope is None:
            if allow_cross_project or workspace is None:
                return None
            return ('global', project_scope(workspace))
        if scope == 'global':
            return ('global',)
        if scope == 'project':
            if workspace is None:
                raise ValueError('workspace_required_for_project_scope')
            return (project_scope(workspace),)
        if SCOPE_RE.fullmatch(scope):
            if not allow_cross_project and workspace is not None and scope != 'global' and scope != project_scope(workspace):
                raise ValueError('memory_scope_mismatch')
            return (scope,)
        raise ValueError('invalid_memory_scope')

    @staticmethod
    def _row_to_item(row, *, include_body: bool = False, query: str | None = None) -> dict:
        tags = json.loads(row['tags_json'])
        aliases = json.loads(row['aliases_json'])
        validity_check = row['validity_check'] or ''
        valid_until = row['valid_until'] or ''
        item = {
            'id': row['id'],
            'kind': row['kind'],
            'scope': row['scope'],
            'title': row['title'],
            'summary': row['summary'],
            'tags': tags,
            'aliases': aliases,
            'pinned': bool(row['pinned']),
            'basis': row['basis'],
            'basis_note': row['basis_note'] or '',
            'validity_check': validity_check,
            'valid_until': valid_until,
            'applicability': entry_applicability(validity_check, valid_until),
            'workspace_name': row['workspace_name'] or '',
            'superseded_by': row['superseded_by'] or '',
            'archived': bool(row['archived']),
            'updated_at': row['updated_at'],
            'sha256': row['sha256'],
            'hit_count': int(row['hit_count']) if 'hit_count' in row.keys() and row['hit_count'] is not None else 0,
            'last_used_at': (row['last_used_at'] or '') if 'last_used_at' in row.keys() else '',
        }
        if include_body:
            item['body'] = row['body']
        elif query:
            combined = f"{row['title']} — {row['summary']} {row['body']}"
            item['snippet'] = centered_snippet(combined, query, 200)
        return item

    def search(
        self,
        query: str | None = None,
        *,
        scope: str | None = None,
        workspace: str | Path | None = None,
        kind: str | None = None,
        include_archived: bool = False,
        limit: int = 20,
        allow_cross_project: bool = False,
    ) -> dict:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError('invalid_search_limit')
        if kind is not None and kind not in KINDS:
            raise ValueError('invalid_memory_kind')
        if query is not None and (not isinstance(query, str) or len(query) > 200):
            raise ValueError('invalid_search_query')
        allowed_scopes = self._allowed_scopes(scope, workspace, allow_cross_project=allow_cross_project)
        self.sync()
        cleaned = query.strip() if query else ''
        db = self._open_index()
        try:
            where = []
            params: list = []
            if not include_archived:
                where.append('e.archived = 0')
            if allowed_scopes == ('__projects__',):
                where.append("e.scope LIKE 'project:%'")
            elif allowed_scopes is not None:
                placeholders = ','.join('?' for _ in allowed_scopes)
                where.append(f'e.scope IN ({placeholders})')
                params.extend(allowed_scopes)
            if kind is not None:
                where.append('e.kind = ?')
                params.append(kind)
            clause = ' AND '.join(where) if where else '1=1'

            rows = []
            if cleaned:
                strict_expr = compile_fts_query(cleaned)
                relaxed_expr = compile_fts_relaxed_query(cleaned)
                exprs: list[str] = []
                for expr in (strict_expr, relaxed_expr):
                    if expr and expr not in exprs:
                        exprs.append(expr)
                for expr in exprs:
                    rows = db.execute(
                        f'''SELECT e.*, COALESCE(s.hit_count, 0) AS hit_count,
                                   COALESCE(s.last_used_at, '') AS last_used_at
                            FROM entries_fts
                            JOIN entries e ON e.doc_id = entries_fts.rowid
                            LEFT JOIN entry_stats s ON s.id = e.id
                            WHERE {clause} AND entries_fts MATCH ?
                            ORDER BY bm25(entries_fts, 8.0, 5.0, 3.0, 1.0), e.pinned DESC, e.updated_at DESC, e.id
                            LIMIT ?''',
                        (*params, expr, limit),
                    ).fetchall()
                    if rows:
                        break
                if not rows:
                    # 0-hit substring fallback for mid-token or punctuation queries.
                    needle = cleaned.casefold()
                    candidates = db.execute(
                        f'''SELECT e.*, COALESCE(s.hit_count, 0) AS hit_count,
                                   COALESCE(s.last_used_at, '') AS last_used_at
                            FROM entries e LEFT JOIN entry_stats s ON s.id = e.id
                            WHERE {clause} ORDER BY e.pinned DESC, e.updated_at DESC, e.id''',
                        params,
                    ).fetchall()
                    for row in candidates:
                        hay = (
                            f"{row['id']}\n{row['title']}\n{row['tags_json']}\n{row['aliases_json']}\n"
                            f"{row['workspace_name']}\n{row['summary']}\n{row['body']}"
                        ).casefold()
                        if needle in hay:
                            rows.append(row)
                            if len(rows) >= limit:
                                break
            else:
                rows = db.execute(
                    f'''SELECT e.*, COALESCE(s.hit_count, 0) AS hit_count,
                               COALESCE(s.last_used_at, '') AS last_used_at
                        FROM entries e LEFT JOIN entry_stats s ON s.id = e.id
                        WHERE {clause}
                        ORDER BY e.pinned DESC, (e.scope != 'global') DESC, e.kind, e.updated_at DESC, e.id
                        LIMIT ?''',
                    (*params, limit),
                ).fetchall()

            count_scopes = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
            if count_scopes is None:
                active_count = db.execute('SELECT COUNT(*) FROM entries WHERE archived=0').fetchone()[0]
            else:
                c_ph = ','.join('?' for _ in count_scopes)
                active_count = db.execute(
                    f'SELECT COUNT(*) FROM entries WHERE archived=0 AND scope IN ({c_ph})',
                    count_scopes,
                ).fetchone()[0]
            return {
                'entries': [self._row_to_item(r, query=cleaned or None) for r in rows],
                'active_count': active_count,
                'consider_tidy': active_count > SOFT_TIDY_THRESHOLD,
            }
        finally:
            db.close()

    def _record_usage(self, entry_ids: list[str]) -> dict[str, tuple[int, str]]:
        if not entry_ids:
            return {}
        now = _now_iso()
        db = self._open_index()
        try:
            db.execute('BEGIN IMMEDIATE')
            try:
                for eid in entry_ids:
                    db.execute(
                        '''INSERT INTO entry_stats(id, hit_count, last_used_at) VALUES (?, 1, ?)
                           ON CONFLICT(id) DO UPDATE SET hit_count = hit_count + 1, last_used_at = excluded.last_used_at''',
                        (eid, now),
                    )
                db.execute('COMMIT')
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise
            return self._read_stats(db, entry_ids)
        finally:
            db.close()

    @staticmethod
    def _read_stats(db: sqlite3.Connection, entry_ids: list[str]) -> dict[str, tuple[int, str]]:
        if not entry_ids:
            return {}
        placeholders = ','.join('?' for _ in entry_ids)
        rows = db.execute(
            f'SELECT id, hit_count, last_used_at FROM entry_stats WHERE id IN ({placeholders})',
            entry_ids,
        ).fetchall()
        return {r['id']: (int(r['hit_count']), r['last_used_at'] or '') for r in rows}

    def get(
        self,
        ids: list[str] | tuple[str, ...],
        *,
        workspace: str | Path | None = None,
        record_usage: bool = True,
        allow_cross_project: bool = False,
    ) -> dict:
        if not isinstance(ids, (list, tuple)) or not 1 <= len(ids) <= 10:
            raise ValueError('invalid_memory_ids')
        allowed_scopes = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
        self.sync()
        results = []
        found_ids: list[str] = []
        usage_ids: list[str] = []
        for entry_id in ids:
            if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
                results.append({'id': str(entry_id), 'found': False, 'error': 'invalid_memory_id'})
                continue
            found = None
            for archived in (False, True):
                try:
                    path = self._entry_path(entry_id, archived=archived)
                    entry = self._read_disk_entry(path, expected_id=entry_id, archived=archived)
                    if allowed_scopes is not None and entry['scope'] not in allowed_scopes:
                        found = {'id': entry_id, 'found': False, 'error': 'memory_scope_mismatch'}
                    else:
                        found = {'found': True, **entry}
                        found_ids.append(entry_id)
                        if not archived:
                            usage_ids.append(entry_id)
                    break
                except FileNotFoundError:
                    continue
                except ValueError as exc:
                    found = {'id': entry_id, 'found': False, 'error': str(exc)}
                    break
            results.append(found or {'id': entry_id, 'found': False, 'error': 'not_found'})

        stats: dict[str, tuple[int, str]] = {}
        unique_found = list(dict.fromkeys(found_ids))
        unique_usage = list(dict.fromkeys(usage_ids))
        if unique_found:
            if record_usage and unique_usage:
                stats = self._record_usage(unique_usage)
                missing = [eid for eid in unique_found if eid not in stats]
                if missing:
                    db = self._open_index()
                    try:
                        stats.update(self._read_stats(db, missing))
                    finally:
                        db.close()
            else:
                db = self._open_index()
                try:
                    stats = self._read_stats(db, unique_found)
                finally:
                    db.close()
        for item in results:
            if item.get('found'):
                hits, last_used = stats.get(item['id'], (0, ''))
                item['hit_count'] = hits
                item['last_used_at'] = last_used
        return {'entries': results}

    def find_similar(
        self,
        title: str,
        summary: str = '',
        tags: list[str] | tuple[str, ...] = (),
        *,
        exclude_id: str | None = None,
        workspace: str | Path | None = None,
        allow_cross_project: bool = False,
        limit: int = 3,
    ) -> list[dict]:
        terms = relaxed_terms(' '.join((title, summary, ' '.join(tags))))
        if not terms:
            return []
        or_parts = []
        for term in terms[:16]:
            if _CJK_RE.search(term):
                or_parts.append(f'"{" ".join(term)}"')
            else:
                escaped = term.replace('"', '""')
                or_parts.append(f'"{escaped}"')
        match_expr = ' OR '.join(or_parts)
        allowed = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
        self.sync()
        db = self._open_index()
        try:
            where = ['e.archived = 0']
            params: list = []
            if exclude_id:
                where.append('e.id != ?')
                params.append(exclude_id)
            if allowed is not None:
                placeholders = ','.join('?' for _ in allowed)
                where.append(f'e.scope IN ({placeholders})')
                params.extend(allowed)
            rows = db.execute(
                f'''SELECT e.id, e.kind, e.scope, e.title, e.summary, e.sha256
                    FROM entries_fts JOIN entries e ON e.doc_id = entries_fts.rowid
                    WHERE {' AND '.join(where)} AND entries_fts MATCH ?
                    ORDER BY bm25(entries_fts, 8.0, 5.0, 3.0, 1.0)
                    LIMIT ?''',
                (*params, match_expr, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []
        finally:
            db.close()

    def _resolve_write_scope(
        self,
        scope: str | None,
        kind: str,
        workspace: str | Path | None,
        *,
        allow_cross_project: bool = False,
    ) -> str:
        if scope is None:
            if kind == 'project':
                if workspace is None:
                    raise ValueError('workspace_required_for_project_scope')
                return project_scope(workspace)
            return 'global'
        if scope == 'global':
            if kind == 'project':
                raise ValueError('project_kind_requires_project_scope')
            return 'global'
        if scope == 'project':
            if workspace is None:
                raise ValueError('workspace_required_for_project_scope')
            return project_scope(workspace)
        if SCOPE_RE.fullmatch(scope):
            if not allow_cross_project and workspace is not None and scope != 'global' and scope != project_scope(workspace):
                raise ValueError('memory_scope_mismatch')
            return scope
        raise ValueError('invalid_memory_scope')

    def _pinned_count(self, scope: str, *, exclude_id: str | None = None) -> int:
        self.sync()
        db = self._open_index()
        try:
            params: list = []
            where = ['archived = 0 AND pinned = 1']
            if exclude_id:
                where.append('id != ?')
                params.append(exclude_id)
            if scope == 'global':
                rows = db.execute(
                    f"SELECT scope, COUNT(*) AS cnt FROM entries WHERE {' AND '.join(where)} GROUP BY scope",
                    params,
                ).fetchall()
                counts = {r['scope']: int(r['cnt']) for r in rows}
                global_cnt = counts.get('global', 0)
                max_proj = max((cnt for sc, cnt in counts.items() if sc != 'global'), default=0)
                return global_cnt + max_proj
            where.append('scope IN (?, ?)')
            params.extend(('global', scope))
            return db.execute(f"SELECT COUNT(*) FROM entries WHERE {' AND '.join(where)}", params).fetchone()[0]
        finally:
            db.close()

    def _prepare_write(
        self,
        args: dict,
        *,
        workspace: str | Path | None = None,
        allow_cross_project: bool = False,
        timestamp: str | None = None,
    ) -> dict:
        action = args.get('action')
        if action not in ('create', 'update', 'archive', 'restore'):
            raise ValueError('invalid_memory_action')
        allowed_scopes = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
        stamp = timestamp if timestamp is not None else _now_iso()

        if action == 'create':
            kind = args.get('kind')
            scope = self._resolve_write_scope(
                args.get('scope'), kind or '', workspace, allow_cross_project=allow_cross_project
            )
            title = args.get('title', '')
            summary = args.get('summary', '')
            tags = args.get('tags', [])
            aliases = args.get('aliases', [])
            pinned = bool(args.get('pinned', False))
            basis = args.get('basis', 'verified')
            basis_note = args.get('basis_note', '')
            validity_check = args.get('validity_check', '')
            valid_until = args.get('valid_until', '')
            ws_name = args.get('workspace_name')
            if ws_name is None and scope.startswith('project:') and workspace is not None:
                ws_name = workspace_label(workspace)
            body = args.get('body', '')
            existing_ids = {p.stem for p in self.root.glob('*.md')}
            archive_dir = self._archive_root(create=False)
            if archive_dir.is_dir():
                existing_ids |= {p.stem for p in archive_dir.glob('*.md')}
            entry_id = args.get('id') or slugify_id(kind or 'fact', title, existing_ids)
            validated = validate_entry_fields(
                entry_id=entry_id, kind=kind, scope=scope, title=title,
                summary=summary, tags=tags, aliases=aliases, pinned=pinned,
                basis=basis, basis_note=basis_note, validity_check=validity_check,
                valid_until=valid_until, workspace_name=ws_name or '',
                body=body, check_secrets=True,
            )
            if validated['pinned'] and self._pinned_count(scope) >= MAX_PINNED_ENTRIES:
                raise ValueError(f'pinned_limit_exceeded:{MAX_PINNED_ENTRIES}')
            active_path = self._entry_path(entry_id, archived=False, allow_missing=True)
            archived_path = self._entry_path(entry_id, archived=True, allow_missing=True)
            if active_path.exists() or archived_path.exists():
                raise ValueError('already_exists')
            meta = {**validated, 'updated_at': stamp}
            after_bytes = render_entry(meta, validated['body'])
            similar = self.find_similar(
                validated['title'], validated['summary'],
                [*validated['tags'], *validated['aliases']], workspace=workspace,
            )
            return {
                'action': 'create',
                'id': entry_id,
                'path': active_path,
                'before_archived': False,
                'after_archived': False,
                'before_bytes': b'',
                'after_bytes': after_bytes,
                'before_sha256': None,
                'after_sha256': _sha256(after_bytes),
                'meta': meta,
                'similar_existing': similar,
            }

        entry_id = args.get('id')
        expected_sha = args.get('expected_sha256')
        if not isinstance(expected_sha, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha):
            raise ValueError('expected_sha256_required')

        if action == 'restore':
            archive_path = self._entry_path(entry_id, archived=True)
            active_path = self._entry_path(entry_id, archived=False, allow_missing=True)
            if active_path.exists():
                raise ValueError('already_exists')
            before_bytes = archive_path.read_bytes()
            current = parse_entry(before_bytes, expected_id=entry_id, archived=True)
            if allowed_scopes is not None and current['scope'] not in allowed_scopes:
                raise ValueError('memory_scope_mismatch')
            if current['sha256'] != expected_sha:
                raise ValueError('hash_conflict')
            pinned = bool(args.get('pinned', current['pinned']))
            if pinned and self._pinned_count(current['scope'], exclude_id=entry_id) >= MAX_PINNED_ENTRIES:
                pinned = False
            validated = validate_entry_fields(
                entry_id=current['id'],
                kind=current['kind'],
                scope=current['scope'],
                title=current['title'],
                summary=current['summary'],
                tags=current['tags'],
                aliases=current['aliases'],
                pinned=pinned,
                basis=current['basis'],
                basis_note=current['basis_note'],
                validity_check=current['validity_check'],
                valid_until=current['valid_until'],
                workspace_name=current['workspace_name'],
                body=current['body'],
                check_secrets=True,
            )
            reason = (args.get('reason') or '').strip()[:300]
            if reason and contains_secret(reason):
                raise ValueError('secret_detected')
            meta = {**validated, 'updated_at': stamp}
            after_bytes = render_entry(meta, validated['body'])
            return {
                'action': 'restore',
                'id': entry_id,
                'path': active_path,
                'archive_path': archive_path,
                'before_archived': True,
                'after_archived': False,
                'before_bytes': before_bytes,
                'after_bytes': after_bytes,
                'before_sha256': current['sha256'],
                'after_sha256': _sha256(after_bytes),
                'meta': meta,
                'reason': reason,
                'similar_existing': [],
            }

        active_path = self._entry_path(entry_id, archived=False)
        before_bytes = active_path.read_bytes()
        current = parse_entry(before_bytes, expected_id=entry_id, archived=False)
        if allowed_scopes is not None and current['scope'] not in allowed_scopes:
            raise ValueError('memory_scope_mismatch')
        if current['sha256'] != expected_sha:
            raise ValueError('hash_conflict')

        if action == 'update':
            kind = args.get('kind', current['kind'])
            scope = self._resolve_write_scope(
                args.get('scope', current['scope']), kind, workspace,
                allow_cross_project=allow_cross_project,
            )
            if scope != current['scope']:
                raise ValueError('memory_scope_immutable')
            pinned = bool(args.get('pinned', current['pinned']))
            if pinned and not current['pinned'] and self._pinned_count(scope, exclude_id=entry_id) >= MAX_PINNED_ENTRIES:
                raise ValueError(f'pinned_limit_exceeded:{MAX_PINNED_ENTRIES}')
            ws_name = args.get('workspace_name', current['workspace_name'])
            if not ws_name and scope.startswith('project:') and workspace is not None and scope == project_scope(workspace):
                ws_name = workspace_label(workspace)
            validated = validate_entry_fields(
                entry_id=entry_id,
                kind=kind,
                scope=scope,
                title=args.get('title', current['title']),
                summary=args.get('summary', current['summary']),
                tags=args.get('tags', current['tags']),
                aliases=args.get('aliases', current['aliases']),
                pinned=pinned,
                basis=args.get('basis', current['basis']),
                basis_note=args.get('basis_note', current['basis_note']),
                validity_check=args.get('validity_check', current['validity_check']),
                valid_until=args.get('valid_until', current['valid_until']),
                workspace_name=ws_name or '',
                body=args.get('body', current['body']),
                check_secrets=True,
            )
            meta = {**validated, 'updated_at': stamp}
            after_bytes = render_entry(meta, validated['body'])
            similar = self.find_similar(
                validated['title'], validated['summary'],
                [*validated['tags'], *validated['aliases']],
                exclude_id=entry_id, workspace=workspace,
            )
            return {
                'action': 'update',
                'id': entry_id,
                'path': active_path,
                'before_archived': False,
                'after_archived': False,
                'before_bytes': before_bytes,
                'after_bytes': after_bytes,
                'before_sha256': current['sha256'],
                'after_sha256': _sha256(after_bytes),
                'meta': meta,
                'reason': (args.get('reason') or '').strip()[:300],
                'similar_existing': similar,
            }

        # action == 'archive'
        reason = (args.get('reason') or '').strip()[:300]
        if reason and contains_secret(reason):
            raise ValueError('secret_detected')
        superseded_by = (args.get('superseded_by') or '').strip() if isinstance(args.get('superseded_by'), str) else ''
        if superseded_by:
            if not ID_RE.fullmatch(superseded_by) or superseded_by == entry_id:
                raise ValueError('invalid_superseded_by')
            try:
                sup_path = self._entry_path(superseded_by, archived=False)
                sup_entry = self._read_disk_entry(sup_path, expected_id=superseded_by, archived=False)
            except (FileNotFoundError, ValueError) as exc:
                raise ValueError('superseded_target_not_found') from exc
            if allowed_scopes is not None and sup_entry['scope'] not in allowed_scopes:
                raise ValueError('memory_scope_mismatch')
        archive_path = self._entry_path(entry_id, archived=True, allow_missing=True)
        meta = {
            'id': current['id'],
            'kind': current['kind'],
            'scope': current['scope'],
            'title': current['title'],
            'summary': current['summary'],
            'tags': current['tags'],
            'aliases': current['aliases'],
            'pinned': False,
            'basis': current['basis'],
            'basis_note': current['basis_note'],
            'validity_check': current['validity_check'],
            'valid_until': current['valid_until'],
            'workspace_name': current['workspace_name'],
            'updated_at': current['updated_at'],
            'archived_at': stamp,
            **({'archive_reason': reason} if reason else {}),
            **({'superseded_by': superseded_by} if superseded_by else {}),
        }
        after_bytes = render_entry(meta, current['body'])
        return {
            'action': 'archive',
            'id': entry_id,
            'path': active_path,
            'archive_path': archive_path,
            'before_archived': False,
            'after_archived': True,
            'before_bytes': before_bytes,
            'after_bytes': after_bytes,
            'before_sha256': current['sha256'],
            'after_sha256': _sha256(after_bytes),
            'meta': meta,
            'reason': reason,
            'superseded_by': superseded_by,
            'similar_existing': [],
        }

    def _read_journal_raw(self) -> list[dict]:
        if _is_link(self.journal_path) or not self.journal_path.is_file():
            return []
        records: list[dict] = []
        try:
            for line in self.journal_path.read_text(encoding='utf-8').splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict) and item.get('op_id'):
                        records.append(item)
                except ValueError:
                    continue
        except OSError:
            return []
        return records

    def _append_journal(self, record: dict) -> str:
        if _is_link(self.journal_path) or _is_link(self.journal_path.parent):
            raise ValueError('link_denied')
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        existing = self._read_journal_raw()
        existing.append(record)
        if len(existing) > JOURNAL_MAX_OPS:
            existing = existing[-JOURNAL_MAX_OPS:]
        payload = ('\n'.join(json.dumps(item, ensure_ascii=False) for item in existing) + '\n').encode('utf-8')
        _atomic_write_bytes(self.journal_path, payload)
        return record['op_id']

    def _current_disk_state(self, entry_id: str) -> tuple[Path | None, bool, str | None, bytes]:
        for archived in (False, True):
            try:
                path = self._entry_path(entry_id, archived=archived)
                raw = path.read_bytes()
                return path, archived, _sha256(raw), raw
            except FileNotFoundError:
                continue
        return None, False, None, b''

    def preview_write(
        self,
        args: dict,
        *,
        workspace: str | Path | None = None,
        allow_cross_project: bool = False,
    ) -> dict:
        with self._lock:
            # Preview snapshots must be deterministic across approval/review latency
            # so snapshot(tool, args, ctx) never falsely flags approval_stale.
            plan = self._prepare_write(
                args, workspace=workspace, allow_cross_project=allow_cross_project,
                timestamp='<pending>',
            )
            self.sync()
            allowed_scopes = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
            active_count = self._active_count(allowed_scopes)
            before_body = _extract_body_text(plan['before_bytes'])
            after_body = _extract_body_text(plan['after_bytes'])
            before_tokens = estimate_body_tokens(before_body)
            after_tokens = estimate_body_tokens(after_body)
            soft_target_tokens = (
                SOFT_PINNED_TOKEN_TARGET if plan['meta'].get('pinned')
                else SOFT_TOKEN_TARGETS[plan['meta']['kind']]
            )
            preview = {
                'action': plan['action'],
                'id': plan['id'],
                'scope': plan['meta']['scope'],
                'kind': plan['meta']['kind'],
                'title': plan['meta']['title'],
                'summary': plan['meta']['summary'],
                'tags': list(plan['meta'].get('tags', ())),
                'aliases': list(plan['meta'].get('aliases', ())),
                'pinned': bool(plan['meta'].get('pinned', False)),
                'basis': plan['meta'].get('basis', ''),
                'basis_note': plan['meta'].get('basis_note', ''),
                'validity_check': plan['meta'].get('validity_check', ''),
                'valid_until': plan['meta'].get('valid_until', ''),
                'before_sha256': plan['before_sha256'],
                'after_sha256': plan['after_sha256'],
                'body_chars': len(after_body),
                'body_chars_delta': len(after_body) - len(before_body),
                'body_tokens': after_tokens,
                'body_tokens_delta': after_tokens - before_tokens,
                'soft_target_tokens': soft_target_tokens,
                'over_soft_target': after_tokens > soft_target_tokens,
                'diff': _preview_diff(plan['before_bytes'], plan['after_bytes'], f"{plan['id']}.md"),
                'similar_existing': plan['similar_existing'],
                'active_count': active_count,
                'consider_tidy': active_count > SOFT_TIDY_THRESHOLD,
            }
            if plan['action'] == 'archive':
                preview['reason'] = plan.get('reason', '')
                if plan.get('superseded_by'):
                    preview['superseded_by'] = plan['superseded_by']
            return preview

    def apply_write(
        self,
        args: dict,
        *,
        workspace: str | Path | None = None,
        actor: str = 'agent',
        allow_cross_project: bool = False,
    ) -> dict:
        with self._lock:
            plan = self._prepare_write(args, workspace=workspace, allow_cross_project=allow_cross_project)
            if plan['action'] in ('create', 'update'):
                _atomic_write_bytes(plan['path'], plan['after_bytes'])
            elif plan['action'] == 'archive':
                self._archive_root(create=True)
                _atomic_write_bytes(plan['archive_path'], plan['after_bytes'])
                plan['path'].unlink()
            else:  # restore
                _atomic_write_bytes(plan['path'], plan['after_bytes'])
                plan['archive_path'].unlink()
            self.sync()
            op_id = 'mop_' + uuid4().hex[:12]
            self._append_journal({
                'op_id': op_id,
                'timestamp': _now_iso(),
                'actor': actor,
                'action': plan['action'],
                'id': plan['id'],
                'title': plan['meta']['title'],
                'scope': plan['meta']['scope'],
                'reason': plan.get('reason', ''),
                'before_archived': plan['before_archived'],
                'after_archived': plan['after_archived'],
                'before_sha256': plan['before_sha256'],
                'after_sha256': plan['after_sha256'],
                'before_text': plan['before_bytes'].decode('utf-8') if plan['before_bytes'] else None,
                'after_text': plan['after_bytes'].decode('utf-8'),
                'reverts_op_id': None,
            })
            allowed_scopes = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
            active_count = self._active_count(allowed_scopes)
            return {
                'status': {
                    'create': 'created', 'update': 'updated',
                    'archive': 'archived', 'restore': 'restored',
                }[plan['action']],
                'op_id': op_id,
                'id': plan['id'],
                'kind': plan['meta']['kind'],
                'scope': plan['meta']['scope'],
                'title': plan['meta']['title'],
                'pinned': bool(plan['meta'].get('pinned', False)),
                'sha256': plan['after_sha256'],
                'active_count': active_count,
                'consider_tidy': active_count > SOFT_TIDY_THRESHOLD,
            }

    def delete_permanently(
        self,
        entry_id: str,
        expected_sha256: str,
        *,
        workspace: str | Path | None = None,
        actor: str = 'user',
        allow_cross_project: bool = False,
    ) -> dict:
        """Host/UI-only permanent deletion; recorded in journal for reversible undo."""
        with self._lock:
            if not isinstance(expected_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_sha256):
                raise ValueError('expected_sha256_required')
            allowed_scopes = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
            path, archived, cur_sha, before_bytes = self._current_disk_state(entry_id)
            if path is None:
                raise FileNotFoundError(entry_id)
            current = parse_entry(before_bytes, expected_id=entry_id, archived=archived)
            if allowed_scopes is not None and current['scope'] not in allowed_scopes:
                raise ValueError('memory_scope_mismatch')
            if cur_sha != expected_sha256:
                raise ValueError('hash_conflict')
            path.unlink()
            self.sync()
            db = self._open_index()
            try:
                db.execute('DELETE FROM entry_stats WHERE id=?', (entry_id,))
            finally:
                db.close()
            op_id = 'mop_' + uuid4().hex[:12]
            self._append_journal({
                'op_id': op_id,
                'timestamp': _now_iso(),
                'actor': actor,
                'action': 'delete',
                'id': entry_id,
                'title': current['title'],
                'scope': current['scope'],
                'reason': '',
                'before_archived': archived,
                'after_archived': False,
                'before_sha256': cur_sha,
                'after_sha256': None,
                'before_text': before_bytes.decode('utf-8'),
                'after_text': None,
                'reverts_op_id': None,
            })
            return {
                'status': 'deleted',
                'op_id': op_id,
                'id': entry_id,
                'active_count': self._active_count(),
            }

    def history(
        self,
        *,
        entry_id: str | None = None,
        limit: int = 30,
        workspace: str | Path | None = None,
        allow_cross_project: bool = True,
    ) -> list[dict]:
        """Return newest-first journal entries with diff summaries and live undoability."""
        with self._lock:
            records = self._read_journal_raw()
            allowed = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
            filtered = []
            for rec in reversed(records):
                if entry_id and rec.get('id') != entry_id:
                    continue
                if allowed is not None and rec.get('scope') not in allowed:
                    continue
                filtered.append(rec)
                if len(filtered) >= limit:
                    break
            state_cache: dict[str, tuple[bool, str | None]] = {}
            out = []
            for rec in filtered:
                eid = rec['id']
                if eid not in state_cache:
                    _p, is_arch, cur_sha, _raw = self._current_disk_state(eid)
                    state_cache[eid] = (is_arch, cur_sha)
                cur_arch, cur_sha = state_cache[eid]
                after_sha = rec.get('after_sha256')
                if after_sha is None:
                    can_undo = cur_sha is None
                else:
                    can_undo = (cur_sha == after_sha and cur_arch == bool(rec.get('after_archived')))
                before_b = (rec.get('before_text') or '').encode('utf-8')
                after_b = (rec.get('after_text') or '').encode('utf-8')
                out.append({
                    'op_id': rec['op_id'],
                    'timestamp': rec.get('timestamp', ''),
                    'actor': rec.get('actor', 'agent'),
                    'action': rec.get('action', ''),
                    'id': eid,
                    'title': rec.get('title', ''),
                    'scope': rec.get('scope', 'global'),
                    'reason': rec.get('reason', ''),
                    'before_sha256': rec.get('before_sha256'),
                    'after_sha256': after_sha,
                    'reverts_op_id': rec.get('reverts_op_id'),
                    'can_undo': can_undo,
                    'diff': _preview_diff(before_b, after_b, f'{eid}.md'),
                })
            return out

    def undo_operation(
        self,
        op_id: str,
        *,
        workspace: str | Path | None = None,
        actor: str = 'user',
        allow_cross_project: bool = False,
    ) -> dict:
        """Atomically reverse one journaled memory mutation if the entry has not diverged."""
        with self._lock:
            records = self._read_journal_raw()
            target = next((r for r in reversed(records) if r.get('op_id') == op_id), None)
            if target is None:
                raise ValueError('journal_op_not_found')
            allowed = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
            if allowed is not None and target.get('scope') not in allowed:
                raise ValueError('memory_scope_mismatch')
            entry_id = target['id']
            cur_path, cur_archived, cur_sha, cur_bytes = self._current_disk_state(entry_id)
            expected_after_sha = target.get('after_sha256')
            expected_after_arch = bool(target.get('after_archived'))
            if expected_after_sha is None:
                if cur_sha is not None:
                    raise ValueError('undo_conflict')
            elif cur_sha != expected_after_sha or cur_archived != expected_after_arch:
                raise ValueError('undo_conflict')

            before_text = target.get('before_text')
            before_archived = bool(target.get('before_archived'))
            if before_text is None:
                if cur_path is not None and cur_path.exists():
                    cur_path.unlink()
                restored_bytes = b''
                restored_sha = None
            else:
                restored_bytes = before_text.encode('utf-8')
                if not before_archived:
                    parsed_before = parse_entry(restored_bytes, expected_id=entry_id, archived=False)
                    if parsed_before['pinned'] and self._pinned_count(parsed_before['scope'], exclude_id=entry_id) >= MAX_PINNED_ENTRIES:
                        raise ValueError(f'pinned_limit_exceeded:{MAX_PINNED_ENTRIES}')
                if before_archived:
                    self._archive_root(create=True)
                dest = self._entry_path(entry_id, archived=before_archived, allow_missing=True)
                _atomic_write_bytes(dest, restored_bytes)
                if cur_path is not None and cur_path != dest and cur_path.exists():
                    cur_path.unlink()
                restored_sha = _sha256(restored_bytes)
            self.sync()
            new_op_id = 'mop_' + uuid4().hex[:12]
            self._append_journal({
                'op_id': new_op_id,
                'timestamp': _now_iso(),
                'actor': actor,
                'action': 'undo',
                'id': entry_id,
                'title': target.get('title', ''),
                'scope': target.get('scope', 'global'),
                'reason': f'Undo {op_id}',
                'before_archived': cur_archived,
                'after_archived': before_archived if before_text is not None else False,
                'before_sha256': cur_sha,
                'after_sha256': restored_sha,
                'before_text': cur_bytes.decode('utf-8') if cur_bytes else None,
                'after_text': before_text,
                'reverts_op_id': op_id,
            })
            return {
                'status': 'undone',
                'op_id': new_op_id,
                'reverted_op_id': op_id,
                'id': entry_id,
                'sha256': restored_sha,
                'archived': before_archived if before_text is not None else False,
                'active_count': self._active_count(allowed),
            }

    def _active_count(self, allowed_scopes: tuple[str, ...] | None = None) -> int:
        db = self._open_index()
        try:
            if allowed_scopes is None:
                return db.execute('SELECT COUNT(*) FROM entries WHERE archived=0').fetchone()[0]
            if allowed_scopes == ('__projects__',):
                return db.execute("SELECT COUNT(*) FROM entries WHERE archived=0 AND scope LIKE 'project:%'").fetchone()[0]
            placeholders = ','.join('?' for _ in allowed_scopes)
            return db.execute(
                f'SELECT COUNT(*) FROM entries WHERE archived=0 AND scope IN ({placeholders})',
                allowed_scopes,
            ).fetchone()[0]
        finally:
            db.close()

    def catalog_entries(self, *, workspace: str | Path | None = None) -> dict:
        """Compact active-entry directory for session-folded context injection."""
        allowed = self._allowed_scopes(None, workspace)
        sync_info = self.sync()
        db = self._open_index()
        try:
            where = ['archived = 0']
            params: list = []
            if allowed is not None:
                placeholders = ','.join('?' for _ in allowed)
                where.append(f'scope IN ({placeholders})')
                params.extend(allowed)
            rows = db.execute(
                f'''SELECT e.id, e.kind, e.scope, e.title, e.summary, e.tags_json, e.aliases_json, e.pinned,
                           e.basis, e.validity_check, e.valid_until, e.workspace_name, e.updated_at,
                           e.body, e.sha256,
                           COALESCE(s.hit_count, 0) AS hit_count,
                           COALESCE(s.last_used_at, '') AS last_used_at
                    FROM entries e LEFT JOIN entry_stats s ON s.id = e.id
                    WHERE {' AND '.join(e_cond for e_cond in (c.replace('archived =', 'e.archived =').replace('scope IN', 'e.scope IN') for c in where))}''',
                params,
            ).fetchall()
            current_now = datetime.now(timezone.utc)
            kind_rank = {'preference': 0, 'project': 1, 'fact': 2, 'playbook': 3}
            scored_rows = []
            for r in rows:
                app = entry_applicability(r['validity_check'] or '', r['valid_until'] or '', now=current_now)
                salience = compute_entry_salience(
                    kind=r['kind'],
                    scope=r['scope'],
                    applicability=app,
                    hit_count=int(r['hit_count'] or 0),
                    updated_at=r['updated_at'] or '',
                    last_used_at=r['last_used_at'] or '',
                    now=current_now,
                )
                scored_rows.append((r, app, salience))
            scored_rows.sort(
                key=lambda item: (
                    0 if item[0]['pinned'] else 1,
                    (0 if item[0]['scope'] != 'global' else 1) if item[0]['pinned'] else 0,
                    kind_rank.get(item[0]['kind'], 3) if item[0]['pinned'] else 0,
                    -round(item[2], 6) if not item[0]['pinned'] else 0.0,
                    item[0]['id'],
                )
            )
            total = len(scored_rows)
            shown = scored_rows[:CATALOG_MAX_ENTRIES]
            entries = []
            pinned_inlined = 0
            for r, app, salience in shown:
                item = {
                    'id': r['id'],
                    'kind': r['kind'],
                    'scope': r['scope'],
                    'title': r['title'],
                    'summary': r['summary'],
                    'tags': json.loads(r['tags_json']),
                    'aliases': json.loads(r['aliases_json']),
                    'pinned': bool(r['pinned']),
                    'applicability': app,
                    'salience': round(salience, 4),
                    'sha256': r['sha256'],
                }
                if r['validity_check']:
                    item['validity_check'] = r['validity_check']
                if r['valid_until']:
                    item['valid_until'] = r['valid_until']
                if r['workspace_name']:
                    item['workspace_name'] = r['workspace_name']
                if r['pinned'] and pinned_inlined < MAX_PINNED_ENTRIES:
                    item['body'] = r['body'][:MAX_PINNED_BODY_CHARS]
                    pinned_inlined += 1
                entries.append(item)

            sup_where = ["e.archived = 1 AND e.superseded_by != ''"]
            sup_params: list = []
            if allowed is not None:
                placeholders = ','.join('?' for _ in allowed)
                sup_where.append(f'e.scope IN ({placeholders})')
                sup_params.extend(allowed)
            sup_rows = db.execute(
                f'''SELECT e.id, e.superseded_by
                    FROM entries e
                    JOIN entries target ON target.id = e.superseded_by AND target.archived = 0
                    WHERE {' AND '.join(sup_where)}
                    ORDER BY e.updated_at DESC LIMIT 30''',
                sup_params,
            ).fetchall()
            superseded = {r['id']: r['superseded_by'] for r in sup_rows}

            return {
                'entries': entries,
                'active_ids': [r['id'] for r in rows],
                'superseded': superseded,
                'total_active': total,
                'truncated': max(0, total - len(shown)),
                'consider_tidy': total > SOFT_TIDY_THRESHOLD,
                'warnings': sync_info['warnings'],
                'legacy_files': sync_info['legacy_files'],
            }
        finally:
            db.close()

    def pinned_entries(self, *, workspace: str | Path | None = None) -> list[dict]:
        """Return compact read-only pinned entries visible to workspace (for subagent inheritance)."""
        catalog = self.catalog_entries(workspace=workspace)
        return [item for item in catalog['entries'] if item.get('pinned') and item.get('body')]

    def health(
        self,
        *,
        workspace: str | Path | None = None,
        allow_cross_project: bool = False,
    ) -> dict:
        """Zero-LLM deterministic memory health report (scoped to workspace unless cross-project allowed)."""
        allowed = self._allowed_scopes(None, workspace, allow_cross_project=allow_cross_project)
        sync_info = self.sync()
        db = self._open_index()
        try:
            where = []
            params: list = []
            if allowed == ('__projects__',):
                where.append("e.scope LIKE 'project:%'")
            elif allowed is not None:
                placeholders = ','.join('?' for _ in allowed)
                where.append(f'e.scope IN ({placeholders})')
                params.extend(allowed)
            clause = f"WHERE {' AND '.join(where)}" if where else ''
            rows = db.execute(
                f'''SELECT e.id, e.archived, e.kind, e.scope, e.title, e.summary,
                           e.tags_json, e.aliases_json, e.pinned, e.basis,
                           e.validity_check, e.valid_until, e.workspace_name,
                           e.updated_at, e.body, e.sha256,
                           COALESCE(s.hit_count, 0) AS hit_count,
                           COALESCE(s.last_used_at, '') AS last_used_at
                    FROM entries e LEFT JOIN entry_stats s ON s.id = e.id
                    {clause}
                    ORDER BY e.archived, e.scope, e.kind, e.id''',
                params,
            ).fetchall()
            return compute_health_report(
                rows,
                root=self.root,
                index_path=self.index_path,
                sync_info=sync_info,
                journal_ops=len(self._read_journal_raw()),
                limits=HealthLimits(
                    kinds=KINDS,
                    body_limits=BODY_LIMITS,
                    soft_token_targets=SOFT_TOKEN_TARGETS,
                    max_pinned_entries=MAX_PINNED_ENTRIES,
                    max_pinned_body_chars=MAX_PINNED_BODY_CHARS,
                    soft_pinned_token_target=SOFT_PINNED_TOKEN_TARGET,
                    soft_tidy_threshold=SOFT_TIDY_THRESHOLD,
                    catalog_max_entries=CATALOG_MAX_ENTRIES,
                    stale_unused_days=STALE_UNUSED_DAYS,
                ),
                estimate_body_tokens=estimate_body_tokens,
                entry_applicability=entry_applicability,
                parse_iso_utc=_parse_iso_utc,
                compute_salience=compute_entry_salience,
            )
        finally:
            db.close()

    def migrate_legacy(self, *, apply: bool = False) -> dict:
        """Convert legacy GA-style L0-L3 files into atomic TOML+MD entries (with backup)."""
        with self._lock:
            result, changed = run_legacy_migration(
                self.root,
                archive_dir=self._archive_root(create=False),
                now_iso=_now_iso(),
                apply=apply,
                codec=LegacyMigrationCodec(
                    id_re=ID_RE,
                    project_legacy_re=PROJECT_LEGACY_RE,
                    legacy_meta_files=LEGACY_META_FILES,
                    backup_dir=BACKUP_DIR,
                    body_limits=BODY_LIMITS,
                    max_title_chars=MAX_TITLE_CHARS,
                    max_summary_chars=MAX_SUMMARY_CHARS,
                    max_tags=MAX_TAGS,
                    max_tag_chars=MAX_TAG_CHARS,
                    slugify_id=slugify_id,
                    validate_entry_fields=validate_entry_fields,
                    render_entry=render_entry,
                    parse_entry=parse_entry,
                    is_link=_is_link,
                    atomic_write_bytes=_atomic_write_bytes,
                ),
                resolve_entry_path=lambda eid: self._entry_path(eid, archived=False, allow_missing=True),
            )
            if changed:
                self.sync()
            return result
