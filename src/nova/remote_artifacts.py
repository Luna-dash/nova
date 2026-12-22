"""Secure remote artifact downloads, previews, and staged uploads for DesktopPortal.

No arbitrary path-addressable file endpoint is ever exposed. Downloads are strictly
limited to session-owned report_task deliverables validated through NOVA's own
Deliverables boundary plus extension/sensitivity filters and 30-minute opaque tokens.
Uploads are owner-scoped, staged privately, and imported into AttachmentService as
content-addressed records without granting host filesystem access.
"""
import asyncio
import contextlib
import io
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import threading
import time
from urllib.parse import quote, unquote

from nova.bridge_policy import bridge_path_policy
from nova.deliverables import Deliverables
from nova.directories import has_extended_or_device_prefix

SENSITIVE = re.compile(
    r'(?:^|[._\-\s])(?:secrets?|credentials?|passwords?|passwd|tokens?|cookies?|'
    r'keychain|private|session[-_]state|storage[-_]state)(?:$|[._\-\s])',
    re.I,
)
FORBIDDEN_EXT = frozenset({
    '.pem', '.key', '.pfx', '.p12', '.kdbx', '.db', '.sqlite', '.sqlite3', '.log', '.har',
})
ALLOWED_EXT = frozenset((
    '.txt .md .csv .tsv .json .yaml .yml .xml .html .css '
    '.js .ts .tsx .jsx .py .ipynb .sql .toml .ini .cfg '
    '.pdf .doc .docx .xls .xlsx .ppt .pptx .odt .ods .odp '
    '.png .jpg .jpeg .gif .webp .bmp .ico .tif .tiff '
    '.zip .7z .tar .gz'
).split())
PREVIEWABLE_IMAGE_EXT = frozenset({'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'})

TTL = 1800
ARTIFACT_LIMIT = 1024
UPLOAD_LIMIT = 256
CHUNKED_CONCURRENT_LIMIT = 16
MAX_FILE = 20 * 1024 * 1024
MAX_MULTIPART_OVERHEAD = 65536
CHUNKED_UPLOAD_SIZE = 512 * 1024
CHUNKED_UPLOAD_MAX_CHUNK = 1024 * 1024
CHUNKED_UPLOAD_TTL = 900
MAX_IMAGE_PIXELS = 16_000_000


class TransferError(Exception):
    def __init__(self, status: int, message: str, *, payload: dict | None = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


def allowed_file(name: str) -> bool:
    return (
        isinstance(name, str)
        and bool(name.strip())
        and not SENSITIVE.search(name)
        and Path(name).suffix.lower() in ALLOWED_EXT
    )


def upload_rejection_reason(name: str) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return '无效文件名'
    if SENSITIVE.search(name):
        return '文件名包含敏感词，出于安全限制禁止远程传输'
    if Path(name).suffix.lower() not in ALLOWED_EXT:
        return '不支持此文件类型（仅支持文档、图片、文本源码和压缩包）'
    return None


def image_previews_supported() -> bool:
    try:
        import PIL.Image  # noqa: F401
        return True
    except ImportError:
        return False


def image_variant(body: bytes, variant: str) -> tuple[bytes, str]:
    """Decode bounded raster images in memory; never render SVG/HTML."""
    from PIL import Image, ImageOps
    import warnings

    if len(body) > MAX_FILE:
        raise ValueError('Image too large')
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(body)) as image:
                types = {
                    'PNG': 'image/png',
                    'JPEG': 'image/jpeg',
                    'GIF': 'image/gif',
                    'WEBP': 'image/webp',
                    'BMP': 'image/bmp',
                }
                content_type = types.get(image.format)
                if not content_type or image.width <= 0 or image.height <= 0 or image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ValueError('Unsupported image dimensions or type')
                if variant == 'preview':
                    image.verify()
                    return body, content_type
                image = ImageOps.exif_transpose(image)
                image.thumbnail((512, 512))
                image = image.convert('RGBA' if 'A' in image.getbands() else 'RGB')
                output = io.BytesIO()
                image.save(output, format='PNG')
                return output.getvalue(), 'image/png'
        except Image.DecompressionBombError as exc:
            raise ValueError('Image exceeds pixel limit') from exc


def _sanitize_upload_name(raw_name: str) -> str:
    clean = str(raw_name or '').replace('\\', '/').rsplit('/', 1)[-1].strip()
    clean = ''.join(ch for ch in clean if ord(ch) >= 32 and ord(ch) != 127)
    return clean[:255]


def _extract_boundary(content_type: str) -> bytes | None:
    if not isinstance(content_type, str):
        return None
    parts = [p.strip() for p in content_type.split(';')]
    if not parts or parts[0].lower() != 'multipart/form-data':
        return None
    for part in parts[1:]:
        if part.lower().startswith('boundary='):
            val = part.split('=', 1)[1].strip()
            if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                val = val[1:-1]
            if 1 <= len(val) <= 200 and val.isascii() and not any(c in val for c in '\r\n'):
                return val.encode('ascii')
    return None


def _parse_content_disposition(header_value: str) -> tuple[str | None, str | None]:
    name_m = re.search(r';\s*name="([^"]*)"', header_value, re.I)
    name = name_m.group(1) if name_m else None
    fn_star = re.search(r";\s*filename\*=(?:UTF-8|utf-8)''([^;\r\n]+)", header_value)
    if fn_star:
        return name, unquote(fn_star.group(1).strip())
    fn_m = re.search(r';\s*filename="((?:\\.|[^"\\])*)"', header_value, re.I)
    if fn_m:
        return name, fn_m.group(1).replace('\\"', '"').replace('\\\\', '\\')
    fn_bare = re.search(r';\s*filename=([^;\r\n]+)', header_value, re.I)
    if fn_bare:
        return name, fn_bare.group(1).strip()
    return name, None


async def parse_single_multipart_file(content_type: str, body_stream, temp_dir: Path) -> tuple[str, Path, int]:
    """Streamingly parse a single-file multipart/form-data body into a private temp file."""
    boundary = _extract_boundary(content_type)
    if boundary is None:
        raise TransferError(400, 'Multipart file required')
    first_delim = b'--' + boundary
    next_delim = b'\r\n--' + boundary
    buf = bytearray()
    total_raw = 0
    max_raw = MAX_FILE + MAX_MULTIPART_OVERHEAD
    stream_iter = body_stream.__aiter__()
    eof = False

    async def fill(min_bytes: int = 1):
        nonlocal total_raw, eof
        while not eof and len(buf) < min_bytes:
            try:
                chunk = await stream_iter.__anext__()
            except StopAsyncIteration:
                eof = True
                break
            if not chunk:
                continue
            total_raw += len(chunk)
            if total_raw > max_raw:
                raise TransferError(413, '上传文件超出 20 MiB 限制')
            buf.extend(chunk)

    await fill(len(first_delim) + 4)
    idx = buf.find(first_delim)
    if idx < 0:
        raise TransferError(400, '无效的上传格式')
    del buf[:idx + len(first_delim)]
    await fill(2)
    if bytes(buf[:2]) == b'--':
        raise TransferError(400, '请上传一个文件')
    if bytes(buf[:2]) != b'\r\n':
        raise TransferError(400, '无效的上传边界')
    del buf[:2]

    # Read part headers (bounded to 16 KiB).
    header_end = -1
    while True:
        header_end = buf.find(b'\r\n\r\n')
        if header_end >= 0:
            break
        if len(buf) > 16384 or eof:
            raise TransferError(400, '无效的上传头信息')
        await fill(len(buf) + 1)
    header_block = bytes(buf[:header_end]).decode('utf-8', errors='replace')
    del buf[:header_end + 4]

    field_name = None
    raw_filename = None
    for line in header_block.split('\r\n'):
        if line.lower().startswith('content-disposition:'):
            field_name, raw_filename = _parse_content_disposition(line.split(':', 1)[1])
            break
    if field_name != 'file' or not raw_filename:
        raise TransferError(400, '仅支持单文件 file 字段上传')
    clean_name = _sanitize_upload_name(raw_filename)
    reason = upload_rejection_reason(clean_name)
    if reason:
        raise TransferError(415, reason)

    temp_dir.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix='nova-up-', dir=str(temp_dir))
    temp_path = Path(temp_name)
    file_size = 0
    keep_tail = len(next_delim) + 2
    try:
        with os.fdopen(fd, 'wb') as out:
            fd = None
            while True:
                pos = buf.find(next_delim)
                if pos >= 0:
                    if pos > 0:
                        file_size += pos
                        if file_size > MAX_FILE:
                            raise TransferError(413, '单个附件不能超过 20 MiB')
                        await asyncio.to_thread(out.write, bytes(buf[:pos]))
                    del buf[:pos + len(next_delim)]
                    break
                if len(buf) > keep_tail:
                    writable = len(buf) - keep_tail
                    file_size += writable
                    if file_size > MAX_FILE:
                        raise TransferError(413, '单个附件不能超过 20 MiB')
                    data = bytes(buf[:writable])
                    del buf[:writable]
                    await asyncio.to_thread(out.write, data)
                if eof:
                    raise TransferError(400, '上传数据不完整')
                await fill(len(buf) + 1)

        await fill(2)
        if bytes(buf[:2]) != b'--':
            # Another part follows: reject multi-part uploads.
            raise TransferError(400, '每次仅支持上传一个文件')
        # Drain any tiny trailing CRLF cleanly without leaving unread frames.
        while not eof:
            await fill(len(buf) + 1)
            buf.clear()
        if file_size <= 0:
            raise TransferError(400, '不能上传空文件')
        return clean_name, temp_path, file_size
    except BaseException:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise


class RemoteArtifactStore:
    """Issues 30-minute owner-scoped capability tokens for report_task deliverables."""

    def __init__(self, bridge, *, clock=time.monotonic):
        self.bridge = bridge
        self.clock = clock
        self.image_lock = asyncio.Semaphore(1)
        self.entries: dict[str, dict] = {}
        self.index: dict[tuple, str] = {}

    def _deliverables(self) -> Deliverables:
        args = getattr(self.bridge, 'args', None)
        protected, denied, file_scope, trusted_paths = bridge_path_policy(args)
        return Deliverables(
            self.bridge.store,
            denied_paths=denied,
            protected_paths=protected,
            file_scope=file_scope,
            trusted_paths=trusted_paths,
        )

    @staticmethod
    def _identity(info: os.stat_result) -> tuple:
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)

    @staticmethod
    def _is_safe_path(path: Path, info: os.stat_result, *, workspace: Path | None = None) -> bool:
        if has_extended_or_device_prefix(str(path)):
            return False
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
            return False
        if path.suffix.lower() in FORBIDDEN_EXT or not allowed_file(path.name):
            return False
        if workspace is not None and path.is_relative_to(workspace):
            parts = path.relative_to(workspace).parts
        else:
            parts = [p for p in path.parts if p and p not in (path.anchor, '/', '\\')]
        for part in parts:
            low = part.lower()
            if part.startswith('.') or SENSITIVE.search(part) or low in {
                'memory', 'config', 'configuration', 'credentials', 'id_rsa', 'id_ed25519',
            }:
                return False
        return True

    def _prune(self) -> None:
        now = self.clock()
        for token, entry in list(self.entries.items()):
            if now - entry['created'] >= TTL:
                self.entries.pop(token, None)
                self.index.pop(entry['key'], None)
        while len(self.entries) >= ARTIFACT_LIMIT:
            token = next(iter(self.entries))
            entry = self.entries.pop(token)
            self.index.pop(entry['key'], None)

    def publish_report_items(self, sid: str, owner: str, items: list[dict]) -> list[dict]:
        """Resolve report_task deliverable paths and return bounded public artifact metadata."""
        if not owner or not items:
            return []
        self._prune()
        service = self._deliverables()
        try:
            workspace = Path(self.bridge.store.session_info(sid)['workspace']).resolve()
        except (OSError, ValueError):
            workspace = None
        found = []
        seen = set()
        for item in items:
            if len(found) >= 8:
                break
            raw_path = item.get('path')
            if not isinstance(raw_path, str) or not raw_path.strip() or has_extended_or_device_prefix(raw_path):
                continue
            try:
                resolved = service.target(sid, raw_path)
                info = resolved.stat()
            except (OSError, ValueError):
                continue
            if resolved in seen or not self._is_safe_path(resolved, info, workspace=workspace):
                continue
            seen.add(resolved)
            ident = self._identity(info)
            key = (owner, sid, str(resolved), ident)
            token = self.index.get(key)
            if token not in self.entries:
                self._prune()
                token = secrets.token_urlsafe(32)  # Always 43 URL-safe chars.
                self.entries[token] = {
                    'created': self.clock(),
                    'key': key,
                    'sid': sid,
                    'path': resolved,
                    'raw_path': raw_path,
                    'identity': ident,
                }
                self.index[key] = token
            ext = resolved.suffix.lower()
            found.append({
                'name': resolved.name,
                'size': info.st_size,
                'extension': ext,
                'previewable': ext in PREVIEWABLE_IMAGE_EXT,
                'url': f'/api/sessions/{sid}/artifacts/{token}',
                'expires_in': max(0, int(TTL - (self.clock() - self.entries[token]['created']))),
            })
        return found

    async def prepare_download(self, method: str, sid: str, token: str, owner: str, variant: str | None = None):
        """Validate capability token and return (status, headers, body_bytes_or_none, chunk_gen_or_none)."""
        self._prune()
        entry = self.entries.get(token)
        if not entry or entry['key'][:2] != (owner, sid) or self.clock() - entry['created'] >= TTL:
            raise TransferError(404, '文件链接已过期或不可用，请刷新会话后重试')
        service = self._deliverables()
        try:
            workspace = Path(self.bridge.store.session_info(sid)['workspace']).resolve()
            resolved = service.target(sid, entry['raw_path'])
            info = resolved.stat()
        except (OSError, ValueError):
            raise TransferError(410, '文件已变更或被移除，请刷新会话') from None
        if resolved != entry['path'] or self._identity(info) != entry['identity'] or not self._is_safe_path(resolved, info, workspace=workspace):
            raise TransferError(410, '文件已变更或不再允许远程读取，请刷新会话')

        fd = None
        try:
            fd = os.open(str(resolved), os.O_RDONLY | getattr(os, 'O_BINARY', 0))
            finfo = os.fstat(fd)
            if self._identity(finfo) != entry['identity'] or finfo.st_nlink != 1:
                raise TransferError(410, '文件已变更，请刷新会话')
            if os.name == 'nt':
                try:
                    import msvcrt
                    import win32file
                    actual = win32file.GetFinalPathNameByHandle(msvcrt.get_osfhandle(fd), 0)
                    if actual.startswith('\\\\?\\'):
                        actual = actual[4:]
                    if Path(actual).resolve(strict=True) != resolved:
                        raise TransferError(410, '文件位置已变更，请刷新会话')
                except ImportError:
                    pass
            if variant in ('thumbnail', 'preview'):
                if method != 'GET':
                    raise TransferError(405, '仅支持 GET 预览请求')
                try:
                    def _read_all_fd(raw_fd: int, limit: int) -> bytes:
                        try:
                            parts = []
                            total = 0
                            while total < limit:
                                chunk = os.read(raw_fd, min(65536, limit - total))
                                if not chunk:
                                    break
                                parts.append(chunk)
                                total += len(chunk)
                            return b''.join(parts)
                        finally:
                            with contextlib.suppress(OSError):
                                os.close(raw_fd)

                    async with self.image_lock:
                        read_fd, fd = fd, None
                        raw_bytes = await asyncio.to_thread(_read_all_fd, read_fd, MAX_FILE + 1)
                        body, content_type = await asyncio.to_thread(image_variant, raw_bytes, variant)
                except ImportError:
                    raise TransferError(503, '图片预览组件未安装，请下载查看') from None
                except (ValueError, OSError, Warning):
                    raise TransferError(415, '图片损坏、格式不支持或像素过大，请下载查看') from None
                return 200, {'content-type': content_type, 'content-length': str(len(body))}, body, None

            quoted = quote(resolved.name, safe='')
            headers = {
                'content-type': 'application/octet-stream',
                'content-disposition': f'attachment; filename="download"; filename*=UTF-8\'\'{quoted}',
                'content-length': str(finfo.st_size),
            }
            if method == 'HEAD':
                os.close(fd)
                fd = None
                return 200, headers, b'', None

            stream_fd = fd
            fd = None
            return 200, headers, None, _FdAsyncStream(stream_fd, finfo.st_size)
        except TransferError:
            raise
        except (FileNotFoundError, PermissionError, OSError):
            raise TransferError(410, '文件当前不可读取') from None
        finally:
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)


class _FdAsyncStream:
    """Async byte iterator owning an OS file descriptor with cancellation-safe close."""

    def __init__(self, raw_fd: int, total_size: int):
        self._fd: int | None = raw_fd
        self._remaining = total_size
        self._lock = threading.Lock()
        self._closed = False

    def __aiter__(self):
        return self

    def _read_chunk(self, size: int) -> bytes:
        with self._lock:
            if self._closed or self._fd is None:
                return b''
            return os.read(self._fd, size)

    def _close_sync(self) -> None:
        with self._lock:
            self._closed = True
            if self._fd is not None:
                raw_fd, self._fd = self._fd, None
                with contextlib.suppress(OSError):
                    os.close(raw_fd)

    async def __anext__(self) -> bytes:
        if self._closed or self._remaining <= 0 or self._fd is None:
            await self.aclose()
            raise StopAsyncIteration
        piece = await asyncio.to_thread(self._read_chunk, min(65536, self._remaining))
        if not piece:
            await self.aclose()
            raise StopAsyncIteration
        self._remaining -= len(piece)
        return piece

    async def aclose(self) -> None:
        if self._fd is not None or not self._closed:
            await asyncio.shield(asyncio.to_thread(self._close_sync))


class RemoteUploadStore:
    """Owner-scoped private staging area for /api/upload and /api/upload/chunked/*."""

    def __init__(self, temp_dir: Path, *, clock=time.monotonic):
        self.temp_dir = Path(temp_dir)
        self.clock = clock
        self.uploads: dict[str, dict] = {}
        self.chunked: dict[str, dict] = {}
        self._chunk_locks: dict[str, asyncio.Lock] = {}
        self.slots = asyncio.Semaphore(2)
        self._cleanup_orphans()

    def _cleanup_orphans(self) -> None:
        """Remove stale temp files left in portal-uploads by a prior crash."""
        with contextlib.suppress(OSError):
            if self.temp_dir.is_symlink() or not self.temp_dir.is_dir():
                return
            for entry in self.temp_dir.iterdir():
                if (
                    not entry.is_symlink()
                    and entry.is_file()
                    and (entry.name.startswith('nova-up-') or entry.name.startswith('nova-chunk-'))
                ):
                    self._unlink(entry)

    def _unlink(self, path: Path | str | None) -> None:
        if path:
            with contextlib.suppress(OSError):
                Path(path).unlink(missing_ok=True)

    def _unlink_chunked(self, entry: dict) -> None:
        io_lock = entry.get('io_lock')
        if io_lock is not None:
            with io_lock:
                self._unlink(entry.get('path'))
        else:
            self._unlink(entry.get('path'))

    def _prune(self) -> None:
        now = self.clock()
        for uid, entry in list(self.uploads.items()):
            if now - entry['created'] >= TTL:
                self.uploads.pop(uid, None)
                self._unlink(entry['path'])
        for cid, entry in list(self.chunked.items()):
            if now - entry['updated'] >= CHUNKED_UPLOAD_TTL:
                lock = self._chunk_locks.get(cid)
                if lock is not None and lock.locked():
                    continue
                self.chunked.pop(cid, None)
                self._chunk_locks.pop(cid, None)
                self._unlink_chunked(entry)

    def close(self) -> None:
        for entry in list(self.uploads.values()):
            self._unlink(entry.get('path'))
        self.uploads.clear()
        for entry in list(self.chunked.values()):
            self._unlink_chunked(entry)
        self.chunked.clear()
        self._chunk_locks.clear()

    def consume(self, owner: str, upload_ids: list[str]) -> None:
        """Remove and unlink staged uploads after durable commit into session storage."""
        if not owner or not upload_ids:
            return
        for uid in upload_ids:
            entry = self.uploads.get(uid)
            if entry and secrets.compare_digest(entry['owner'], owner):
                self.uploads.pop(uid, None)
                self._unlink(entry.get('path'))

    def _register_staged(self, owner: str, name: str, temp_path: Path, size: int) -> dict:
        self._prune()
        if len(self.uploads) >= UPLOAD_LIMIT:
            self._unlink(temp_path)
            raise TransferError(429, '待发送附件缓存已满，请稍后再试')
        upload_id = secrets.token_urlsafe(24)
        self.uploads[upload_id] = {
            'created': self.clock(),
            'owner': owner,
            'name': name,
            'path': temp_path,
            'size': size,
        }
        return {
            'upload_id': upload_id,
            'name': name,
            'size': size,
            'expires_at': int(time.time() + TTL),
        }

    async def handle_multipart(self, owner: str, content_type: str, body_stream) -> dict:
        if not owner:
            raise TransferError(403, '缺少会话所有权标识')
        self._prune()
        if len(self.uploads) >= UPLOAD_LIMIT:
            raise TransferError(429, '待发送附件缓存已满，请稍后再试')
        async with self.slots:
            name, temp_path, size = await parse_single_multipart_file(content_type, body_stream, self.temp_dir)
            return self._register_staged(owner, name, temp_path, size)

    async def handle_chunked(self, method: str, tail: str, query: str, owner: str, body_bytes: bytes | None, json_body: dict | None):
        if not owner:
            raise TransferError(403, '缺少会话所有权标识')
        self._prune()
        if method == 'POST' and tail == '/init':
            if query:
                raise TransferError(400, '不接受查询参数')
            if not isinstance(json_body, dict) or set(json_body) != {'filename', 'size'}:
                raise TransferError(400, '上传元数据无效')
            raw_name = json_body.get('filename')
            total_size = json_body.get('size')
            if not isinstance(raw_name, str) or not isinstance(total_size, int) or isinstance(total_size, bool):
                raise TransferError(400, '上传元数据无效')
            name = _sanitize_upload_name(raw_name)
            reason = upload_rejection_reason(name)
            if not name or reason:
                raise TransferError(415, reason or '不支持的文件类型')
            if total_size <= 0 or total_size > MAX_FILE:
                raise TransferError(413, '单个附件不能超过 20 MiB')
            if len(self.chunked) >= CHUNKED_CONCURRENT_LIMIT:
                raise TransferError(429, '并发分片上传数量已达上限')
            cid = secrets.token_urlsafe(24)

            def _make_temp():
                self.temp_dir.mkdir(parents=True, exist_ok=True)
                fd, name_path = tempfile.mkstemp(prefix='nova-chunk-', dir=str(self.temp_dir))
                os.close(fd)
                return Path(name_path)

            temp_path = None
            try:
                temp_path = await asyncio.to_thread(_make_temp)
                if len(self.chunked) >= CHUNKED_CONCURRENT_LIMIT:
                    self._unlink(temp_path)
                    raise TransferError(429, '并发分片上传数量已达上限')
                now = self.clock()
                self.chunked[cid] = {
                    'owner': owner,
                    'name': name,
                    'size': total_size,
                    'offset': 0,
                    'path': temp_path,
                    'io_lock': threading.Lock(),
                    'created': now,
                    'updated': now,
                }
            except BaseException:
                if temp_path is not None and cid not in self.chunked:
                    self._unlink(temp_path)
                raise
            return 200, {
                'upload_id': cid,
                'chunk_size': CHUNKED_UPLOAD_SIZE,
                'offset': 0,
                'size': total_size,
            }

        match = re.fullmatch(r'/([A-Za-z0-9_-]{16,64})(/complete)?', tail)
        if not match:
            raise TransferError(404, '上传任务不存在')
        cid, complete = match.groups()
        entry = self.chunked.get(cid)
        if not entry or not secrets.compare_digest(entry['owner'], owner):
            raise TransferError(404, '上传任务不存在或已过期')

        if method == 'GET' and not complete:
            return 200, {
                'upload_id': cid,
                'offset': entry['offset'],
                'size': entry['size'],
                'name': entry['name'],
            }

        lock = self._chunk_locks.setdefault(cid, asyncio.Lock())
        async with lock:
            entry = self.chunked.get(cid)
            if not entry or not secrets.compare_digest(entry['owner'], owner):
                raise TransferError(404, '上传任务不存在或已过期')

            if method == 'DELETE' and not complete:
                self.chunked.pop(cid, None)
                self._chunk_locks.pop(cid, None)
                await asyncio.to_thread(self._unlink_chunked, entry)
                return 204, None

            if method == 'PUT' and not complete:
                qm = re.fullmatch(r'offset=([0-9]{1,10})', query or '')
                if not qm:
                    raise TransferError(400, '缺少 offset 参数')
                req_offset = int(qm.group(1))
                if req_offset != entry['offset']:
                    raise TransferError(409, 'Offset mismatch', payload={'detail': 'Offset mismatch', 'offset': entry['offset']})
                chunk = body_bytes or b''
                if not chunk or len(chunk) > CHUNKED_UPLOAD_MAX_CHUNK:
                    raise TransferError(400, '分片大小无效')
                if entry['offset'] + len(chunk) > entry['size'] or entry['offset'] + len(chunk) > MAX_FILE:
                    raise TransferError(413, '上传大小超过预期或 20 MiB 限制')

                io_lock = entry['io_lock']

                def _write_chunk(path: Path, offset: int, data: bytes):
                    with io_lock:
                        with path.open('r+b') as fp:
                            fp.seek(offset)
                            fp.truncate(offset)
                            try:
                                fp.write(data)
                            except OSError:
                                with contextlib.suppress(OSError):
                                    fp.seek(offset)
                                    fp.truncate(offset)
                                raise

                try:
                    await asyncio.to_thread(_write_chunk, entry['path'], req_offset, chunk)
                except OSError:
                    raise TransferError(500, '写入上传分片失败，请检查磁盘空间后重试') from None
                entry['offset'] += len(chunk)
                entry['updated'] = self.clock()
                return 200, {
                    'upload_id': cid,
                    'offset': entry['offset'],
                    'size': entry['size'],
                }

            if method == 'POST' and complete == '/complete':
                if entry['offset'] != entry['size']:
                    raise TransferError(409, '上传尚未完成')
                self.chunked.pop(cid, None)
                self._chunk_locks.pop(cid, None)
                return 200, self._register_staged(owner, entry['name'], entry['path'], entry['size'])

        raise TransferError(403, '此操作未开放')

    async def read_staged(self, owner: str, upload_ids: list[str]) -> list[tuple[str, bytes]]:
        """Validate and read staged uploads into memory without mutating session storage."""
        if not upload_ids:
            return []
        if (
            not isinstance(upload_ids, list)
            or len(upload_ids) > 8
            or any(not isinstance(item, str) or not item for item in upload_ids)
            or len(set(upload_ids)) != len(upload_ids)
        ):
            raise TransferError(400, '附件列表无效')
        self._prune()
        now = self.clock()
        staged = []
        for uid in upload_ids:
            entry = self.uploads.get(uid)
            if not entry or now - entry['created'] >= TTL or not secrets.compare_digest(entry['owner'], owner):
                raise TransferError(400, '附件已过期或不属于当前登录，请重新上传')
            staged.append(entry)

        blobs: list[tuple[str, bytes]] = []
        for entry in staged:
            try:
                raw = await asyncio.to_thread(entry['path'].read_bytes)
            except OSError:
                raise TransferError(400, '临时附件已失效，请重新上传') from None
            blobs.append((entry['name'], raw))
        return blobs

    async def import_for_session(self, owner: str, upload_ids: list[str], attachment_service, sid: str) -> list[str]:
        blobs = await self.read_staged(owner, upload_ids)
        imported = []
        for name, raw in blobs:
            try:
                record = attachment_service.import_bytes(sid, raw, name=name)
            except ValueError as exc:
                raise TransferError(400, f'附件校验失败：{exc}') from None
            imported.append(record['id'])
        return imported
