"""Project opt-in for the local, one-shot CodeGraph writer; never launches MCP."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import os
import platform
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
from time import monotonic

from nova.extensions import CODEGRAPH_EXTENSION_ID, resolve_managed_command
from nova.tools.codegraph import INDEX, SCHEMA_VERSION, _signature
from nova.tools.workspace import ReadError

WRITER_VERSION = '1.6.3'
MIN_WRITER_VERSION = (1, 6, 0)
MAX_WRITER_MAJOR = 1
_SEMVER_RE = re.compile(r'(?:^|\bv?)(\d+)\.(\d+)\.(\d+)\b')

MIN_SOURCE_FILES = 50
LARGE_SOURCE_FILES = 2000
_PROBE_ENTRY_LIMIT = 20_000
_PROBE_TTL_SECONDS = 60.0
_POST_RUN_SYNC_DELAY = 2.0

_IGNORED_DIRS = frozenset({
    '.git', '.hg', '.svn', '.codegraph',
    'node_modules', '.venv', 'venv', '__pycache__',
    '.mypy_cache', '.pytest_cache', '.ruff_cache',
    'dist', 'build', 'target', 'out', '.next', '.nuxt', '.turbo', 'coverage', '.tox',
})

_SOURCE_EXTENSIONS = frozenset({
    '.py', '.pyi', '.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs',
    '.go', '.rs', '.java', '.kt', '.kts', '.c', '.h', '.cc', '.cpp', '.cxx', '.hpp',
    '.cs', '.rb', '.php', '.swift', '.scala', '.lua', '.sh',
})


def _compatible_writer_version(raw: str) -> bool:
    """Accept CodeGraph 1.x >= 1.6.0; schema compatibility is enforced by _inspect()."""
    match = _SEMVER_RE.search(str(raw or '').strip())
    if not match:
        return False
    parsed = tuple(int(part) for part in match.groups())
    return parsed[0] <= MAX_WRITER_MAJOR and parsed >= MIN_WRITER_VERSION


def session_workspace(store, session):
    """Resolve the indexable directory workspace for any non-scratch session."""
    info = store.session_info(session)
    if info.get('workspace_kind') == 'scratch':
        return None
    workspace = info.get('workspace')
    return Path(workspace) if workspace else None


def project_workspace(store, session):
    project = store.session_project(session)
    if not project:
        return None
    workspace = store.session_info(session)['workspace']
    if workspace != project['workspace']:
        return None
    return project['id'], Path(workspace)


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _inspect(root):
    db = root / INDEX
    try:
        info = db.parent.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError('unsafe_index_path')
        size = _signature(db)[2]
    except FileNotFoundError:
        return None
    except ReadError:
        raise ValueError('index_busy_or_unsafe') from None
    try:
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
            conn.execute('PRAGMA trusted_schema=OFF')
            if conn.execute('SELECT MAX(version) FROM schema_versions').fetchone() != (SCHEMA_VERSION,):
                raise ValueError('index_incompatible')
            count = conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]
    except sqlite3.Error:
        raise ValueError('index_incompatible') from None
    return {'files': count, 'bytes': size}


def _fingerprint(root):
    """Observe adds/deletes/edits (including dirty and untracked files), not just HEAD."""
    digest = sha256()
    todo = [root]
    count = 0
    while todo:
        directory = todo.pop()
        with os.scandir(directory) as entries:
            for entry in sorted(entries, key=lambda x: x.name):
                if entry.name in ('.git', '.codegraph'):
                    continue
                info = entry.stat(follow_symlinks=False)
                if _linked(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if entry.name in _IGNORED_DIRS:
                        continue
                    count += 1
                    if count > 250_000:
                        raise ValueError('workspace_too_large')
                    todo.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    count += 1
                    if count > 250_000:
                        raise ValueError('workspace_too_large')
                    p = Path(entry.path)
                    digest.update(os.fsencode(str(p.relative_to(root))) + b'\0')
                    digest.update(f'{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}\n'.encode())
    return digest.digest()


def probe_workspace(root, *, min_source_files=MIN_SOURCE_FILES, large_source_files=LARGE_SOURCE_FILES):
    """Fast early-exit scan estimating supported source-file scale for CodeGraph eligibility."""
    root = Path(root)
    todo = [root]
    visited = 0
    source_files = 0
    capped = False
    ext_counts: dict[str, int] = {}
    while todo and not capped:
        directory = todo.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name in ('.git', '.codegraph'):
                        continue
                    visited += 1
                    if visited > _PROBE_ENTRY_LIMIT:
                        capped = True
                        break
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if _linked(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if entry.name in _IGNORED_DIRS:
                            continue
                        todo.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        ext = Path(entry.name).suffix.lower()
                        if ext in _SOURCE_EXTENSIONS:
                            source_files += 1
                            lang = ext.lstrip('.')
                            ext_counts[lang] = ext_counts.get(lang, 0) + 1
                            if source_files > large_source_files:
                                capped = True
                                break
        except OSError:
            continue

    top_languages = [lang for lang, _ in sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    reported = min(source_files, large_source_files)
    if source_files == 0:
        tier = 'non_code'
        allowed = False
        reason = '未检测到受支持的源码文件，不开放代码图索引。'
    elif source_files < min_source_files:
        tier = 'small'
        allowed = False
        reason = f'当前仅检测到 {reported} 个源码文件（低于 {min_source_files} 阈值），直接文本搜索更快，不开放代码图。'
    elif source_files < large_source_files:
        tier = 'recommended'
        allowed = True
        suffix = '+' if capped else ''
        reason = f'检测到约 {reported}{suffix} 个源码文件，可手动初始化代码图以加速跨文件符号导航。'
    else:
        tier = 'large'
        allowed = True
        reason = f'检测到 {reported}+ 个源码文件，首次建图可能需要数秒至数十秒并占用数十 MB 磁盘。'
    return {
        'tier': tier,
        'source_files': reported,
        'source_files_capped': capped,
        'languages': top_languages,
        'recommended': allowed,
        'allowed': allowed,
        'min_source_files': min_source_files,
        'reason': reason,
    }


def _managed_writer(root, args):
    """Resolve NOVA-managed CodeGraph executable ahead of system PATH, rejecting paths inside root."""
    if args is None or (getattr(args, 'data_dir', None) is None and getattr(args, 'home', None) is None):
        return None
    command = resolve_managed_command(args, CODEGRAPH_EXTENSION_ID)
    if not command:
        return None
    resolved_root = Path(root).resolve()
    for token in command:
        if token.startswith('-'):
            continue
        p = Path(token)
        if p.exists():
            try:
                if p.resolve().is_relative_to(resolved_root):
                    return None
            except OSError:
                return None
    return command


def _writer(root):
    # Do not run a Windows .cmd shim: it would create a child that might
    # outlive cancellation. Use the bundled Node and CLI directly instead.
    for entry in os.get_exec_path():
        folder = Path(entry)
        if not folder.is_absolute() or folder.resolve().is_relative_to(root):
            continue
        if os.name != 'nt':
            exe = shutil.which('codegraph', path=str(folder))
            if exe and not Path(exe).resolve().is_relative_to(root):
                return (exe,)
            continue
        arch = {'AMD64': 'x64', 'ARM64': 'arm64'}.get(platform.machine().upper())
        bundles = (folder.parent, folder / 'node_modules' / '@colbymchenry' / f'codegraph-win32-{arch}')
        for bundle in bundles:
            node = bundle / 'node.exe'
            cli = bundle / 'lib' / 'dist' / 'bin' / 'codegraph.js'
            if all(p.is_file() and not p.resolve().is_relative_to(root) for p in (node, cli)):
                return (str(node), '--liftoff-only', '--disable-warning=ExperimentalWarning', str(cli))
        exe = folder / 'codegraph.exe'
        if exe.is_file() and not exe.resolve().is_relative_to(root):
            return (str(exe),)
    raise ValueError('writer_missing')


async def _command(command, root, *args):
    env = dict(os.environ, CODEGRAPH_TELEMETRY='0', CODEGRAPH_DIR='.codegraph', CODEGRAPH_NO_DOWNLOAD='1')
    # In 1.6.3 init only *offers* a fallback hook when watching is disabled;
    # this override skips that offer. Neither init nor sync starts a watcher.
    env.pop('CODEGRAPH_NO_WATCH', None)
    env['CODEGRAPH_FORCE_WATCH'] = '1'
    env.pop('NODE_OPTIONS', None)
    env.pop('NODE_PATH', None)
    process = await asyncio.create_subprocess_exec(*command, *args, cwd=root, env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if args == ('--version',) else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
    try:
        out, _ = await asyncio.wait_for(process.communicate(), 180)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode != 0:
        raise ValueError('writer_failed')
    return out.strip().decode('ascii', errors='replace') if out else ''


class ProjectCodeGraph:
    def __init__(self, store, args, *, min_source_files=MIN_SOURCE_FILES, post_run_delay=_POST_RUN_SYNC_DELAY):
        self.store = store
        self.args = args
        self.protected = tuple(Path(p).resolve() for p in (
            getattr(args, 'home', None), getattr(args, 'config_dir', None),
            *getattr(args, 'deny_path', ())) if p is not None)
        self.min_source_files = int(min_source_files)
        self.post_run_delay = float(post_run_delay)
        self.jobs = {}
        self.states = {}
        self.fingerprints = {}
        self.closed = False
        self.next_check = {}
        self._pending_restart = {}
        self._pending_resync = {}
        self._probes = {}
        self._sync_timers = {}
        self._listeners = set()

    def _has_existing_index(self, root):
        try:
            info = (root / INDEX).lstat()
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode) and not _linked(info)

    def _probe(self, root, *, refresh=False):
        now = monotonic()
        cached = self._probes.get(root)
        if not refresh and cached is not None and now < cached[0]:
            return cached[1]
        result = probe_workspace(root, min_source_files=self.min_source_files)
        self._probes[root] = (now + _PROBE_TTL_SECONDS, result)
        return result

    def ensure_probe(self, session, *, refresh=False):
        root = session_workspace(self.store, session)
        if not root:
            return None
        return self._probe(root, refresh=refresh)

    async def ensure_probe_async(self, session, *, refresh=False):
        root = session_workspace(self.store, session)
        if not root:
            return None
        now = monotonic()
        cached = self._probes.get(root)
        if not refresh and cached is not None and now < cached[0]:
            return cached[1]
        result = await asyncio.to_thread(probe_workspace, root, min_source_files=self.min_source_files)
        self._probes[root] = (monotonic() + _PROBE_TTL_SECONDS, result)
        return result

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _notify(self, root=None):
        payload = str(root) if root is not None else None
        for cb in tuple(self._listeners):
            try:
                cb(payload)
            except Exception:
                pass

    def status(self, session):
        root = session_workspace(self.store, session)
        if not root:
            return None
        has_index = self._has_existing_index(root)
        eligibility = self._probe(root)
        if not self.store.workspace_codegraph_enabled(root):
            return {'enabled': False, 'state': 'off', 'has_index': has_index, 'eligibility': eligibility}
        return {
            'enabled': True,
            'has_index': has_index,
            'eligibility': eligibility,
            **self.states.get(root, {'state': 'not_built'}),
        }

    def ready(self, session):
        root = session_workspace(self.store, session)
        if not root or not self.store.workspace_codegraph_enabled(root):
            return False
        return self.states.get(root, {}).get('state') == 'ready'

    def configure(self, session, enabled, *, probe_refresh=True):
        root = session_workspace(self.store, session)
        if not root:
            raise ValueError('Open a directory workspace before configuring its code index')
        if type(enabled) is not bool:
            raise ValueError('Expected a boolean CodeGraph setting')
        if enabled:
            eligibility = self._probe(root, refresh=probe_refresh)
            already_enabled = self.store.workspace_codegraph_enabled(root)
            if not eligibility['allowed'] and not self._has_existing_index(root) and not already_enabled:
                raise ValueError('workspace_too_small')
        binding = project_workspace(self.store, session)
        self.store.set_workspace_codegraph_enabled(root, enabled, project=binding[0] if binding else None)
        if enabled:
            self.next_check.pop(root, None)
            self.enter(session)
        else:
            timer = self._sync_timers.pop(root, None)
            if timer is not None:
                timer.cancel()
            self._pending_resync.pop(root, None)
            if root in self.jobs:
                self.jobs[root].cancel()
        self._notify(root)
        return self.status(session)

    def notify_run_finished(self, session):
        """Schedule a debounced fingerprint check / background sync after an agent run finishes."""
        if self.closed:
            return
        root = session_workspace(self.store, session)
        if not root or not self.store.workspace_codegraph_enabled(root):
            return
        self._probes.pop(root, None)
        prev = self._sync_timers.pop(root, None)
        if prev is not None:
            prev.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _fire():
            self._sync_timers.pop(root, None)
            if not self.closed:
                self.enter(session, bypass_cooldown=True)

        self._sync_timers[root] = loop.call_later(max(0.0, self.post_run_delay), _fire)

    def enter(self, session, *, force=False, bypass_cooldown=False):
        root = session_workspace(self.store, session)
        if self.closed or not root:
            return
        if not self.store.workspace_codegraph_enabled(root):
            if force:
                raise ValueError('Enable the code index before refreshing it')
            return
        if force:
            self._probes.pop(root, None)
        job = self.jobs.get(root)
        if job and not job.done():
            if job.cancelling():
                self._pending_restart[root] = (session, force or bool(self._pending_restart.get(root, (None, False))[1]))
            elif force or bypass_cooldown:
                self._pending_resync[root] = (session, force or bool(self._pending_resync.get(root, (None, False))[1]))
            return
        if not force and not bypass_cooldown and monotonic() < self.next_check.get(root, 0):
            return
        if self.states.get(root, {}).get('state') != 'ready':
            self.states[root] = {**self.states.get(root, {}), 'state': 'checking', 'error': None}
            self._notify(root)
        self.jobs[root] = task = asyncio.create_task(self._update(root, force))
        task.add_done_callback(lambda done: self._done(root, done))

    def _done(self, root, task):
        if self.jobs.get(root) is task:
            self.jobs.pop(root)
            if task.cancelled():
                self.states.pop(root, None)
                self.fingerprints.pop(root, None)
                self._pending_resync.pop(root, None)
                self._notify(root)
                pending = self._pending_restart.pop(root, None)
                if pending and not self.closed:
                    sess, force = pending
                    self.enter(sess, force=force)
            else:
                self.next_check[root] = monotonic() + 10
                self._pending_restart.pop(root, None)
                self._notify(root)
                resync = self._pending_resync.pop(root, None)
                if resync and not self.closed:
                    sess, force = resync
                    self.enter(sess, force=force, bypass_cooldown=True)

    def _resolve_writer(self, root):
        managed = _managed_writer(root, self.args)
        if managed is not None:
            return managed, 'managed'
        return _writer(root), 'system'

    async def stop_active_jobs(self):
        """Cancel and await in-flight writer subprocesses so extension upgrades can swap binaries safely."""
        for timer in self._sync_timers.values():
            timer.cancel()
        self._sync_timers.clear()
        self._pending_restart.clear()
        self._pending_resync.clear()
        jobs = tuple(self.jobs.values())
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)

    def on_writer_changed(self):
        """Clear stale writer-missing failures after managed extension install/upgrade/uninstall."""
        self.next_check.clear()
        for root, state in list(self.states.items()):
            if state.get('state') == 'failed' and state.get('error') in ('writer_missing', 'writer_version'):
                self.states.pop(root, None)
        self._notify(None)

    async def _update(self, root, force):
        def preflight():
            if (root.resolve(strict=True) != root or not root.is_dir() or root == root.parent
                    or root == Path.home() or any(root.is_relative_to(p) or p.is_relative_to(root)
                                                  for p in self.protected)):
                raise ValueError('workspace_not_allowed')
            return _inspect(root), _fingerprint(root)

        try:
            info, before = await asyncio.to_thread(preflight)
            if info is not None and not force and self.fingerprints.get(root) == before:
                self.states[root] = {**self.states[root], **info, 'state': 'ready'}
                return
            self.states[root] = {**self.states[root], **(info or {}), 'error': None,
                                 'state': 'stale' if info else 'building'}
            self._notify(root)
            executable, writer_source = await asyncio.to_thread(self._resolve_writer, root)
            if not _compatible_writer_version(await _command(executable, root, '--version')):
                raise ValueError('writer_version')
            self.states[root]['state'] = 'updating' if info is not None else 'building'
            self.states[root]['writer_source'] = writer_source
            self._notify(root)
            if info is None:
                await _command(executable, root, 'init', '--local-only')
            else:
                await _command(executable, root, 'sync', '--quiet')
            info, after = await asyncio.to_thread(preflight)
            if info is None:
                raise ValueError('index_missing_after_write')
            self.fingerprints[root] = before
            self.states[root] = {**info, 'state': 'ready' if before == after else 'stale',
                                 'writer_source': writer_source,
                                 'updated_at': datetime.now(timezone.utc).isoformat()}
        except (OSError, ValueError, TimeoutError) as exc:
            error = (str(exc) if type(exc) is ValueError else
                     'writer_timeout' if isinstance(exc, TimeoutError) else 'workspace_io')
            self.fingerprints.pop(root, None)
            self.states[root] = {**self.states[root], 'state': 'failed', 'error': error}

    async def close(self):
        self.closed = True
        for timer in self._sync_timers.values():
            timer.cancel()
        self._sync_timers.clear()
        self._pending_resync.clear()
        jobs = tuple(self.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
