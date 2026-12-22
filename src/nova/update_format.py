"""Signed Windows release format. No URLs or executable instructions from the manifest."""
import base64
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MANIFEST = 'nova-win-x64.json'
LAYERS = ('runtime', 'backend', 'desktop')
MAX_LAYER = 128 << 20
MAX_MANIFEST = 2 << 20


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:0|[1-9]\d{0,7})(?:\.(?:0|[1-9]\d{0,7})){2}', value, re.ASCII):
        raise ValueError('无效的正式版本号')
    return tuple(map(int, value.split('.')))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':')).encode('ascii')


def filename(layer):
    return f'nova-{layer}-win-x64.zip'


def _path(name, layer):
    parts = name.split('/')
    if any(p in ('', '.', '..') or p.endswith((' ', '.')) or '\\' in p or ':' in p or Path(p).is_reserved()
           for p in parts):
        raise ValueError('非法组件路径')
    if layer == 'desktop':
        return name == 'nova-desktop.exe'
    return name.startswith('runtime/app/' if layer == 'backend' else 'runtime/') and (
        layer == 'backend' or not name.startswith('runtime/app/'))


def verify(raw, public):
    if len(raw) > MAX_MANIFEST:
        raise ValueError('版本清单过大')
    envelope = json.loads(raw)
    doc = envelope['release']
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            base64.b64decode(envelope['signature'], validate=True), canonical(doc))
    except InvalidSignature as exc:
        raise ValueError('更新签名验证失败') from exc
    version(doc['version'])
    if doc['format'] != 'nova-win-x64-1' or set(doc['layers']) != set(LAYERS):
        raise ValueError('版本不兼容，请使用新版完整包')
    seen = set()
    for layer, meta in doc['layers'].items():
        if not 0 < meta['size'] <= MAX_LAYER or not meta['files']:
            raise ValueError('无效组件')
        for name in meta['files']:
            if not _path(name, layer) or name.casefold() in seen:
                raise ValueError('组件文件冲突')
            seen.add(name.casefold())
    return doc


def read_member(archive, name, limit):
    if archive.getinfo(name).file_size > limit:
        raise ValueError('文件过大')
    return archive.read(name)


def materialize(target, meta, *, archive=None, prefix='', source=None):
    """Only create signed files in a fresh slot, never extract archive paths."""
    remaining = 512 << 20
    for name, expected in meta['files'].items():
        if archive is not None:
            data = read_member(archive, prefix + name, remaining)
        else:
            data = (source / name).read_bytes()
        remaining -= len(data)
        if remaining < 0 or digest(data) != expected:
            raise ValueError('组件文件校验失败，请重新下载完整包')
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as out:
            out.write(data)


def unpack_full(package, target, public):
    with ZipFile(package) as archive:
        raw = read_member(archive, MANIFEST, MAX_MANIFEST)
        doc = verify(raw, public)
        for meta in doc['layers'].values():
            materialize(target, meta, archive=archive, prefix=f"versions/{doc['version']}/")
    return raw
