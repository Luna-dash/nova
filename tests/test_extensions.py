"""Offline regression tests for NOVA shared external extension public service and Bridge v2 ops."""
from __future__ import annotations

import asyncio
import hashlib
import io
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import httpx

from nova.bridge import NovaError
from nova.desktop import DesktopBridge
from nova.extensions import (
    CODEGRAPH_EXTENSION_ID,
    ExtensionError,
    ExtensionManager,
    ExtensionRegistry,
    ExtensionSpec,
    PlatformTarget,
    codegraph_extension_spec,
    parse_sha256sums,
    resolve_codegraph_command,
    resolve_managed_command,
    safe_extract_archive,
    verify_codegraph_command,
)
from nova.project.codegraph import MIN_SOURCE_FILES, ProjectCodeGraph
from nova.store.sqlite import Store


def _fake_codegraph_script(version: str, schema_version: int = 16, files_count: int = 1) -> str:
    return (
        'import sqlite3, sys\n'
        'from pathlib import Path\n'
        'args = sys.argv[1:]\n'
        'if args == ["--version"]:\n'
        f'    print("{version}")\n'
        '    sys.exit(0)\n'
        'if args and args[0] in ("init", "sync"):\n'
        '    db = Path.cwd() / ".codegraph" / "codegraph.db"\n'
        '    db.parent.mkdir(parents=True, exist_ok=True)\n'
        '    conn = sqlite3.connect(db)\n'
        '    conn.executescript(\n'
        '        "CREATE TABLE IF NOT EXISTS schema_versions(version INTEGER);"\n'
        '        "DELETE FROM schema_versions;"\n'
        f'        "INSERT INTO schema_versions VALUES ({schema_version});"\n'
        '        "CREATE TABLE IF NOT EXISTS files(path TEXT);"\n'
        '        "DELETE FROM files;"\n'
        '    )\n'
        f'    for i in range({files_count}):\n'
        '        conn.execute("INSERT INTO files VALUES (?)", (f"f_{i}.py",))\n'
        '    conn.commit()\n'
        '    conn.close()\n'
        '    sys.exit(0)\n'
        'sys.exit(1)\n'
    )


def _build_zip_bytes(entries: dict[str, bytes], *, top_dir: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in entries.items():
            name = f'{top_dir}/{rel}' if top_dir else rel
            zf.writestr(name, data)
    return buf.getvalue()


def _build_tar_gz_bytes(entries: dict[str, tuple[bytes, int]], *, top_dir: str | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        for rel, (data, mode) in entries.items():
            name = f'{top_dir}/{rel}' if top_dir else rel
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _test_codegraph_spec(*, detect_system=None) -> ExtensionSpec:
    """Build a test ExtensionSpec exercising the real CodeGraph SQLite schema smoke verifier via Python."""
    base = codegraph_extension_spec()

    def _resolve(version_dir: Path, _target: PlatformTarget) -> tuple[str, ...]:
        script = version_dir / 'fake_codegraph.py'
        if not script.is_file():
            raise ExtensionError('extension/layout_invalid', 'missing fake_codegraph.py')
        return (sys.executable, str(script))

    async def _verify(version_dir: Path, target: PlatformTarget):
        return await verify_codegraph_command(_resolve(version_dir, target))

    return ExtensionSpec(
        id=base.id,
        name=base.name,
        description=base.description,
        homepage_url=base.homepage_url,
        github_repo=base.github_repo,
        runtime_flag=base.runtime_flag,
        protocol_label=base.protocol_label,
        min_version=base.min_version,
        max_major=base.max_major,
        asset_matcher=base.asset_matcher,
        resolve_command=_resolve,
        verify_install=_verify,
        detect_system=detect_system,
    )


class ArchiveSecurityAndLayoutTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_sha256sums_and_archive_security_guards(self):
        good_sha = 'a' * 64
        sums = parse_sha256sums(f'{good_sha}  codegraph-win32-x64.zip\nnot-a-hash  ignore\n')
        self.assertEqual(sums['codegraph-win32-x64.zip'], good_sha)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Zip-slip traversal rejected.
            slip_zip = root / 'slip.zip'
            with zipfile.ZipFile(slip_zip, 'w') as zf:
                zf.writestr('../escape.txt', b'boom')
            with self.assertRaises(ExtensionError) as cm:
                safe_extract_archive(slip_zip, root / 'out1')
            self.assertEqual(cm.exception.code, 'extension/unsafe_archive')

            # 2. Zip symlink rejected.
            sym_zip = root / 'sym.zip'
            with zipfile.ZipFile(sym_zip, 'w') as zf:
                zi = zipfile.ZipInfo('link.txt')
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, b'/etc/passwd')
            with self.assertRaises(ExtensionError) as cm2:
                safe_extract_archive(sym_zip, root / 'out2')
            self.assertEqual(cm2.exception.code, 'extension/unsafe_archive')

            # 3. Tar symlink rejected.
            sym_tar = root / 'sym.tar.gz'
            with tarfile.open(sym_tar, 'w:gz') as tf:
                ti = tarfile.TarInfo('pkg/link')
                ti.type = tarfile.SYMTYPE
                ti.linkname = '/etc/passwd'
                tf.addfile(ti)
            with self.assertRaises(ExtensionError) as cm3:
                safe_extract_archive(sym_tar, root / 'out3')
            self.assertEqual(cm3.exception.code, 'extension/unsafe_archive')

            # 4. Decompression byte bomb rejected.
            big_zip = root / 'big.zip'
            big_zip.write_bytes(_build_zip_bytes({'payload.bin': b'A' * 4096}, top_dir='pkg'))
            with self.assertRaises(ExtensionError) as cm4:
                safe_extract_archive(big_zip, root / 'out4', max_bytes=1024)
            self.assertEqual(cm4.exception.code, 'extension/archive_too_large')

            # 5. Single top-level wrapper dir stripped cleanly for tar.gz.
            ok_tar = root / 'ok.tar.gz'
            ok_tar.write_bytes(
                _build_tar_gz_bytes({'bin/codegraph': (b'#!/bin/sh\necho ok\n', 0o755)}, top_dir='codegraph-linux-x64')
            )
            extracted_bytes, extracted_files = safe_extract_archive(ok_tar, root / 'out5', strip_top_dir=True)
            self.assertEqual(extracted_files, 1)
            self.assertGreater(extracted_bytes, 0)
            self.assertTrue((root / 'out5' / 'bin' / 'codegraph').is_file())

    def test_resolve_codegraph_command_layouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win_dir = root / 'win'
            (win_dir / 'lib' / 'dist' / 'bin').mkdir(parents=True)
            (win_dir / 'node.exe').write_bytes(b'MZ')
            (win_dir / 'lib' / 'dist' / 'bin' / 'codegraph.js').write_text('// cli', encoding='utf-8')
            cmd = resolve_codegraph_command(win_dir, PlatformTarget('win32', 'x64'))
            self.assertTrue(cmd[0].endswith('node.exe'))
            self.assertTrue(cmd[-1].endswith('codegraph.js'))

            unix_dir = root / 'unix'
            (unix_dir / 'bin').mkdir(parents=True)
            (unix_dir / 'bin' / 'codegraph').write_text('#!/bin/sh\n', encoding='utf-8')
            ucmd = resolve_codegraph_command(unix_dir, PlatformTarget('linux', 'x64'))
            self.assertEqual(ucmd, (str(unix_dir / 'bin' / 'codegraph'),))

            empty_dir = root / 'empty'
            empty_dir.mkdir()
            with self.assertRaises(ExtensionError) as cm:
                resolve_codegraph_command(empty_dir, PlatformTarget('win32', 'x64'))
            self.assertEqual(cm.exception.code, 'extension/layout_invalid')

    async def test_verify_codegraph_command_enforces_schema_v16_and_semver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_script = root / 'ok.py'
            ok_script.write_text(_fake_codegraph_script('1.6.7', schema_version=16, files_count=1), encoding='utf-8')
            res = await verify_codegraph_command((sys.executable, str(ok_script)))
            self.assertEqual(res.version, '1.6.7')
            self.assertEqual(res.protocol_label, 'Schema v16')
            self.assertEqual(res.metadata['schema_version'], 16)

            v17_script = root / 'v17.py'
            v17_script.write_text(_fake_codegraph_script('1.6.8', schema_version=17, files_count=1), encoding='utf-8')
            with self.assertRaises(ExtensionError) as cm:
                await verify_codegraph_command((sys.executable, str(v17_script)))
            self.assertEqual(cm.exception.code, 'extension/schema_incompatible')

            v2_script = root / 'v2.py'
            v2_script.write_text(_fake_codegraph_script('2.0.0', schema_version=16, files_count=1), encoding='utf-8')
            with self.assertRaises(ExtensionError) as cm2:
                await verify_codegraph_command((sys.executable, str(v2_script)))
            self.assertEqual(cm2.exception.code, 'extension/version_incompatible')


class ExtensionManagerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_same_version_reinstall_restores_files_and_pointer(self):
        target = PlatformTarget('win32', 'x64')
        asset_name = 'codegraph-win32-x64.zip'

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            spec = _test_codegraph_spec(detect_system=lambda _t: None)
            mgr = ExtensionManager(
                SimpleNamespace(data_dir=root), registry=ExtensionRegistry((spec,)), platform_target=target,
            )
            archive = root / asset_name
            files = {'fake_codegraph.py': _fake_codegraph_script('1.6.3').encode(), 'notes.txt': b'original'}
            archive.write_bytes(_build_zip_bytes(files, top_dir='codegraph-win32-x64'))
            await mgr.install(spec.id, archive_path=str(archive))
            pointer = root / 'extensions' / spec.id / 'current.json'
            original = pointer.read_bytes()
            active = pointer.parent / 'versions' / '1.6.3'

            def snapshot():
                return {f.relative_to(active): f.read_bytes() for f in active.rglob('*') if f.is_file()}

            before = snapshot()
            self.assertEqual(before[Path('notes.txt')], b'original')
            files.update({'notes.txt': b'replaced', 'extra.txt': b'new'})
            archive.write_bytes(_build_zip_bytes(files, top_dir='codegraph-win32-x64'))
            with patch('nova.extensions.manager._atomic_write_json', side_effect=OSError('pointer failed')):
                with self.assertRaisesRegex(OSError, 'pointer failed'):
                    await mgr.install(spec.id, archive_path=str(archive))

            self.assertEqual(pointer.read_bytes(), original)
            self.assertEqual(snapshot(), before)
            self.assertFalse(list(active.parent.glob('.old-*')))
            self.assertFalse((await mgr.status(spec.id))['busy'])

    async def test_install_upgrade_schema_gate_rollback_local_import_and_uninstall(self):
        target = PlatformTarget('win32', 'x64')
        asset_name = 'codegraph-win32-x64.zip'

        pkg_163 = _build_zip_bytes(
            {'fake_codegraph.py': _fake_codegraph_script('1.6.3', schema_version=16).encode('utf-8')},
            top_dir='codegraph-win32-x64',
        )
        pkg_167 = _build_zip_bytes(
            {'fake_codegraph.py': _fake_codegraph_script('1.6.7', schema_version=16).encode('utf-8')},
            top_dir='codegraph-win32-x64',
        )
        pkg_168_bad_schema = _build_zip_bytes(
            {'fake_codegraph.py': _fake_codegraph_script('1.6.8', schema_version=17).encode('utf-8')},
            top_dir='codegraph-win32-x64',
        )
        pkg_166_local = _build_zip_bytes(
            {'fake_codegraph.py': _fake_codegraph_script('1.6.6', schema_version=16).encode('utf-8')},
            top_dir='codegraph-win32-x64',
        )

        releases_state: dict[str, list[dict]] = {'items': []}
        blobs: dict[str, bytes] = {
            f'/dl/v1.6.3/{asset_name}': pkg_163,
            '/dl/v1.6.3/SHA256SUMS': f'{hashlib.sha256(pkg_163).hexdigest()}  {asset_name}\n'.encode('utf-8'),
            f'/dl/v1.6.7/{asset_name}': pkg_167,
            '/dl/v1.6.7/SHA256SUMS': f'{hashlib.sha256(pkg_167).hexdigest()}  {asset_name}\n'.encode('utf-8'),
            f'/dl/v1.6.8/{asset_name}': pkg_168_bad_schema,
            '/dl/v1.6.8/SHA256SUMS': f'{hashlib.sha256(pkg_168_bad_schema).hexdigest()}  {asset_name}\n'.encode('utf-8'),
        }

        def make_release(tag: str, size: int) -> dict:
            return {
                'tag_name': tag,
                'draft': False,
                'prerelease': False,
                'html_url': f'https://github.com/colbymchenry/codegraph/releases/tag/{tag}',
                'published_at': '2026-12-16T00:00:00Z',
                'assets': [
                    {'name': asset_name, 'size': size, 'browser_download_url': f'https://downloads.test/dl/{tag}/{asset_name}'},
                    {'name': 'SHA256SUMS', 'size': 128, 'browser_download_url': f'https://downloads.test/dl/{tag}/SHA256SUMS'},
                ],
            }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == 'api.github.com':
                return httpx.Response(200, json=releases_state['items'])
            if request.url.path in blobs:
                return httpx.Response(200, content=blobs[request.url.path])
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.AsyncClient(transport=transport, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'data'
            workspace = root / 'workspace'
            workspace.mkdir()
            ws_cg = workspace / '.codegraph'
            ws_cg.mkdir()
            (ws_cg / 'keep.txt').write_text('user workspace index', encoding='utf-8')

            args = SimpleNamespace(data_dir=data_dir)
            spec = _test_codegraph_spec(detect_system=lambda _t: None)
            registry = ExtensionRegistry((spec,))
            mgr = ExtensionManager(args, registry=registry, platform_target=target, http_client_factory=factory)

            hook_log: list[str] = []
            mgr.register_hooks(
                CODEGRAPH_EXTENSION_ID,
                before_mutate=lambda: hook_log.append('before'),
                after_change=lambda act: hook_log.append(f'after:{act}'),
            )

            # Initial status: zero files created on disk, source='none'.
            st0 = await mgr.status(CODEGRAPH_EXTENSION_ID)
            self.assertFalse(st0['installed'])
            self.assertEqual(st0['source'], 'none')
            self.assertFalse((data_dir / 'extensions').exists())

            # Releases contain incompatible v2.0.0 alongside compatible v1.6.3 -> must skip v2.0.0!
            releases_state['items'] = [
                make_release('v2.0.0', 999),
                make_release('v1.6.3', len(pkg_163)),
            ]
            chk1 = await mgr.check_update(CODEGRAPH_EXTENSION_ID)
            self.assertEqual(chk1['latest_upstream_version'], '2.0.0')
            self.assertEqual(chk1['latest_compatible_version'], '1.6.3')
            self.assertTrue(chk1['update_available'])

            # Install v1.6.3 from official release.
            res1 = await mgr.install(CODEGRAPH_EXTENSION_ID)
            self.assertTrue(res1['changed'])
            self.assertEqual(res1['extension']['source'], 'managed')
            self.assertEqual(res1['extension']['version'], '1.6.3')
            self.assertEqual(res1['extension']['protocol_label'], 'Schema v16')
            self.assertFalse(res1['extension']['busy'])
            self.assertIsNone(res1['extension']['rollback_version'])
            self.assertEqual(hook_log, ['before', 'after:installing'])

            cmd1 = resolve_managed_command(args, CODEGRAPH_EXTENSION_ID, registry=registry, platform_target=target)
            self.assertIsNotNone(cmd1)
            self.assertIn('1.6.3', cmd1[-1])

            # Upgrade to v1.6.7 -> succeeds and keeps 1.6.3 for 1-version rollback.
            releases_state['items'] = [make_release('v1.6.7', len(pkg_167)), make_release('v1.6.3', len(pkg_163))]
            res2 = await mgr.update(CODEGRAPH_EXTENSION_ID)
            self.assertTrue(res2['changed'])
            self.assertEqual(res2['extension']['version'], '1.6.7')
            self.assertEqual(res2['extension']['rollback_version'], '1.6.3')

            # Up-to-date second update call is a clean no-op.
            res_noop = await mgr.update(CODEGRAPH_EXTENSION_ID)
            self.assertFalse(res_noop['changed'])
            self.assertEqual(res_noop['action'], 'up_to_date')

            # Upstream releases v1.6.8 with Schema v17 -> smoke verification MUST reject & preserve v1.6.7!
            releases_state['items'] = [make_release('v1.6.8', len(pkg_168_bad_schema))]
            with self.assertRaises(ExtensionError) as cm_schema:
                await mgr.update(CODEGRAPH_EXTENSION_ID)
            self.assertEqual(cm_schema.exception.code, 'extension/schema_incompatible')
            st_after_bad = await mgr.status(CODEGRAPH_EXTENSION_ID)
            self.assertEqual(st_after_bad['version'], '1.6.7')
            self.assertEqual(st_after_bad['rollback_version'], '1.6.3')
            self.assertFalse((data_dir / 'extensions' / 'codegraph' / 'versions' / '1.6.8').exists())

            # SHA-256 mismatch is rejected before extraction.
            blobs['/dl/v1.6.7/SHA256SUMS'] = f'{"0" * 64}  {asset_name}\n'.encode('utf-8')
            releases_state['items'] = [make_release('v1.6.7', len(pkg_167))]
            with self.assertRaises(ExtensionError) as cm_sha:
                await mgr.install(CODEGRAPH_EXTENSION_ID, version='1.6.7')
            self.assertEqual(cm_sha.exception.code, 'extension/checksum_mismatch')

            # Rollback from v1.6.7 -> v1.6.3 works cleanly.
            res_rb = await mgr.rollback(CODEGRAPH_EXTENSION_ID)
            self.assertTrue(res_rb['changed'])
            self.assertEqual(res_rb['extension']['version'], '1.6.3')
            self.assertEqual(res_rb['extension']['rollback_version'], '1.6.7')

            # Local archive offline import installs v1.6.6 and prunes oldest version (keeps only 1.6.6 + 1.6.3).
            local_zip = root / 'offline-codegraph.zip'
            local_zip.write_bytes(pkg_166_local)
            res_local = await mgr.install(CODEGRAPH_EXTENSION_ID, archive_path=str(local_zip))
            self.assertEqual(res_local['extension']['version'], '1.6.6')
            self.assertEqual(res_local['extension']['install_origin'], 'archive')
            self.assertEqual(res_local['extension']['rollback_version'], '1.6.3')
            kept_dirs = sorted(p.name for p in (data_dir / 'extensions' / 'codegraph' / 'versions').iterdir())
            self.assertEqual(kept_dirs, ['1.6.3', '1.6.6'])

            # Uninstall deletes ONLY <data_dir>/extensions/codegraph/ and never touches workspace/.codegraph/.
            res_un = await mgr.uninstall(CODEGRAPH_EXTENSION_ID)
            self.assertTrue(res_un['changed'])
            self.assertFalse(res_un['extension']['installed'])
            self.assertEqual(res_un['extension']['source'], 'none')
            self.assertFalse((data_dir / 'extensions' / 'codegraph').exists())
            self.assertTrue((ws_cg / 'keep.txt').is_file())

    async def test_github_api_rate_limit_falls_back_to_releases_latest_redirect(self):
        target = PlatformTarget('linux', 'x64')

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == 'api.github.com':
                return httpx.Response(403, json={'message': 'API rate limit exceeded'})
            if str(request.url) == 'https://github.com/colbymchenry/codegraph/releases/latest':
                return httpx.Response(
                    302,
                    headers={'Location': 'https://github.com/colbymchenry/codegraph/releases/tag/v1.6.7'},
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.AsyncClient(transport=transport, timeout=timeout)
        with tempfile.TemporaryDirectory() as tmp:
            mgr = ExtensionManager(
                SimpleNamespace(data_dir=Path(tmp) / 'data'),
                registry=ExtensionRegistry((_test_codegraph_spec(detect_system=lambda _t: None),)),
                platform_target=target,
                http_client_factory=factory,
            )
            chk = await mgr.check_update(CODEGRAPH_EXTENSION_ID)
            self.assertEqual(chk['latest_compatible_version'], '1.6.7')
            self.assertTrue(chk['asset_available'])
            self.assertEqual(chk['asset_name'], 'codegraph-linux-x64.tar.gz')

    async def test_project_codegraph_prefers_managed_writer_and_hooks_pause_active_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / 'data'
            ws = base / 'workspace'
            ws.mkdir()
            for i in range(MIN_SOURCE_FILES):
                (ws / f'mod_{i:02d}.py').write_text(f'def f_{i}(): return {i}\n', encoding='utf-8')

            args = SimpleNamespace(data_dir=data_dir, home=data_dir / 'state')
            (data_dir / 'state').mkdir(parents=True)
            with Store(data_dir / 'state' / 'state.db') as store:
                sid = store.create_session(ws)
                cg = ProjectCodeGraph(store, args, post_run_delay=0.02)
                self.addAsyncCleanup(cg.close)

                # Managed writer takes precedence over system PATH (_writer is never even called).
                managed_cmd = (sys.executable, str(base / 'managed_cg.py'))
                (base / 'managed_cg.py').write_text(
                    _fake_codegraph_script('1.6.7', schema_version=16, files_count=MIN_SOURCE_FILES),
                    encoding='utf-8',
                )
                with (
                    patch('nova.project.codegraph.resolve_managed_command', return_value=managed_cmd),
                    patch('nova.project.codegraph._writer', side_effect=AssertionError('should not fall back to PATH')),
                ):
                    cg.configure(sid, True)
                    await cg.jobs[ws]
                    await asyncio.sleep(0)
                    st = cg.status(sid)
                    self.assertEqual(st['state'], 'ready')
                    self.assertEqual(st['writer_source'], 'managed')

                # stop_active_jobs cancels running writer job without closing ProjectCodeGraph.
                started = asyncio.Event()
                gate = asyncio.Event()

                async def slow_cmd(*_a, **_kw):
                    started.set()
                    await gate.wait()
                    return '1.6.7'

                with (
                    patch('nova.project.codegraph.resolve_managed_command', return_value=managed_cmd),
                    patch('nova.project.codegraph._command', side_effect=slow_cmd),
                ):
                    cg.enter(sid, force=True)
                    await asyncio.wait_for(started.wait(), timeout=2.0)
                    self.assertIn(ws, cg.jobs)
                    await cg.stop_active_jobs()
                    self.assertEqual(cg.jobs, {})
                    self.assertFalse(cg.closed)

                # on_writer_changed clears stale writer_missing failure state.
                cg.states[ws] = {'state': 'failed', 'error': 'writer_missing'}
                cg.on_writer_changed()
                self.assertNotIn(ws, cg.states)

    async def test_bridge_extensions_plugin_ops_events_and_nonblocking_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'data'
            cfg_dir = data_dir / 'config'
            cfg_dir.mkdir(parents=True)
            (cfg_dir / 'channels.toml').write_text(
                '[channels.axonhub]\nbase_url = "https://example.invalid/v1"\napi_key = "sk-test"\n',
                encoding='utf-8',
            )
            (cfg_dir / 'models.toml').write_text(
                '[defaults]\ncontext_window = 128000\n\n[models.m1]\nchannel = "axonhub"\nmodel_id = "m1"\nprotocol = "oai_chat"\n',
                encoding='utf-8',
            )
            (cfg_dir / 'settings.toml').write_text('session_models = ["m1"]\n\n[selection]\nmain = "m1"\n', encoding='utf-8')
            args = SimpleNamespace(data_dir=data_dir, home=data_dir / 'state', config_dir=cfg_dir)
            (data_dir / 'state').mkdir(parents=True)

            with Store(data_dir / 'state' / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    # Inject test registry on bridge.extensions so we exercise real Bridge v2 pipeline offline.
                    spec = _test_codegraph_spec(detect_system=lambda _t: None)
                    bridge.extensions = ExtensionManager(
                        args,
                        registry=ExtensionRegistry((spec,)),
                        platform_target=PlatformTarget('win32', 'x64'),
                    )

                    seen_events: list[tuple[str, dict]] = []
                    bridge.event_bus.subscribe(lambda ev: seen_events.append((ev.topic, ev.payload)))

                    listed = await bridge.bridge_runtime.call('extensions.list', {})
                    self.assertEqual(len(listed['extensions']), 1)
                    self.assertEqual(listed['extensions'][0]['id'], 'codegraph')
                    self.assertEqual(listed['extensions'][0]['source'], 'none')

                    # Local archive import through Bridge v2 emits 'extensions' event and validates schema.
                    archive = root / 'cg-local.zip'
                    archive.write_bytes(
                        _build_zip_bytes(
                            {'fake_codegraph.py': _fake_codegraph_script('1.6.7', schema_version=16).encode('utf-8')},
                            top_dir='codegraph-win32-x64',
                        )
                    )
                    installed = await bridge.bridge_runtime.call(
                        'extensions.install',
                        {'id': 'codegraph', 'archive_path': str(archive)},
                    )
                    self.assertTrue(installed['changed'])
                    self.assertEqual(installed['extension']['version'], '1.6.7')
                    self.assertTrue(any(t == 'extensions' and p.get('extension_id') == 'codegraph' for t, p in seen_events))

                    # Unknown extension returns structured NovaError('extension/not_found').
                    with self.assertRaises(NovaError) as cm:
                        await bridge.bridge_runtime.call('extensions.status', {'id': 'unknown-ext'})
                    self.assertEqual(cm.exception.code, 'extension/not_found')

                    # Uninstall succeeds cleanly via Bridge v2.
                    uninstalled = await bridge.bridge_runtime.call('extensions.uninstall', {'id': 'codegraph'})
                    self.assertTrue(uninstalled['changed'])
                    self.assertEqual(uninstalled['extension']['source'], 'none')
                finally:
                    await bridge.close()


if __name__ == '__main__':
    unittest.main()
