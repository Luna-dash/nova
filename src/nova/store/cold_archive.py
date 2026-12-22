"""Cold archive packaging, managed v1 reference scanning, and atomic two-phase restoration.

Pure ``nova.store`` module with zero imports from host/adapter layers.
Managed cold archives live under ``<data_dir>/archive/sessions/``:
- v2 bundles are self-contained ``tar.gz`` archives (``payload.json`` + managed assets).
- Legacy v1 bundles are ``json.gz`` archives without embedded managed attachments or
  file checkpoint objects, and may also retain unhydrated L4/blob references; all GC
  entry points consult ``scan_managed_cold_archives()`` so legacy v1 dependencies are
  protected and unreadable bundles fail closed before destructive cleanup.
"""
from __future__ import annotations

from dataclasses import dataclass
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tarfile
import tempfile
import zlib

from nova.store import archive
from nova.store.records import encode, now
from nova.store.session_rows import (
    _collect_delegation_ids,
    _collect_run_ids,
    _collect_step_ids,
    _placeholders,
    _table_columns,
    _table_exists,
)
from nova.usage import _step_profile, normalize_usage

_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_BLOB_DIGEST_IN_TEXT_RE = re.compile(r'"_nova_blob"\s*:\s*"([0-9a-f]{64})"')

COLD_BUNDLE_VERSION = 2
COLD_BUNDLE_V1 = 1
COLD_PAYLOAD_MEMBER = 'payload.json'
COLD_ASSETS_DIR = 'assets'
COLD_ATTACHMENTS_PREFIX = f'{COLD_ASSETS_DIR}/attachments/'
COLD_CHECKPOINTS_PREFIX = f'{COLD_ASSETS_DIR}/checkpoints/'
COLD_IO_CHUNK_BYTES = 256 * 1024

# Export/restore table list in topological parent -> child order.
BUNDLE_TABLES = (
    'sessions',
    'session_directories',
    'session_access',
    'session_delegation_settings',
    'session_context_state',
    'session_workspace_invalidations',
    'working_memory',
    'runs',
    'inputs',
    'events',
    'steps',
    'messages',
    'calls',
    'input_messages',
    'input_request_receipts',
    'approvals',
    'artifacts',
    'code_outputs',
    'hook_state',
    'hook_items',
    'delegations',
    'delegation_inputs',
    'delegation_attempts',
    'delegation_snapshots',
    'mailbox_envelopes',
    'file_checkpoints',
    'file_restore_plans',
    'session_branches',
)


@dataclass(frozen=True)
class ManagedColdArchiveRefs:
    """External managed assets still required by managed cold archives on disk."""

    archive_dir: Path
    v1_bundles: tuple[str, ...] = ()
    v2_bundles: tuple[str, ...] = ()
    attachments: frozenset[str] = frozenset()
    checkpoint_objects: frozenset[str] = frozenset()
    l4_digests: frozenset[str] = frozenset()
    request_blobs: frozenset[str] = frozenset()
    unreadable_bundles: tuple[dict[str, str], ...] = ()

    @property
    def has_unreadable(self) -> bool:
        return bool(self.unreadable_bundles)

    def require_verified_for_gc(self, action: str) -> None:
        if not self.unreadable_bundles:
            return
        details = '; '.join(
            f"{item['path']} ({item['error']})" for item in self.unreadable_bundles[:5]
        )
        extra = f' (+{len(self.unreadable_bundles) - 5} more)' if len(self.unreadable_bundles) > 5 else ''
        raise ValueError(
            f'Refusing destructive {action}: unable to verify managed cold archive references '
            f'under {self.archive_dir}: {details}{extra}'
        )


@dataclass(frozen=True)
class _StagedWrite:
    target: Path
    stage_path: Path
    expected_sha: str
    expected_bytes: int | None


def _is_link(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def _resolve_data_dir(store, *, data_dir=None) -> Path:
    if data_dir is not None:
        return Path(data_dir).resolve()
    state_dir = store.path.parent.resolve()
    if state_dir.name == 'state':
        return state_dir.parent
    return state_dir.with_name(state_dir.name + '-data')


def _safe_basename(value: str | None) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError('Invalid managed asset name')
    name = Path(value).name
    if not name or name in ('.', '..') or value != name or '/' in value or '\\' in value:
        raise ValueError(f'Unsafe managed asset name: {value!r}')
    return name


def _sha256_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    with path.open('rb') as stream:
        while True:
            chunk = stream.read(COLD_IO_CHUNK_BYTES)
            if not chunk:
                break
            size += len(chunk)
            hasher.update(chunk)
    return hasher.hexdigest(), size


def _sha256_stream(stream) -> tuple[str, int]:
    hasher = hashlib.sha256()
    size = 0
    while True:
        chunk = stream.read(COLD_IO_CHUNK_BYTES)
        if not chunk:
            break
        size += len(chunk)
        hasher.update(chunk)
    return hasher.hexdigest(), size


def _ensure_safe_managed_dir(directory: Path) -> Path:
    if _is_link(directory):
        raise ValueError(f'Refusing to write into symlinked directory: {directory}')
    directory.mkdir(parents=True, exist_ok=True)
    if _is_link(directory) or not directory.is_dir():
        raise ValueError(f'Invalid managed directory: {directory}')
    return directory.resolve(strict=True)


def _validate_skeleton_stub(value: object) -> bool:
    """Return True iff value is a valid _nova_skeleton tombstone without external refs."""
    if not isinstance(value, dict) or archive.SKELETON_MARKER not in value:
        return False
    if archive.MARKER in value or archive.BLOB_MARKER in value:
        return False
    meta = value.get(archive.SKELETON_MARKER)
    if not isinstance(meta, dict):
        return False
    if meta.get('version') != 1:
        return False
    raw_bytes = meta.get('bytes')
    if type(raw_bytes) is not int or raw_bytes < 0:
        return False
    if archive.extract_blob_refs(value):
        return False
    return True


def _extract_payload_external_refs(
    store,
    tables: dict,
) -> tuple[set[str], set[str]]:
    """Collect any unhydrated L4 and request_blob SHA-256 digests referenced in bundle rows."""
    l4_digests: set[str] = set()
    blob_digests: set[str] = set()
    for table, field in archive.FIELDS:
        rows = tables.get(table)
        if rows is None:
            continue
        if not isinstance(rows, list):
            raise ValueError(f'Invalid cold bundle table rows for {table}')
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f'Invalid row in cold bundle table {table}')
            raw = row.get(field)
            if raw is None or raw == '':
                continue
            if not isinstance(raw, str):
                raise ValueError(f'Invalid {table}.{field} type in cold bundle')
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and archive.SKELETON_MARKER in parsed:
                if not _validate_skeleton_stub(parsed):
                    raise ValueError(f'Invalid skeleton stub in cold bundle {table}.{field}')
                continue
            if isinstance(parsed, dict) and archive.MARKER in parsed:
                meta = parsed.get(archive.MARKER)
                if (
                    not isinstance(meta, dict)
                    or meta.get('version') != 1
                    or not isinstance(meta.get('sha256'), str)
                    or not _HEX64_RE.fullmatch(meta['sha256'])
                    or type(meta.get('bytes')) is not int
                    or meta['bytes'] < 0
                ):
                    raise ValueError(f'Invalid L4 reference in cold bundle {table}.{field}')
                l4_digests.add(meta['sha256'])
                if table == 'steps':
                    refs = parsed.get('blob_refs')
                    if isinstance(refs, list):
                        for b in refs:
                            if isinstance(b, str) and _HEX64_RE.fullmatch(b):
                                blob_digests.add(b)
                    elif store is not None:
                        try:
                            raw_inner = archive._read(store, parsed)
                            blob_digests.update(_BLOB_DIGEST_IN_TEXT_RE.findall(raw_inner))
                        except archive.ArchiveError:
                            # L4 object may currently be absent; keep its L4 digest protected.
                            pass
                continue
            if table == 'steps':
                blob_digests.update(archive.extract_blob_refs(parsed))
    return l4_digests, blob_digests


def _validate_and_hydrate_bundle_payload_rows(store, tables: dict) -> None:
    """Validate every step/code_output payload in tables and hydrate any L4/blob references fail-closed.

    Legitimate ``_nova_skeleton`` tombstones are validated and preserved as-is.
    Any unreadable/corrupt L4 or ``request_blobs`` reference raises ``ArchiveError`` or ``ValueError``.
    """
    for table, field in archive.FIELDS:
        rows = tables.get(table)
        if rows is None:
            continue
        if not isinstance(rows, list):
            raise ValueError(f'Invalid cold bundle table rows for {table}')
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f'Invalid row in cold bundle table {table}')
            raw = row.get(field)
            if raw is None or raw == '':
                continue
            if not isinstance(raw, str):
                raise ValueError(f'Invalid {table}.{field} type in cold bundle for {row.get("id")!r}')
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise ValueError(f'Corrupt {table}.{field} JSON in cold bundle for {row.get("id")!r}') from exc
            if isinstance(parsed, dict) and archive.SKELETON_MARKER in parsed:
                if not _validate_skeleton_stub(parsed):
                    raise ValueError(f'Invalid skeleton stub in cold bundle {table}.{field} for {row.get("id")!r}')
                continue
            if isinstance(parsed, dict) and archive.MARKER in parsed:
                row[field] = encode(archive.load(store, raw))
            elif table == 'steps':
                hydrated = archive.hydrate_blobs(store, parsed)
                if hydrated is not parsed:
                    row[field] = encode(hydrated)


def _required_managed_refs_from_tables(tables: dict) -> tuple[dict[str, tuple[str, int]], set[str]]:
    """Return required (managed_attachments {rel: (sha256, bytes)}, checkpoint_hashes) from table rows."""
    req_atts: dict[str, tuple[str, int]] = {}
    artifacts = tables.get('artifacts')
    if artifacts is not None and not isinstance(artifacts, list):
        raise ValueError('Invalid artifacts table in cold bundle')
    for row in artifacts or ():
        if not isinstance(row, dict):
            raise ValueError('Invalid artifact row in cold bundle')
        meta_raw = row.get('metadata_json')
        try:
            meta = json.loads(meta_raw) if isinstance(meta_raw, str) and meta_raw else {}
        except ValueError as exc:
            raise ValueError(f"Corrupt artifact metadata in cold bundle: {row.get('id')!r}") from exc
        if isinstance(meta, dict) and meta.get('source_path'):
            continue
        rel = _safe_basename(row.get('relative_path'))
        sha = row.get('sha256')
        size = row.get('byte_count')
        if not isinstance(sha, str) or not _HEX64_RE.fullmatch(sha) or type(size) is not int or size < 0:
            raise ValueError(f'Invalid managed attachment metadata in cold bundle: {rel}')
        existing = req_atts.get(rel)
        if existing is not None and existing != (sha, size):
            raise ValueError(f'Conflicting managed attachment metadata in cold bundle: {rel!r}')
        req_atts[rel] = (sha, size)

    req_cps: set[str] = set()
    checkpoints = tables.get('file_checkpoints')
    if checkpoints is not None and not isinstance(checkpoints, list):
        raise ValueError('Invalid file_checkpoints table in cold bundle')
    for row in checkpoints or ():
        if not isinstance(row, dict):
            raise ValueError('Invalid file_checkpoint row in cold bundle')
        if row.get('released_at'):
            continue
        raw_manifest = row.get('manifest_json')
        try:
            manifest = json.loads(raw_manifest) if isinstance(raw_manifest, str) and raw_manifest else {}
        except ValueError as exc:
            raise ValueError(f"Corrupt file_checkpoint manifest in cold bundle: {row.get('id')!r}") from exc
        if isinstance(manifest, dict):
            for entry in manifest.values():
                if isinstance(entry, dict) and isinstance(entry.get('hash'), str):
                    h = entry['hash']
                    if not _HEX64_RE.fullmatch(h):
                        raise ValueError(f'Invalid checkpoint hash in cold bundle: {h!r}')
                    req_cps.add(h)

    restore_plans = tables.get('file_restore_plans')
    if restore_plans is not None and not isinstance(restore_plans, list):
        raise ValueError('Invalid file_restore_plans table in cold bundle')
    for row in restore_plans or ():
        if not isinstance(row, dict):
            raise ValueError('Invalid file_restore_plan row in cold bundle')
        if row.get('state') not in ('preview', 'applying'):
            continue
        raw_plan = row.get('payload_json')
        try:
            plan = json.loads(raw_plan) if isinstance(raw_plan, str) and raw_plan else {}
        except ValueError as exc:
            raise ValueError(f"Corrupt file_restore_plan payload in cold bundle: {row.get('id')!r}") from exc
        current = plan.get('current') if isinstance(plan, dict) else None
        if isinstance(current, dict):
            for entry in current.values():
                if isinstance(entry, dict) and isinstance(entry.get('hash'), str):
                    h = entry['hash']
                    if not _HEX64_RE.fullmatch(h):
                        raise ValueError(f'Invalid restore plan checkpoint hash in cold bundle: {h!r}')
                    req_cps.add(h)
    return req_atts, req_cps


def _validate_v2_manifest_covers_refs(
    payload: dict,
    req_atts: dict[str, tuple[str, int]],
    req_cps: set[str],
) -> tuple[dict[str, dict], dict[str, dict]]:
    manifest = payload.get('assets')
    if manifest is None:
        if req_atts or req_cps:
            raise ValueError('Cold archive v2 bundle missing asset manifest for required assets')
        return {}, {}
    if not isinstance(manifest, dict):
        raise ValueError('Invalid cold archive asset manifest')
    raw_atts = manifest.get('managed_attachments') or ()
    raw_cps = manifest.get('checkpoint_objects') or ()
    if not isinstance(raw_atts, list) and raw_atts != ():
        raise ValueError('Invalid cold archive managed_attachments manifest')
    if not isinstance(raw_cps, list) and raw_cps != ():
        raise ValueError('Invalid cold archive checkpoint_objects manifest')
    manifest_atts: dict[str, dict] = {}
    for item in raw_atts:
        if not isinstance(item, dict) or not isinstance(item.get('relative_path'), str):
            raise ValueError('Invalid managed attachment entry in cold archive manifest')
        rel = _safe_basename(item['relative_path'])
        if rel in manifest_atts:
            raise ValueError(f'Duplicate managed attachment manifest entry: {rel}')
        manifest_atts[rel] = item
    manifest_cps: dict[str, dict] = {}
    for item in raw_cps:
        if not isinstance(item, dict) or not isinstance(item.get('sha256'), str):
            raise ValueError('Invalid checkpoint entry in cold archive manifest')
        digest = item['sha256']
        if not _HEX64_RE.fullmatch(digest):
            raise ValueError(f'Invalid checkpoint digest in cold archive manifest: {digest!r}')
        if digest in manifest_cps:
            raise ValueError(f'Duplicate checkpoint manifest entry: {digest}')
        manifest_cps[digest] = item
    for rel, (exp_sha, exp_bytes) in req_atts.items():
        m_info = manifest_atts.get(rel)
        if m_info is None:
            raise ValueError(f'Cold archive v2 manifest missing attachment: {rel}')
        if m_info.get('member') != COLD_ATTACHMENTS_PREFIX + rel:
            raise ValueError(f"Unexpected attachment member path in cold bundle: {m_info.get('member')!r}")
        if m_info.get('sha256') != exp_sha or m_info.get('bytes') != exp_bytes:
            raise ValueError(f'Cold archive v2 manifest checksum/size mismatch for attachment: {rel}')
    for digest in req_cps:
        m_info = manifest_cps.get(digest)
        if m_info is None:
            raise ValueError(f'Cold archive v2 manifest missing checkpoint object: {digest}')
        if m_info.get('member') != COLD_CHECKPOINTS_PREFIX + digest:
            raise ValueError(f"Unexpected checkpoint member path in cold bundle: {m_info.get('member')!r}")
    return manifest_atts, manifest_cps


def _inspect_bundle_for_gc(store, path: Path) -> tuple[int, dict, dict[str, tuple[str, int]], set[str], set[str], set[str]]:
    """Inspect a managed cold bundle quickly without decompressing large v2 asset bodies.

    Returns ``(version, payload, req_atts, req_cps, l4_digests, blob_digests)``.
    """
    try:
        with tarfile.open(path, mode='r:gz') as tf:
            payload_member = None
            first = tf.next()
            if first is None:
                raise ValueError('Empty tar cold archive bundle')
            if first.isfile() and first.name == COLD_PAYLOAD_MEMBER:
                payload_member = first
            else:
                cur = first
                while cur is not None:
                    if not cur.isfile():
                        raise ValueError(f'Unsupported non-regular entry in cold bundle: {cur.name!r}')
                    if cur.name == COLD_PAYLOAD_MEMBER:
                        if payload_member is not None:
                            raise ValueError('Duplicate payload.json in cold bundle')
                        payload_member = cur
                    cur = tf.next()
            if payload_member is None:
                raise ValueError('Cold archive bundle missing payload.json')
            p_stream = tf.extractfile(payload_member)
            if p_stream is None:
                raise ValueError('Unable to read payload.json from cold archive bundle')
            payload = json.loads(p_stream.read().decode('utf-8'))
            if not isinstance(payload, dict) or payload.get('version') != COLD_BUNDLE_VERSION:
                raise ValueError('Unsupported tar cold archive bundle version')
            tables = payload.get('tables')
            if not isinstance(tables, dict):
                raise ValueError('Invalid cold archive bundle tables')
            req_atts, req_cps = _required_managed_refs_from_tables(tables)
            _validate_v2_manifest_covers_refs(payload, req_atts, req_cps)
            l4_refs, blob_refs = _extract_payload_external_refs(store, tables)
            return COLD_BUNDLE_VERSION, payload, req_atts, req_cps, l4_refs, blob_refs
    except tarfile.ReadError:
        pass

    with gzip.open(path, 'rb') as stream:
        raw = stream.read()
    payload = json.loads(raw.decode('utf-8'))
    if not isinstance(payload, dict) or payload.get('version') != COLD_BUNDLE_V1:
        raise ValueError('Unsupported cold archive bundle format')
    tables = payload.get('tables')
    if not isinstance(tables, dict):
        raise ValueError('Invalid cold archive bundle tables')
    req_atts, req_cps = _required_managed_refs_from_tables(tables)
    l4_refs, blob_refs = _extract_payload_external_refs(store, tables)
    return COLD_BUNDLE_V1, payload, req_atts, req_cps, l4_refs, blob_refs


def scan_managed_cold_archives(store, *, data_dir=None) -> ManagedColdArchiveRefs:
    """Scan ``<data_dir>/archive/sessions/`` and collect all external assets required by legacy v1 bundles.

    Managed boundary: only bundles inside ``<data_dir>/archive/sessions/`` are managed by GC.
    - Self-contained v2 bundles do not keep on-disk attachment/checkpoint copies alive.
    - Legacy v1 bundles protect their required attachments, checkpoint objects, and any
      unhydrated L4/blob references across all GC entry points.
    - Any unreadable, corrupt, unknown-version, or symlinked archive entry is recorded in
      ``unreadable_bundles`` so destructive GC fails closed.
    """
    resolved_data = _resolve_data_dir(store, data_dir=data_dir)
    archive_root = resolved_data / 'archive'
    sessions_dir = archive_root / 'sessions'

    unreadable: list[dict[str, str]] = []
    if _is_link(archive_root):
        unreadable.append({'path': str(archive_root), 'error': 'archive directory is a symlink'})
        return ManagedColdArchiveRefs(archive_dir=sessions_dir, unreadable_bundles=tuple(unreadable))
    if not sessions_dir.exists() and not _is_link(sessions_dir):
        return ManagedColdArchiveRefs(archive_dir=sessions_dir)
    if _is_link(sessions_dir) or not sessions_dir.is_dir():
        unreadable.append({'path': str(sessions_dir), 'error': 'archive/sessions path is not a regular directory'})
        return ManagedColdArchiveRefs(archive_dir=sessions_dir, unreadable_bundles=tuple(unreadable))

    sessions_root = sessions_dir.resolve(strict=True)
    v1_bundles: list[str] = []
    v2_bundles: list[str] = []
    attachments: set[str] = set()
    checkpoint_objects: set[str] = set()
    l4_digests: set[str] = set()
    request_blobs: set[str] = set()

    def _on_walk_error(exc: OSError) -> None:
        unreadable.append({
            'path': str(getattr(exc, 'filename', None) or sessions_root),
            'error': f'{type(exc).__name__}: {exc}',
        })

    for root_dir, dirs, files in os.walk(sessions_root, followlinks=False, onerror=_on_walk_error):
        base = Path(root_dir)
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            dp = base / d
            if _is_link(dp):
                unreadable.append({'path': str(dp), 'error': 'symlinked directory under archive/sessions'})
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for name in sorted(files):
            if name.startswith('.cold-'):
                continue
            if not name.endswith('.gz'):
                continue
            fp = base / name
            if _is_link(fp):
                unreadable.append({'path': str(fp), 'error': 'symlinked cold archive bundle'})
                continue
            try:
                st = fp.lstat()
            except OSError as exc:
                unreadable.append({'path': str(fp), 'error': f'{type(exc).__name__}: {exc}'})
                continue
            if not stat.S_ISREG(st.st_mode):
                unreadable.append({'path': str(fp), 'error': 'non-regular cold archive entry'})
                continue
            try:
                resolved_fp = fp.resolve(strict=True)
                if not resolved_fp.is_relative_to(sessions_root):
                    raise ValueError('cold archive path escapes archive/sessions')
                version, _payload, req_atts, req_cps, l4_refs, blob_refs = _inspect_bundle_for_gc(store, resolved_fp)
            except (
                OSError,
                EOFError,
                gzip.BadGzipFile,
                zlib.error,
                tarfile.TarError,
                UnicodeError,
                ValueError,
                KeyError,
            ) as exc:
                unreadable.append({'path': str(fp), 'error': f'{type(exc).__name__}: {exc}'})
                continue

            if version == COLD_BUNDLE_V1:
                v1_bundles.append(str(resolved_fp))
                attachments.update(req_atts.keys())
                checkpoint_objects.update(req_cps)
                l4_digests.update(l4_refs)
                request_blobs.update(blob_refs)
            else:
                v2_bundles.append(str(resolved_fp))
                # Self-contained v2 bundles embed attachments & checkpoints; still protect
                # any unexpectedly unhydrated L4/blob references if present.
                l4_digests.update(l4_refs)
                request_blobs.update(blob_refs)

    return ManagedColdArchiveRefs(
        archive_dir=sessions_root,
        v1_bundles=tuple(v1_bundles),
        v2_bundles=tuple(v2_bundles),
        attachments=frozenset(attachments),
        checkpoint_objects=frozenset(checkpoint_objects),
        l4_digests=frozenset(l4_digests),
        request_blobs=frozenset(request_blobs),
        unreadable_bundles=tuple(unreadable),
    )


def _collect_bundle_rows(db, tree_ids: list[str]) -> dict[str, list[dict]]:
    sph = _placeholders(tree_ids)
    run_ids = _collect_run_ids(db, tree_ids)
    step_ids = _collect_step_ids(db, run_ids)
    delegation_ids = _collect_delegation_ids(db, tree_ids, run_ids)
    input_ids = [r[0] for r in db.execute(f'SELECT id FROM inputs WHERE session_id IN ({sph})', tuple(tree_ids))]
    call_ids = (
        [r[0] for r in db.execute(f'SELECT id FROM calls WHERE step_id IN ({_placeholders(step_ids)})', tuple(step_ids))]
        if step_ids else []
    )

    def fetch(table: str, where: str, params) -> list[dict]:
        if not _table_exists(db, table):
            return []
        return [dict(r) for r in db.execute(f'SELECT * FROM "{table}" WHERE {where}', tuple(params)).fetchall()]

    data: dict[str, list[dict]] = {}
    data['sessions'] = fetch('sessions', f'id IN ({sph})', tree_ids)
    for t in ('session_directories', 'session_access', 'session_delegation_settings',
              'session_context_state', 'session_workspace_invalidations', 'working_memory',
              'runs', 'inputs', 'events', 'messages', 'artifacts', 'code_outputs',
              'file_checkpoints', 'file_restore_plans', 'session_branches'):
        data[t] = fetch(t, f'session_id IN ({sph})', tree_ids)
    data['steps'] = fetch('steps', f'run_id IN ({_placeholders(run_ids)})', run_ids) if run_ids else []
    data['calls'] = fetch('calls', f'step_id IN ({_placeholders(step_ids)})', step_ids) if step_ids else []
    data['input_messages'] = fetch('input_messages', f'input_id IN ({_placeholders(input_ids)})', input_ids) if input_ids else []
    data['input_request_receipts'] = fetch('input_request_receipts', f'input_id IN ({_placeholders(input_ids)})', input_ids) if input_ids else []
    data['approvals'] = fetch('approvals', f'call_id IN ({_placeholders(call_ids)})', call_ids) if call_ids else []
    data['hook_state'] = fetch('hook_state', f'run_id IN ({_placeholders(run_ids)})', run_ids) if run_ids else []
    data['hook_items'] = fetch('hook_items', f'run_id IN ({_placeholders(run_ids)})', run_ids) if run_ids else []
    data['delegations'] = fetch('delegations', f'id IN ({_placeholders(delegation_ids)})', delegation_ids) if delegation_ids else []
    data['delegation_inputs'] = fetch('delegation_inputs', f'delegation_id IN ({_placeholders(delegation_ids)})', delegation_ids) if delegation_ids else []
    data['delegation_attempts'] = fetch('delegation_attempts', f'delegation_id IN ({_placeholders(delegation_ids)})', delegation_ids) if delegation_ids else []
    data['delegation_snapshots'] = fetch('delegation_snapshots', f'delegation_id IN ({_placeholders(delegation_ids)})', delegation_ids) if delegation_ids else []
    data['mailbox_envelopes'] = fetch('mailbox_envelopes', f'target_session_id IN ({sph})', tree_ids)
    return data


def _collect_required_cold_assets(store, rows_by_table: dict[str, list[dict]]) -> tuple[list[dict], list[dict]]:
    """Collect managed attachment files and active checkpoint objects referenced by a cold bundle.

    Fails closed (raises ValueError) if any required managed file is missing, linked, or corrupt.
    External ``source_path`` attachments stay untouched user-path references by design.
    """
    att_root = (store.path.parent / 'attachments').resolve()
    cp_root = (store.path.parent / 'file-checkpoints' / 'objects').resolve()

    req_atts, req_cps = _required_managed_refs_from_tables(rows_by_table)

    managed_attachments: list[dict] = []
    if req_atts and _is_link(att_root):
        raise ValueError('Attachments directory must not be a symlink')
    for rel, (expected_sha, expected_bytes) in sorted(req_atts.items()):
        file_path = att_root / rel
        if _is_link(file_path) or not file_path.is_file():
            raise ValueError(f'Missing managed attachment file for cold archive: {rel}')
        resolved = file_path.resolve(strict=True)
        if resolved.parent != att_root:
            raise ValueError(f'Managed attachment path escapes attachments directory: {rel}')
        actual_sha, actual_bytes = _sha256_file(resolved)
        if actual_sha != expected_sha or actual_bytes != expected_bytes:
            raise ValueError(f'Managed attachment checksum/size mismatch for cold archive: {rel}')
        managed_attachments.append({
            'relative_path': rel,
            'sha256': actual_sha,
            'bytes': actual_bytes,
            'member': COLD_ATTACHMENTS_PREFIX + rel,
            'source_path': resolved,
        })

    checkpoint_objects: list[dict] = []
    if req_cps and _is_link(cp_root):
        raise ValueError('Checkpoint objects directory must not be a symlink')
    for digest in sorted(req_cps):
        obj_path = cp_root / digest
        if _is_link(obj_path) or not obj_path.is_file():
            raise ValueError(f'Missing file checkpoint object for cold archive: {digest}')
        resolved = obj_path.resolve(strict=True)
        if resolved.parent != cp_root:
            raise ValueError(f'Checkpoint object escapes objects directory: {digest}')
        actual_sha, actual_bytes = _sha256_file(resolved)
        if actual_sha != digest:
            raise ValueError(f'File checkpoint object checksum mismatch: {digest}')
        checkpoint_objects.append({
            'sha256': digest,
            'bytes': actual_bytes,
            'member': COLD_CHECKPOINTS_PREFIX + digest,
            'source_path': resolved,
        })
    return managed_attachments, checkpoint_objects


def _write_verified_cold_tar_gz(
    bundle_path: Path,
    payload_bytes: bytes,
    payload_sha: str,
    managed_attachments: list[dict],
    checkpoint_objects: list[dict],
) -> None:
    """Write a deterministic, streaming tar.gz cold bundle and verify every member before atomic publish."""
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.cold-', dir=bundle_path.parent)
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, 'wb') as raw_stream:
            with gzip.GzipFile(filename='', mode='wb', compresslevel=6, fileobj=raw_stream, mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode='w', format=tarfile.PAX_FORMAT) as tf:
                    info = tarfile.TarInfo(name=COLD_PAYLOAD_MEMBER)
                    info.size = len(payload_bytes)
                    info.mode = 0o600
                    info.mtime = 0
                    tf.addfile(info, io.BytesIO(payload_bytes))
                    for item in managed_attachments:
                        src = item['source_path']
                        m = tarfile.TarInfo(name=item['member'])
                        m.size = item['bytes']
                        m.mode = 0o600
                        m.mtime = 0
                        with src.open('rb') as fp:
                            tf.addfile(m, fp)
                    for item in checkpoint_objects:
                        src = item['source_path']
                        m = tarfile.TarInfo(name=item['member'])
                        m.size = item['bytes']
                        m.mode = 0o600
                        m.mtime = 0
                        with src.open('rb') as fp:
                            tf.addfile(m, fp)
            raw_stream.flush()
            os.fsync(raw_stream.fileno())

        # Read-back verification of every archive member before atomic rename / DB purge.
        expected_members: dict[str, tuple[str, int]] = {
            COLD_PAYLOAD_MEMBER: (payload_sha, len(payload_bytes)),
        }
        for item in managed_attachments:
            expected_members[item['member']] = (item['sha256'], item['bytes'])
        for item in checkpoint_objects:
            expected_members[item['member']] = (item['sha256'], item['bytes'])
        verified: set[str] = set()
        with tarfile.open(tmp_path, mode='r:gz') as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    raise ValueError(f'Unexpected non-regular member in cold bundle: {member.name!r}')
                if member.name not in expected_members:
                    raise ValueError(f'Unexpected member in cold bundle: {member.name!r}')
                if member.name in verified:
                    raise ValueError(f'Duplicate member in cold bundle: {member.name!r}')
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise ValueError(f'Unable to read cold bundle member: {member.name!r}')
                got_sha, got_size = _sha256_stream(extracted)
                exp_sha, exp_size = expected_members[member.name]
                if got_sha != exp_sha or got_size != exp_size:
                    raise ValueError(f'Cold archive bundle verification failed for {member.name!r}')
                verified.add(member.name)
        if verified != set(expected_members):
            missing = sorted(set(expected_members) - verified)
            raise ValueError(f'Cold archive bundle verification missing members: {missing[:5]}')
        os.replace(tmp_path, bundle_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _stage_verified_stream(
    target: Path,
    src_stream,
    *,
    expected_sha256: str,
    expected_bytes: int | None = None,
    prefix: str,
    overwrite_conflicts: bool = False,
) -> _StagedWrite | None:
    """Verify a tar member stream and, if needed, write it to a same-dir staging file without touching target.

    - If ``target`` already exists with identical content: verifies the bundle stream and returns None (reused).
    - If ``target`` already exists with different content and ``overwrite_conflicts`` is False: raises ValueError.
    - Otherwise writes & fsyncs to a sibling temporary file and returns ``_StagedWrite`` for atomic commit.
    """
    if _is_link(target):
        raise ValueError(f'Refusing to overwrite symlinked asset path: {target.name}')
    reuse_existing = False
    if target.exists():
        if not target.is_file():
            raise ValueError(f'Existing asset path is not a regular file: {target.name}')
        cur_sha, cur_bytes = _sha256_file(target)
        if cur_sha == expected_sha256 and (expected_bytes is None or cur_bytes == expected_bytes):
            reuse_existing = True
        elif not overwrite_conflicts:
            raise ValueError(
                f'Existing managed asset has different content; refusing to overwrite: {target.name}'
            )

    if reuse_existing:
        # Still verify the bundle member itself so tampered bundles cannot hide behind existing files.
        got_sha, got_bytes = _sha256_stream(src_stream)
        if got_sha != expected_sha256 or (expected_bytes is not None and got_bytes != expected_bytes):
            raise ValueError(f'Cold bundle asset checksum/size mismatch: {target.name}')
        return None

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=prefix, suffix='.stage', dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        hasher = hashlib.sha256()
        written = 0
        with os.fdopen(fd, 'wb') as out:
            while True:
                chunk = src_stream.read(COLD_IO_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                hasher.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if hasher.hexdigest() != expected_sha256 or (expected_bytes is not None and written != expected_bytes):
            raise ValueError(f'Cold bundle asset checksum/size mismatch: {target.name}')
        return _StagedWrite(
            target=target,
            stage_path=tmp_path,
            expected_sha=expected_sha256,
            expected_bytes=expected_bytes,
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _reserve_backup_path(target: Path) -> Path:
    fd, bak_name = tempfile.mkstemp(prefix='.cold-bak-', suffix='.tmp', dir=str(target.parent))
    os.close(fd)
    return Path(bak_name)


def _verify_existing_managed_assets(
    store,
    req_atts: dict[str, tuple[str, int]],
    req_cps: set[str],
) -> None:
    """For legacy v1 bundles without embedded assets, verify every required managed asset exists on disk."""
    att_root = (store.path.parent / 'attachments').resolve()
    cp_root = (store.path.parent / 'file-checkpoints' / 'objects').resolve()
    missing: list[str] = []
    if req_atts and _is_link(att_root):
        raise ValueError('Attachments directory must not be a symlink')
    if req_cps and _is_link(cp_root):
        raise ValueError('Checkpoint objects directory must not be a symlink')
    for rel, (exp_sha, exp_bytes) in sorted(req_atts.items()):
        p = att_root / rel
        if _is_link(p) or not p.is_file():
            missing.append(f'attachment:{rel}')
            continue
        resolved = p.resolve(strict=True)
        if resolved.parent != att_root:
            missing.append(f'attachment_escape:{rel}')
            continue
        got_sha, got_bytes = _sha256_file(resolved)
        if got_sha != exp_sha or got_bytes != exp_bytes:
            missing.append(f'attachment_corrupt:{rel}')
    for digest in sorted(req_cps):
        p = cp_root / digest
        if _is_link(p) or not p.is_file():
            missing.append(f'checkpoint:{digest[:12]}')
            continue
        resolved = p.resolve(strict=True)
        if resolved.parent != cp_root:
            missing.append(f'checkpoint_escape:{digest[:12]}')
            continue
        got_sha, _ = _sha256_file(resolved)
        if got_sha != digest:
            missing.append(f'checkpoint_corrupt:{digest[:12]}')
    if missing:
        raise ValueError(
            'Cold archive bundle is missing required managed assets on disk and cannot be restored losslessly: '
            + ', '.join(missing[:8])
        )


def _extract_bundle_tree_ids(payload: dict) -> tuple[str, list[str]]:
    root_sid = payload.get('root_session_id')
    if not isinstance(root_sid, str) or not root_sid:
        raise ValueError('Cold archive bundle missing root_session_id')
    tables = payload.get('tables')
    if not isinstance(tables, dict):
        raise ValueError('Invalid cold archive bundle tables')
    session_rows = tables.get('sessions')
    if not isinstance(session_rows, list) or not session_rows:
        raise ValueError('Cold archive bundle contains no session rows')
    row_ids: list[str] = []
    for row in session_rows:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id']:
            raise ValueError('Invalid session row in cold archive bundle')
        row_ids.append(row['id'])
    if root_sid not in row_ids:
        raise ValueError(f'Cold archive bundle missing root session row: {root_sid}')
    raw_tree = payload.get('tree_session_ids')
    if raw_tree is None:
        tree_ids = list(dict.fromkeys([root_sid, *row_ids]))
    elif isinstance(raw_tree, list) and all(isinstance(s, str) and s for s in raw_tree):
        tree_ids = list(dict.fromkeys([*raw_tree, *row_ids]))
    else:
        raise ValueError('Invalid tree_session_ids in cold archive bundle')
    return root_sid, tree_ids


def _validate_rolled_up_buckets(payload: dict) -> list[dict]:
    buckets = payload.get('rolled_up_buckets')
    if buckets is None:
        return []
    if not isinstance(buckets, list):
        raise ValueError('Invalid rolled_up_buckets in cold archive bundle')
    validated: list[dict] = []
    for item in buckets:
        if not isinstance(item, dict):
            raise ValueError('Invalid rollup bucket entry in cold archive bundle')
        if (
            not isinstance(item.get('day_utc'), str)
            or not isinstance(item.get('workspace'), str)
            or not isinstance(item.get('profile_id'), str)
        ):
            raise ValueError('Incomplete rollup bucket key in cold archive bundle')
        validated.append(item)
    return validated


def _check_no_existing_sessions(db, tree_ids: list[str]) -> None:
    if not tree_ids:
        return
    row = db.execute(
        f'SELECT id FROM sessions WHERE id IN ({_placeholders(tree_ids)}) LIMIT 1',
        tuple(tree_ids),
    ).fetchone()
    if row is not None:
        raise ValueError(f'Session {row[0]} already exists in state.db')


def _prepare_cold_bundle_restore(
    store,
    path: Path,
    *,
    overwrite_conflicts: bool = False,
) -> tuple[dict, str, list[str], list[dict], list[_StagedWrite], dict[str, int]]:
    """Parse, fully validate, hydrate L4/blob refs, and stage v2 assets without modifying target files or DB."""
    db = store.db
    is_tar = False
    try:
        is_tar = tarfile.is_tarfile(path)
    except OSError:
        is_tar = False

    if not is_tar:
        with gzip.open(path, 'rb') as stream:
            raw = stream.read()
        payload = json.loads(raw.decode('utf-8'))
        if not isinstance(payload, dict) or payload.get('version') != COLD_BUNDLE_V1:
            raise ValueError('Unsupported cold archive bundle format')
        root_sid, tree_ids = _extract_bundle_tree_ids(payload)
        buckets = _validate_rolled_up_buckets(payload)
        _check_no_existing_sessions(db, tree_ids)
        tables = payload['tables']
        req_atts, req_cps = _required_managed_refs_from_tables(tables)
        _validate_and_hydrate_bundle_payload_rows(store, tables)
        _verify_existing_managed_assets(store, req_atts, req_cps)
        return payload, root_sid, tree_ids, buckets, [], {'attachments': 0, 'checkpoint_objects': 0}

    staged_writes: list[_StagedWrite] = []
    restored_atts = 0
    restored_cps = 0
    try:
        with tarfile.open(path, mode='r:gz') as tf:
            members_by_name: dict[str, tarfile.TarInfo] = {}
            for member in tf.getmembers():
                if not member.isfile():
                    raise ValueError(f'Unsupported non-regular entry in cold bundle: {member.name!r}')
                if member.name in members_by_name:
                    raise ValueError(f'Duplicate entry in cold bundle: {member.name!r}')
                members_by_name[member.name] = member
            payload_member = members_by_name.get(COLD_PAYLOAD_MEMBER)
            if payload_member is None:
                raise ValueError('Cold archive bundle missing payload.json')
            p_stream = tf.extractfile(payload_member)
            if p_stream is None:
                raise ValueError('Unable to read payload.json from cold archive bundle')
            payload = json.loads(p_stream.read().decode('utf-8'))
            if not isinstance(payload, dict) or payload.get('version') != COLD_BUNDLE_VERSION:
                raise ValueError('Unsupported cold archive bundle format')
            root_sid, tree_ids = _extract_bundle_tree_ids(payload)
            buckets = _validate_rolled_up_buckets(payload)
            _check_no_existing_sessions(db, tree_ids)
            tables = payload['tables']

            req_atts, req_cps = _required_managed_refs_from_tables(tables)
            manifest_atts, manifest_cps = _validate_v2_manifest_covers_refs(payload, req_atts, req_cps)
            _validate_and_hydrate_bundle_payload_rows(store, tables)

            if req_atts:
                att_root = _ensure_safe_managed_dir(store.path.parent / 'attachments')
                for rel, (exp_sha, exp_bytes) in sorted(req_atts.items()):
                    m_info = manifest_atts.get(rel)
                    member_name = (
                        m_info.get('member') if isinstance(m_info, dict) and isinstance(m_info.get('member'), str)
                        else COLD_ATTACHMENTS_PREFIX + rel
                    )
                    if member_name != COLD_ATTACHMENTS_PREFIX + rel:
                        raise ValueError(f'Unexpected attachment member path in cold bundle: {member_name!r}')
                    member = members_by_name.get(member_name)
                    if member is None:
                        raise ValueError(f'Cold archive bundle missing managed attachment: {rel}')
                    stream = tf.extractfile(member)
                    if stream is None:
                        raise ValueError(f'Unable to extract managed attachment: {rel}')
                    target = att_root / rel
                    if target.resolve().parent != att_root:
                        raise ValueError(f'Managed attachment escapes attachments directory: {rel}')
                    staged = _stage_verified_stream(
                        target,
                        stream,
                        expected_sha256=exp_sha,
                        expected_bytes=exp_bytes,
                        prefix='.cold-att-',
                        overwrite_conflicts=overwrite_conflicts,
                    )
                    if staged is not None:
                        staged_writes.append(staged)
                    restored_atts += 1

            if req_cps:
                cp_root = _ensure_safe_managed_dir(store.path.parent / 'file-checkpoints' / 'objects')
                for digest in sorted(req_cps):
                    m_info = manifest_cps.get(digest)
                    member_name = (
                        m_info.get('member') if isinstance(m_info, dict) and isinstance(m_info.get('member'), str)
                        else COLD_CHECKPOINTS_PREFIX + digest
                    )
                    if member_name != COLD_CHECKPOINTS_PREFIX + digest:
                        raise ValueError(f'Unexpected checkpoint member path in cold bundle: {member_name!r}')
                    member = members_by_name.get(member_name)
                    if member is None:
                        raise ValueError(f'Cold archive bundle missing file checkpoint object: {digest}')
                    exp_bytes = m_info.get('bytes') if isinstance(m_info, dict) and isinstance(m_info.get('bytes'), int) else None
                    stream = tf.extractfile(member)
                    if stream is None:
                        raise ValueError(f'Unable to extract file checkpoint object: {digest}')
                    target = cp_root / digest
                    if target.resolve().parent != cp_root:
                        raise ValueError(f'Checkpoint object escapes objects directory: {digest}')
                    staged = _stage_verified_stream(
                        target,
                        stream,
                        expected_sha256=digest,
                        expected_bytes=exp_bytes,
                        prefix='.cold-cp-',
                        overwrite_conflicts=overwrite_conflicts,
                    )
                    if staged is not None:
                        staged_writes.append(staged)
                    restored_cps += 1
    except BaseException:
        for item in staged_writes:
            try:
                item.stage_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return payload, root_sid, tree_ids, buckets, staged_writes, {
        'attachments': restored_atts,
        'checkpoint_objects': restored_cps,
    }


def write_cold_bundle(store, root_sid: str, tree: list[str], bundle_path: Path, est_bytes: int) -> dict:
    """Write and verify one bundle before lifecycle purges any rows."""
    db = store.db
    # Capture full table rows + hydrate any L4/blob payloads (fail-closed on missing/corrupt data).
    rows_by_table = _collect_bundle_rows(db, tree)
    _validate_and_hydrate_bundle_payload_rows(store, rows_by_table)

    # Collect and verify all managed attachment files and active checkpoint objects before writing/purging.
    managed_attachments, checkpoint_objects = _collect_required_cold_assets(store, rows_by_table)
    asset_bytes = (
        sum(item['bytes'] for item in managed_attachments)
        + sum(item['bytes'] for item in checkpoint_objects)
    )

    # Preview rollup buckets matching purge_sessions so restore can debit accurately.
    run_ids = _collect_run_ids(db, tree)
    rolled_preview = []
    if run_ids:
        rph = _placeholders(run_ids)
        step_rows = db.execute(f"""
            WITH step_times AS (
                SELECT json_extract(payload_json, '$.step_id') AS step_id,
                       MIN(created_at) AS date
                FROM events WHERE kind='request_started' AND run_id IN ({rph})
                GROUP BY step_id
            )
            SELECT st.id, st.usage_json, st.request_json,
                   r.created_at AS run_created_at, s.workspace, t.date AS step_date
            FROM steps st
            JOIN runs r ON r.id=st.run_id
            JOIN sessions s ON s.id=r.session_id
            LEFT JOIN step_times t ON t.step_id=st.id
            WHERE st.run_id IN ({rph})
        """, (*run_ids, *run_ids)).fetchall()
        bucket_map: dict[tuple[str, str, str], dict] = {}
        for r in step_rows:
            day_raw = r['step_date'] or r['run_created_at'] or ''
            day_utc = day_raw[:10] if len(day_raw) >= 10 and day_raw[4:5] == '-' else now()[:10]
            prof = _step_profile(r['request_json'], default_profile_id='', archive_shim=store) or ''
            key = (day_utc, r['workspace'] or '', prof)
            acc = bucket_map.setdefault(key, {
                'day_utc': day_utc, 'workspace': r['workspace'] or '', 'profile_id': prof,
                'steps': 0, 'reported_steps': 0, 'input_reported_steps': 0,
                'output_reported_steps': 0, 'total_reported_steps': 0, 'cache_reported_steps': 0,
                'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0,
                'cached_tokens': 0, 'cache_creation_tokens': 0, 'cache_input_tokens': 0,
            })
            acc['steps'] += 1
            u = normalize_usage(r['usage_json'])
            if 'total_tokens' not in u and 'prompt_tokens' in u and 'completion_tokens' in u:
                u['total_tokens'] = u['prompt_tokens'] + u['completion_tokens']
            if u:
                acc['reported_steps'] += 1
                acc['input_reported_steps'] += int('prompt_tokens' in u)
                acc['output_reported_steps'] += int('completion_tokens' in u)
                acc['total_reported_steps'] += int('total_tokens' in u)
                acc['cache_reported_steps'] += int(u.get('cache_reported_steps') or 0)
                for k in ('prompt_tokens', 'completion_tokens', 'total_tokens',
                          'cached_tokens', 'cache_creation_tokens', 'cache_input_tokens'):
                    acc[k] += int(u.get(k) or 0)
        rolled_preview = list(bucket_map.values())

    try:
        transcript = store.export_session_markdown(root_sid)
    except Exception:
        transcript = ''

    payload = {
        'version': COLD_BUNDLE_VERSION,
        'root_session_id': root_sid,
        'tree_session_ids': tree,
        'exported_at': now(),
        'rolled_up_buckets': rolled_preview,
        'assets': {
            'managed_attachments': [
                {
                    'relative_path': item['relative_path'],
                    'sha256': item['sha256'],
                    'bytes': item['bytes'],
                    'member': item['member'],
                }
                for item in managed_attachments
            ],
            'checkpoint_objects': [
                {
                    'sha256': item['sha256'],
                    'bytes': item['bytes'],
                    'member': item['member'],
                }
                for item in checkpoint_objects
            ],
        },
        'tables': rows_by_table,
        'transcript_markdown': transcript,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    _write_verified_cold_tar_gz(bundle_path, raw, digest, managed_attachments, checkpoint_objects)

    return {
        'session_id': root_sid,
        'bundle_path': str(bundle_path),
        'sha256': digest,
        'bundle_bytes': bundle_path.stat().st_size,
        'estimated_bytes': est_bytes + asset_bytes,
        'attachments_bundled': len(managed_attachments),
        'checkpoint_objects_bundled': len(checkpoint_objects),
    }


def _debit_usage_rollups(db, buckets: list[dict]) -> None:
    if not buckets or not _table_exists(db, 'usage_rollups'):
        return
    for acc in buckets:
        db.execute("""
            UPDATE usage_rollups SET
                steps = MAX(0, steps - ?),
                reported_steps = MAX(0, reported_steps - ?),
                input_reported_steps = MAX(0, input_reported_steps - ?),
                output_reported_steps = MAX(0, output_reported_steps - ?),
                total_reported_steps = MAX(0, total_reported_steps - ?),
                cache_reported_steps = MAX(0, cache_reported_steps - ?),
                prompt_tokens = MAX(0, prompt_tokens - ?),
                completion_tokens = MAX(0, completion_tokens - ?),
                total_tokens = MAX(0, total_tokens - ?),
                cached_tokens = MAX(0, cached_tokens - ?),
                cache_creation_tokens = MAX(0, cache_creation_tokens - ?),
                cache_input_tokens = MAX(0, cache_input_tokens - ?)
            WHERE day_utc=? AND workspace=? AND profile_id=?
        """, (
            int(acc.get('steps') or 0), int(acc.get('reported_steps') or 0),
            int(acc.get('input_reported_steps') or 0), int(acc.get('output_reported_steps') or 0),
            int(acc.get('total_reported_steps') or 0), int(acc.get('cache_reported_steps') or 0),
            int(acc.get('prompt_tokens') or 0), int(acc.get('completion_tokens') or 0),
            int(acc.get('total_tokens') or 0), int(acc.get('cached_tokens') or 0),
            int(acc.get('cache_creation_tokens') or 0), int(acc.get('cache_input_tokens') or 0),
            acc['day_utc'], acc['workspace'], acc['profile_id'],
        ))
        db.execute(
            'DELETE FROM usage_rollups WHERE day_utc=? AND workspace=? AND profile_id=? AND steps=0',
            (acc['day_utc'], acc['workspace'], acc['profile_id']),
        )


def restore_cold_session(
    store,
    bundle_path: str | Path,
    *,
    overwrite_conflicts: bool = False,
) -> dict:
    """Restore a cold-archived session bundle atomically across SQLite and managed asset files.

    Two-phase commit design:
    1. Prepare: validate format, session collisions, L4/blob payload integrity (fail-closed),
       and stage all v2 managed assets to sibling temp files without touching target paths.
       Same-content target files are reused; different-content targets are rejected unless
       ``overwrite_conflicts=True`` (which creates rollbackable backups).
    2. Commit: insert all rows with strict ``INSERT INTO``, debit usage rollups, rebuild FTS,
       and publish staged files immediately before SQLite ``COMMIT``. Any failure rolls back
       both SQLite and every filesystem change.
    """
    path = Path(bundle_path)
    if not path.is_file() or _is_link(path):
        raise ValueError(f'Cold archive bundle not found: {path}')
    db = store.db
    # Releasing a savepoint does not commit the outer transaction. We must own
    # the final COMMIT before discarding backups of replaced asset files.
    if db.in_transaction:
        raise RuntimeError('Cold restore requires its own top-level transaction')

    payload, root_sid, tree_ids, buckets, staged_writes, asset_counts = _prepare_cold_bundle_restore(
        store, path, overwrite_conflicts=overwrite_conflicts,
    )
    tables = payload['tables']
    published_new: list[Path] = []
    replaced_backups: list[tuple[Path, Path]] = []
    try:
        with store.transaction():
            _check_no_existing_sessions(db, tree_ids)
            # Insert tables in strict topological parent -> child order without silent REPLACE.
            for table in BUNDLE_TABLES:
                rows = tables.get(table) or []
                if not rows or not _table_exists(db, table):
                    continue
                valid_cols = _table_columns(db, table)
                deferred_run_parents: list[tuple[str, str]] = []
                deferred_env_corrs: list[tuple[str, str]] = []
                for row in rows:
                    cols = [c for c in row.keys() if c in valid_cols]
                    if not cols:
                        continue
                    vals = [row[c] for c in cols]
                    col_sql = ','.join(f'"{c}"' for c in cols)
                    ph = _placeholders(cols)
                    if table == 'runs' and 'parent_run_id' in cols:
                        idx = cols.index('parent_run_id')
                        saved_parent = vals[idx]
                        vals[idx] = None
                        db.execute(f'INSERT INTO "{table}" ({col_sql}) VALUES ({ph})', tuple(vals))
                        if saved_parent:
                            deferred_run_parents.append((saved_parent, row['id']))
                    elif table == 'mailbox_envelopes' and 'correlation_id' in cols:
                        idx = cols.index('correlation_id')
                        saved_corr = vals[idx]
                        vals[idx] = None
                        db.execute(f'INSERT INTO "{table}" ({col_sql}) VALUES ({ph})', tuple(vals))
                        if saved_corr:
                            deferred_env_corrs.append((saved_corr, row['input_id']))
                    else:
                        db.execute(f'INSERT INTO "{table}" ({col_sql}) VALUES ({ph})', tuple(vals))
                for saved_parent, rid in deferred_run_parents:
                    db.execute('UPDATE runs SET parent_run_id=? WHERE id=?', (saved_parent, rid))
                for saved_corr, env_input_id in deferred_env_corrs:
                    db.execute(
                        'UPDATE mailbox_envelopes SET correlation_id=? WHERE input_id=?',
                        (saved_corr, env_input_id),
                    )

            # Ensure restored sessions are visible in UI (not left soft-deleted).
            sph = _placeholders(tree_ids)
            db.execute(f'UPDATE sessions SET deleted_at=NULL WHERE id IN ({sph})', tuple(tree_ids))
            _debit_usage_rollups(db, buckets)

            # Rebuild FTS5 entries for restored rows.
            if getattr(store, '_has_history_fts', False):
                for m in tables.get('messages') or ():
                    if m.get('role') in ('user', 'assistant'):
                        seq = m.get('seq')
                        inj = db.execute(
                            "SELECT 1 FROM events WHERE session_id=? AND seq=? "
                            "AND kind IN ('runtime_injection', 'workspace_context_invalidated') LIMIT 1",
                            (m['session_id'], (seq or 0) + 1),
                        ).fetchone()
                        if inj is None:
                            mrow = db.execute('SELECT rowid FROM messages WHERE id=?', (m['id'],)).fetchone()
                            if mrow is not None:
                                try:
                                    content = json.loads(m['content_json'])
                                except (TypeError, ValueError):
                                    content = m.get('content_json')
                                store._index_message_fts(
                                    m['id'], m['session_id'], m.get('run_id'), m['role'], content, mrow[0],
                                )
                run_session = {r['id']: r['session_id'] for r in (tables.get('runs') or ())}
                step_run = {s['id']: s['run_id'] for s in (tables.get('steps') or ())}
                for c in tables.get('calls') or ():
                    rid = step_run.get(c['step_id'], '')
                    sid = run_session.get(rid, '')
                    crow = db.execute('SELECT rowid FROM calls WHERE id=?', (c['id'],)).fetchone()
                    if crow is not None and sid:
                        store._index_call_fts(
                            c['id'], sid, rid, c['tool_name'], c['state'], c['args_json'], c.get('result_json'), crow[0],
                        )
                for r in tables.get('runs') or ():
                    rrow = db.execute('SELECT rowid FROM runs WHERE id=?', (r['id'],)).fetchone()
                    if rrow is not None:
                        store._index_run_fts(r['id'], r['session_id'], r['status'], r.get('end_reason'), rrow[0])

            # All SQL statements succeeded; publish already-fsynced staged files right before COMMIT.
            for item in staged_writes:
                if _is_link(item.target):
                    raise ValueError(f'Refusing to overwrite symlinked asset path: {item.target.name}')
                if item.target.exists():
                    if not item.target.is_file():
                        raise ValueError(f'Existing asset path is not a regular file: {item.target.name}')
                    cur_sha, cur_bytes = _sha256_file(item.target)
                    if cur_sha == item.expected_sha and (
                        item.expected_bytes is None or cur_bytes == item.expected_bytes
                    ):
                        item.stage_path.unlink(missing_ok=True)
                        continue
                    if not overwrite_conflicts:
                        raise ValueError(
                            f'Existing managed asset has different content; refusing to overwrite: {item.target.name}'
                        )
                    bak = _reserve_backup_path(item.target)
                    os.replace(item.target, bak)
                    replaced_backups.append((item.target, bak))
                    os.replace(item.stage_path, item.target)
                else:
                    os.replace(item.stage_path, item.target)
                    published_new.append(item.target)

        # SQLite transaction committed; backups are no longer needed.
        for _, bak in replaced_backups:
            try:
                bak.unlink(missing_ok=True)
            except OSError:
                pass
    except BaseException:
        for p in reversed(published_new):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        for target, bak in reversed(replaced_backups):
            try:
                if bak.exists():
                    os.replace(bak, target)
            except OSError:
                pass
        raise
    finally:
        for item in staged_writes:
            try:
                item.stage_path.unlink(missing_ok=True)
            except OSError:
                pass

    if getattr(store, '_event_listeners', None):
        for listener in tuple(store._event_listeners):
            try:
                listener(root_sid, store.latest_event_seq(root_sid))
            except Exception:
                pass
    return {
        'restored': True,
        'session': root_sid,
        'restored_sessions': len(tree_ids),
        'restored_attachments': asset_counts['attachments'],
        'restored_checkpoint_objects': asset_counts['checkpoint_objects'],
    }
