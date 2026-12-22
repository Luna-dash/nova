"""P2 Batch 3 tests: file_patch multi-edit/near-matches, file_write create_parents, settings whitelist, automation schema, codegraph semver, desktop runtime options."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from model_fixture import write_config
from nova.automation.tools import AutomationTools
from nova.core.types import ToolContext
from nova.desktop import DesktopBridge
from nova.model.profiles import ModelConfigError, load_model_config
from nova.model.settings import read_config, save_config
from nova.project.codegraph import _compatible_writer_version
from nova.store.sqlite import Store
from nova.tools.files import file_tools
from nova.tools.registry import Registry, argument_error


class Batch3ToolsAndSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_patch_multi_edit_atomic_and_near_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'demo.py'
            initial = 'def alpha():\n    return 1\n\ndef beta():\n    return 2\n'
            target.write_text(initial, encoding='utf-8')
            sha = hashlib.sha256(target.read_bytes()).hexdigest()

            tools = Registry(file_tools())
            patch_tool = tools.get('file_patch')
            ctx = ToolContext(root, asyncio.Event())

            # Atomic failure on second edit leaves file untouched and returns near_matches hint.
            bad_args = {
                'path': 'demo.py',
                'expected_hash': sha,
                'edits': [
                    {'old_content': 'return 1', 'new_content': 'return 10'},
                    {'old_content': 'def beta():\n    return 222', 'new_content': 'def beta():\n    return 20'},
                ],
            }
            self.assertIsNone(argument_error(patch_tool.schema, bad_args))
            failed = await patch_tool.execute(bad_args, ctx)
            self.assertFalse(failed.success)
            self.assertEqual(failed.effect, 'none')
            self.assertEqual(failed.content['edit_index'], 1)
            self.assertEqual(failed.content['matches'], 0)
            self.assertTrue(failed.content.get('near_matches'))
            self.assertEqual(failed.content['near_matches'][0]['start_line'], 4)
            self.assertEqual(target.read_text(encoding='utf-8'), initial)

            # Valid atomic multi-edit updates both blocks in one write.
            good_args = {
                'path': 'demo.py',
                'expected_hash': sha,
                'edits': [
                    {'old_content': 'return 1', 'new_content': 'return 10'},
                    {'old_content': 'return 2', 'new_content': 'return 20'},
                ],
            }
            self.assertIsNone(argument_error(patch_tool.schema, good_args))
            ok = await patch_tool.execute(good_args, ctx)
            self.assertTrue(ok.success)
            self.assertEqual(ok.effect, 'confirmed')
            self.assertEqual(target.read_text(encoding='utf-8'), 'def alpha():\n    return 10\n\ndef beta():\n    return 20\n')

    async def test_file_write_explicit_create_parents_and_preview_is_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools = Registry(file_tools())
            write_tool = tools.get('file_write')
            ctx = ToolContext(root, asyncio.Event())

            # Default create_parents=False still rejects missing parents.
            r1 = await write_tool.execute({'path': 'nested/sub/a.txt', 'content': 'hi'}, ctx)
            self.assertFalse(r1.success)
            self.assertEqual(r1.content['code'], 'parent_not_found')
            self.assertFalse((root / 'nested').exists())

            # Preview with create_parents=True does NOT create directories yet.
            args = {'path': 'nested/sub/a.txt', 'content': 'hi', 'create_parents': True}
            self.assertIsNone(argument_error(write_tool.schema, args))
            prev = write_tool.preview(args, ctx)
            self.assertTrue(prev['create_parents'])
            self.assertFalse((root / 'nested').exists())

            # Actual execution creates missing parent dirs and writes atomically.
            r2 = await write_tool.execute(args, ctx)
            self.assertTrue(r2.success)
            self.assertEqual((root / 'nested' / 'sub' / 'a.txt').read_text(encoding='utf-8'), 'hi')

            # Parent traversal still denied even with create_parents=True.
            r3 = await write_tool.execute({'path': '../escape/a.txt', 'content': 'no', 'create_parents': True}, ctx)
            self.assertFalse(r3.success)

    def test_settings_whitelist_context_optimizer_and_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = write_config(Path(tmp))
            rev = read_config(cfg_dir)['revision']
            saved = save_config(cfg_dir, {
                'revision': rev,
                'kind': 'settings',
                'values': {
                    'tool_result_view': 'compact',
                    'context_plugins': ['json', 'output'],
                    'max_steps': 40,
                    'run_timeout': 180,
                },
            })
            self.assertEqual(saved['settings']['tool_result_view'], 'compact')
            self.assertEqual(saved['settings']['context_plugins'], ['json', 'output'])
            self.assertEqual(saved['settings']['max_steps'], 40)
            loaded = load_model_config(cfg_dir)
            self.assertEqual(loaded.run['tool_result_view'], 'compact')
            self.assertEqual(loaded.run['context_plugins'], ['json', 'output'])
            self.assertEqual(loaded.run['max_steps'], 40)

            # Invalid context plugin or non-positive max_steps is rejected cleanly.
            with self.assertRaises(ModelConfigError):
                save_config(cfg_dir, {
                    'revision': saved['revision'],
                    'kind': 'settings',
                    'values': {'context_plugins': ['nonexistent_plugin']},
                })
            with self.assertRaises(ModelConfigError):
                save_config(cfg_dir, {
                    'revision': saved['revision'],
                    'kind': 'settings',
                    'values': {'max_steps': 0},
                })

    def test_automation_draft_schema_and_codegraph_semver(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Store(Path(tmp) / 'state.db') as store:
                tools = {t.name: t for t in AutomationTools(store).tools()}
                draft_schema = tools['automation_draft'].schema
                self.assertIsNone(argument_error(draft_schema, {
                    'spec': {'name': 'Daily check', 'prompt': 'Check status', 'kind': 'daily', 'mode': 'remind', 'time': '09:00', 'timezone': 'Asia/Shanghai'},
                }))
                # Disallows script kind in draft schema and missing required fields.
                self.assertIsNotNone(argument_error(draft_schema, {'spec': {'name': 'Bad', 'prompt': 'x', 'kind': 'script', 'mode': 'auto'}}))
                self.assertIsNotNone(argument_error(draft_schema, {'spec': {'name': 'Incomplete'}}))

        self.assertTrue(_compatible_writer_version('1.6.3'))
        self.assertTrue(_compatible_writer_version('v1.6.4'))
        self.assertTrue(_compatible_writer_version('codegraph 1.9.0'))
        self.assertFalse(_compatible_writer_version('1.5.9'))
        self.assertFalse(_compatible_writer_version('2.0.0'))
        self.assertFalse(_compatible_writer_version('unknown'))

    async def test_desktop_runtime_options_persist_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = write_config(root / 'cfg')
            args = SimpleNamespace(
                home=root / 'home', config_dir=cfg_dir, data_dir=root / 'data',
                deny_path=[], enable_file_writes=True, enable_code_run=True,
                enable_web=False, enable_gui=False,
            )
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    initial = await bridge.handle({'op': 'runtime_options'})
                    self.assertEqual(initial, {
                        'enable_file_writes': True, 'enable_code_run': True,
                        'enable_web': False, 'enable_gui': False,
                        'subagent_host_execute': True,
                        'auto_project_rules': True,
                        'enable_automation': False, 'enable_workbench': False,
                        'enable_projects': False,
                        'enable_skills': False,
                        'enable_codegraph_plugin': False,
                        'default_approval_mode': 'trusted',
                        'default_subagent_mode': 'auto',
                        'default_subagent_model': None,
                        'file_scope': 'workspace',
                        'trusted_paths': [],
                    })
                    saved = await bridge.handle({'op': 'save_runtime_options', 'options': {'enable_gui': True, 'enable_web': True}})
                    self.assertTrue(saved['enable_gui'])
                    self.assertTrue(saved['enable_web'])
                    self.assertTrue((cfg_dir / 'desktop_runtime.json').is_file())
                    self.assertEqual(json.loads((cfg_dir / 'desktop_runtime.json').read_text(encoding='utf-8'))['enable_gui'], True)
                finally:
                    await bridge.close()

                # New DesktopBridge reloads persisted desktop_runtime.json automatically.
                args2 = SimpleNamespace(
                    home=root / 'home', config_dir=cfg_dir, data_dir=root / 'data',
                    deny_path=[], enable_file_writes=True, enable_code_run=True,
                    enable_web=False, enable_gui=False,
                )
                bridge2 = DesktopBridge(store, args2, demo=True)
                try:
                    reloaded = await bridge2.handle({'op': 'runtime_options'})
                    self.assertTrue(reloaded['enable_gui'])
                    self.assertTrue(reloaded['enable_web'])
                finally:
                    await bridge2.close()


if __name__ == '__main__':
    unittest.main()
