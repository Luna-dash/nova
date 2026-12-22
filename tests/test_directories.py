import asyncio
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.directories import configure, bind_directories, prompt_paths, default_data_directory
from nova.store.sqlite import Store
from nova.workspaces import open_session
from nova.core.types import ToolContext
from nova.tools.workspace import Workspace, ReadError
from nova.tools.files import file_tools
from nova.tools.execution import execution_tools


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.args = SimpleNamespace(home=None, data_dir=self.root / 'data',
                                    workspace=None, scratch=False, session=None)
        configure(self.args)
        self.store = Store(self.args.home / 'state.db')
        self.addCleanup(self.store.close)
        self.project = self.root / 'source'
        self.project.mkdir()

    def session(self, scratch=False):
        args = SimpleNamespace(**vars(self.args))
        args.scratch = scratch
        args.workspace = None if scratch else self.project
        sid = open_session(self.store, args)
        return self.store.session_info(sid)

    def context(self, info):
        return ToolContext(Path(info['workspace']), asyncio.Event(),
                           files_dir=Path(info['files_dir']), runtime_dir=Path(info['runtime_dir']))

    def test_project_and_task_layout_and_restore(self):
        project = self.session()
        task = self.session(True)
        self.assertEqual(Path(project['workspace']), self.project)
        self.assertEqual(Path(project['files_dir']), self.args.temp_dir / 'tasks' / project['id'])
        self.assertEqual(Path(task['workspace']).parent, self.args.temp_dir / 'tasks')
        self.assertEqual(task['workspace'], task['files_dir'])
        for info in (project, task):
            for name in ('working-files', 'results'):
                self.assertTrue((Path(info['files_dir']) / name).is_dir())
            args = SimpleNamespace(**vars(self.args))
            args.session = info['id']
            args.temp_dir = self.root / 'different'
            open_session(self.store, args)
            self.assertEqual(self.store.session_info(info['id']), info)
            self.assertFalse(args.temp_dir.exists())
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertEqual(str(Path(project['files_dir']) / 'results'), prompt_paths(project)['results'])

    def test_deliverable_rule_follows_workspace_kind(self):
        from nova.prompt import assemble
        project, task = self.session(), self.session(True)
        self.assertEqual((project['workspace_kind'], task['workspace_kind']), ('directory', 'scratch'))

        def text(info):
            return assemble(info['workspace'], 'Windows', task_directories=prompt_paths(info),
                            workspace_kind=info['workspace_kind']).prepend([])[0]['content']['text']
        chosen, scratch = text(project), text(task)
        self.assertIn('一律照写在 workspace', chosen)
        self.assertIn('未指定位置的交付产物才放 results', chosen)
        self.assertNotIn('用户点名', scratch)
        self.assertIn('交付产物放 results', scratch)
        for info in (project, task):
            sys_content = assemble(info['workspace'], 'Windows', task_directories=prompt_paths(info),
                                   workspace_kind=info['workspace_kind']).prepend([])[0]['content']
            self.assertIn('working-files/<主题>.md', sys_content['text'])
            self.assertNotIn('working-files/<主题>.md', sys_content['blocks'][0])
            self.assertIn('working-files/<主题>.md', sys_content['blocks'][1])
        without = assemble(project['workspace'], 'Windows').prepend([])[0]['content']['text']
        self.assertNotIn('working-files/<主题>.md', without)

    def test_file_tools_and_session_isolation(self):
        one, two = self.session(), self.session()
        ctx = self.context(one)
        target = Path(one['files_dir']) / 'results' / 'report.txt'
        tool = next(t for t in file_tools(denied_paths=(self.args.home,)) if t.name == 'file_write')
        asyncio.run(tool.execute({'path': str(target), 'content': 'report'}, ctx))
        self.assertEqual(target.read_text(), 'report')
        ws = Workspace(ctx, (self.args.home,), threading.Event())
        self.assertEqual(ws.reading({'path': str(target)})['content'], '1: report')
        for path in (Path(two['files_dir']) / 'results', self.args.home / 'state.db',
                     Path(one['files_dir']) / '..' / two['id']):
            with self.assertRaises(ReadError):
                ws.target(str(path))

    def test_missing_bound_directory_not_recreated(self):
        info = self.session()
        target = Path(info['files_dir']) / 'results'
        target.rmdir()
        with self.assertRaisesRegex(ValueError, 'missing'):
            bind_directories(self.store, info['id'], self.args)
        self.assertFalse(target.exists())

    def test_legacy_session_gets_stable_files_without_moving_source(self):
        sid = self.store.create_session(self.project)
        bind_directories(self.store, sid, self.args)
        first = self.store.session_info(sid)
        bind_directories(self.store, sid, self.args)
        self.assertEqual(first, self.store.session_info(sid))
        self.assertEqual(Path(first['workspace']), self.project)

    def test_runtime_script_location_and_cleanup(self):
        info = self.session()
        ctx = self.context(info)
        marker = Path(info['files_dir']) / 'results' / 'script-location.txt'
        script = f'from pathlib import Path\nPath({str(marker)!r}).write_text(__file__)'
        tool = execution_tools()[0]
        asyncio.run(tool.execute({'script': script, 'type': 'python'}, ctx))
        script_path = Path(marker.read_text())
        self.assertTrue(script_path.is_relative_to(ctx.runtime_dir))
        self.assertFalse(script_path.exists())
        self.assertEqual(list(ctx.runtime_dir.iterdir()), [])

    def test_default_stable_and_legacy_detection(self):
        checkout = self.root / 'checkout'
        with patch('nova.directories.Path.home', return_value=self.root / 'user'), \
             patch('nova.directories.__file__', str(checkout / 'src' / 'nova' / 'directories.py')):
            args = SimpleNamespace(home=None, data_dir=None)
            configure(args)
            self.assertEqual(args.home, checkout / 'data' / 'state')
            self.assertEqual(args.data_dir, checkout / 'data')
            self.assertEqual(args.temp_dir, Path(os.environ.get('NOVA_TEMP_DIR') or checkout / 'data'))
            self.assertEqual(args.config_dir, checkout / 'data' / 'config')
            self.assertFalse((self.root / 'user' / '.nova').exists())
            explicit = SimpleNamespace(home=None, data_dir=self.root / 'explicit')
            configure(explicit)
            self.assertEqual(explicit.home, self.root / 'explicit' / 'state')
            old = self.root / 'user' / '.nova'
            old.mkdir(parents=True)
            (old / 'state.db').touch()
            with self.assertRaisesRegex(ValueError, 'Legacy state'):
                configure(SimpleNamespace(home=None, data_dir=None))
        args = SimpleNamespace(home=self.root / 'old-state', data_dir=None)
        configure(args)
        self.assertEqual(args.home, self.root / 'old-state')
        self.assertEqual(args.temp_dir, self.root / 'old-state-data' / 'temp')

    def test_config_libraries_use_new_root_and_legacy_home(self):
        from nova.model.admin import catalog_for
        from nova.personas import library_for
        library = library_for(self.store, self.args)
        library.set_default('general')
        self.assertTrue((self.args.config_dir / 'personas' / 'default.toml').is_file())
        self.assertEqual(catalog_for(self.args).path.parent, self.args.data_dir / 'cache' / 'models')
        legacy = SimpleNamespace(home=self.root / 'legacy', data_dir=None)
        configure(legacy)
        self.assertEqual(legacy.config_dir, self.root / 'legacy-data' / 'config')
        self.assertEqual(library_for(self.store, legacy).root, legacy.config_dir / 'personas')

    def test_workspace_home_overlap_rejected(self):
        for path in (self.args.home, self.args.home / "nested", self.args.config_dir):
            path.mkdir(exist_ok=True)
            args = SimpleNamespace(**vars(self.args))
            args.workspace = path
            with self.assertRaisesRegex(ValueError, 'overlap'):
                open_session(self.store, args)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 0)

    @unittest.skipUnless(os.name == 'nt', 'Windows junction probe')
    def test_replaced_root_rejected_on_restore_and_tool_access(self):
        info = self.session()
        files = Path(info['files_dir'])
        moved = files.with_name(files.name + '-saved')
        files.rename(moved)
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(files), str(moved)],
                                capture_output=True)
        self.assertEqual(result.returncode, 0)
        try:
            with self.assertRaisesRegex(ValueError, 'link'):
                bind_directories(self.store, info['id'], self.args)
            with self.assertRaises(ReadError):
                Workspace(self.context(info), (), threading.Event())
        finally:
            files.rmdir()
            moved.rename(files)


class DefaultDataDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / 'checkout'
        self.root.mkdir()
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_clean_checkout_defaults_to_own_data(self):
        self.assertEqual(default_data_directory(self.root), self.root / 'data')

    def test_relative_marker_is_root_relative_not_cwd(self):
        (self.root / '.nova-data-dir').write_text('../data', encoding='utf8')
        self.assertEqual(default_data_directory(self.root).resolve(), self.root.parent / 'data')

    def test_environment_overrides_marker(self):
        (self.root / '.nova-data-dir').write_text('../data', encoding='utf8')
        os.environ['NOVA_DATA_DIR'] = str(self.root / 'custom')
        self.assertEqual(default_data_directory(self.root), self.root / 'custom')

    def test_empty_marker_fails_instead_of_opening_new_data(self):
        (self.root / '.nova-data-dir').write_text('  ', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'Empty data directory'):
            default_data_directory(self.root)

    def test_explicit_data_bypasses_defaults(self):
        args = SimpleNamespace(home=None, data_dir=self.root / 'explicit')
        with patch('nova.directories.default_data_directory', side_effect=AssertionError):
            configure(args)
        self.assertEqual(args.data_dir, self.root / 'explicit')
