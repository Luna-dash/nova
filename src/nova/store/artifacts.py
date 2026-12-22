"""Attachment and code-output storage for Store."""
import json

from nova.store.records import encode, now, uid


class ArtifactMixin:
    """Mixin for Store; relies on self.db, self.transaction() and self._event()."""

    def _validate_attachment_refs(self, session, content):
        if not isinstance(content, dict):
            return
        containers = [content]
        if isinstance(content.get('result'), dict):
            containers.append(content['result'])
        for container in containers:
            if 'attachments' not in container:
                continue
            refs = container['attachments']
            if not isinstance(refs, (list, tuple)):
                raise ValueError('Attachments must be a list of references')
            for ref in refs:
                if not isinstance(ref, dict) or not isinstance(ref.get('artifact_id'), str):
                    raise ValueError('Attachment reference requires a complete artifact_id')
                if 'data' in ref:
                    raise ValueError('Attachment bytes are request-local, not durable message data')
                if self.attachment(session, ref['artifact_id']) is None:
                    raise ValueError('Attachment is not registered in this session')

    def save_code_output(self, session, call_id, streams, counts, quota, *, source_complete=True):
        saved = sum(map(len, streams.values()))
        complete = source_complete and all(len(streams[key]) == counts[key] for key in streams)
        ident = uid()
        with self.transaction():
            used = self.db.execute('SELECT COALESCE(SUM(saved_chars),0) FROM code_outputs '
                                   'WHERE session_id=?', (session,)).fetchone()[0]
            if used + saved > quota:
                raise ValueError('Output archive session quota exceeded')
            self.db.execute('INSERT INTO code_outputs VALUES (?,?,?,?,?,?,?)',
                            (ident, session, call_id, encode(streams), encode(counts), saved, int(complete)))
        return {'output_id': ident, 'saved_chars': {key: len(value) for key, value in streams.items()},
                'observed_chars': counts, 'complete': complete,
                'read_tool': 'output_read'}

    def code_output(self, session, ident):
        row = self.db.execute('SELECT * FROM code_outputs WHERE session_id=? AND id=?',
                              (session, ident)).fetchone()
        if row is None:
            return None
        from nova.store.archive import SKELETON_MARKER, SkeletonizedPayloadError, skeleton_reference
        try:
            streams = self.load_payload(row['streams_json'])
        except SkeletonizedPayloadError:
            stub = skeleton_reference(row['streams_json']) or {}
            return {'expired': True, 'counts': json.loads(row['counts_json']),
                    'complete': bool(row['complete']), 'skeleton': stub.get(SKELETON_MARKER)}
        return {'streams': streams, 'counts': json.loads(row['counts_json']),
                'complete': bool(row['complete'])}

    def has_session_code_outputs(self, session) -> bool:
        row = self.db.execute('SELECT 1 FROM code_outputs WHERE session_id=? LIMIT 1', (session,)).fetchone()
        return row is not None

    def has_session_attachments(self, session) -> bool:
        row = self.db.execute('SELECT 1 FROM artifacts WHERE session_id=? LIMIT 1', (session,)).fetchone()
        return row is not None

    def attachment(self, session, ident):
        row = self.db.execute('SELECT * FROM artifacts WHERE id=? AND session_id=?', (ident, session)).fetchone()
        if row is None:
            return None
        record = dict(row)
        record.update(json.loads(row['metadata_json']))
        return record

    def attachment_by_hash(self, session, digest):
        row = self.db.execute("SELECT * FROM artifacts WHERE session_id=? AND sha256=? "
                               "AND json_extract(metadata_json, '$.source_path') IS NULL",
                              (session, digest)).fetchone()
        if row is None:
            return None
        record = dict(row)
        record.update(json.loads(row['metadata_json']))
        return record

    def register_attachment(self, session, ident, relative_path, digest, byte_count,
                            media_type, image_format, name, width=None, height=None, *,
                            call_id=None, source_path=None, kind='image', extra_metadata=None):
        if len(digest) != 64 or byte_count < 0 or kind not in ('image', 'document', 'file'):
            raise ValueError('Invalid attachment metadata')
        if kind == 'image' and (not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0):
            raise ValueError('Invalid attachment metadata')
        meta = {'kind': kind, 'format': image_format, 'name': name, 'width': width,
                'height': height, 'created_at': now()}
        if source_path:
            meta['source_path'] = source_path
        if isinstance(extra_metadata, dict):
            for key, value in extra_metadata.items():
                if key not in ('kind', 'format', 'name', 'width', 'height', 'created_at', 'source_path') and value is not None:
                    meta[key] = value
        metadata = encode(meta)
        with self.transaction():
            old = self.attachment(session, ident) if source_path else self.attachment_by_hash(session, digest)
            if old is not None:
                return old
            self.db.execute('INSERT INTO artifacts '
                            '(id,session_id,call_id,relative_path,sha256,byte_count,media_type,metadata_json) '
                            'VALUES (?,?,?,?,?,?,?,?)',
                            (ident, session, call_id, relative_path, digest, byte_count,
                             media_type, metadata))
            return self.attachment(session, ident)

    def accepted_image_refs(self, session):
        """Only committed valid replies consume the image references they received."""
        accepted = set()
        rows = self.db.execute("""SELECT s.request_json FROM steps s
            JOIN runs r ON r.id=s.run_id
            WHERE r.session_id=? AND s.state='completed'""", (session,))
        for row in rows:
            request = self.load_payload(row['request_json'], projection=True)
            media = request.get('media', {}) if isinstance(request, dict) else {}
            if isinstance(media, dict):
                accepted.update(media.get('sent_image_refs', ()))
        return accepted

    def sent_attachments(self, session):
        """Return latest image projections whose request reached completed."""
        latest = {}
        rows = self.db.execute("""SELECT s.request_json FROM steps s
            JOIN runs r ON r.id=s.run_id
            WHERE r.session_id=? AND s.state='completed' ORDER BY s.rowid""", (session,)).fetchall()
        for row in rows:
            try:
                request = self.load_payload(row['request_json'], projection=True)
            except (TypeError, ValueError):
                continue
            media = request.get('media', ()) if isinstance(request, dict) else ()
            if isinstance(media, dict) and isinstance(media.get('attachment_ids'), list):
                sent = set(media.get('sent_attachment_ids', ()))
                for ident in media['attachment_ids']:
                    latest[ident] = ident in sent
            elif isinstance(media, list):
                for item in media:
                    if isinstance(item, dict) and isinstance(item.get('artifact_id'), str):
                        latest[item['artifact_id']] = (item.get('projection') == 'image'
                                                      and item.get('reason') == 'image')
        return {ident for ident, sent in latest.items() if sent}
