"""Contracts for capability guidance and durable review read boundaries."""
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from nova.capability_prompts import path_prompts
from nova.core.plugins import ControllerPlugins, PluginAssembly, PluginSpec
from nova.desktop_recovery import task_maintenance
from nova.prompt import EMPTY_PREFIX
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class CapabilityPromptTests(unittest.TestCase):
    def test_independent_path_capabilities(self):
        plugins = ControllerPlugins(PluginAssembly(Registry([]), (
            PluginSpec('paths', prompts=path_prompts()),)))
        for access in (False, True):
            for code in (False, True):
                with self.subTest(access=access, code=code):
                    names = (['request_read_access'] if access else []) + (['code_run'] if code else [])
                    prefix = plugins.prompt(EMPTY_PREFIX, [{'name': name} for name in names])
                    text = prefix.messages_json
                    self.assertEqual('paths.access' in text, access)
                    self.assertEqual('非 OS 沙箱' in text, code)
                    self.assertEqual('先用 request_read_access 申请最小范围' in text, access)
                    self.assertEqual(text.count('操作审批 allow 不扩展路径权限'), int(access or code))

    def test_boundary_only_for_actual_capabilities(self):
        plugins = ControllerPlugins(PluginAssembly(Registry([]), (
            PluginSpec('paths', prompts=path_prompts()),)))
        for name, boundary in (('web_fetch', False), ('web_execute_js', True), ('file_patch', True)):
            with self.subTest(name=name):
                text = plugins.prompt(EMPTY_PREFIX, [{'name': name}]).messages_json
                self.assertEqual('paths.boundary' in text, boundary)
                self.assertNotIn('先用 request_read_access 申请最小范围', text)

    def test_readonly_file_boundary_without_access_request(self):
        plugins = ControllerPlugins(PluginAssembly(Registry([]), (
            PluginSpec('paths', prompts=path_prompts()),)))
        for name in ('file_read', 'file_write'):
            text = plugins.prompt(EMPTY_PREFIX, [{'name': name}]).messages_json
            self.assertIn('access_paths', text)
            self.assertIn('paths.boundary', text)
            self.assertNotIn('paths.access', text)
            self.assertNotIn('非 OS 沙箱', text)

    def test_memory_guidance_single_owner_and_readonly(self):
        from nova.memory_features import memory_plugins
        from nova.memory import Memory
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'state.db')
            try:
                session = store.create_session(tmp)
                specs = memory_plugins(store, SimpleNamespace(enable_task_memory=False),
                    Memory(Path(tmp) / 'memory', index_path=Path(tmp) / 'memory_index.db'),
                    session)
                plugins = ControllerPlugins(PluginAssembly(Registry([]), specs))
                full = plugins.prompt(EMPTY_PREFIX, [
                    {'name': 'memory_search'}, {'name': 'memory_get'}, {'name': 'memory_write'}]).messages_json
                self.assertEqual(full.count('memory.read'), 1)
                self.assertEqual(full.count('memory.guidance'), 1)
                self.assertIn('memory_write', full)
                writer = next(t for t in specs[0].tools if t.name == 'memory_write')
                self.assertTrue(writer.requires_approval)
                self.assertNotIn('长期记忆采用GA的L0', full)
                readonly = plugins.prompt(EMPTY_PREFIX, [{'name': 'memory_get'}]).messages_json
                self.assertIn('memory.read', readonly)
                self.assertNotIn('memory.guidance', readonly)
                self.assertNotIn('memory_write', plugins.prompt(EMPTY_PREFIX, []).messages_json)
            finally:
                store.close()


class RecoveryReadBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.tmp.name)
        self.store.enqueue(self.session, 'test')
        self.run = self.store.claim(self.session)

    async def test_recovery_projection_is_read_only(self):
        self.store.set_hook_state(self.run, 'task.checkpoint', '1', {
            'checkpoint': {'goal': 'Keep read-only'},
            'needs_refresh': False,
        })
        before = self.store.db.total_changes
        writes = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                  sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_DROP_TABLE}
        self.store.db.set_authorizer(lambda action, *args:
            sqlite3.SQLITE_DENY if action in writes else sqlite3.SQLITE_OK)
        try:
            projection = task_maintenance(self.store, self.run)
        finally:
            self.store.db.set_authorizer(None)
        self.assertEqual(projection['checkpoint']['goal'], 'Keep read-only')
        self.assertEqual(self.store.db.total_changes, before)
