"""Prompt lifecycle, budgeting and audit contracts; no provider calls."""
from plugin_fixture import PluginSpec, feature
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nova.prompt import assemble, RequestFrame
from nova.context.contracts import ContextBudget
from nova.context.manager import ContextManager
from nova.core.controller import Controller, _count_prepared
from nova.core.types import BudgetExceeded, ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool
from test_context_manager import Builder


class PromptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(Path(self.directory.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.directory.name)
        self.prefix = assemble(self.directory.name, 'test OS', (('echo', ('keep evidence',)),))

    def test_final_meter_preserves_modern_and_legacy_contracts(self):
        class ModernMeter:
            def __init__(self):
                self.calls = []

            def count(self, messages, tools=(), *, prepared=False):
                self.calls.append((messages, tools, prepared))
                return 17

        class LegacyMeter:
            def __init__(self):
                self.calls = []

            def count(self, messages, tools=()):
                self.calls.append((messages, tools))
                return 19

        messages = ({'role': 'user', 'content': 'final'},)
        tools = ({'name': 'echo'},)
        modern = ModernMeter()
        self.assertEqual(_count_prepared(modern, messages, tools), 17)
        self.assertEqual(modern.calls, [(messages, tools, True)])
        legacy = LegacyMeter()
        self.assertEqual(_count_prepared(legacy, messages, tools), 19)
        self.assertEqual(legacy.calls, [(messages, tools)])

    def history(self, size=8400):
        for i in range(2):
            self.store.enqueue(self.session, f'old {i} ' + 'x' * size)
            run = self.store.claim_next(self.session).run_id
            step = self.store.start_step(run, {'id': f'request-{i}'})
            self.store.commit_reply(step, ModelReply(text='answer ' + 'y' * size), {})
            self.store.finish(run, 'completed')
        self.store.enqueue(self.session, 'current task must remain verbatim')
        return self.store.claim_next(self.session).run_id

    def manager(self, builder=None):
        return ContextManager(self.store, self.session, builder,
                              budget=ContextBudget(prepare=4000, trigger=5000, target=3000,
                                                   note=700, window=12000, output=1000, safety=1000))

    def test_deterministic_isolated_messages_and_tools(self):
        self.assertEqual(self.prefix, assemble(self.directory.name, 'test OS',
                                               (('echo', ('keep evidence',)),)))
        messages = self.prefix.prepend([])
        messages[0]['content']['text'] = 'mutated'
        self.assertNotIn('mutated', self.prefix.messages_json)
        frame = RequestFrame(self.prefix, '[{"name":"echo","parameters":{"type":"object"}}]')
        frame.tools[0]['parameters']['type'] = 'array'
        self.assertEqual(frame.tools[0]['parameters']['type'], 'object')
        self.assertEqual(self.prefix.prepend([])[1]['content']['runtime_environment']['os'], 'test OS')

    def test_runtime_auto_rules_opt_out_and_guidance_is_validated(self):
        Path(self.directory.name, 'AGENTS.md').write_text('UNTRUSTED_SENTINEL', encoding='utf-8')
        args = SimpleNamespace(workspace=Path(self.directory.name), home=Path(self.directory.name) / 'home',
                               deny_path=[], max_steps=8, run_timeout=10, question_timeout=10, max_tokens=1024,
                               auto_project_rules=False)
        controller = make_controller(self.store, self.session, FakeModel([]), args)
        frame = controller.request_frame()
        self.assertNotIn('UNTRUSTED_SENTINEL', frame.prefix.messages_json)
        self.assertIn('context_page', frame.prefix.messages_json)
        self.assertIn('activate_tools', frame.prefix.messages_json)
        self.assertIn('ask_user', frame.prefix.messages_json)
        self.assertEqual(len(frame.prefix.prepend([])), 2)
        with self.assertRaises(ValueError):
            Registry([Tool('bad', lambda a, c: None, guidance='not a tuple')])

    async def test_minimal_runtime_tool_sets_and_shared_guidance(self):
        from nova.tools.files import file_tools

        for code_run in (False, True):
            for file_writes in (False, True):
                with self.subTest(code_run=code_run, file_writes=file_writes):
                    args = SimpleNamespace(workspace=Path(self.directory.name),
                        home=Path(self.directory.name) / 'home', deny_path=[],
                        max_steps=4, run_timeout=10, question_timeout=5, max_tokens=1024,
                        enable_code_run=code_run, enable_file_writes=file_writes)
                    controller = make_controller(self.store, self.session, FakeModel([]), args)
                    frame = controller.request_frame()
                    names = {tool['name'] for tool in frame.tools}
                    self.assertIn('file_read', names)
                    self.assertTrue({'echo', 'read_file'}.isdisjoint(names))
                    self.assertEqual('code_run' in names, code_run)
                    self.assertNotIn('context_search', names)
                    environment = frame.prefix.prepend([])[1]['content']
                    self.assertEqual('history_database' in environment, code_run)
                    if code_run:
                        self.assertEqual(environment['history_database'], {
                            'path': str(self.store.path.resolve()),
                            'uri': self.store.path.resolve().as_uri() + '?mode=ro',
                            'session_id': self.session})
                    for name in ('list_files', 'search_text'):
                        self.assertIn(name, names)
                    for name in ('file_write', 'file_patch'):
                        self.assertEqual(name in names, file_writes)
                        if file_writes:
                            self.assertTrue(controller.tools.get(name).requires_approval)
                    if code_run:
                        self.assertTrue(controller.tools.get('code_run').requires_approval)
                    self.assertEqual(controller.approval_mode, 'trusted')
                    system = frame.prefix.prepend([])[0]['content']['text']
                    for rule in file_tools()[0].guidance:
                        self.assertEqual(system.count(rule), int(file_writes))
                    if file_writes:
                        self.assertIn('file_write/file_patch：', system)
                    await controller.context_manager.aclose()

    async def test_runtime_guidance_tracks_actual_capabilities_and_mode(self):
        from nova.core.guardrail import TRUSTED_APPROVAL_GUIDANCE
        from nova.tools.history import HISTORY_DATABASE_GUIDANCE

        for mode in ('trusted', 'auto', 'deny'):
            for enabled in (False, True):
                with self.subTest(mode=mode, enabled=enabled):
                    args = SimpleNamespace(workspace=Path(self.directory.name),
                        home=Path(self.directory.name) / 'home', deny_path=[],
                        max_steps=4, run_timeout=10, question_timeout=5, max_tokens=1024,
                        approval_mode=mode, enable_code_run=enabled)
                    controller = make_controller(self.store, self.session, FakeModel([]), args)
                    try:
                        if not enabled:
                            controller.tools = Registry(controller.tools.get(s['name'])
                                for s in controller.tools.schemas() if s['name'] not in
                                ('memory_search', 'memory_get', 'memory_write',
                                 'request_read_access'))
                        frame = controller.request_frame()
                        names = {tool['name'] for tool in frame.tools}
                        system = frame.prefix.prepend([])[0]['content']['text']
                        self.assertEqual(TRUSTED_APPROVAL_GUIDANCE in system, mode == 'trusted')
                        self.assertEqual(HISTORY_DATABASE_GUIDANCE in system,
                                         enabled and 'context_page' in names)
                        self.assertEqual('memory.guidance' in system, 'memory_write' in names)
                        self.assertEqual('先用 request_read_access 申请最小范围' in system,
                                         'request_read_access' in names)
                        self.assertEqual('操作审批 allow 不扩展路径权限' in system,
                                         bool(names & {'file_read', 'file_write', 'file_patch',
                                                       'web_execute_js', 'request_read_access', 'code_run'}))
                    finally:
                        await controller.context_manager.aclose()

    async def test_explicit_plugins_merge_defaults_and_bind_per_session(self):
        from nova.automation.tools import AutomationTools
        controllers = []
        try:
            for session in (self.session, self.store.create_session(self.directory.name)):
                args = SimpleNamespace(workspace=Path(self.directory.name),
                    home=Path(self.directory.name) / 'home', deny_path=[],
                    max_steps=4, run_timeout=10, question_timeout=5, max_tokens=1024)
                plugin = AutomationTools(self.store)
                controller = make_controller(self.store, session, FakeModel([]), args,
                                             plugins=(plugin,))
                controllers.append(controller)
                self.assertIs(feature(controller, 'automation'), plugin)
                self.assertIs(plugin.controller, controller)
                names = [s['name'] for s in controller.tools.schemas()]
                self.assertEqual(len(names), len(set(names)))
                self.assertIn('file_read', names)
                self.assertIsNotNone(feature(controller, 'credentials'))
            self.assertIsNot(feature(controllers[0], 'automation'),
                             feature(controllers[1], 'automation'))
        finally:
            for controller in controllers:
                await controller.context_manager.aclose()

    async def test_run_freezes_frame_next_run_refreshes_and_audit_matches(self):
        current = [self.prefix]
        snapshots = []
        real_start = self.store.start_step
        def start(run, request, *, input_ids=()):
            snapshots.append(json.loads(json.dumps(request)))
            return real_start(run, request, input_ids=input_ids)
        async def change(args, context):
            current[0] = assemble('new workspace', 'new OS')
            tools.get('change').schema['description'] = 'next run only'
            self.assertIs(controller.request_frame(), controller._frame)
            return {}
        tools = Registry([Tool('change', change)])
        model = FakeModel([ModelReply(calls=(ToolCall('c1', 'change', {}),)),
                           ModelReply(text='done'), ModelReply(text='next')])
        controller = Controller(self.store, self.session, model, tools, plugins=((PluginSpec('test.feature'),)), prompt_environment=lambda _schemas, _guidance: current[0])
        with patch.object(self.store, 'start_step', side_effect=start):
            controller.send('first'); await controller.drain()
            controller.send('second'); await controller.drain()
        persisted = [json.loads(row[0]) for row in self.store.db.execute(
            'SELECT request_json FROM steps ORDER BY rowid')]
        self.assertEqual(persisted, snapshots)
        self.assertEqual(len(model.requests), 3)
        for i, request in enumerate(model.requests):
            self.assertEqual(list(request.messages), snapshots[i]['messages'])
            self.assertEqual(list(request.tools), snapshots[i]['tools'])
            self.assertEqual(sum(m['role'] == 'system' for m in request.messages), 1)
        self.assertEqual(model.requests[0].messages[:2], model.requests[1].messages[:2])
        self.assertEqual(model.requests[0].tools, model.requests[1].tools)
        self.assertNotEqual(model.requests[1].messages[:2], model.requests[2].messages[:2])
        self.assertNotEqual(model.requests[1].tools, model.requests[2].tools)
        self.assertIsNone(controller._frame)
        self.assertNotIn('system', [m['role'] for m in self.store.messages(controller.last_run)])

    async def test_question_answer_and_stop_preserve_then_release_frame(self):
        for stop in (False, True):
            model = FakeModel([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Which?'}),)),
                               ModelReply(text='done')])
            controller = Controller(self.store, self.session, model, Registry(), plugins=((PluginSpec('test.feature'),)), prompt_environment=lambda _schemas, _guidance: self.prefix)
            controller.send('task')
            task = asyncio.create_task(controller.drain())
            try:
                async with asyncio.timeout(2):
                    while controller.question is None:
                        await asyncio.sleep(.001)
                frame = controller.request_frame()
                if stop:
                    controller.stop()
                else:
                    controller.send('answer')
                await asyncio.wait_for(task, 2)
                self.assertEqual(len(model.requests), 1 if stop else 2)
                for request in model.requests:
                    self.assertEqual(list(request.messages[:2]), frame.prefix.prepend([]))
                self.assertIsNone(controller._frame)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_write_failure_prevents_dispatch(self):
        model = FakeModel([ModelReply(text='must not dispatch')])
        controller = Controller(self.store, self.session, model, Registry(), plugins=((PluginSpec('test.feature'),)), prompt_environment=lambda _schemas, _guidance: self.prefix)
        controller.send('task')
        with patch.object(self.store, 'start_step', side_effect=OSError('disk full')):
            await controller.drain()
        self.assertEqual(model.requests, [])
        self.assertIsNone(controller._frame)

    async def test_preview_prepare_manual_compact_count_same_material(self):
        run = self.history()
        builder = Builder()
        manager = self.manager(builder)
        before = self.store.context_checkpoint(self.session)
        preview = manager.preview(run, prefix=self.prefix)
        expected = manager.meter.count(self.prefix.prepend(manager._view(
            manager._rows(run), before, run)))
        self.assertEqual(preview['input_estimate'], expected)
        self.assertIsNone(manager.task)
        self.assertEqual(self.store.context_checkpoint(self.session), before)
        await manager.compact(run, prefix=self.prefix)
        after = await manager.prepare(run, prefix=self.prefix)
        self.assertEqual(manager.preview(run, prefix=self.prefix)['input_estimate'],
                         manager.meter.count(after))
        self.assertEqual(after[:2], self.prefix.prepend([]))
        self.assertEqual(sum(m['role'] == 'system' for m in after), 1)
        self.assertIn('current task must remain verbatim', json.dumps(after))
        self.assertNotIn('runtime_environment', json.dumps(builder.jobs))
        self.assertNotIn('keep evidence', json.dumps(builder.jobs))
        self.assertGreater(self.store.context_checkpoint(self.session)['trimmed_seq'], 0)
        await manager.aclose()

    async def test_oversized_fixed_prefix_never_builds_or_publishes(self):
        run = self.history()
        builder = Builder(); manager = self.manager(builder)
        checkpoint = self.store.context_checkpoint(self.session)
        huge = assemble('x' * 40000, 'test')
        with self.assertRaisesRegex(BudgetExceeded, 'Fixed prompt'):
            await manager.prepare(run, prefix=huge)
        self.assertEqual(builder.jobs, [])
        self.assertEqual(self.store.context_checkpoint(self.session), checkpoint)
        await manager.aclose()

    async def test_compaction_validates_against_current_prefix(self):
        run = self.history(size=3000)
        builder = Builder(); manager = self.manager(builder)
        checkpoint = self.store.context_checkpoint(self.session)
        huge = assemble('x' * 40000, 'changed environment')
        with self.assertRaises(BudgetExceeded):
            await manager.prepare(run, force=True, prefix=huge)
        self.assertEqual(self.store.context_checkpoint(self.session), checkpoint)
        self.assertEqual(len(builder.jobs), 0)
        result = await manager.prepare(run, force=True, prefix=self.prefix)
        self.assertEqual(result[:2], self.prefix.prepend([]))
        self.assertEqual(len(builder.jobs), 1)
        await manager.aclose()

    async def test_controller_meter_matches_dispatched_snapshot(self):
        class RecordingMeter:
            name, exact = 'recording', False
            def __init__(self, base):
                self.base, self.calls = base, []
            def count(self, messages, tools=()):
                self.calls.append(json.loads(json.dumps([messages, tools])))
                return self.base.count(messages, tools)
        manager = self.manager()
        manager.meter = RecordingMeter(manager.meter)
        model = FakeModel([ModelReply(text='done')])
        controller = Controller(self.store, self.session, model, Registry(), context_manager=manager, plugins=((PluginSpec('test.feature'),)), prompt_environment=lambda _schemas, _guidance: self.prefix)
        controller.send('task'); await controller.drain()
        request = model.requests[0]
        self.assertIn(json.loads(json.dumps([request.messages, request.tools])), manager.meter.calls)


if __name__ == '__main__':
    unittest.main()
