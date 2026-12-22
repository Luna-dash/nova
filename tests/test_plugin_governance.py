"""Regression tests for plugin organization contracts and cross-entry governance."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nova.core.controller import Controller
from nova.core.guardrail import evaluate_guardrail
from nova.core.plugins import PluginSpec
from nova.core.types import ModelReply, ToolCall
from nova.credential_plugin import CredentialPlugin
from nova.memory import Memory
from nova.memory_features import memory_tools
from nova.model.fake import FakeModel
from nova.project.tools import ProjectTools
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.trust import approval_kind
from nova.tools.web import BrowserBridge, web_tools


class Stage1GovernanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.root))

    async def test_trusted_guardrail_protects_project_revise_with_user_approval(self):
        # ProjectTools.project_revise mutates user-approved project scope and must require human confirmation
        # even in trusted/auto/smart modes, and ProjectTools no longer carries legacy register().
        project = self.store.create_project(str(self.root), 'goal', ['c1'], source='user', reason='init')
        self.store.bind_project(self.session, project['id'])
        plugin = ProjectTools(self.store)
        self.assertFalse(hasattr(plugin, 'register'))

        model = FakeModel([
            ModelReply(calls=(ToolCall('rev1', 'project_revise', {
                'project_version': 1, 'criteria': ['changed'], 'reason': 'test',
            }),)),
            ModelReply(text='done'),
        ])
        ctrl = Controller(self.store, self.session, model, Registry(), approval_mode='trusted', plugins=(plugin,))
        ctrl.send('revise project')
        task = asyncio.create_task(ctrl.drain())
        try:
            async with asyncio.timeout(5):
                while ctrl.approval is None:
                    await asyncio.sleep(0.01)
            self.assertEqual(ctrl.approval['snapshot']['tool'], 'project_revise')
            self.assertIsNone(ctrl.approval.get('session_grant_key'))
            ctrl.decide_approval(ctrl.approval['id'], False)
            await asyncio.wait_for(task, 5)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.store.project(project['id'])['version'], 1)

    def test_memory_write_has_explicit_approval_kind_and_trusted_behavior(self):
        mem = Memory(self.root / 'mem', index_path=self.root / 'mem.db')
        tools = {t.name: t for t in memory_tools(mem, workspace=self.root)}
        writer = tools['memory_write']
        self.assertEqual(approval_kind(writer), 'memory_write')
        self.assertIsNone(evaluate_guardrail(writer, {'action': 'create'}))
        self.assertTrue(writer.needs_user_approval({'action': 'archive'}))
        self.assertFalse(writer.needs_user_approval({'action': 'create'}))

    def test_credential_plugin_omits_empty_request_stop(self):
        spec = CredentialPlugin(None).describe()
        self.assertIsNotNone(spec.lifecycle)
        self.assertIsNone(spec.lifecycle.request_stop)
        self.assertTrue(callable(spec.lifecycle.finish_run))

    async def test_web_tools_session_key_isolates_sessions_sharing_workspace(self):
        bridge = BrowserBridge()
        seen_keys = []

        def fake_connect(*, cancel_event=None):
            return SimpleNamespace()

        def fake_scan(args, *, session_key=None, cancel_event=None):
            seen_keys.append(session_key)
            return {'status': 'success', 'content': 'ok', 'metadata': {'tabs_count': 1, 'active_tab': 't1'}}

        bridge.connect = fake_connect
        bridge.scan = fake_scan

        t1 = next(t for t in web_tools(bridge=bridge, session='sess-a') if t.name == 'web_scan')
        t2 = next(t for t in web_tools(bridge=bridge, session='sess-b') if t.name == 'web_scan')
        ctx = SimpleNamespace(workspace=self.root, cancelled=asyncio.Event(), runtime_dir=None, files_dir=None,
                              output_limit=None, call_id='c1')
        await t1.execute({}, ctx)
        await t2.execute({}, ctx)
        self.assertEqual(seen_keys, ['sess-a', 'sess-b'])

    async def test_chat_closes_browser_bridge_when_enable_web(self):
        from nova.chat import chat as run_chat

        args = SimpleNamespace(
            home=self.root / 'home',
            config_dir=self.root / 'config',
            workspace=self.root,
            session=self.session,
            enable_web=True,
        )
        fake_model = FakeModel([])
        fake_model.aclose = AsyncMock()
        with (
            patch('nova.chat.make_model', return_value=fake_model),
            patch('nova.chat.make_controller', side_effect=RuntimeError('stop_early')),
            patch('nova.tools.web.close_browser_bridge') as close_web,
        ):
            with self.assertRaisesRegex(RuntimeError, 'stop_early'):
                await run_chat(self.store, args)
        close_web.assert_called_once_with()

    async def test_chat_routes_child_approval_via_approval_facade(self):
        from nova.chat import Conversation

        emitted = []
        child_session = self.store.create_session(str(self.root))
        child_model = FakeModel([])
        child_ctrl = Controller(self.store, child_session, child_model, Registry(), approval_mode='ask')
        child_ctrl.active = 'child-run-1'
        child_ctrl.approval = {
            'id': 'call-child-1',
            'tool': 'file_write',
            'decision': None,
            'snapshot': {'tool': 'file_write', 'preview': {'path': 'a.txt'}},
        }
        decided = []
        child_ctrl.decide_approval = lambda call_id, allow, **kw: decided.append((call_id, allow))

        parent_ctrl = Controller(
            self.store, self.session, FakeModel([]), Registry(),
            plugins=(PluginSpec('custom.children', approval_children=lambda: (child_ctrl,)),),
        )
        conv = Conversation(self.store, parent_ctrl, emitted.append)
        await conv.poll()
        self.assertTrue(any('call-child-1' in line for line in emitted), emitted)
        conv.submit('/approve call-child-1')
        self.assertEqual(decided, [('call-child-1', True)])
        await conv.close()


class Stage2PromptAndWorkerPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.root))

    def test_web_search_plugin_prompt_follows_prompt_view(self):
        from nova.core.plugins import ControllerPlugins, PluginAssembly
        from nova.prompt import EMPTY_PREFIX
        from nova.tools.web_research import web_search_plugin

        spec = web_search_plugin(None, has_browser=False)
        plugins = ControllerPlugins(PluginAssembly(Registry(), (spec,)))

        # Readonly worker view: web_map & output_read directly visible, no activate_tools, no code_run.
        worker_text = plugins.prompt(EMPTY_PREFIX, [
            {'name': 'web_search'}, {'name': 'web_fetch'}, {'name': 'web_map'}, {'name': 'output_read'},
        ]).messages_json
        self.assertIn('整站摸底可用 web_map', worker_text)
        self.assertNotIn('激活 web_extra', worker_text)
        self.assertIn('output_read', worker_text)
        self.assertNotIn('code_run', worker_text)

        # Main agent with defer_tools + code_run: advertises web_extra activation and code_run guardrail.
        main_text = plugins.prompt(EMPTY_PREFIX, [
            {'name': 'web_search'}, {'name': 'web_fetch'}, {'name': 'activate_tools'}, {'name': 'code_run'},
        ]).messages_json
        self.assertIn('激活 web_extra', main_text)
        self.assertIn('勿用 code_run 绕过限制', main_text)

        # When web_scan is already active, do not tell model to activate browser group.
        active_browser_text = plugins.prompt(EMPTY_PREFIX, [
            {'name': 'web_search'}, {'name': 'web_fetch'}, {'name': 'web_scan'},
        ]).messages_json
        self.assertIn('web_scan', active_browser_text)
        self.assertNotIn('激活 browser 组', active_browser_text)

    def test_gui_plugin_prompt_only_describes_visible_tools(self):
        from nova.core.plugins import ControllerPlugins, PluginAssembly
        from nova.prompt import EMPTY_PREFIX
        from nova.tools.gui import gui_plugin

        plugins = ControllerPlugins(PluginAssembly(Registry(), (gui_plugin(),)))

        # Hidden (deferred): emits nothing.
        self.assertEqual(plugins.prompt(EMPTY_PREFIX, [{'name': 'file_read'}]).messages_json, EMPTY_PREFIX.messages_json)

        # Non-Windows / OCR-only without code_run: mentions only gui_ocr.
        ocr_only = plugins.prompt(EMPTY_PREFIX, [{'name': 'gui_ocr'}]).messages_json
        self.assertIn('gui_ocr', ocr_only)
        self.assertNotIn('gui_list_windows', ocr_only)
        self.assertNotIn('gui_capture_window', ocr_only)
        self.assertNotIn('code_run', ocr_only)

        # Full Windows + code_run: mentions all 4 and code_run.
        full = plugins.prompt(EMPTY_PREFIX, [
            {'name': 'gui_list_windows'}, {'name': 'gui_capture_window'},
            {'name': 'gui_uia_snapshot'}, {'name': 'gui_ocr'}, {'name': 'code_run'},
        ]).messages_json
        for name in ('gui_list_windows', 'gui_capture_window', 'gui_uia_snapshot', 'gui_ocr', 'code_run'):
            self.assertIn(name, full)

    def test_worker_composes_web_research_plugin_with_dynamic_availability_and_prompt(self):
        from nova.delegation.service import DelegationService, WorkerProfile
        from nova.tools.web_research import save_web_search_config

        cfg = self.root / 'config'
        cfg.mkdir()
        save_web_search_config(cfg, {'enabled': True})

        self.store.enqueue(self.session, 'research task')
        run = self.store.claim_next(self.session).run_id
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('d1', 'subagent_run', {'task': 'check docs'}),)), {})
        call_id = self.store.calls(run)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=False)

        svc = DelegationService(
            self.store,
            (WorkerProfile('default', 'main'),),
            parent_tools=lambda sid: ('file_read', 'web_search', 'web_fetch', 'web_map', 'output_read'),
            budget_scope=lambda r: 'scope:' + r,
            config_dir=cfg,
        )
        record = svc.create(origin_run_id=run, origin_call_id=call_id, task='check docs', profile='default')
        child = svc.make_controller(record['id'], FakeModel([]))

        self.assertIsNotNone(child.plugins.get('web.research'))
        frame = child.request_frame()
        tool_names = {t['name'] for t in frame.tools}
        self.assertTrue({'web_search', 'web_fetch', 'web_map'} <= tool_names)
        sys_text = frame.prefix.prepend([])[0]['content']['text']
        self.assertIn('web.research', sys_text)
        self.assertIn('整站摸底可用 web_map', sys_text)
        self.assertNotIn('code_run', sys_text)

        # Disabling web_search.toml dynamically hides web tools on the worker controller too.
        save_web_search_config(cfg, {'enabled': False})
        hidden_names = {t['name'] for t in child.tools.schemas()}
        self.assertFalse(hidden_names & {'web_search', 'web_fetch', 'web_map'})

    def test_plugin_assembly_validates_request_files_async_hooks_and_host_state_conflicts(self):
        from nova.core.plugins import PluginAssembly

        bad_async = SimpleNamespace(
            start=lambda s, r: None,
            before_tool=lambda s, r, t, a: None,
            finish=lambda s, r: None,
            start_async='not_callable',
        )
        with self.assertRaisesRegex(ValueError, 'Invalid request files capability'):
            PluginAssembly(Registry(), (PluginSpec('files.bad', request_files=bad_async),))

        with self.assertRaisesRegex(ValueError, 'unique'):
            Controller(self.store, self.session, FakeModel([]), Registry(),
                       plugins=(PluginSpec('host.session_state'),))

    def test_tool_output_limit_and_runtime_feature_plugins(self):
        from nova.runtime import make_controller
        from nova.tools.registry import Tool

        async def noop(args, ctx):
            return {'ok': True}

        with self.assertRaisesRegex(ValueError, 'output_limit'):
            Registry([Tool('bad_limit', noop, output_limit=0)])

        custom = Tool('custom_reader', noop, may_have_effect=False, output_limit=4321)
        ctrl = Controller(self.store, self.session, FakeModel([]), Registry(),
                          plugins=(PluginSpec('custom.reader', tools=(custom,)),))
        self.assertEqual(ctrl.tool_char_limits['custom_reader'], 4321)
        self.assertNotIn('web_scan', ctrl.tool_char_limits)

        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.root / 'config', workspace=self.root,
            deny_path=[], max_tokens=1024, enable_code_run=True, enable_web=True,
            enable_gui=True, enable_codegraph=True, approval_mode='auto', no_context_notes=True,
        )
        model = FakeModel([])
        model.spec = SimpleNamespace(
            context_window=128000, context_safety=2048, output_reserve=4096,
            vision=True, protocol='oai_chat', max_tokens=4096,
        )
        rt_ctrl = make_controller(self.store, self.session, model, args)
        for plugin_id in ('web.browser', 'history.context', 'attachments', 'gui.host', 'codegraph', 'web.research'):
            self.assertIsNotNone(rt_ctrl.plugins.get(plugin_id), plugin_id)
        self.assertEqual(rt_ctrl.tool_char_limits['web_scan'], 12000)
        self.assertEqual(rt_ctrl.tool_char_limits['gui_ocr'], 12000)
        self.assertEqual(rt_ctrl.tool_char_limits['code_navigate'], 8000)

    def test_tool_visibility_is_exclusive_and_custom_plugin_declares_its_own_deferred_group(self):
        from nova.core.plugins import PluginAssembly, ToolGroupSpec
        from nova.tools.activation import ToolActivationPlugin
        from nova.tools.registry import Tool

        async def custom_exec(args, ctx):
            return {'ok': True}

        # Two tool_visibility providers conflict before bind().
        events = []
        vis = SimpleNamespace(
            visible_tools=lambda ts: ts,
            is_deferred=lambda t: False,
            ensure_tool_active=lambda name, run=None: False,
        )
        with self.assertRaisesRegex(ValueError, 'tool_visibility.*first.*second'):
            PluginAssembly(Registry(), (
                PluginSpec('first', tool_visibility=vis, bind=lambda c: events.append('first')),
                PluginSpec('second', tool_visibility=vis),
            ))
        self.assertEqual(events, [])

        # Cross-group tool membership conflict is rejected before bind().
        with self.assertRaisesRegex(ValueError, 'Tool group shared_tool: conflict'):
            PluginAssembly(Registry(), (
                PluginSpec('p1', tool_groups=(ToolGroupSpec('g1', 'G1', ('shared_tool',)),)),
                PluginSpec('p2', tool_groups=(ToolGroupSpec('g2', 'G2', ('shared_tool',)),)),
            ))

        # Brand-new plugin declares its own deferred group without editing activation.py or controller.py!
        custom_plugin = PluginSpec(
            'custom.lab',
            tools=(Tool('lab_probe', custom_exec, may_have_effect=False, output_limit=2222),),
            tool_groups=(ToolGroupSpec('lab', '实验性探测工具', ('lab_probe',)),),
        )
        ctrl = Controller(
            self.store, self.session, FakeModel([]), Registry(),
            plugins=(custom_plugin, ToolActivationPlugin(self.store, self.session)),
        )
        self.assertTrue(ctrl.tools.is_deferred('lab_probe'))
        self.assertNotIn('lab_probe', {t['name'] for t in ctrl.request_frame().tools})
        sys_text = ctrl.request_frame().prefix.prepend([])[0]['content']['text']
        self.assertIn('- lab: 实验性探测工具 (lab_probe)', sys_text)
        self.assertEqual(ctrl.tool_char_limits['lab_probe'], 2222)

        # Direct activation works via typed controller.tool_visibility (not plugins.get('tools.activation')).
        ctrl._ensure_tool_active('lab_probe', None)
        self.assertFalse(ctrl.tools.is_deferred('lab_probe'))
        self.assertIn('lab_probe', {t['name'] for t in ctrl.request_frame().tools})

    def test_structural_plugin_isolation_boundaries(self):
        from test_import_cycles import _graph, _modules

        modules = _modules()
        edges = _graph(modules)
        forbidden_activation_deps = {
            'nova.memory_features', 'nova.delegation.tools', 'nova.credential_plugin',
            'nova.project.tools', 'nova.tools.gui', 'nova.tools.web',
            'nova.tools.web_research', 'nova.automation.tools', 'nova.tools.codegraph',
        }
        self.assertEqual(edges['nova.tools.activation'] & forbidden_activation_deps, set())
        controller_src = modules['nova.core.controller'].read_text(encoding='utf-8')
        self.assertNotIn('plugins.get(', controller_src)
        for mod_name, deps in edges.items():
            if mod_name == 'nova.runtime' or mod_name.startswith(('nova.core', 'nova.tools')):
                self.assertNotIn('nova.workbench', deps, mod_name)
                self.assertNotIn('nova.portal_plugin', deps, mod_name)


if __name__ == '__main__':
    unittest.main()
