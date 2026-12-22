import asyncio
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from symlink_fixture import create_symlink

from nova.core.types import ToolContext
from nova.directories import configure
from nova.prompt import assemble
from nova.store.sqlite import Store
from nova.tools.execution import execution_tools
from nova.tools.files import file_tools
from nova.tools.workspace import Workspace, ReadError, workspace_tools
from nova.workspaces import open_session


class TaskAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.data = self.root / 'data'
        self.temp = self.root / 'task-files'
        self.inputs = self.root / 'inputs'
        self.inputs.mkdir()
        (self.inputs / 'report.txt').write_text('input data', encoding='utf-8')
        (self.inputs / 'sibling.txt').write_text('not authorized', encoding='utf-8')
        self.store = Store(self.data / 'state' / 'state.db')
        self.addCleanup(self.store.close)

    def args(self, **kw):
        return SimpleNamespace(**dict(dict(home=self.data / 'state', temp_dir=self.temp,
            workspace=None, scratch=False, session=None, read_path=[], write_path=[], deny_path=[]), **kw))

    def context(self, sid):
        info = self.store.session_info(sid)
        return ToolContext(Path(info['workspace']), asyncio.Event(), 'run', 'call',
            files_dir=Path(info['files_dir']), runtime_dir=Path(info['runtime_dir']),
            access_paths=tuple(self.store.access_paths(sid)))

    def tool(self, name, args, ctx, denied=()):
        tools = workspace_tools(denied_paths=denied) + file_tools(denied_paths=denied) + execution_tools(denied_paths=denied)
        return asyncio.run(next(t for t in tools if t.name == name).execute(args, ctx))

    def test_default_task_real_tools_and_external_input(self):
        sid = open_session(self.store, self.args(read_path=[self.inputs / 'report.txt']))
        ctx = self.context(sid)
        self.assertTrue(ctx.workspace.is_relative_to(self.temp / 'tasks'))
        self.assertNotEqual(ctx.workspace, Path.cwd())
        self.assertTrue(self.tool('file_read', {'path': str(self.inputs / 'report.txt')}, ctx).success)
        self.assertFalse(self.tool('file_read', {'path': str(self.inputs / 'sibling.txt')}, ctx).success)
        self.assertFalse(self.tool('file_write', {'path': str(self.inputs / 'report.txt'),
                                                'content': 'changed'}, ctx).success)
        self.assertFalse(self.tool('code_run', {'script': 'print(1)', 'cwd': str(self.inputs)}, ctx).success)
        result = self.tool('code_run', {'script': "from pathlib import Path\nPath('results/out.txt').write_text('ok')"}, ctx)
        self.assertTrue(result.success, result.content)
        self.assertEqual((ctx.workspace / 'results/out.txt').read_text(), 'ok')
        self.assertEqual((self.inputs / 'report.txt').read_text(), 'input data')

    def test_write_grant_directory_create_and_deny_priority(self):
        sid = open_session(self.store, self.args(write_path=[self.inputs]))
        ctx = self.context(sid)
        path = self.inputs / 'new.txt'
        self.assertTrue(self.tool('file_write', {'path': str(path), 'content': 'new'}, ctx).success)
        self.assertTrue(self.tool('code_run', {'script': 'print(123)', 'cwd': str(self.inputs)}, ctx).success)
        self.assertFalse(self.tool('file_read', {'path': str(path)}, ctx, [self.inputs]).success)
        self.assertFalse(self.tool('file_write', {'path': str(path), 'content': 'no'}, ctx, [path]).success)
        self.assertEqual(path.read_text(), 'new')

    def test_single_file_write_cannot_authorize_sibling(self):
        target = self.inputs / 'report.txt'
        sid = open_session(self.store, self.args(write_path=[target]))
        ws = Workspace(self.context(sid), (), threading.Event())
        self.assertEqual(ws.target(str(target), write=True), target)
        with self.assertRaises(ReadError):
            ws.target(str(self.inputs / 'sibling.txt'), write=True)
        with self.assertRaises(ReadError):
            ws.target(str(self.inputs), write=True)

    def test_resume_persists_paths_upgrades_and_isolates_grants(self):
        path = self.inputs / 'report.txt'
        sid = open_session(self.store, self.args(read_path=[path]))
        old = self.store.session_info(sid)
        with Store(self.store.path) as reopened:
            open_session(reopened, self.args(session=sid, temp_dir=self.root / 'other-temp'))
            self.assertEqual(reopened.session_info(sid), old)
            self.assertEqual(reopened.access_paths(sid), [{'path': str(path), 'mode': 'read'}])
        open_session(self.store, self.args(session=sid, write_path=[path]))
        open_session(self.store, self.args(session=sid, read_path=[path]))
        self.assertEqual(self.store.access_paths(sid)[0]['mode'], 'write')
        other = open_session(self.store, self.args())
        self.assertEqual(self.store.access_paths(other), [])
        self.assertFalse(self.tool('file_read', {'path': str(path)}, self.context(other)).success)

    def test_invalid_grants_rejected_before_session_creation(self):
        private = self.inputs / '.env'
        private.write_text('not a credential; test fixture')
        for path in [self.inputs / 'missing.txt', self.store.path.parent]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                open_session(self.store, self.args(read_path=[path]))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 0)
        session = open_session(self.store, self.args(read_path=[private]))
        self.assertTrue(self.tool('file_read', {'path': str(private)}, self.context(session)).success)

    def test_link_replacement_rejected_on_resume(self):
        target = self.inputs / 'report.txt'
        sid = open_session(self.store, self.args(read_path=[target]))
        target.unlink()
        create_symlink(target, self.inputs / 'sibling.txt')
        with self.assertRaises(ValueError):
            open_session(self.store, self.args(session=sid))

    def test_prompt_exposes_grants_as_data(self):
        grants = [{'path': str(self.inputs), 'mode': 'read'}]
        prefix = assemble('task', 'test', access_paths=grants)
        messages = json.loads(prefix.messages_json)
        self.assertEqual(messages[1]['content']['access_paths'], grants)
        self.assertNotIn('code_run', messages[0]['content']['text'])

    def test_temp_root_independent_from_state_and_environment_override(self):
        with patch.dict(os.environ, {'NOVA_TEMP_DIR': str(self.temp)}):
            args = SimpleNamespace(home=None, data_dir=self.data, temp_dir=None)
            configure(args)
            self.assertEqual(args.temp_dir, self.temp)
            self.assertEqual(args.home, self.data / 'state')
            explicit = self.root / 'explicit-temp'
            args = SimpleNamespace(home=None, data_dir=self.data, temp_dir=explicit)
            configure(args)
            self.assertEqual(args.temp_dir, explicit)

    def test_image_import_uses_session_grants_and_auxiliary_files(self):
        from PIL import Image
        from nova.attachments import AttachmentError, AttachmentService
        image = self.inputs / 'pixel.png'
        Image.new('RGB', (2, 3)).save(image)
        sid = open_session(self.store, self.args())
        service = AttachmentService(self.store, self.root / 'attachments')
        with self.assertRaises(AttachmentError):
            service.import_image(sid, str(image), workspace=self.store.workspace(sid))
        open_session(self.store, self.args(session=sid, read_path=[image]))
        result = service.import_image(sid, str(image), workspace=self.store.workspace(sid))
        self.assertTrue(result['id'])
        denied = AttachmentService(self.store, self.root / 'attachments', denied_paths=[image])
        with self.assertRaises(AttachmentError):
            denied.import_image(sid, str(image), workspace=self.store.workspace(sid))

    def test_legacy_directory_session_still_uses_original_project(self):
        sid = self.store.create_session(self.inputs)
        open_session(self.store, self.args(session=sid))
        self.assertEqual(self.store.workspace(sid), str(self.inputs))
        self.assertEqual(self.store.session_info(sid)['workspace_kind'], 'directory')


if __name__ == '__main__':
    unittest.main()
