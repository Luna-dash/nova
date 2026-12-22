import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nova.project.codegraph import MIN_SOURCE_FILES, ProjectCodeGraph, _fingerprint, probe_workspace
from nova.store.sqlite import Store


class ProjectCodeGraphTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / 'workspace'
        self.root.mkdir()
        self.db = self.root / '.codegraph' / 'codegraph.db'
        self.store = Store(base / 'state.db')
        self.addCleanup(self.store.close)
        self.session, self.peer, self.unbound = (self.store.create_session(self.root) for _ in range(3))
        self.scratch = self.store.create_session(self.root, workspace_kind='scratch')
        self.project = self.store.create_project(self.root, 'Ship parser', ['Parses Unicode'],
                                                 source='user', reason='Requested')['id']
        for session in (self.session, self.peer):
            self.store.bind_project(session, self.project)
        self.graph = ProjectCodeGraph(self.store, SimpleNamespace(), post_run_delay=0.02)
        self.addAsyncCleanup(self.graph.close)

    def _seed_source_files(self, count=MIN_SOURCE_FILES, *, ext='.py'):
        for i in range(count):
            (self.root / f'mod_{i:03d}{ext}').write_text(f'def f_{i}(): pass\n', encoding='utf8')

    async def wait(self):
        await self.graph.jobs[self.root]
        await asyncio.sleep(0)
        self.assertNotIn(self.root, self.graph.jobs)

    async def wait_settled(self):
        for _ in range(200):
            if self.root in self.graph.jobs:
                await self.wait()
            elif self.root in self.graph._sync_timers:
                await asyncio.sleep(0.01)
            else:
                return
        self.fail('CodeGraph background sync did not settle in time')

    async def test_project_opt_in_build_sync_and_disable(self):
        commands = []

        async def writer(command, root, *args):
            self.assertEqual(root, self.root)
            if args == ('--version',):
                return '1.6.3'
            commands.append(args[0])
            self.assertFalse(self.graph.ready(self.session))
            if args[0] == 'init':
                self.db.parent.mkdir()
            with closing(sqlite3.connect(self.db)) as db, db:
                db.executescript('''CREATE TABLE IF NOT EXISTS schema_versions(version);
                    DELETE FROM schema_versions; INSERT INTO schema_versions VALUES(16);
                    CREATE TABLE IF NOT EXISTS files(path); DELETE FROM files;''')
                db.executemany('INSERT INTO files VALUES (?)', [(p.name,) for p in root.glob('*.py')])
            return ''

        self._seed_source_files(MIN_SOURCE_FILES)
        self.graph.enter(self.session)
        s_off = self.graph.status(self.session)
        self.assertFalse(s_off['enabled'])
        self.assertEqual(s_off['state'], 'off')
        self.assertEqual(s_off['eligibility']['tier'], 'recommended')
        self.assertTrue(s_off['eligibility']['allowed'])
        # Workspace-scoped CodeGraph works for unbound directory sessions, while scratch stays excluded.
        u_off = self.graph.status(self.unbound)
        self.assertFalse(u_off['enabled'])
        self.assertEqual(u_off['state'], 'off')
        self.assertIsNone(self.graph.status(self.scratch))
        self.assertEqual(self.graph.jobs, {})
        with (patch('nova.project.codegraph._writer', return_value=('codegraph',)),
              patch('nova.project.codegraph._command', new=AsyncMock(side_effect=writer))):
            self.graph.configure(self.session, True)
            self.graph.enter(self.peer)  # Same workspace shares the in-flight write.
            await self.wait()
            self.assertTrue(self.graph.ready(self.peer))
            self.assertTrue(self.graph.ready(self.unbound))
            self.assertFalse(self.graph.ready(self.scratch))
            self.assertEqual(self.graph.status(self.peer)['files'], MIN_SOURCE_FILES)
            with closing(Store(self.store.path)) as reopened:
                self.assertTrue(reopened.codegraph_enabled(self.project))
                self.assertTrue(reopened.workspace_codegraph_enabled(self.root))

            self.graph.next_check.clear()
            self.graph.enter(self.peer)
            await self.wait()
            self.assertEqual(commands, ['init'])
            (self.root / 'other.py').write_text('def other(): pass\n', encoding='utf8')
            self.graph.next_check.clear()
            self.graph.enter(self.peer)
            await self.wait()
            self.assertEqual(commands, ['init', 'sync'])
            self.assertEqual(self.graph.status(self.session)['files'], MIN_SOURCE_FILES + 1)
            self.graph.configure(self.peer, False)
            self.assertFalse(self.graph.ready(self.session))
            self.assertTrue(self.db.is_file())

    async def test_missing_writer_disables_navigation_without_index(self):
        self._seed_source_files(MIN_SOURCE_FILES)
        with patch('nova.project.codegraph._writer', side_effect=ValueError('writer_missing')):
            self.graph.configure(self.session, True)
            await self.wait()
        status = self.graph.status(self.session)
        self.assertTrue(status['enabled'])
        self.assertEqual(status['state'], 'failed')
        self.assertEqual(status['error'], 'writer_missing')
        self.assertFalse(self.graph.ready(self.peer))
        self.assertFalse(self.db.exists())

    async def test_eligibility_blocks_non_code_and_small_repos_and_ignores_vendor_dirs(self):
        # Docs + vendored code in node_modules/.venv must not count as project source files.
        (self.root / 'README.md').write_text('# Notes\n', encoding='utf8')
        for ignored in ('node_modules', '.venv', 'dist', '__pycache__'):
            sub = self.root / ignored
            sub.mkdir()
            for i in range(60):
                (sub / f'vendor_{i}.py').write_text('x = 1\n', encoding='utf8')

        probe = probe_workspace(self.root)
        self.assertEqual(probe['tier'], 'non_code')
        self.assertEqual(probe['source_files'], 0)
        self.assertFalse(probe['allowed'])
        with self.assertRaisesRegex(ValueError, 'workspace_too_small'):
            self.graph.configure(self.session, True)

        # Fingerprint must also ignore node_modules edits.
        fp_before = _fingerprint(self.root)
        (self.root / 'node_modules' / 'vendor_0.py').write_text('x = 2\n', encoding='utf8')
        self.assertEqual(_fingerprint(self.root), fp_before)

        # Small repo (< 50 source files) is strictly blocked.
        self._seed_source_files(12)
        probe_small = probe_workspace(self.root)
        self.assertEqual(probe_small['tier'], 'small')
        self.assertEqual(probe_small['source_files'], 12)
        self.assertEqual(probe_small['languages'], ['py'])
        self.assertFalse(probe_small['allowed'])
        with self.assertRaisesRegex(ValueError, 'workspace_too_small'):
            self.graph.configure(self.session, True)

        # Large tier detection caps accurately.
        probe_large = probe_workspace(self.root, min_source_files=5, large_source_files=10)
        self.assertEqual(probe_large['tier'], 'large')
        self.assertEqual(probe_large['source_files'], 10)
        self.assertTrue(probe_large['source_files_capped'])
        self.assertTrue(probe_large['allowed'])

        # Pre-existing index on a small workspace remains manageable so existing users are not locked out.
        self.db.parent.mkdir()
        self.db.write_bytes(b'placeholder')
        with patch('nova.project.codegraph._writer', side_effect=ValueError('writer_missing')):
            status = self.graph.configure(self.session, True)
            self.assertTrue(status['enabled'])
            self.assertTrue(status['has_index'])
            await self.wait()

    async def test_post_run_debounced_sync_skips_readonly_and_coalesces_edits(self):
        commands = []

        async def writer(command, root, *args):
            if args == ('--version',):
                return '1.6.3'
            commands.append(args[0])
            self.db.parent.mkdir(exist_ok=True)
            with closing(sqlite3.connect(self.db)) as db, db:
                db.executescript('''CREATE TABLE IF NOT EXISTS schema_versions(version);
                    DELETE FROM schema_versions; INSERT INTO schema_versions VALUES(16);
                    CREATE TABLE IF NOT EXISTS files(path); DELETE FROM files;''')
                db.executemany('INSERT INTO files VALUES (?)', [(p.name,) for p in root.glob('*.py')])
            return ''

        self._seed_source_files(MIN_SOURCE_FILES)
        # Disabled workspace: notify_run_finished is a no-op.
        self.graph.notify_run_finished(self.session)
        await asyncio.sleep(0.05)
        self.assertEqual(commands, [])

        with (patch('nova.project.codegraph._writer', return_value=('codegraph',)),
              patch('nova.project.codegraph._command', new=AsyncMock(side_effect=writer))):
            self.graph.configure(self.session, True)
            await self.wait()
            self.assertEqual(commands, ['init'])

            # Read-only run: fingerprint unchanged -> zero writer invocations even bypassing cooldown.
            self.graph.notify_run_finished(self.session)
            await self.wait_settled()
            self.assertEqual(commands, ['init'])

            # Rapid consecutive edits/run finishes coalesce into a single background sync.
            (self.root / 'added_a.py').write_text('def a(): pass\n', encoding='utf8')
            self.graph.notify_run_finished(self.session)
            (self.root / 'added_b.py').write_text('def b(): pass\n', encoding='utf8')
            self.graph.notify_run_finished(self.session)
            await self.wait_settled()
            self.assertEqual(commands, ['init', 'sync'])
            self.assertEqual(self.graph.status(self.session)['files'], MIN_SOURCE_FILES + 2)
