"""Safe archive inspection, SHA-256 verification, and bounded extraction for external extensions."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import zipfile

from nova.directories import has_extended_or_device_prefix
from nova.extensions.spec import ExtensionError

_SHA256_LINE_RE = re.compile(r'^\s*([0-9a-fA-F]{64})\s+[*]?(.+?)\s*$')
_COPY_CHUNK = 65_536


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse standard GNU SHA256SUMS text into {filename: lowercase_hex_digest}."""
    mapping: dict[str, str] = {}
    for line in str(text or '').splitlines():
        match = _SHA256_LINE_RE.match(line)
        if not match:
            continue
        digest = match.group(1).lower()
        name = match.group(2).strip().lstrip('./')
        if name:
            mapping[name] = digest
            mapping[PurePosixPath(name).name] = digest
    return mapping


def sha256_file(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a file using bounded streaming reads."""
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while True:
            chunk = handle.read(_COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_archive_parts(raw_name: str) -> tuple[str, ...]:
    if not raw_name or '\x00' in raw_name:
        raise ExtensionError('extension/unsafe_archive', '归档包含非法空字节路径')
    normalized = raw_name.replace('\\', '/')
    if has_extended_or_device_prefix(raw_name) or normalized.startswith('/'):
        raise ExtensionError('extension/unsafe_archive', f'归档包含绝对或设备路径：{raw_name}')
    parts: list[str] = []
    for part in normalized.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            raise ExtensionError('extension/unsafe_archive', f'归档包含目录穿越路径：{raw_name}')
        if ':' in part and not parts:
            raise ExtensionError('extension/unsafe_archive', f'归档包含盘符路径：{raw_name}')
        parts.append(part)
    return tuple(parts)


def _common_top_dir(entries: list[tuple[str, tuple[str, ...], bool]]) -> str | None:
    """Return shared single top-level directory name if every entry resides under it."""
    top_names: set[str] = set()
    has_root_file = False
    for _, parts, is_dir in entries:
        if not parts:
            continue
        if len(parts) == 1 and not is_dir:
            has_root_file = True
        top_names.add(parts[0])
    if not has_root_file and len(top_names) == 1:
        return next(iter(top_names))
    return None


def _safe_dest_path(dest_root: Path, rel_parts: tuple[str, ...]) -> Path:
    target = dest_root.joinpath(*rel_parts)
    resolved_root = dest_root.resolve()
    resolved_target = target.resolve(strict=False)
    if not resolved_target.is_relative_to(resolved_root):
        raise ExtensionError('extension/unsafe_archive', f'归档路径逃逸目标目录：{"/".join(rel_parts)}')
    return target


def _apply_safe_posix_mode(path: Path, raw_mode: int) -> None:
    if os.name == 'nt':
        return
    # Strip setuid/setgid/sticky bits; keep standard read/write/exec bits.
    safe_mode = raw_mode & 0o777
    if safe_mode:
        # Ensure owner read/write so NOVA can always clean up / uninstall later.
        safe_mode |= 0o600
        try:
            os.chmod(path, safe_mode)
        except OSError:
            pass


def _copy_bounded(src, dst, *, current_bytes: int, max_bytes: int) -> int:
    total = current_bytes
    while True:
        chunk = src.read(_COPY_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ExtensionError(
                'extension/archive_too_large',
                f'归档解压后体积超过安全上限（{max_bytes // (1024 * 1024)} MiB）',
            )
        dst.write(chunk)
    return total


def _extract_zip(
    archive_path: Path,
    dest_dir: Path,
    *,
    strip_top_dir: bool,
    max_bytes: int,
    max_files: int,
) -> tuple[int, int]:
    try:
        zf_ctx = zipfile.ZipFile(archive_path, 'r')
    except (zipfile.BadZipFile, OSError) as exc:
        raise ExtensionError('extension/invalid_archive', f'无效的 ZIP 归档：{exc}') from None

    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ExtensionError('extension/archive_too_large', f'归档内文件数量超过上限（{max_files}）')

        parsed: list[tuple[zipfile.ZipInfo, tuple[str, ...], bool]] = []
        for info in infos:
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ExtensionError('extension/unsafe_archive', f'归档包含不允许的符号链接：{info.filename}')
            parts = _normalize_archive_parts(info.filename)
            is_dir = info.is_dir() or stat.S_ISDIR(mode)
            parsed.append((info, parts, is_dir))

        strip_prefix = _common_top_dir([(i.filename, p, d) for i, p, d in parsed]) if strip_top_dir else None
        total_bytes = 0
        extracted_files = 0
        for info, parts, is_dir in parsed:
            rel = parts[1:] if (strip_prefix and parts and parts[0] == strip_prefix) else parts
            if not rel:
                continue
            target = _safe_dest_path(dest_dir, rel)
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            extracted_files += 1
            if extracted_files > max_files:
                raise ExtensionError('extension/archive_too_large', f'归档内文件数量超过上限（{max_files}）')
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, 'r') as src, target.open('wb') as dst:
                total_bytes = _copy_bounded(src, dst, current_bytes=total_bytes, max_bytes=max_bytes)
            unix_mode = (info.external_attr >> 16) & 0o777
            _apply_safe_posix_mode(target, unix_mode)
        return total_bytes, extracted_files


def _extract_tar(
    archive_path: Path,
    dest_dir: Path,
    *,
    strip_top_dir: bool,
    max_bytes: int,
    max_files: int,
) -> tuple[int, int]:
    try:
        tf_ctx = tarfile.open(archive_path, 'r:*')
    except (tarfile.TarError, OSError) as exc:
        raise ExtensionError('extension/invalid_archive', f'无效的 TAR 归档：{exc}') from None

    with tf_ctx as tf:
        members = tf.getmembers()
        if len(members) > max_files:
            raise ExtensionError('extension/archive_too_large', f'归档内文件数量超过上限（{max_files}）')

        parsed: list[tuple[tarfile.TarInfo, tuple[str, ...], bool]] = []
        for member in members:
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise ExtensionError(
                    'extension/unsafe_archive',
                    f'归档包含不允许的链接或设备节点：{member.name}',
                )
            if not (member.isfile() or member.isdir()):
                continue
            parts = _normalize_archive_parts(member.name)
            parsed.append((member, parts, member.isdir()))

        strip_prefix = _common_top_dir([(m.name, p, d) for m, p, d in parsed]) if strip_top_dir else None
        total_bytes = 0
        extracted_files = 0
        for member, parts, is_dir in parsed:
            rel = parts[1:] if (strip_prefix and parts and parts[0] == strip_prefix) else parts
            if not rel:
                continue
            target = _safe_dest_path(dest_dir, rel)
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            extracted_files += 1
            if extracted_files > max_files:
                raise ExtensionError('extension/archive_too_large', f'归档内文件数量超过上限（{max_files}）')
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, target.open('wb') as dst:
                total_bytes = _copy_bounded(src, dst, current_bytes=total_bytes, max_bytes=max_bytes)
            _apply_safe_posix_mode(target, member.mode)
        return total_bytes, extracted_files


def safe_extract_archive(
    archive_path: Path,
    dest_dir: Path,
    *,
    strip_top_dir: bool = True,
    max_bytes: int = 300 * 1024 * 1024,
    max_files: int = 10_000,
) -> tuple[int, int]:
    """Safely extract a .zip or .tar.gz/.tgz archive into an empty destination directory."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    low = archive_path.name.lower()
    if low.endswith('.zip'):
        return _extract_zip(
            archive_path,
            dest_dir,
            strip_top_dir=strip_top_dir,
            max_bytes=max_bytes,
            max_files=max_files,
        )
    if low.endswith(('.tar.gz', '.tgz')):
        return _extract_tar(
            archive_path,
            dest_dir,
            strip_top_dir=strip_top_dir,
            max_bytes=max_bytes,
            max_files=max_files,
        )
    raise ExtensionError(
        'extension/unsupported_archive',
        f'不支持的归档格式：{archive_path.name}（仅支持 .zip / .tar.gz / .tgz）',
    )


def directory_size_bytes(root: Path) -> int:
    """Compute total regular-file bytes inside a directory without following symlinks."""
    if not root.exists():
        return 0
    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISLNK(info.st_mode):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        except OSError:
            continue
    return total


def safe_rmtree(path: Path) -> bool:
    """Best-effort recursive removal handling read-only files on Windows."""
    if not path.exists():
        return True

    def _on_exc(_func, p, _exc):
        try:
            os.chmod(p, 0o700)
        except OSError:
            pass
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                os.rmdir(p)
            else:
                os.unlink(p)
        except OSError:
            pass

    try:
        shutil.rmtree(path, onexc=_on_exc)
    except OSError:
        return not path.exists()
    return not path.exists()
