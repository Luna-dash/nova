import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from model_fixture import cli_config
from unittest.mock import patch

from nova.store.migrations import SCHEMA_VERSION
from nova.store.sqlite import Store
from nova.workspaces import open_session
from nova.core.types import ToolContext
from nova.runtime import make_controller
from nova.model.fake import FakeModel


class WorkspacesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'state'
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)

    def args(self, **kwargs):
        return SimpleNamespace(**dict(dict(home=self.home, session=None, workspace=None,
                                          scratch=False), **kwargs))

    def test_direct_default_and_file_rejection(self):
        session = open_session(self.store, self.args())
        self.assertTrue(Path(self.store.workspace(session)).is_relative_to(self.root / 'temp' / 'tasks'))
        self.assertEqual(self.store.session_info(session)['workspace_kind'], 'scratch')
        explicit = open_session(self.store, self.args(workspace=self.root))
        self.assertEqual(self.store.workspace(explicit), str(self.root))
        file = self.root / 'file'
        file.touch()
        with self.assertRaisesRegex(ValueError, 'directory'):
            open_session(self.store, self.args(workspace=file))

    def test_unique_persistent_and_resume_from_other_cwd(self):
        first = open_session(self.store, self.args(scratch=True))
        second = open_session(self.store, self.args(scratch=True))
        path = Path(self.store.workspace(first))
        self.assertNotEqual(path, Path(self.store.workspace(second)))
        self.assertFalse(path.is_relative_to(self.home))
        (path / 'result.txt').write_text('keep', encoding='utf-8')
        with patch('nova.workspaces.Path.cwd', return_value=self.root):
            self.assertEqual(open_session(self.store, self.args(session=first)), first)
        with Store(self.home / 'state.db') as reopened:
            self.assertEqual(open_session(reopened, self.args(session=first)), first)
            self.assertEqual(reopened.workspace(first), str(path))
        self.assertEqual((path / 'result.txt').read_text(), 'keep')

    def test_conflicts_and_missing_do_not_create_sessions(self):
        session = open_session(self.store, self.args(scratch=True))
        for args in [self.args(session=session, scratch=True),
                     self.args(session=session, workspace=self.root),
                     self.args(scratch=True, workspace=self.root)]:
            with self.assertRaises(ValueError):
                open_session(self.store, args)
        saved = Path(self.store.workspace(session))
        self.assertEqual(open_session(self.store, self.args(session=session, workspace=saved)), session)
        (saved / "working-files").rmdir()
        (saved / "results").rmdir()
        saved.rmdir()
        with self.assertRaisesRegex(ValueError, 'missing'):
            open_session(self.store, self.args(session=session))
        self.assertFalse(saved.exists())
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 1)

    def test_keep_is_metadata_only_and_validated(self):
        session = open_session(self.store, self.args(scratch=True))
        path = Path(self.store.workspace(session))
        (path / 'result').write_text('unchanged')
        for name in ['', '  ', 'bad\nname', 'x' * 121]:
            with self.assertRaises(ValueError):
                self.store.keep_workspace(session, name)
        info = self.store.keep_workspace(session, '长期分析')
        self.assertEqual(info['workspace_kind'], 'retained')
        self.assertEqual(info['workspace_name'], '长期分析')
        self.assertEqual(info['workspace'], str(path))
        self.assertEqual((path / 'result').read_text(), 'unchanged')
        project = self.root / 'project'
        project.mkdir()
        direct = open_session(self.store, self.args(workspace=project))
        with self.assertRaises(ValueError):
            self.store.keep_workspace(direct, 'direct')

    def test_failed_creation_removes_only_new_empty_directory(self):
        with patch.object(self.store, 'create_session', side_effect=RuntimeError('db failure')):
            with self.assertRaisesRegex(RuntimeError, 'db failure'):
                open_session(self.store, self.args(scratch=True))
        self.assertEqual(list((self.root / 'temp' / 'tasks').iterdir()), [])

    def test_legacy_database_migration_preserves_history(self):
        schema = Path(__file__).resolve().parent / 'fixtures/schema_v3.sql'
        frozen = schema.read_text(encoding='utf-8')
        for version in (1, 2, 3):
            with self.subTest(version=version):
                path = self.root / f'legacy-v{version}.db'
                text = frozen
                if version == 2:
                    text = text.replace(',\n  project_rules_path TEXT', '')
                elif version == 1:
                    text = text.replace(",\n  workspace_kind TEXT NOT NULL DEFAULT 'directory' CHECK(workspace_kind IN ('directory','scratch','retained')),\n  workspace_name TEXT", '')
                    text = text.replace(',\n  project_rules_path TEXT', '')
                text = text.replace('PRAGMA user_version = 3;', f'PRAGMA user_version = {version};')
                with closing(sqlite3.connect(path)) as db:
                    db.executescript(text)
                    columns = 4 if version == 1 else 6 if version == 2 else 7
                    values = ('old', str(self.root), 'date', 7, 'retained', 'keep', 'AGENTS.md')[:columns]
                    db.execute(f"INSERT INTO sessions VALUES ({','.join('?' * columns)})", values)
                    db.execute('INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)',
                               ('message', 'old', None, None, 1, 'user', '"keep me"', 0))
                    db.execute('INSERT INTO artifacts VALUES (?,?,?,?,?,?,?)',
                               ('image', 'old', None, f'image-v{version}.png', 'a' * 64, 3, 'image/png'))
                    db.commit()
                with Store(path) as migrated:
                    info = migrated.session_info('old')
                    self.assertEqual(info['last_seq'], 7)
                    self.assertEqual(info['workspace_kind'], 'directory' if version == 1 else 'retained')
                    self.assertEqual(info['workspace_name'], None if version == 1 else 'keep')
                    self.assertEqual(info['project_rules_path'], 'AGENTS.md' if version == 3 else None)
                    self.assertEqual(migrated.db.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                    self.assertEqual(migrated.db.execute('SELECT content_json FROM messages').fetchone()[0], '"keep me"')
                    self.assertEqual(migrated.attachment('old', 'image')['sha256'], 'a' * 64)
                with Store(path) as reopened:
                    self.assertEqual(reopened.workspace('old'), str(self.root))
                    self.assertEqual(reopened.session_info('old')['last_seq'], 7)

    def test_scratch_uses_same_tools_and_permission_defaults(self):
        session = open_session(self.store, self.args(scratch=True))
        path = Path(self.store.workspace(session))
        (path / 'note.txt').write_text('visible')
        args = self.args(deny_path=[], max_tokens=100, max_steps=8,
                         run_timeout=30, question_timeout=30)
        registry = make_controller(self.store, session, FakeModel([]), args).tools
        self.assertIsNone(registry.get('file_write'))
        self.assertIsNotNone(registry.get('code_run'))
        async def read():
            return await registry.get('file_read').execute(
                {'path': 'note.txt'}, ToolContext(path, asyncio.Event()))
        result = asyncio.run(read())
        self.assertTrue(result.success, result)
        self.assertEqual(result.content['content'], '1: visible')

    def test_scratch_write_and_execute_use_persisted_directory(self):
        session = open_session(self.store, self.args(scratch=True))
        path = Path(self.store.workspace(session))
        args = self.args(deny_path=[], max_tokens=100, max_steps=8,
                         run_timeout=30, question_timeout=30,
                         enable_file_writes=True, enable_code_run=True)
        tools = make_controller(self.store, session, FakeModel([]), args).tools

        async def exercise():
            context = ToolContext(path, asyncio.Event())
            write = await tools.get('file_write').execute(
                {'path': 'input.txt', 'content': 'scratch data'}, context)
            self.assertTrue(write.success, write.content)
            run = await tools.get('code_run').execute({'script':
                "from pathlib import Path; Path('output.txt').write_text(Path('input.txt').read_text().upper())"}, context)
            self.assertTrue(run.success, run.content)
        asyncio.run(exercise())
        self.assertEqual((path / 'output.txt').read_text(), 'SCRATCH DATA')
        self.assertFalse((self.home / 'output.txt').exists())

    def cli(self, *args, cwd=None, input=None):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'), PYTHONUTF8='1')
        return subprocess.run([sys.executable, '-m', 'nova', '--home', str(self.home), *args],
                              cwd=cwd or self.root, input=input, capture_output=True,
                              text=True, encoding='utf-8', env=env, timeout=20)

    def test_cli_demo_keep_inspect_and_conflicts(self):
        run = self.cli('demo', '--scratch')
        self.assertEqual(run.returncode, 0, run.stderr)
        data = json.loads(run.stdout)
        path = Path(data['workspace'])
        self.assertTrue(path.is_dir())
        keep = self.cli('keep-workspace', '--session', data['session'], '--name', '保留')
        self.assertEqual(keep.returncode, 0, keep.stderr)
        self.assertEqual(json.loads(keep.stdout)['workspace'], str(path))
        inspected = json.loads(self.cli('inspect').stdout)
        info = next(s for s in inspected['sessions'] if s['id'] == data['session'])
        self.assertEqual(info['workspace_kind'], 'retained')
        for command in [('demo', '--scratch', '--workspace', str(self.root)),
                        ('chat', '--scratch', '--session', data['session'], *cli_config(self.root))]:
            result = self.cli(*command)
            self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(len(json.loads(self.cli('inspect').stdout)['sessions']), 1)

    def test_cli_chat_resume_keeps_directory_without_model_request(self):
        first = self.cli('chat', '--scratch', *cli_config(self.root), input='/exit\n')
        self.assertEqual(first.returncode, 0, first.stderr)
        info = json.loads(self.cli('inspect').stdout)['sessions'][0]
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        resumed = self.cli('chat', '--session', info['id'], *cli_config(self.root),
                           cwd=elsewhere, input='/exit\n')
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn(info['workspace'], resumed.stdout)
        self.assertTrue(Path(info['workspace']).is_dir())
        self.assertEqual(len(json.loads(self.cli('inspect').stdout)['sessions']), 1)
