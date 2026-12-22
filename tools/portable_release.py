"""Build a standalone Windows x64 installation and signed, independently reusable layers."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from nova.update_format import (LAYERS, MANIFEST, canonical, digest, filename, verify, version)  # noqa: E402

EMBED = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
EMBED_SHA = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'


def runtime(work, target, cache=None):
    if cache is None:
        cache = work / 'embed.zip'
        with urlopen(EMBED, timeout=90) as response:
            cache.write_bytes(response.read())
    if digest(cache.read_bytes()) != EMBED_SHA:
        raise ValueError('Unexpected embedded Python distribution')
    with ZipFile(cache) as archive:
        archive.extractall(target)
    (target / 'python312._pth').write_bytes(b'python312.zip\n.\napp\nlib\n')
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--only-binary=:all:', '--no-compile',
                    '--ignore-installed', '--target', target / 'lib', '-r', ROOT / 'tools/portable-requirements.txt'],
                   check=True)
    scripts = target / 'lib/bin'
    if scripts.exists():
        shutil.rmtree(scripts)


def put(archive, name, data):
    # Stable timestamps: rebuilding a wheel must not invalidate identical layers.
    archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


def layers(slot, out, release, key):
    groups = {name: {} for name in LAYERS}
    for path in sorted(slot.rglob('*')):
        if path.is_file():
            name = path.relative_to(slot).as_posix()
            layer = 'desktop' if name == 'nova-desktop.exe' else (
                'backend' if name.startswith('runtime/app/') else 'runtime')
            groups[layer][name] = path
    doc = {'format': 'nova-win-x64-1', 'version': release, 'layers': {}}
    assets = []
    for layer, paths in groups.items():
        asset = out / filename(layer)
        files = {}
        with ZipFile(asset, 'w') as archive:
            for name, path in paths.items():
                data = path.read_bytes()
                files[name] = digest(data)
                put(archive, name, data)
        assets.append(asset)
        doc['layers'][layer] = {'size': asset.stat().st_size, 'sha256': digest(asset.read_bytes()), 'files': files}
    signed = base64.b64encode(key.sign(canonical(doc))).decode('ascii')
    raw = canonical({'release': doc, 'signature': signed})
    verify(raw, key.public_key().public_bytes_raw())
    (out / MANIFEST).write_bytes(raw)
    (slot / MANIFEST).write_bytes(raw)
    return [*assets, out / MANIFEST]


def validate(tag, wheel, desktop):
    from email.parser import BytesParser
    import json
    import tomllib

    release = tag.removeprefix('v')
    version(release)
    if tag != 'v' + release or not wheel or not desktop or not desktop.is_file() or not wheel.is_file():
        raise ValueError('Expected vX.Y.Z, wheel and desktop executable')
    with ZipFile(wheel) as archive:
        meta, = (n for n in archive.namelist() if n.endswith('.dist-info/METADATA'))
        metadata = BytesParser().parsebytes(archive.read(meta))
        if metadata['Name'] != 'nova-agent' or wheel.name != f'nova_agent-{release}-py3-none-any.whl':
            raise ValueError('Unexpected wheel')
    versions = [metadata['Version'], tomllib.loads((ROOT / 'pyproject.toml').read_text('utf8'))['project']['version'],
                tomllib.loads((ROOT / 'desktop/src-tauri/Cargo.toml').read_text('utf8'))['package']['version']]
    for name in ('desktop/package.json', 'desktop/src-tauri/tauri.conf.json'):
        versions.append(json.loads((ROOT / name).read_text('utf8'))['version'])
    if set(versions) != {release}:
        raise ValueError(f'{tag} does not match package versions {versions}')
    probe = subprocess.check_output([desktop.resolve(), '--portable-version'], timeout=10)
    if probe.strip() != f'nova-portable-1:{release}'.encode():
        raise ValueError('Desktop version mismatch')
    return release


def build(tag, wheel, desktop, out, *, cache=None):
    if sys.version_info[:2] != (3, 12) or sys.platform != 'win32' or sys.maxsize < 2**32:
        raise RuntimeError('Use Windows x64 CPython 3.12')
    # Never pass the signing seed to pip, rustc or the built application.
    seed = os.environ.pop('NOVA_RELEASE_SIGNING_KEY', '')
    release = validate(tag, wheel, desktop)
    if not seed:
        raise RuntimeError('Set NOVA_RELEASE_SIGNING_KEY (base64 Ed25519 seed)')
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(seed, validate=True))
    with tempfile.TemporaryDirectory(prefix='nova-pack-') as tmp:
        work = Path(tmp)
        root = work / 'portable'
        slot = root / 'versions' / release
        slot.mkdir(parents=True)
        subprocess.run(['rustc', '--edition', '2021', '-O', ROOT / 'tools/portable_launcher.rs',
                        '-o', work / 'NOVA.exe'], check=True, cwd=work)
        shutil.move(work / 'NOVA.exe', root / 'NOVA.exe')
        runtime(work, slot / 'runtime', cache)
        with ZipFile(wheel) as archive:
            archive.extractall(slot / 'runtime/app')
        shutil.copyfile(desktop, slot / 'nova-desktop.exe')
        (root / 'current').write_bytes(release.encode())
        (root / 'update.pub').write_bytes(key.public_key().public_bytes_raw())
        subprocess.run([slot / 'runtime/python.exe', '-I', '-B', '-X', 'utf8', '-c',
                        'import nova.desktop, nova.updates, openai, PIL.Image, importlib.metadata as m; '
                        f'assert m.version("nova-agent") == {release!r}'], cwd=root, check=True)
        assets = layers(slot, out, release, key)
        shutil.copyfile(out / MANIFEST, root / MANIFEST)
        (root / 'README-UPGRADE.txt').write_text(
            f'NOVA {tag}\n解压到新的可写目录，运行 NOVA.exe。不要覆盖旧安装。\n'
            '设置中检查更新或导入完整 ZIP；完全退出后再启动。备份位于 updates/backups。\n'
            '恢复：退出所有实例，保留故障现场，另解压原版至新目录，将对应备份的 data 复制到新目录下。\n'
            '取消外置数据目录变量，确认新目录使用该副本再启动。升级后的新增数据不会自动恢复。\n', encoding='utf-8-sig')
        full = out / f'nova-desktop-{tag}-win-x64.zip'
        with ZipFile(full, 'w', compression=ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob('*')):
                if path.is_file():
                    archive.write(path, path.relative_to(root))
        return [*assets, full]


def check_assets(tag, assets):
    """Verify a single build batch, including explicit --assets uploads."""
    release = tag.removeprefix('v')
    version(release)
    files = {p.name: p for p in assets}
    full = f'nova-desktop-{tag}-win-x64.zip'
    wheel = f'nova_agent-{release}-py3-none-any.whl'
    expected = {full, wheel, MANIFEST, 'SHA256SUMS.txt', *(filename(k) for k in LAYERS)}
    if tag != 'v' + release or set(files) != expected or len(files) != len(assets):
        raise ValueError('Incomplete, duplicate or unexpected release assets')
    sums = files.pop('SHA256SUMS.txt').read_text('utf8').splitlines()
    hashes = {name: digest(path.read_bytes()) for name, path in files.items()}
    if sums != [f'{hashes[name]}  {name}' for name in sorted(files)]:
        raise ValueError('Release checksum mismatch')
    raw = files[MANIFEST].read_bytes()
    with ZipFile(files[full]) as archive:
        doc = verify(raw, archive.read('update.pub'))
        if (doc['version'] != release or archive.read('current') != release.encode()
                or archive.read(MANIFEST) != raw or archive.read(f'versions/{release}/{MANIFEST}') != raw
                or not archive.getinfo('NOVA.exe').file_size):
            raise ValueError('Full package mismatch')
        for layer, meta in doc['layers'].items():
            if hashes[filename(layer)] != meta['sha256']:
                raise ValueError('Layer mismatch')
            for name, sha in meta['files'].items():
                if digest(archive.read(f'versions/{release}/{name}')) != sha:
                    raise ValueError('Full package file mismatch')
    with ZipFile(files[wheel]) as archive:
        backend = {'runtime/app/' + n: digest(archive.read(n)) for n in archive.namelist() if not n.endswith('/')}
        if backend != doc['layers']['backend']['files']:
            raise ValueError('Wheel does not match packaged backend')
