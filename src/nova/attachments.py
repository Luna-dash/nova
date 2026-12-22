"""Durable image & document attachments. Message history stores references, never file bytes."""
import asyncio
import base64
from io import BytesIO
import hashlib
import os
from pathlib import Path
import stat
import threading
from types import SimpleNamespace
import warnings

from nova.atomic_io import atomic_write_bytes
from nova.attachment_docs import (
    DEFAULT_INLINE_EXCERPT_CHARS,
    IMAGE_EXTENSIONS,
    MAX_READ_CHARS,
    DocumentError,
    extension_for_document,
    extract_document_text,
    verify_document,
    verify_passthrough_file,
)
from nova.tools.workspace import Workspace, ReadError

SUPPORTED = {
    'PNG': ('png', 'image/png'),
    'JPEG': ('jpg', 'image/jpeg'),
    'GIF': ('gif', 'image/gif'),
    'WEBP': ('webp', 'image/webp'),
}
DOC_META_KEYS = ('summary', 'preview', 'pages', 'sheets', 'sheet_count', 'rows', 'columns', 'lines', 'total_chars', 'extension')
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_PASSTHROUGH_BYTES = 512 * 1024 * 1024
STREAM_CHUNK_BYTES = 1024 * 1024
DEFAULT_MAX_PIXELS = 40_000_000
MAX_DIMENSION = 20_000


class AttachmentError(ValueError):
    """A recoverable import/read error with a stable, user-displayable code."""


def attachment_references(value):
    """Yield reference dictionaries from trusted stored JSON, without following them."""
    if isinstance(value, dict):
        refs = value.get('attachments')
        if isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, dict) and isinstance(ref.get('artifact_id'), str):
                    yield ref
        # ToolResult content may contain nested data, but do not interpret arbitrary
        # dictionaries with an artifact_id key as attachments.
    elif isinstance(value, list):
        for item in value:
            yield from attachment_references(item)


def verify_image(data, *, max_bytes=DEFAULT_MAX_BYTES, max_pixels=DEFAULT_MAX_PIXELS):
    """Validate encoded bytes and return bounded metadata; do not decompress into history."""
    if not isinstance(data, bytes) or not data:
        raise AttachmentError('empty_image')
    if len(data) > max_bytes:
        raise AttachmentError('image_bytes_limit')
    try:
        from PIL import Image
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                kind = image.format
                if kind not in SUPPORTED:
                    raise AttachmentError('unsupported_image_format')
                width, height = image.size
                if width <= 0 or height <= 0 or width > MAX_DIMENSION or height > MAX_DIMENSION:
                    raise AttachmentError('image_dimensions_limit')
                if width * height > max_pixels:
                    raise AttachmentError('image_pixels_limit')
                image.verify()
    except AttachmentError:
        raise
    except (OSError, ValueError, SyntaxError, Warning, Image.DecompressionBombError) as exc:
        raise AttachmentError('invalid_image') from exc
    extension, media_type = SUPPORTED[kind]
    return {'kind': 'image', 'format': kind.lower(), 'extension': extension, 'media_type': media_type,
            'width': width, 'height': height}


def _stream_sha256(path, *, max_bytes, empty_error='empty_attachment'):
    """Hash a regular file in fixed chunks without loading large payloads into memory."""
    hasher = hashlib.sha256()
    total = 0
    with path.open('rb') as stream:
        while True:
            chunk = stream.read(STREAM_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise AttachmentError('attachment_bytes_limit')
            hasher.update(chunk)
    if total <= 0:
        raise AttachmentError(empty_error)
    return hasher.hexdigest(), total


def verify_attachment(data, *, name='', max_bytes=DEFAULT_MAX_BYTES, max_pixels=DEFAULT_MAX_PIXELS,
                      allow_passthrough=False):
    """Validate supported image, document, or (when enabled) pass-through file bytes."""
    suffix = Path(name).suffix.lower() if name else ''
    is_image_name = suffix in IMAGE_EXTENSIONS
    if not isinstance(data, bytes) or not data:
        raise AttachmentError('empty_image' if is_image_name else 'empty_attachment')
    if len(data) > max_bytes:
        raise AttachmentError('image_bytes_limit' if is_image_name else 'attachment_bytes_limit')
    try:
        return verify_image(data, max_bytes=max_bytes, max_pixels=max_pixels)
    except AttachmentError as img_exc:
        if str(img_exc) in ('image_pixels_limit', 'image_dimensions_limit', 'unsupported_image_format'):
            if allow_passthrough:
                return verify_passthrough_file(len(data), name=name, reason=str(img_exc))
            raise
        try:
            return verify_document(data, name=name, max_bytes=max_bytes)
        except DocumentError as doc_exc:
            code = str(doc_exc)
            if code in (
                'encrypted_pdf',
                'document_too_large',
                'pdf_extractor_unavailable',
                'xlsx_extractor_unavailable',
                'xlsx_extraction_failed',
            ):
                if allow_passthrough:
                    return verify_passthrough_file(len(data), name=name, reason=code)
                raise AttachmentError(code) from doc_exc
            if code == 'unsupported_attachment_format':
                if is_image_name:
                    raise img_exc from None
                if allow_passthrough:
                    return verify_passthrough_file(len(data), name=name, reason='passthrough')
            raise AttachmentError(code) from doc_exc


class AttachmentService:
    """File/data ownership around Store's small durable attachment record methods."""

    def __init__(self, store, root, *, denied_paths=(), protected_paths=(),
                 file_scope='workspace', trusted_paths=(),
                 max_bytes=DEFAULT_MAX_BYTES, max_passthrough_bytes=DEFAULT_MAX_PASSTHROUGH_BYTES,
                 max_pixels=DEFAULT_MAX_PIXELS):
        self.store = store
        self.root = Path(root).resolve()
        self.denied_paths = tuple(denied_paths)
        self.protected_paths = tuple(protected_paths)
        self.file_scope = file_scope
        self.trusted_paths = tuple(str(p) for p in (trusted_paths or ()) if str(p).strip())
        self.max_bytes = max_bytes
        self.max_passthrough_bytes = max(max_bytes, max_passthrough_bytes)
        self.max_pixels = max_pixels

    def _effective_access(self, session):
        from nova.tools.workspace import resolve_effective_access_paths
        grants = self.store.access_paths(session) if session is not None else ()
        return resolve_effective_access_paths(
            grants,
            file_scope=self.file_scope,
            trusted_paths=self.trusted_paths,
            protected_paths=self.protected_paths,
        )

    def _source(self, workspace, raw, session=None):
        root = Path(workspace).resolve(strict=True)
        info = self.store.session_info(session) if session is not None else {}
        context = SimpleNamespace(workspace=root, cancelled=threading.Event(),
            files_dir=info.get('files_dir'),
            protected_paths=self.protected_paths,
            file_scope=self.file_scope,
            access_paths=self._effective_access(session))
        # Keep absolute in-workspace image paths compatible with legacy sessions.
        candidate = Path(raw)
        if candidate.is_absolute():
            base = root if candidate.is_relative_to(root) else None
            if base is None:
                # Windows 8.3 prefixes can name the same workspace. Validate
                # that prefix, then let Workspace inspect every child component.
                from nova.directories import checked_directory
                for parent in candidate.parents:
                    if parent.is_dir() and parent.samefile(root):
                        try:
                            checked_directory(parent)
                        except ValueError as exc:
                            raise AttachmentError('link_denied') from exc
                        base = parent
                        break
            if base is not None:
                raw = candidate.relative_to(base).as_posix()
            elif self.file_scope != 'full' and not context.access_paths and not context.files_dir:
                raise AttachmentError('outside_workspace')
        try:
            return Workspace(context, self.denied_paths, threading.Event()).target(raw)
        except ReadError as exc:
            raise AttachmentError(str(exc)) from exc

    def _doc_extra(self, metadata):
        return {key: metadata[key] for key in DOC_META_KEYS if key in metadata} or None

    def import_image(self, session, raw_path, *, workspace, call_id=None):
        try:
            source = self._source(workspace, raw_path, session)
            with source.open('rb') as stream:
                data = stream.read(self.max_bytes + 1)
        except OSError as exc:
            raise AttachmentError('image_read_failed') from exc
        if len(data) > self.max_bytes:
            raise AttachmentError('image_bytes_limit')
        return self._import_bytes(session, data, name=source.name, call_id=call_id, allow_documents=False)

    def import_file(self, session, raw_path, *, workspace, call_id=None):
        """Import any authorized attachment (image, document, or pass-through/large file) by reference."""
        try:
            source = self._source(workspace, raw_path, session)
            info = source.stat()
            if stat.S_ISDIR(info.st_mode):
                raise AttachmentError('directory_attachment_unsupported')
            if not stat.S_ISREG(info.st_mode):
                raise AttachmentError('attachment_read_failed')
            if info.st_size > self.max_passthrough_bytes:
                raise AttachmentError('attachment_bytes_limit')
        except AttachmentError:
            raise
        except OSError as exc:
            raise AttachmentError('attachment_read_failed') from exc
        return self.reference_file(session, str(source), call_id=call_id)

    def inspect_source(self, raw_path):
        """Inspect exactly the file explicitly attached by the user, not its directory."""
        source = Path(raw_path)
        if not source.is_absolute():
            raise AttachmentError('absolute_image_path_required')
        try:
            # Retain the selected lexical path so a retargeted symlink is detected on read.
            source = Path(os.path.abspath(source))
            resolved = source.resolve(strict=True)
            blocked = (*self.denied_paths, *self.protected_paths)
            if any(resolved == Path(p).resolve() or resolved.is_relative_to(Path(p).resolve())
                   for p in blocked):
                raise AttachmentError('image_path_denied')
            info = resolved.stat()
            if stat.S_ISDIR(info.st_mode):
                raise AttachmentError('directory_attachment_unsupported')
            if not stat.S_ISREG(info.st_mode):
                raise AttachmentError('attachment_missing')
            is_image_name = source.suffix.lower() in IMAGE_EXTENSIONS
            if info.st_size == 0:
                raise AttachmentError('empty_image' if is_image_name else 'empty_attachment')
            if info.st_size > self.max_passthrough_bytes:
                raise AttachmentError('attachment_bytes_limit')
            if info.st_size <= self.max_bytes:
                with source.open('rb') as stream:
                    data = stream.read(self.max_bytes + 1)
                if len(data) <= self.max_bytes:
                    metadata = verify_attachment(data, name=source.name, max_bytes=self.max_bytes,
                                                 max_pixels=self.max_pixels, allow_passthrough=True)
                    metadata['sha256'] = hashlib.sha256(data).hexdigest()
                    metadata['byte_count'] = len(data)
                    return source, resolved, data, metadata
            digest, actual_size = _stream_sha256(
                source, max_bytes=self.max_passthrough_bytes,
                empty_error='empty_image' if is_image_name else 'empty_attachment',
            )
        except AttachmentError:
            raise
        except OSError as exc:
            raise AttachmentError('attachment_missing') from exc
        metadata = verify_passthrough_file(actual_size, name=source.name, reason='size_limit')
        metadata['sha256'] = digest
        metadata['byte_count'] = actual_size
        return source, resolved, None, metadata

    def reference_file(self, session, raw_path, *, expected_sha256=None, call_id=None, inspected=None):
        if inspected is None:
            source, resolved, data, metadata = self.inspect_source(raw_path)
        else:
            source, resolved, data, metadata = inspected
        digest = metadata['sha256']
        byte_count = metadata['byte_count']
        if expected_sha256 and digest != expected_sha256:
            raise AttachmentError('attachment_hash_changed')
        ident = 'ref_' + hashlib.sha256((session + '\0' + str(source) + '\0' + digest).encode()).hexdigest()[:32]
        record = self.store.register_attachment(
            session, ident, ident, digest, byte_count, metadata['media_type'], metadata['format'],
            source.name, metadata.get('width'), metadata.get('height'), call_id=call_id,
            source_path=str(source), kind=metadata.get('kind', 'image'),
            extra_metadata=self._doc_extra(metadata))
        return self.describe(record)

    def import_bytes(self, session, data, *, name='image', call_id=None):
        """Import explicitly supplied attachment bytes without granting filesystem access."""
        return self._import_bytes(session, data, name=name, call_id=call_id,
                                  allow_documents=True, allow_passthrough=True)

    _RECOVERABLE_STORAGE_ERRORS = frozenset({
        'attachment_missing',
        'attachment_hash_changed',
        'attachment_size_changed',
        'empty_attachment',
        'empty_image',
        'attachment_bytes_limit',
    })

    def _write_managed_bytes(self, relative_path, ident, data):
        target = self._managed_target_path(relative_path, create_root=True)
        try:
            atomic_write_bytes(target, data, prefix='.' + ident + '.')
        except OSError as exc:
            raise AttachmentError('image_store_failed') from exc
        return target

    def _ensure_stored_record(self, session, record, data, digest):
        if record.get('sha256') != digest or record.get('byte_count') != len(data):
            raise AttachmentError(
                'attachment_size_changed' if record.get('byte_count') != len(data) else 'attachment_hash_changed'
            )
        try:
            verified, _, _ = self.verify_record(session, record['id'], allow_authorized_modified=False)
            return verified
        except AttachmentError as exc:
            if str(exc) not in self._RECOVERABLE_STORAGE_ERRORS:
                raise
        self._write_managed_bytes(record['relative_path'], record['id'], data)
        verified, _, _ = self.verify_record(session, record['id'], allow_authorized_modified=False)
        return verified

    def _import_bytes(self, session, data, *, name='image', call_id=None,
                      allow_documents=True, allow_passthrough=False):
        if allow_documents:
            metadata = verify_attachment(data, name=name, max_bytes=self.max_bytes,
                                         max_pixels=self.max_pixels, allow_passthrough=allow_passthrough)
        else:
            metadata = verify_image(data, max_bytes=self.max_bytes, max_pixels=self.max_pixels)
        digest = hashlib.sha256(data).hexdigest()
        old = self.store.attachment_by_hash(session, digest)
        if old is not None:
            return self.describe(self._ensure_stored_record(session, old, data, digest))
        # Session-scoped deterministic IDs permit the same bytes in independent sessions.
        ident = 'att_' + hashlib.sha256((session + '\0' + digest).encode()).hexdigest()[:32]
        filename = ident + '.' + metadata['extension']
        self._write_managed_bytes(filename, ident, data)
        record = self.store.register_attachment(
            session, ident, filename, digest, len(data), metadata['media_type'],
            metadata['format'], Path(name).name, metadata.get('width'), metadata.get('height'),
            call_id=call_id, kind=metadata.get('kind', 'image'),
            extra_metadata=self._doc_extra(metadata))
        return self.describe(self._ensure_stored_record(session, record, data, digest))

    def describe(self, record):
        info = {key: record.get(key) for key in
                ('id', 'session_id', 'call_id', 'sha256', 'byte_count', 'media_type',
                 'format', 'name', 'width', 'height', 'created_at')}
        info['kind'] = record.get('kind', 'image')
        for key in DOC_META_KEYS:
            if key in record:
                info[key] = record[key]
        return info

    def reference(self, session, artifact_id):
        record = self.store.attachment(session, artifact_id)
        if record is None:
            raise AttachmentError('unknown_attachment')
        return {'artifact_id': record['id'], **self.describe(record)}

    def authorized_source_path(self, session, record):
        """Return canonical local source_path only when authorized by the session's active file_scope."""
        source_path = record.get('source_path') if isinstance(record, dict) else None
        if not source_path or session is None:
            return None
        try:
            info = self.store.session_info(session)
            resolved = self._source(info['workspace'], source_path, session)
        except (AttachmentError, ValueError, OSError):
            return None
        return str(resolved)

    def authorized_path(self, session, artifact_id):
        record = self.store.attachment(session, artifact_id)
        if record is None:
            return None
        return self.authorized_source_path(session, record)

    def file_reference(self, session, artifact_id):
        """Plan a tool-readable path without reading bytes or creating files."""
        record = self.store.attachment(session, artifact_id)
        if record is None:
            raise AttachmentError('unknown_attachment')
        info = self.store.session_info(session)
        root = Path(info.get('files_dir') or info['workspace'])
        kind = record.get('kind', 'image')
        if kind in ('document', 'file'):
            extension = extension_for_document(record)
            subdir = 'file-inputs'
        else:
            extension = next(ext for ext, mime in SUPPORTED.values() if mime == record['media_type'])
            subdir = 'image-inputs'
        # Content-addressed, generated filename; never trust user filenames as paths.
        path = root / 'working-files' / subdir / (record['sha256'] + '.' + extension)
        context = SimpleNamespace(workspace=info['workspace'], files_dir=info.get('files_dir'),
                                  memory_dir=None, cancelled=threading.Event(),
                                  protected_paths=self.protected_paths)
        try:
            return str(Workspace(context, self.denied_paths, threading.Event()).target(str(path), allow_missing=True))
        except ReadError as exc:
            raise AttachmentError(str(exc)) from exc

    def _managed_target_path(self, relative_path, *, create_root=False):
        if not isinstance(relative_path, str) or not relative_path:
            raise AttachmentError('invalid_attachment_path')
        expected = Path(relative_path).name
        if not expected or expected in ('.', '..') or relative_path != expected:
            raise AttachmentError('invalid_attachment_path')
        from nova.directories import checked_directory, has_extended_or_device_prefix
        if has_extended_or_device_prefix(self.root):
            raise AttachmentError('invalid_attachment_path')
        for part in (*reversed(self.root.parents), self.root):
            if part.is_symlink() or getattr(part, 'is_junction', lambda: False)():
                raise AttachmentError('invalid_attachment_path')
        if create_root:
            try:
                root = checked_directory(self.root, create=True)
            except ValueError as exc:
                raise AttachmentError('invalid_attachment_path') from exc
            except OSError as exc:
                raise AttachmentError('image_store_failed') from exc
            if root != self.root:
                raise AttachmentError('invalid_attachment_path')
        else:
            if not self.root.exists():
                raise AttachmentError('attachment_missing')
            if not self.root.is_dir():
                raise AttachmentError('invalid_attachment_path')
        path = self.root / expected
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            raise AttachmentError('invalid_attachment_path')
        try:
            info = path.lstat()
        except FileNotFoundError:
            if create_root:
                return path
            raise AttachmentError('attachment_missing') from None
        except OSError as exc:
            raise AttachmentError('attachment_missing') from exc
        if not stat.S_ISREG(info.st_mode):
            raise AttachmentError('invalid_attachment_path')
        return path

    def _stored_path(self, record):
        path = self._managed_target_path(record.get('relative_path'), create_root=False)
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise AttachmentError('attachment_missing') from exc
        if resolved.parent != self.root or resolved != path.absolute():
            raise AttachmentError('invalid_attachment_path')
        return resolved

    def _verify_file_io(self, record):
        """Pure filesystem streaming verification (thread-safe; performs no SQLite calls)."""
        if record.get('source_path'):
            source = Path(os.path.abspath(record['source_path']))
            try:
                resolved = source.resolve(strict=True)
                blocked = (*self.denied_paths, *self.protected_paths)
                if any(resolved == Path(p).resolve() or resolved.is_relative_to(Path(p).resolve())
                       for p in blocked):
                    raise AttachmentError('image_path_denied')
                info = resolved.stat()
                if stat.S_ISDIR(info.st_mode):
                    raise AttachmentError('directory_attachment_unsupported')
                if not stat.S_ISREG(info.st_mode):
                    raise AttachmentError('attachment_missing')
                digest, actual_size = _stream_sha256(source, max_bytes=self.max_passthrough_bytes)
            except AttachmentError:
                raise
            except OSError as exc:
                raise AttachmentError('attachment_missing') from exc
            return source, actual_size, digest
        resolved = self._stored_path(record)
        try:
            digest, actual_size = _stream_sha256(resolved, max_bytes=self.max_bytes)
        except OSError as exc:
            raise AttachmentError('attachment_missing') from exc
        return resolved, actual_size, digest

    def verify_record(self, session, artifact_id, *, allow_authorized_modified=False):
        """Verify attachment integrity via streaming without forcing large files into RAM."""
        record = self.store.attachment(session, artifact_id)
        if record is None:
            raise AttachmentError('unknown_attachment')
        _, actual_size, digest = self._verify_file_io(record)
        if actual_size != record['byte_count'] or digest != record['sha256']:
            err_code = 'attachment_size_changed' if actual_size != record['byte_count'] else 'attachment_hash_changed'
            if allow_authorized_modified and record.get('source_path'):
                auth_path = self.authorized_source_path(session, record)
                if auth_path is not None:
                    _, _, _, live_meta = self.inspect_source(auth_path)
                    return record, True, live_meta
            raise AttachmentError(err_code)
        return record, False, None

    async def preview_payload(self, session, artifact_id):
        """Verify and build a bounded desktop/remote preview payload for a session attachment."""
        record = self.store.attachment(session, artifact_id)
        if record is None:
            raise AttachmentError('unknown_attachment')
        auth_path = self.authorized_source_path(session, record)
        src_file, actual_size, digest = await asyncio.to_thread(self._verify_file_io, record)
        modified = actual_size != record['byte_count'] or digest != record['sha256']
        live_meta = None
        data = None
        if modified:
            if auth_path is None:
                raise AttachmentError(
                    'attachment_size_changed' if actual_size != record['byte_count'] else 'attachment_hash_changed'
                )
            _, _, data, live_meta = await asyncio.to_thread(self.inspect_source, auth_path)
        effective = live_meta if live_meta is not None else record
        kind = effective.get('kind', 'image')
        if kind in ('document', 'file') or (modified and data is None):
            payload = {
                'kind': kind,
                'name': record['name'],
                'media_type': effective['media_type'],
                'format': effective.get('format', ''),
                'byte_count': effective['byte_count'],
                'summary': effective.get('summary', ''),
                'preview': effective.get('preview', ''),
                'url': '',
            }
            if modified:
                payload['modified_since_attach'] = True
            return payload
        if not modified:
            data = await asyncio.to_thread(src_file.read_bytes)
            if len(data) != record['byte_count'] or hashlib.sha256(data).hexdigest() != record['sha256']:
                raise AttachmentError('attachment_hash_changed')
        payload = {
            'kind': 'image',
            'name': record['name'],
            'media_type': effective['media_type'],
            'format': effective.get('format', ''),
            'byte_count': effective['byte_count'],
            'url': 'data:' + effective['media_type'] + ';base64,' + base64.b64encode(data).decode('ascii'),
        }
        if modified:
            payload['modified_since_attach'] = True
        return payload

    def _copy_verified_io(self, src_file, target_path, record):
        """Pure filesystem verified streaming copy (thread-safe; performs no SQLite calls)."""
        from nova.directories import checked_directory
        path = Path(target_path)
        checked_directory(path.parent, create=True)
        try:
            hasher = hashlib.sha256()
            written = 0
            with path.open('xb') as out, src_file.open('rb') as inp:
                while True:
                    chunk = inp.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > self.max_passthrough_bytes:
                        raise AttachmentError('attachment_bytes_limit')
                    hasher.update(chunk)
                    out.write(chunk)
            if written != record['byte_count'] or hasher.hexdigest() != record['sha256']:
                path.unlink(missing_ok=True)
                raise AttachmentError('attachment_hash_changed')
        except FileExistsError:
            try:
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise AttachmentError('image_reference_changed')
                existing_digest, _ = _stream_sha256(path, max_bytes=self.max_passthrough_bytes)
            except (AttachmentError, OSError):
                raise AttachmentError('image_reference_changed') from None
            if existing_digest != record['sha256']:
                raise AttachmentError('image_reference_changed') from None
        except AttachmentError:
            path.unlink(missing_ok=True)
            raise
        except OSError as exc:
            path.unlink(missing_ok=True)
            raise AttachmentError('attachment_read_failed') from exc
        return str(path)

    def export_verified(self, session, artifact_id):
        """Materialize only the user-attached file into the existing session file scope."""
        record, _, _ = self.verify_record(session, artifact_id, allow_authorized_modified=False)
        src_file = (Path(os.path.abspath(record['source_path'])) if record.get('source_path')
                    else self._stored_path(record))
        target = self.file_reference(session, artifact_id)
        exported = self._copy_verified_io(src_file, target, record)
        # Re-validate the target path binding after creation against symlinks/reparse points.
        return self.file_reference(session, artifact_id) if exported else exported

    def _read_source_bytes(self, raw_path):
        """Pure filesystem bounded read + SHA-256 verification without re-parsing document structure."""
        source = Path(raw_path)
        if not source.is_absolute():
            raise AttachmentError('absolute_image_path_required')
        try:
            source = Path(os.path.abspath(source))
            resolved = source.resolve(strict=True)
            blocked = (*self.denied_paths, *self.protected_paths)
            if any(resolved == Path(p).resolve() or resolved.is_relative_to(Path(p).resolve())
                   for p in blocked):
                raise AttachmentError('image_path_denied')
            info = resolved.stat()
            if stat.S_ISDIR(info.st_mode):
                raise AttachmentError('directory_attachment_unsupported')
            if not stat.S_ISREG(info.st_mode):
                raise AttachmentError('attachment_missing')
            is_image_name = source.suffix.lower() in IMAGE_EXTENSIONS
            if info.st_size == 0:
                raise AttachmentError('empty_image' if is_image_name else 'empty_attachment')
            if info.st_size > self.max_bytes:
                raise AttachmentError('attachment_bytes_limit')
            with source.open('rb') as stream:
                data = stream.read(self.max_bytes + 1)
        except AttachmentError:
            raise
        except OSError as exc:
            raise AttachmentError('attachment_missing') from exc
        if len(data) > self.max_bytes:
            raise AttachmentError('attachment_bytes_limit')
        return data, hashlib.sha256(data).hexdigest()

    def read_verified_io(self, record):
        """Thread-safe verified byte read for an already-fetched attachment record (no SQLite, no re-parse)."""
        if record.get('source_path'):
            data, digest = self._read_source_bytes(record['source_path'])
        else:
            resolved = self._stored_path(record)
            try:
                with resolved.open('rb') as stream:
                    data = stream.read(self.max_bytes + 1)
            except OSError as exc:
                raise AttachmentError('attachment_missing') from exc
            digest = hashlib.sha256(data).hexdigest()
        if len(data) != record['byte_count'] or len(data) > self.max_bytes:
            raise AttachmentError('attachment_size_changed')
        if digest != record['sha256']:
            raise AttachmentError('attachment_hash_changed')
        return data

    def read_for_projection_io(self, record, auth_path):
        """Thread-safe projection read tolerating live edits on authorized paths."""
        try:
            data = self.read_verified_io(record)
            return data, False, None
        except AttachmentError as exc:
            if str(exc) not in ('attachment_hash_changed', 'attachment_size_changed', 'attachment_bytes_limit'):
                raise
            if auth_path is None:
                raise
            _, _, data, live_meta = self.inspect_source(auth_path)
            return data, True, live_meta

    def read_verified(self, session, artifact_id):
        record = self.store.attachment(session, artifact_id)
        if record is None:
            raise AttachmentError('unknown_attachment')
        return record, self.read_verified_io(record)

    def read_for_projection(self, session, artifact_id):
        """Read attachment bytes for request projection, tolerating live edits on authorized paths."""
        record = self.store.attachment(session, artifact_id)
        if record is None:
            raise AttachmentError('unknown_attachment')
        auth_path = self.authorized_source_path(session, record)
        data, modified, live_meta = self.read_for_projection_io(record, auth_path)
        return record, data, modified, live_meta


    def read_document_text(self, session, artifact_id, *, offset=0,
                           max_chars=DEFAULT_INLINE_EXCERPT_CHARS,
                           page_start=None, page_end=None, sheet=None):
        record, data = self.read_verified(session, artifact_id)
        if record.get('kind', 'image') != 'document':
            raise AttachmentError('not_a_document_attachment')
        try:
            return record, extract_document_text(
                data, record, offset=offset, max_chars=max_chars,
                page_start=page_start, page_end=page_end, sheet=sheet)
        except DocumentError as exc:
            raise AttachmentError(str(exc)) from exc


def read_image_tool(service, session):
    """Register a verified reference; the following request performs projection."""
    from nova.core.types import ToolResult
    from nova.tools.registry import Tool

    async def read_image(arguments, context):
        modified_note = ''
        try:
            if 'path' in arguments:
                record = service.import_image(session, arguments['path'], workspace=context.workspace,
                                              call_id=context.call_id or None)
                ident = record['id']
                service.read_verified(session, ident)
            else:
                ident = arguments['artifact_id']
                try:
                    service.read_verified(session, ident)
                except AttachmentError as exc:
                    if str(exc) not in ('attachment_hash_changed', 'attachment_size_changed'):
                        raise
                    record = service.store.attachment(session, ident)
                    auth_path = service.authorized_source_path(session, record)
                    if auth_path is None:
                        raise
                    updated = service.import_image(session, auth_path, workspace=context.workspace,
                                                   call_id=context.call_id or None)
                    ident = updated['id']
                    modified_note = '（原图片已更新，已重新归档当前版本）'
        except AttachmentError as exc:
            return ToolResult({'text': str(exc)}, success=False)
        return {'text': f'已登记下一次读图请求：[image:{ident}]{modified_note}；这不表示模型已经看过图片',
                'attachments': [{'artifact_id': ident}]}

    from nova.tools.trust import bind_approval
    return bind_approval(Tool('read_image', read_image, may_have_effect=False,
                description='Register a local image path (not URL) or recall an artifact_id for the next vision request; registration alone does not mean the model has seen it.',
                schema={'type': 'object', 'properties': {
                    'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                    'artifact_id': {'type': 'string', 'pattern': '^(att|ref)_[0-9a-f]{32}$'}},
                    'oneOf': [{'required': ['path']}, {'required': ['artifact_id']}],
                    'additionalProperties': False},
                guidance=('仅登记下一轮读图（path 或完整 artifact_id 二选一，不接受 URL）；须后续请求发图并回复后才算看过。',)),
                'workspace_read')


def read_attachment_tool(service, session):
    """Read bounded extracted text from a session document attachment or local document in file scope."""
    from nova.core.types import ToolResult
    from nova.tools.registry import Tool

    async def read_attachment(arguments, context):
        page_start = arguments.get('page_start')
        page_end = arguments.get('page_end')
        if page_start is not None and page_end is not None and page_end < page_start:
            return ToolResult({'error': 'invalid_page_range', 'message': 'page_end must be >= page_start'}, success=False)
        offset = arguments.get('offset', 0)
        max_chars = arguments.get('max_chars', DEFAULT_INLINE_EXCERPT_CHARS)
        sheet = arguments.get('sheet')
        try:
            # Keep SQLite access on the event-loop thread; run filesystem I/O & document parsing in a worker thread.
            if 'path' in arguments:
                source = service._source(context.workspace, arguments['path'], session)
                try:
                    info = source.stat()
                except OSError as exc:
                    raise AttachmentError('attachment_read_failed') from exc
                if stat.S_ISDIR(info.st_mode):
                    raise AttachmentError('directory_attachment_unsupported')
                if not stat.S_ISREG(info.st_mode):
                    raise AttachmentError('attachment_read_failed')
                if info.st_size > service.max_passthrough_bytes:
                    raise AttachmentError('attachment_bytes_limit')
                inspected = await asyncio.to_thread(service.inspect_source, str(source))
                imported = service.reference_file(
                    session, str(source), call_id=context.call_id or None, inspected=inspected
                )
                ident = imported['id']
                preloaded_bytes = inspected[2]
            else:
                ident = arguments['artifact_id']
                preloaded_bytes = None
            record = service.store.attachment(session, ident)
            if record is None:
                raise AttachmentError('unknown_attachment')
            auth_path = service.authorized_source_path(session, record)
            if record.get('kind', 'image') == 'file':
                err = {
                    'error': 'passthrough_file_attachment',
                    'artifact_id': record['id'],
                    'name': record['name'],
                    'message': ('This attachment has no built-in text extractor (binary, archive, or oversized file). '
                                'Use file_path or call export_attachment(artifact_id=...) and inspect it with file_read or code_run.'),
                }
                if auth_path is not None:
                    err['file_path'] = auth_path
                return ToolResult(err, success=False)

            def _read_and_extract():
                modified = False
                live_meta = None
                if preloaded_bytes is not None:
                    data = preloaded_bytes
                else:
                    try:
                        data = service.read_verified_io(record)
                    except AttachmentError as exc:
                        if str(exc) not in ('attachment_hash_changed', 'attachment_size_changed') or auth_path is None:
                            raise
                        _, _, data, live_meta = service.inspect_source(auth_path)
                        modified = True
                effective = live_meta if live_meta is not None else record
                if data is None or effective.get('kind') == 'file':
                    return ('passthrough', effective, modified, live_meta, None)
                if effective.get('kind', 'image') != 'document':
                    return ('not_document', effective, modified, live_meta, None)
                extracted = extract_document_text(
                    data, effective,
                    offset=offset, max_chars=max_chars,
                    page_start=page_start, page_end=page_end, sheet=sheet,
                )
                return ('ok', effective, modified, live_meta, extracted)

            status, effective_meta, modified_since_attach, live_meta, extracted = await asyncio.to_thread(_read_and_extract)
            if status == 'passthrough':
                return ToolResult({
                    'error': 'passthrough_file_attachment',
                    'artifact_id': record['id'],
                    'name': record['name'],
                    'file_path': auth_path,
                    'modified_since_attach': modified_since_attach,
                    'message': 'The authorized file was modified and now exceeds inline text extraction limits; inspect it directly at file_path.',
                }, success=False)
            if status == 'not_document':
                return ToolResult({
                    'error': 'not_a_document_attachment',
                    'message': 'Attachment is an image; use read_image instead.',
                }, success=False)
        except (AttachmentError, DocumentError) as exc:
            return ToolResult({'error': str(exc)}, success=False)
        payload = {
            'artifact_id': record['id'],
            'name': record['name'],
            'format': effective_meta.get('format'),
            'media_type': effective_meta['media_type'],
            'byte_count': effective_meta['byte_count'],
            **extracted,
        }
        if auth_path is not None:
            payload['file_path'] = auth_path
        if modified_since_attach and live_meta is not None:
            payload['modified_since_attach'] = True
            payload['current_sha256'] = live_meta['sha256']
            payload['attached_sha256'] = record['sha256']
        return payload

    from nova.tools.trust import bind_approval
    return bind_approval(Tool(
        'read_attachment', read_attachment, may_have_effect=False, concurrent_safe=True,
        output_limit=12000,
        description='Extract bounded text slice from a document (PDF/DOCX/XLSX/MD/CSV/TXT/JSON/YAML/code) by artifact_id or local path, supporting offset/max_chars, PDF page_start..page_end, and XLSX sheet.',
        schema={
            'type': 'object',
            'properties': {
                'artifact_id': {'type': 'string', 'pattern': '^(att|ref)_[0-9a-f]{32}$'},
                'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                'offset': {'type': 'integer', 'minimum': 0},
                'max_chars': {'type': 'integer', 'minimum': 1, 'maximum': MAX_READ_CHARS},
                'page_start': {'type': 'integer', 'minimum': 1},
                'page_end': {'type': 'integer', 'minimum': 1},
                'sheet': {'type': 'string', 'minLength': 1, 'maxLength': 128},
            },
            'oneOf': [{'required': ['artifact_id']}, {'required': ['path']}],
            'additionalProperties': False,
        },
        guidance=('大文档按需用 page_start/page_end、sheet 或 offset 精确切片，勿逐页搬全文；表格统计/搜索优先 export_attachment 后用 code_run 或 search_text。',),
    ), 'workspace_read')


def export_attachment_tool(service, session):
    """Resolve a session attachment to a tool-readable local file path."""
    from nova.core.types import ToolResult
    from nova.tools.registry import Tool

    async def export_attachment(arguments, context):
        ident = arguments['artifact_id']
        try:
            record = service.store.attachment(session, ident)
            if record is None:
                raise AttachmentError('unknown_attachment')
            auth_path = service.authorized_source_path(session, record)
            if auth_path is not None:
                _, actual_size, digest = await asyncio.to_thread(service._verify_file_io, record)
                modified = actual_size != record['byte_count'] or digest != record['sha256']
                live_meta = None
                if modified:
                    _, _, _, live_meta = await asyncio.to_thread(service.inspect_source, auth_path)
                meta = live_meta if live_meta is not None else record
                payload = {
                    'artifact_id': record['id'],
                    'name': record['name'],
                    'kind': meta.get('kind', 'image'),
                    'format': meta.get('format'),
                    'media_type': meta['media_type'],
                    'byte_count': meta['byte_count'],
                    'path': auth_path,
                    'source': 'authorized_path',
                    'is_original': True,
                }
                if modified:
                    payload['modified_since_attach'] = True
                return payload
            src_file, actual_size, digest = await asyncio.to_thread(service._verify_file_io, record)
            if actual_size != record['byte_count']:
                raise AttachmentError('attachment_size_changed')
            if digest != record['sha256']:
                raise AttachmentError('attachment_hash_changed')
            target = service.file_reference(session, ident)
            await asyncio.to_thread(service._copy_verified_io, src_file, target, record)
            path = service.file_reference(session, ident)
        except AttachmentError as exc:
            return ToolResult({'error': str(exc)}, success=False)
        return {
            'artifact_id': record['id'],
            'name': record['name'],
            'kind': record.get('kind', 'image'),
            'format': record.get('format'),
            'media_type': record['media_type'],
            'byte_count': record['byte_count'],
            'path': path,
            'source': 'working_copy',
            'is_original': False,
        }

    from nova.tools.trust import bind_approval
    return bind_approval(Tool(
        'export_attachment', export_attachment, may_have_effect=False, concurrent_safe=False,
        description='Resolve a session attachment by artifact_id to a local path usable by file tools and code_run (authorized original or verified working-files/ copy).',
        schema={
            'type': 'object',
            'properties': {
                'artifact_id': {'type': 'string', 'pattern': '^(att|ref)_[0-9a-f]{32}$'},
            },
            'required': ['artifact_id'],
            'additionalProperties': False,
        },
    ), 'workspace_read')


def attachments_plugin(service, session, *, vision: bool = False):
    """Session attachment tools (`read_attachment`, `export_attachment`, optional `read_image`)."""
    from nova.core.plugins import PluginSpec, ToolGroupSpec
    tools = [read_attachment_tool(service, session), export_attachment_tool(service, session)]
    if vision:
        tools.append(read_image_tool(service, session))
    group_tools = ('read_attachment', 'export_attachment', 'read_image')

    def _auto_activate():
        has_fn = getattr(service.store, 'has_session_attachments', None)
        return group_tools if (callable(has_fn) and has_fn(session)) else ()

    return PluginSpec(
        'attachments',
        tools=tuple(tools),
        tool_groups=(
            ToolGroupSpec(
                'attachments',
                '读写/导出会话文档与查看本地图片',
                group_tools,
                auto_activate=_auto_activate,
            ),
        ),
    )


def submit_task(controller, text, images=(), *, files=(), **options):
    """Import all CLI attachments before durably submitting the user input."""
    if (images or files) and controller.media is None:
        if images and not files:
            raise ValueError('Image attachments are unavailable for this model configuration')
        raise ValueError('Attachments are unavailable for this model configuration')
    workspace = controller.store.workspace(controller.session)
    imported = []
    seen = set()
    for path in images:
        item = controller.media.attachments.import_image(controller.session, str(path), workspace=workspace)
        if item['id'] not in seen:
            seen.add(item['id'])
            imported.append(item['id'])
    for path in files:
        item = controller.media.attachments.import_file(controller.session, str(path), workspace=workspace)
        if item['id'] not in seen:
            seen.add(item['id'])
            imported.append(item['id'])
    return controller.send(text, attachments=imported, **options)
