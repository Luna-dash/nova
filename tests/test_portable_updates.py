"""Exercise the same signed layers used by the packager, without real feeds or profiles."""
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from nova import updates as u
from nova.update_format import MANIFEST, canonical, filename, verify, version
from tools.portable_release import layers


@pytest.fixture
def install(tmp_path, monkeypatch):
    for name in ('NOVA_DATA_DIR', 'NOVA_CONFIG_DIR', 'NOVA_TEMP_DIR'):
        monkeypatch.delenv(name, raising=False)
    key = Ed25519PrivateKey.generate()
    root = tmp_path / '独立 目录'
    root.mkdir()
    (root / 'current').write_text('0.1.9')
    (root / 'update.pub').write_bytes(key.public_key().public_bytes_raw())
    app = u.Installation(root)
    out = tmp_path / 'out'
    out.mkdir()
    for revision, slot in [('0.1.9', app.slot), ('0.1.10', tmp_path / 'new')]:
        (slot / 'runtime/app').mkdir(parents=True)
        (slot / 'runtime/python.exe').write_bytes(b'runtime')
        (slot / 'runtime/app/main.py').write_text(revision)
        (slot / 'nova-desktop.exe').write_bytes(b'desktop')
        assets = layers(slot, out, revision, key)
    package = tmp_path / 'full.zip'
    with ZipFile(package, 'w') as archive:
        archive.write(out / MANIFEST, MANIFEST)
        for path in slot.rglob('*'):
            if path.is_file():
                archive.write(path, 'versions/0.1.10/' + path.relative_to(slot).as_posix())
    urls = {asset.name: asset.read_bytes() for asset in assets}
    calls = []

    def fetch(url, limit):
        calls.append(url)
        if url in u.FEEDS:
            prefix = 'a/' if url == u.FEEDS[0] else 'b/'
            items = [{'name': name, 'browser_download_url': prefix + name} for name in urls]
            return canonical([{'tag_name': 'v0.1.10', 'assets': items}])
        prefix, name = url.split('/')
        if prefix == 'a' and name != MANIFEST:
            return b'broken'
        return urls[name]

    monkeypatch.setattr(u, 'fetch', fetch)
    monkeypatch.setattr(u, 'spawn', lambda *a, **kw: pytest.fail('unexpected spawn'))
    return app, package, calls


def test_incremental_fallback_and_commit(install, monkeypatch):
    app, _, calls = install
    result = app.run('check')
    assert result['available'] == '0.1.10' and result['bytes'] > 0
    with pytest.raises(ValueError, match='重新检查'):
        app.run('stage', 'outdated')
    assert app.run('stage', result['digest'])['pending'] == '0.1.10'
    assert [c for c in calls if c.endswith('.zip')] == [p + filename('backend') for p in ('a/', 'b/')]
    assert app.pointer.read_text() == '0.1.9'
    data = app.root / '工作区'
    (app.root / '.nova-data-dir').write_text(data.name, encoding='utf8')
    data.mkdir()
    (data / 'db').write_bytes(b'old')
    with u.HomeLock(data / 'state'), pytest.raises(u.HomeLockedError):
        app.run('launch')
    assert not app.trial.exists()

    def acknowledge(root, slot, trial):
        assert trial and app.trial.exists() and app.pointer.read_text() == '0.1.9'
        (data / 'db').write_bytes(b'new')
        (slot / 'ready').write_text(slot.name)

    monkeypatch.setattr(u, 'spawn', acknowledge)
    app.run('launch')
    assert next(app.state.glob('backups/*/data/db')).read_bytes() == b'old'
    assert app.pointer.read_text() == '0.1.10' and not app.pending.exists() and not app.trial.exists()
    with pytest.raises(ValueError, match='仅支持升级'):
        u.Installation(app.root).run('offline', install[1])


def test_offline_fail_closed_and_delayed_ack(install, monkeypatch):
    app, package, calls = install
    app.run('offline', package)
    assert not calls
    monkeypatch.setattr(u, 'spawn', lambda *a, **kw: SimpleNamespace(poll=lambda: 1))
    with pytest.raises(ValueError, match='未确认'):
        app.run('launch')
    with pytest.raises(ValueError, match='暂停启动'):
        app.run('launch')
    assert app.pointer.read_text() == '0.1.9'
    assert Path(json.loads(app.trial.read_text())['backup']).is_dir()
    (app.root / 'versions/0.1.10/ready').write_text('0.1.10')
    app.run('launch')
    assert app.pointer.read_text() == '0.1.10' and not app.trial.exists()


def test_recheck_before_launch(install):
    app, package, _ = install
    app.run('offline', package)
    (app.root / 'versions/0.1.10/runtime/python.exe').write_bytes(b'changed')
    with pytest.raises(ValueError, match='改变'):
        app.run('launch')
    assert not app.trial.exists() and app.pointer.read_text() == '0.1.9'


def test_untrusted_or_modified(install):
    app, package, _ = install
    with ZipFile(package) as archive:
        raw = archive.read(MANIFEST)
    with pytest.raises(ValueError, match='签名'):
        verify(raw.replace(b'0.1.10', b'0.1.11'), app.public)
    (app.root / 'update.pub').write_bytes(Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    with pytest.raises(ValueError, match='签名'):
        u.Installation(app.root).run('offline', package)
    assert not app.pending.exists()


@pytest.mark.parametrize('text', ['0.1', 'v1.2.3', '../1', '01.2.3', '1.2.3-beta', '1.2.3\n'])
def test_strict_release_version(text):
    with pytest.raises(ValueError):
        version(text)


def test_release_filters(install, monkeypatch):
    app, _, calls = install
    fetch = u.fetch

    def filtered(url, limit):
        if url in u.FEEDS:
            stable, = json.loads(fetch(url, limit))
            hidden = [{'tag_name': 'v2.0.0', flag: True, 'assets': [
                {'name': MANIFEST, 'browser_download_url': 'excluded'}
            ]} for flag in ('draft', 'prerelease')]
            return canonical([*hidden, stable])
        return fetch(url, limit)

    monkeypatch.setattr(u, 'fetch', filtered)
    assert app.run('check')['available'] == '0.1.10'
    assert 'excluded' not in calls


def test_same_version_mirror_conflict(install, monkeypatch):
    app, _, _ = install

    def conflicting(feed, public):
        yield {'version': '0.1.10', 'layers': {'backend': feed}}, {}

    monkeypatch.setattr(u, 'releases', conflicting)
    with pytest.raises(ValueError, match='同版本发布内容冲突'):
        app.run('check')
    assert not app.pending.exists()
