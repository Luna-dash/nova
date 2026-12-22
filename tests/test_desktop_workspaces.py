"""Workspace selection must match the paths actually persisted on creation."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from nova.desktop import DesktopBridge
from nova.store.sqlite import Store


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.args = SimpleNamespace(home=self.root / 'state', temp_dir=self.root / 'scratch-root')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.bridge = DesktopBridge(self.store, self.args, demo=True)
        self.addAsyncCleanup(self.bridge.close)

    async def request(self, op, **kwargs):
        return await self.bridge.handle(dict(op=op, **kwargs))

    async def test_selection_only_validates_and_allocates_nothing(self):
        self.assertEqual(await self.request('workspace_options'),
                         {'scratch_root': str(self.args.temp_dir / 'tasks')})
        for value, expected in [('', ''), (str(self.root), str(self.root))]:
            self.assertEqual(await self.request('validate_workspace', workspace=value),
                             {'workspace': expected})
        file = self.root / 'file.txt'
        file.write_text('file', encoding='utf-8')
        for value in ('relative-folder', str(self.root / 'missing'), str(file)):
            with self.assertRaises(ValueError):
                await self.request('validate_workspace', workspace=value)
            with self.assertRaises(ValueError):
                await self.request('create', workspace=value)
        self.assertEqual((await self.request('list'))['sessions'], [])
        self.assertFalse(self.args.temp_dir.exists())

    async def test_scratch_is_unique_persisted_and_survives_reopen(self):
        first = (await self.request('create', workspace=''))['session']
        second = (await self.request('create', workspace=''))['session']
        self.assertNotEqual(first['workspace'], second['workspace'])
        for info in (first, second):
            workspace = Path(info['workspace'])
            self.assertEqual(workspace.parent, self.args.temp_dir / 'tasks')
            self.assertTrue(workspace.is_dir())
            self.assertEqual(info['workspace_kind'], 'scratch')
        marker = Path(first['workspace']) / 'kept.txt'
        marker.write_text('keep', encoding='utf-8')
        await self.bridge.close()
        self.store.close()
        with Store(self.root / 'state.db') as reopened:
            bridge = DesktopBridge(reopened, self.args, demo=True)
            snapshot = await bridge.handle(dict(op='snapshot', session=first['id']))
            self.assertEqual(snapshot['session']['workspace'], first['workspace'])
            self.assertEqual(marker.read_text(encoding='utf-8'), 'keep')
            await bridge.close()

    async def test_explicit_folder_is_persisted_with_separate_task_assets(self):
        workspace = self.root / '自选 文件夹'
        workspace.mkdir()
        info = (await self.request('create', workspace=str(workspace)))['session']
        self.assertEqual(info['workspace'], str(workspace))
        self.assertEqual(info['workspace_kind'], 'directory')
        self.assertNotEqual(info['files_dir'], info['workspace'])
        self.assertTrue(Path(info['files_dir']).is_dir())
