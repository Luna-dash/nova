"""Lossless L4 payload storage; SQLite keeps state and small image projections.

Archive files are part of durable state, NOT a cache. Never remove them on a timer.
A failed write/transaction can leave an unreferenced file, never a dangling ref.
"""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import warnings
import zlib

from nova.store.capabilities import store_capabilities

MARKER = '_nova_l4'
SKELETON_MARKER = '_nova_skeleton'
BLOB_MARKER = '_nova_blob'
BLOB_MIN_BYTES = 4096
FRAME_BLOB_MIN_BYTES = 1024
DEFAULT_TRIGGER = 4 * 1024 * 1024
DEFAULT_BATCH_BYTES = 32 * 1024 * 1024
AUTO_CHECK_INTERVAL = 60  # seconds; explicit status/archive commands remain immediate
MIN_BYTES = 4096
FIELDS = (('steps', 'request_json'), ('code_outputs', 'streams_json'))


class ArchiveError(ValueError):
    pass


class SkeletonizedPayloadError(ArchiveError):
    """Raised when attempting to read the full body of a skeletonized record."""


def _utc_now_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def root(store):
    return store.path.parent / (store.path.name + '.l4')


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def reference(text):
    value = json.loads(text)
    return value if isinstance(value, dict) and MARKER in value else None


def skeleton_reference(text):
    value = json.loads(text)
    return value if isinstance(value, dict) and SKELETON_MARKER in value else None


def _is_blob_ref(value):
    return isinstance(value, dict) and BLOB_MARKER in value


def _blob_slots(request):
    """Yield (message index or None for tools, digest); nested data is never a ref."""
    if not isinstance(request, dict):
        return
    tools = request.get('tools')
    if _is_blob_ref(tools):
        yield None, _blob_digest(tools)
    messages = request.get('messages')
    if isinstance(messages, list):
        for index, message in enumerate(messages):
            if _is_blob_ref(message):
                yield index, _blob_digest(message)


def extract_blob_refs(value):
    return sorted({digest for _, digest in _blob_slots(value)})


def _model_projection(request):
    model = request.get('model') if isinstance(request, dict) else None
    if not isinstance(model, dict):
        return {}
    proj = {}
    if isinstance(model.get('profile_id'), str) and model['profile_id']:
        proj['profile_id'] = model['profile_id']
    fb = model.get('fallback')
    if isinstance(fb, dict) and isinstance(fb.get('active'), str) and fb['active']:
        proj['fallback'] = {'active': fb['active']}
    return {'model': proj} if proj else {}


def _has_blob_created_at(store):
    return store_capabilities(store).request_blob_created_at


def _store_blob(store, kind, value, *, min_bytes=BLOB_MIN_BYTES, has_created_at=None):
    raw = dumps(value).encode('utf-8')
    if len(raw) < min_bytes:
        return value
    digest = hashlib.sha256(raw).hexdigest()
    compressed = zlib.compress(raw, level=6)
    if has_created_at is None:
        has_created_at = _has_blob_created_at(store)
    if has_created_at:
        store.db.execute(
            'INSERT OR IGNORE INTO request_blobs (sha256, kind, data, created_at) VALUES (?, ?, ?, ?)',
            (digest, kind, compressed, _utc_now_iso()),
        )
    else:
        store.db.execute(
            'INSERT OR IGNORE INTO request_blobs (sha256, kind, data) VALUES (?, ?, ?)',
            (digest, kind, compressed),
        )
    return {BLOB_MARKER: digest, 'kind': kind, 'bytes': len(raw)}


def _blob_digest(ref):
    digest = ref.get(BLOB_MARKER)
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ArchiveError('Invalid request blob reference')
    return digest


def _load_blob(store, digest):
    row = store.db.execute('SELECT data FROM request_blobs WHERE sha256=?', (digest,)).fetchone()
    if row is None:
        raise ArchiveError('Missing request blob: ' + digest[:12])
    try:
        raw = zlib.decompress(row[0])
    except zlib.error as exc:
        raise ArchiveError('Corrupt request blob: ' + digest[:12]) from exc
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ArchiveError('Request blob checksum mismatch: ' + digest[:12])
    return json.loads(raw.decode('utf-8'))


def _read(store, ref):
    meta = ref[MARKER]
    if (not isinstance(meta, dict) or meta.get('version') != 1
            or not isinstance(meta.get('sha256'), str)
            or not re.fullmatch('[0-9a-f]{64}', meta['sha256'])
            or type(meta.get('bytes')) is not int or meta['bytes'] < 0):
        raise ArchiveError('Invalid L4 reference')
    path = root(store) / (meta['sha256'] + '.json.gz')
    try:
        with gzip.open(path, 'rb') as stream:
            raw = stream.read(meta['bytes'] + 1)
        if len(raw) != meta['bytes'] or hashlib.sha256(raw).hexdigest() != meta['sha256']:
            raise ArchiveError('L4 checksum/length mismatch: ' + path.name)
        return raw.decode('utf-8')
    except (OSError, EOFError, UnicodeError) as exc:
        raise ArchiveError('Cannot read L4 payload: ' + str(path)) from exc


def deduplicate_request(store, request):
    """Deduplicate static tools and historical message frames into compressed request_blobs.

    The trailing message stays inline unless it is a system/runtime_environment frame,
    preventing O(N^2) prefix duplication across multi-step sessions while keeping
    single-turn large requests eligible for direct L4 archival.
    """
    if not isinstance(request, dict):
        return request
    if not store_capabilities(store).request_blobs:
        return request
    has_created_at = _has_blob_created_at(store)
    out = dict(request)
    tools = out.get('tools')
    if isinstance(tools, list) and tools:
        out['tools'] = _store_blob(store, 'tools', tools, has_created_at=has_created_at)
    messages = out.get('messages')
    if isinstance(messages, list) and messages:
        changed = False
        new_messages = []
        last_idx = len(messages) - 1
        for idx, msg in enumerate(messages):
            if isinstance(msg, dict) and not _is_blob_ref(msg):
                is_prefix_meta = (
                    msg.get('role') == 'system'
                    or (isinstance(msg.get('content'), dict)
                        and 'runtime_environment' in msg['content'])
                )
                if is_prefix_meta or (len(messages) > 1 and idx < last_idx):
                    replaced = _store_blob(
                        store, 'message', msg,
                        min_bytes=FRAME_BLOB_MIN_BYTES, has_created_at=has_created_at,
                    )
                    if replaced is not msg:
                        changed = True
                    new_messages.append(replaced)
                    continue
            new_messages.append(msg)
        if changed:
            out['messages'] = new_messages
    return out


def _hydrate_and_count_blobs(store, value):
    """Return the original object if inline; count distinct digests per request."""
    out = value
    seen = set()
    for index, digest in _blob_slots(value):
        item = _load_blob(store, digest)
        if _is_blob_ref(item):
            raise ArchiveError('Unresolved request blob reference: ' + digest[:12])
        seen.add(digest)
        if out is value:
            out = dict(value)
        if index is None:
            out['tools'] = item
        else:
            if out['messages'] is value['messages']:
                out['messages'] = list(value['messages'])
            out['messages'][index] = item
    return out, len(seen)


def hydrate_blobs(store, value):
    return _hydrate_and_count_blobs(store, value)[0]


def load(store, text, *, projection=False):
    value = json.loads(text)
    if isinstance(value, dict) and SKELETON_MARKER in value:
        if projection:
            return {**value.get('image_projection', {'media': {}}), **value.get('model_projection', {})}
        raise SkeletonizedPayloadError('Payload was skeletonized by retention policy')
    if isinstance(value, dict) and MARKER in value:
        if projection:
            return {**value.get('image_projection', {}), **value.get('model_projection', {})}
        value = json.loads(_read(store, value))
    elif projection:
        return value
    return hydrate_blobs(store, value)


def _projection(request):
    # Exactly the subset consumed by accepted_image_refs/sent_attachments.
    return {'media': request.get('media', {})}


def make_skeleton_stub(text, *, request=False, pruned_at=None, store=None):
    """Build a compact _nova_skeleton tombstone preserving billing & image projections."""
    parsed = json.loads(text) if isinstance(text, str) else text
    raw_bytes = len(text.encode('utf-8')) if isinstance(text, str) else len(dumps(parsed).encode('utf-8'))
    image_proj = None
    model_proj = {}
    if isinstance(parsed, dict) and SKELETON_MARKER in parsed:
        return text if isinstance(text, str) else dumps(parsed)
    if isinstance(parsed, dict) and MARKER in parsed:
        raw_bytes = int(parsed[MARKER].get('bytes', raw_bytes))
        if request:
            image_proj = parsed.get('image_projection') or {'media': {}}
            if isinstance(parsed.get('model_projection'), dict):
                model_proj = parsed['model_projection']
            elif store is not None:
                try:
                    inner = json.loads(_read(store, parsed))
                    model_proj = _model_projection(inner)
                except (ArchiveError, ValueError):
                    model_proj = {}
    elif request and isinstance(parsed, dict):
        image_proj = _projection(parsed)
        model_proj = _model_projection(parsed)
    stub = {
        SKELETON_MARKER: {
            'version': 1,
            'bytes': raw_bytes,
            'pruned_at': pruned_at or _utc_now_iso(),
        }
    }
    if request:
        stub['image_projection'] = image_proj if image_proj is not None else {'media': {}}
        if model_proj:
            stub['model_projection'] = model_proj
    return dumps(stub)


def _write(store, text, *, request=False):
    raw = text.encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    ref = {MARKER: {'version': 1, 'sha256': digest, 'bytes': len(raw)}}
    if request:
        parsed = json.loads(text)
        ref['image_projection'] = _projection(parsed)
        model_proj = _model_projection(parsed)
        if model_proj:
            ref['model_projection'] = model_proj
        blob_refs = extract_blob_refs(parsed)
        if blob_refs:
            ref['blob_refs'] = blob_refs
    directory = root(store)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (digest + '.json.gz')
    if target.exists():
        _read(store, ref)  # Never trust an existing/truncated object.
        return dumps(ref)
    fd, temp = tempfile.mkstemp(prefix='.pending-', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(gzip.compress(raw, compresslevel=6, mtime=0))
            stream.flush()
            os.fsync(stream.fileno())
        # Validate compressed data before publishing a durable reference.
        if gzip.decompress(Path(temp).read_bytes()) != raw:
            raise ArchiveError('L4 write verification failed')
        os.replace(temp, target)
        if os.name != 'nt':
            descriptor = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        _read(store, ref)
        return dumps(ref)
    finally:
        Path(temp).unlink(missing_ok=True)


def _rows(store, *, keep_steps=2):
    # Global newest snapshots stay hot; unfinished requests are never candidates.
    caps = store_capabilities(store)
    for table, field in FIELDS:
        if not caps.has_table(table):
            continue
        condition = ''
        args = ()
        if table == 'steps':
            condition = "WHERE state!='request_started' AND id NOT IN (SELECT id FROM steps ORDER BY rowid DESC LIMIT ?)"
            args = (keep_steps,)
        cursor = store.db.execute(f'SELECT id,{field} FROM {table} {condition} ORDER BY rowid', args)
        for row in cursor:
            text = row[field]
            if len(text) >= MIN_BYTES and reference(text) is None and skeleton_reference(text) is None:
                yield table, field, row['id'], text


def status(store):
    caps = store_capabilities(store)
    result = {'archive_directory': str(root(store)), 'trigger_bytes': DEFAULT_TRIGGER,
              'keep_steps': 2, 'hot_bytes': 0, 'archived_records': 0,
              'skeleton_records': 0, 'archived_raw_bytes': 0, 'fields': {}}
    for table, field in FIELDS:
        if not caps.has_table(table):
            result['fields'][table] = {
                'hot_bytes': 0,
                'archived_records': 0,
                'skeleton_records': 0,
            }
            continue
        # SQL filters small refs; do not decode/transfer all large hot snapshots.
        rows = store.db.execute(f'SELECT {field} FROM {table} WHERE json_type({field}, \'$.{MARKER}\') IS NOT NULL')
        refs = [reference(row[0]) for row in rows]
        skel_rows = store.db.execute(
            f'SELECT {field} FROM {table} WHERE json_type({field}, \'$.{SKELETON_MARKER}\') IS NOT NULL'
        ).fetchall()
        stored = store.db.execute(f'SELECT COALESCE(SUM(length(CAST({field} AS BLOB))),0) FROM {table}').fetchone()[0]
        ref_bytes = sum(len(dumps(ref).encode('utf-8')) for ref in refs)
        skel_bytes = sum(len(row[0].encode('utf-8')) for row in skel_rows)
        hot_bytes = max(0, stored - ref_bytes - skel_bytes)
        result['fields'][table] = {
            'hot_bytes': hot_bytes,
            'archived_records': len(refs),
            'skeleton_records': len(skel_rows),
        }
        result['hot_bytes'] += hot_bytes
        result['archived_records'] += len(refs)
        result['skeleton_records'] += len(skel_rows)
        result['archived_raw_bytes'] += sum(ref[MARKER]['bytes'] for ref in refs)
    page_size = store.db.execute('PRAGMA page_size').fetchone()[0]
    result['database_bytes'] = store.path.stat().st_size
    result['free_page_bytes'] = store.db.execute('PRAGMA freelist_count').fetchone()[0] * page_size
    result['auto_vacuum'] = store.db.execute('PRAGMA auto_vacuum').fetchone()[0]
    result['wal_bytes'] = Path(str(store.path) + '-wal').stat().st_size if Path(str(store.path) + '-wal').exists() else 0
    result['archive_bytes'] = sum(p.stat().st_size for p in root(store).glob('*.json.gz'))
    if caps.request_blobs:
        blob_row = store.db.execute('SELECT COUNT(*), COALESCE(SUM(length(data)), 0) FROM request_blobs').fetchone()
        result['blob_count'] = blob_row[0]
        result['blob_bytes'] = blob_row[1]
    return result


def archive(store, *, apply=False, keep_steps=2, max_records=64,
            max_bytes=DEFAULT_BATCH_BYTES):
    if keep_steps < 0 or max_records <= 0 or max_bytes <= 0:
        raise ValueError('Invalid archive limits')
    result = {'applied': apply, 'records': 0, 'raw_bytes': 0, 'replaced_bytes': 0}
    # IMMEDIATE prevents state changes between selection, durable files and refs;
    # dry-run stays strictly read-only via read_snapshot().
    ctx = store.transaction() if apply else store.read_snapshot()
    with ctx:
        for table, field, ident, text in _rows(store, keep_steps=keep_steps):
            size = len(text.encode('utf-8'))
            if result['records'] and (result['records'] >= max_records or result['raw_bytes'] + size > max_bytes):
                break
            if apply:
                stub = _write(store, text, request=table == 'steps')
                store.db.execute(f'UPDATE {table} SET {field}=? WHERE id=?', (stub, ident))
                result['replaced_bytes'] += size - len(stub.encode('utf-8'))
            result['records'] += 1
            result['raw_bytes'] += size
    return result


def verify(store, *, restore=False):
    caps = store_capabilities(store)
    count = 0
    verified_blobs = 0
    # Atomic restoration: one missing object leaves ALL refs untouched;
    # pure verification runs inside a read-only snapshot.
    ctx = store.transaction() if restore else store.read_snapshot()
    with ctx:
        # Check inline requests before restore makes L4 requests inline, too.
        if caps.has_table('steps'):
            blob_rows = store.db.execute(
                f"SELECT id, request_json FROM steps "
                f"WHERE json_type(request_json, '$.{MARKER}') IS NULL "
                f"AND json_type(request_json, '$.{SKELETON_MARKER}') IS NULL "
                f"AND instr(request_json, '\"{BLOB_MARKER}\"') > 0"
            )
            for row in blob_rows:
                try:
                    parsed = json.loads(row['request_json'])
                except ValueError as exc:
                    raise ArchiveError('Corrupt step request JSON: ' + str(row['id'])) from exc
                _, blob_count = _hydrate_and_count_blobs(store, parsed)
                verified_blobs += blob_count

        for table, field in FIELDS:
            if not caps.has_table(table):
                continue
            rows = store.db.execute(f'SELECT id,{field} FROM {table} WHERE json_type({field}, \'$.{MARKER}\') IS NOT NULL')
            for row in rows:
                text = _read(store, reference(row[field]))
                parsed = json.loads(text)
                if table == 'steps':
                    _, blob_count = _hydrate_and_count_blobs(store, parsed)
                    verified_blobs += blob_count
                if restore:
                    store.db.execute(f'UPDATE {table} SET {field}=? WHERE id=?', (text, row['id']))
                count += 1
    return {'verified_records': count, 'verified_blobs': verified_blobs, 'restored': restore,
            'archive_files_retained': True}


def vacuum(store):
    # Check every referenced object before a maintenance operation.
    verify(store)
    checkpoint = store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
    if checkpoint[0]:
        raise ArchiveError('Database busy; close other readers before vacuum')
    if store.db.execute('PRAGMA auto_vacuum').fetchone()[0] != 2:
        store.db.execute('PRAGMA auto_vacuum=INCREMENTAL')
    store.db.execute('VACUUM')
    checkpoint = store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
    if checkpoint[0]:
        raise ArchiveError('Vacuum finished but WAL is busy; retry checkpoint when idle')
    return status(store)


def automatic(store):
    """Check hot payloads at most once per minute, including after failures."""
    try:
        now = time.monotonic()
        if now < getattr(store, '_archive_check_after', float('-inf')):
            return
        # Cheap upper bound; no payload scan while the database is small.
        size = store.db.execute('PRAGMA page_size').fetchone()[0]
        used = (store.db.execute('PRAGMA page_count').fetchone()[0]
                - store.db.execute('PRAGMA freelist_count').fetchone()[0]) * size
        if used < DEFAULT_TRIGGER:
            return
        # Set before scanning/writing so failures and low hot-byte counts back off too.
        store._archive_check_after = now + AUTO_CHECK_INTERVAL
        if status(store)['hot_bytes'] >= DEFAULT_TRIGGER:
            archive(store, apply=True)
    except (OSError, ValueError, sqlite3.Error) as exc:
        warnings.warn(f'L4 automatic archive failed; hot records retained: {exc}', RuntimeWarning, stacklevel=2)
