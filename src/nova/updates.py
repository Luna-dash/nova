"""Portable-only updater. All entry points use the installed slot's isolated Python."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZipFile

import httpx

from nova.store.lock import HomeLock, HomeLockedError
from nova.update_format import (LAYERS, MANIFEST, MAX_MANIFEST, canonical, digest, filename,
                                materialize, unpack_full, verify, version)

FEEDS = ('https://api.github.com/repos/Luna-dash/nova/releases',
         'https://api.atomgit.com/api/v5/repos/lunadash/nova/releases')


def fetch(url, limit):
    if urlsplit(url).scheme != 'https':
        raise ValueError('需要 HTTPS')
    with httpx.stream('GET', url, follow_redirects=True, timeout=20) as response:
        response.raise_for_status()
        if response.url.scheme != 'https':
            raise ValueError('需要 HTTPS')
        content = bytearray()
        for block in response.iter_bytes():
            if len(content) + len(block) > limit:
                raise ValueError('下载超出大小限制')
            content.extend(block)
        return bytes(content)


def releases(feed, public):
    for entry in json.loads(fetch(feed, 4 << 20)):
        if entry.get('draft') or entry.get('prerelease'):
            continue
        assets = entry.get('assets') or entry.get('attach_files') or []
        urls = {a.get('name') or a.get('file_name'): a.get('browser_download_url') or a.get('download_url')
                for a in assets}
        if not urls.get(MANIFEST):
            continue
        raw = fetch(urls[MANIFEST], MAX_MANIFEST)
        doc = verify(raw, public)
        if entry['tag_name'] != 'v' + doc['version']:
            raise ValueError('发布标签不匹配')
        yield doc, urls


def latest(public):
    candidates = []
    for feed in FEEDS:
        try:
            candidates.extend(releases(feed, public))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            continue
    if not candidates:
        raise ValueError('未获得可信稳定版，请稍后重试或导入完整 ZIP')
    doc, _ = max(candidates, key=lambda item: version(item[0]['version']))
    mirrors = []
    for other, urls in candidates:
        if other['version'] == doc['version']:
            if other != doc:
                raise ValueError('同版本发布内容冲突')
            mirrors.append(urls)
    return doc, mirrors


def download(layer, meta, mirrors):
    for urls in mirrors:
        try:
            data = fetch(urls[filename(layer)], meta['size'])
            if len(data) == meta['size'] and digest(data) == meta['sha256']:
                return data
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            continue
    raise ValueError(f'{layer} 下载或校验失败')


def atomic(path, text):
    temp = path.with_name('.' + uuid4().hex)
    with temp.open('x', encoding='utf8') as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(path)


def data_dir(root):
    configured = os.environ.get('NOVA_DATA_DIR')
    marker = root / '.nova-data-dir'
    if not configured and marker.is_file():
        configured = marker.read_text('utf8').strip()
        if not configured:
            raise ValueError('数据目录标记为空')
    return (root / (configured or 'data')).resolve()


def backup(root, data):
    # The caller owns HomeLock. A link must never turn a backup into an unbounded traversal.
    if root.is_relative_to(data) or any(data.is_relative_to(root / name) for name in ('versions', 'updates')):
        raise ValueError('数据与程序目录重叠')
    if any(os.environ.get(k) for k in ('NOVA_CONFIG_DIR', 'NOVA_TEMP_DIR')):
        raise ValueError('外置配置或工作目录请先手动备份并使用独立完整包')
    dest = root / 'updates' / 'backups' / (time.strftime('%Y%m%d-%H%M%S-') + uuid4().hex[:8])

    def ignore(folder, names):
        for name in names:
            child = Path(folder) / name
            if child.is_symlink() or child.is_junction():
                raise ValueError('数据目录含链接，请先手动备份并使用独立完整包')
        return ['owner.lock'] if Path(folder) == data / 'state' else []

    shutil.copytree(data, dest / 'data', ignore=ignore)
    return dest


def spawn(root, slot, trial=False):
    env = os.environ.copy()
    env.pop('NOVA_UPDATE_TRIAL', None)
    if trial:
        env['NOVA_UPDATE_TRIAL'] = '1'
    return subprocess.Popen([slot / 'nova-desktop.exe'], cwd=root, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def check_slot(slot, doc):
    expected = {name: sha for meta in doc['layers'].values() for name, sha in meta['files'].items()}
    for path in slot.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('更新目录出现链接')
        if not path.is_dir():
            name = path.relative_to(slot).as_posix()
            if name != MANIFEST and digest(path.read_bytes()) != expected.pop(name, None):
                raise ValueError('更新目录已改变')
    if expected:
        raise ValueError('更新文件不完整')


class Installation:
    def __init__(self, root):
        self.root = root
        self.state = root / 'updates'
        self.pointer = root / 'current'
        self.current = self.pointer.read_text('ascii')
        version(self.current)
        self.slot = root / 'versions' / self.current
        self.public = (root / 'update.pub').read_bytes()
        self.pending = self.state / 'pending'
        self.trial = self.state / 'trial.json'

    def run(self, action, arg=None):
        with HomeLock(self.state):
            if self.pointer.read_text('ascii') != self.current:
                raise ValueError('版本已切换，请重新启动')
            if action == 'launch':
                return self.launch()
            result = {'version': self.current}
            if self.pending.exists():
                result['pending'] = self.pending.read_text('ascii')
                return result
            if action == 'status':
                return result
            if action == 'offline':
                with tempfile.TemporaryDirectory(dir=self.state) as tmp:
                    raw = unpack_full(arg, Path(tmp), self.public)
                    self.stage(Path(tmp), raw)
            elif action in ('check', 'stage'):
                self.online(action, arg, result)
            else:
                raise ValueError('无效操作')
            if self.pending.exists():
                result['pending'] = self.pending.read_text('ascii')
            return result

    def online(self, action, arg, result):
        doc, mirrors = latest(self.public)
        identity = digest(canonical(doc))
        if action == 'stage' and arg != identity:
            raise ValueError('版本信息已变化，请重新检查')
        if version(doc['version']) <= version(self.current):
            return
        local = verify((self.slot / MANIFEST).read_bytes(), self.public)
        changed = [k for k in LAYERS if local['layers'][k]['files'] != doc['layers'][k]['files']]
        if action == 'check':
            result.update(available=doc['version'], digest=identity, bytes=sum(doc['layers'][k]['size'] for k in changed))
            return
        with tempfile.TemporaryDirectory(dir=self.state) as tmp:
            target = Path(tmp)
            for layer, meta in doc['layers'].items():
                if layer not in changed:
                    materialize(target, meta, source=self.slot)
                else:
                    with ZipFile(io.BytesIO(download(layer, meta, mirrors))) as archive:
                        materialize(target, meta, archive=archive)
            self.stage(target, fetch_manifest(doc, mirrors, self.public))

    def stage(self, target, raw):
        new = verify(raw, self.public)['version']
        if version(new) <= version(self.current):
            raise ValueError('仅支持升级到更高版本')
        (target / MANIFEST).write_bytes(raw)
        dest = self.root / 'versions' / new
        if dest.exists():
            raise ValueError('目标版本目录已存在，请核对后手动移出')
        target.rename(dest)
        atomic(self.pending, new)

    def commit(self, new):
        atomic(self.pointer, new)
        self.pending.unlink(missing_ok=True)
        self.trial.unlink()

    def launch(self):
        if self.trial.exists():
            journal = json.loads(self.trial.read_text('utf8'))
            new = journal['version']
            version(new)
            slot = self.root / 'versions' / new
            if ready(slot, new):
                self.commit(new)
                spawn(self.root, slot)
                return
            raise ValueError(f"升级试启动未确认，已暂停启动以保护数据。请按恢复手册处理。备份：{journal['backup']}")
        if not self.pending.exists():
            spawn(self.root, self.slot)
            return
        new = self.pending.read_text('ascii')
        if version(new) <= version(self.current):
            raise ValueError('无效待更新版本')
        slot = self.root / 'versions' / new
        doc = verify((slot / MANIFEST).read_bytes(), self.public)
        if doc['version'] != new or slot.is_junction() or slot.is_symlink():
            raise ValueError('版本目录不匹配')
        check_slot(slot, doc)
        data = data_dir(self.root)
        with HomeLock(data / 'state'):
            snapshot = backup(self.root, data)
            atomic(self.trial, json.dumps({'version': new, 'previous': self.current, 'backup': str(snapshot)}))
        child = spawn(self.root, slot, trial=True)
        for _ in range(600):
            if ready(slot, new):
                self.commit(new)
                return
            if child.poll() is not None:
                break
            time.sleep(.1)
        raise ValueError(f'新版启动未确认，请勿直接降级。请按恢复手册处理。备份：{snapshot}')


def ready(slot, new):
    path = slot / 'ready'
    return path.is_file() and path.read_text('ascii') == new


def fetch_manifest(doc, mirrors, public):
    for urls in mirrors:
        try:
            raw = fetch(urls[MANIFEST], MAX_MANIFEST)
            if verify(raw, public) == doc:
                return raw
        except (httpx.HTTPError, KeyError, ValueError):
            continue
    raise ValueError('版本清单已改变')


def main():
    try:
        install = Installation(Path.cwd())
        if Path(sys.executable).resolve() != install.slot / 'runtime' / 'python.exe':
            raise ValueError('仅支持从当前便携版启动')
        result = install.run(*sys.argv[1:])
        print(json.dumps(result))
    except HomeLockedError:
        sys.exit('更新或数据目录正在使用中，请完全退出后重试。')
    except Exception as exc:
        sys.exit(str(exc) if isinstance(exc, ValueError) else f'更新失败 ({type(exc).__name__})，请检查文件、网络及磁盘空间。')


if __name__ == '__main__':
    main()
