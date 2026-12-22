"""Phase 1 regressions: child sidebar hiding, output_read, code_navigate, two-axis permissions, B2 execute, roles, auto activation."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.core.controller import Controller
from nova.core.guardrail import TRUSTED_APPROVAL_GUIDANCE
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.delegation.host import DelegationHost
from nova.delegation.tools import DelegationTools
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class SubagentPhase1Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'hello.txt').write_text('hello world\n' * 1500, encoding='utf-8')
        self.shared = self.root / 'trusted_shared'
        self.shared.mkdir()
        (self.shared / 'spec.txt').write_text('shared secret spec', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.parent_session = self.store.create_session(self.ws)

    def _dispatch_run_call(self, run_id, args):
        step = self.store.start_step(run_id, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('p1', 'subagent_run', args),)), {})
        call_id = self.store.calls(run_id)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        return call_id

    def test_child_session_hidden_from_desktop_and_summaries_lists(self):
        self.store.enqueue(self.parent_session, 'root task')
        run_id = self.store.claim(self.parent_session)
        args = {'task': 'inspect workspace', 'profile': 'worker'}
        call_id = self._dispatch_run_call(run_id, args)
        service = DelegationService(
            self.store, [WorkerProfile('worker', 'm1')],
            parent_tools=lambda _: READ_TOOLS,
            budget_scope=lambda r: 'b:' + r,
        )
        record = service.create(origin_run_id=run_id, origin_call_id=call_id, **args)
        child_id = record['child_session_id']

        desktop_ids = [s['id'] for s in self.store.desktop_sessions()]
        summary_ids = [s['id'] for s in self.store.session_summaries()]
        self.assertIn(self.parent_session, desktop_ids)
        self.assertNotIn(child_id, desktop_ids)
        self.assertNotIn(child_id, summary_ids)
        # Explicit lookup by child session id remains readable.
        explicit = self.store.session_summaries(session=child_id)
        self.assertEqual([s['id'] for s in explicit], [child_id])

    async def test_worker_output_read_recovers_archived_tool_output(self):
        self.store.enqueue(self.parent_session, 'run script with large stdout')
        run_id = self.store.claim(self.parent_session)
        args = {'task': 'run script and inspect full output', 'role': 'general'}
        call_id = self._dispatch_run_call(run_id, args)
        profile = WorkerProfile('worker', 'm1', tool_batch_chars=600)
        service = DelegationService(
            self.store, [profile],
            parent_tools=lambda _: READ_TOOLS | {'file_write', 'file_patch', 'code_run'},
            budget_scope=lambda r: 'b:' + r,
            allow_execution=True,
        )
        record = service.create(origin_run_id=run_id, origin_call_id=call_id, profile='worker', **args)
        self.assertIn('output_read', record['effective_policy']['tools'])
        self.assertIn('code_run', record['effective_policy']['tools'])

        captured_output_id = {}
        worker_requests = []

        async def worker_gen(request):
            step_no = len(worker_requests)
            worker_requests.append(request)
            if step_no == 0:
                return ModelReply(calls=(ToolCall('r1', 'code_run', {
                    'type': 'python',
                    'script': 'print("MARKER_START"); print("X" * 3000); print("MARKER_END")',
                }),))
            if step_no == 1:
                for msg in reversed(request.messages):
                    if msg.get('role') == 'tool':
                        result_obj = msg['content'].get('result', {})
                        archive = result_obj.get('output_archive') or {}
                        if archive.get('output_id'):
                            captured_output_id['id'] = archive['output_id']
                            break
                self.assertIn('id', captured_output_id, request.messages)
                return ModelReply(calls=(ToolCall('r2', 'output_read', {
                    'output_id': captured_output_id['id'], 'offset': 2950, 'limit': 200,
                }),))
            return ModelReply('recovered output successfully')

        controller = service.make_controller(record['id'], SimpleNamespace(generate=worker_gen),
                                             approval_mode='trusted')
        self.store.result(call_id, 'succeeded', 'confirmed', {'ok': True})
        self.store.finish(run_id, 'completed')
        await controller.drain()

        child_runs = self.store.runs(record['child_session_id'])
        self.assertEqual(child_runs[0]['status'], 'completed', child_runs[0])
        calls = self.store.calls(child_runs[0]['id'])
        self.assertEqual([c['tool_name'] for c in calls], ['code_run', 'output_read'])
        self.assertEqual(calls[1]['state'], 'succeeded')
        read_res = json.loads(calls[1]['result_json'])
        self.assertIn('MARKER_END', read_res['text'])

    async def test_two_axis_trusted_paths_and_trusted_guardrail_guidance(self):
        self.store.enqueue(self.parent_session, 'edit in trusted path')
        run_id = self.store.claim(self.parent_session)
        args = {
            'task': 'read and write in shared dir',
            'role': 'general',
            'directory_context': {'access_paths': [{'path': str(self.shared), 'mode': 'write'}]},
        }
        call_id = self._dispatch_run_call(run_id, args)
        protected = (self.root / 'protected',)
        (self.root / 'protected').mkdir()
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'file_write', 'file_patch', 'code_run'},
            budget_scope=lambda r: 'b:' + r,
            protected_paths=protected,
            allow_execution=True,
            file_scope='trusted_paths',
            trusted_paths=(str(self.shared),),
        )
        record = service.create(origin_run_id=run_id, origin_call_id=call_id, profile='readonly', **args)
        self.assertEqual(record['effective_policy']['version'], 5)
        self.assertEqual(record['effective_policy']['mode'], 'execute')
        self.assertTrue(record['effective_policy']['write'])
        self.assertTrue(record['effective_policy']['host_execute'])
        self.assertIn('code_run', record['effective_policy']['tools'])
        self.assertIn('file_write', record['effective_policy']['tools'])

        parent = Controller(
            self.store, self.parent_session, SimpleNamespace(), Registry(workspace_tools()),
            approval_mode='trusted', file_scope='trusted_paths', trusted_paths=(str(self.shared),),
        )
        parent.active = run_id
        host = DelegationHost(service, parent, max_workers=1)
        self.addAsyncCleanup(host.aclose, grace=0.2)

        worker_model = FakeModel([
            ModelReply(calls=(
                ToolCall('c1', 'file_read', {'path': str(self.shared / 'spec.txt')}),
                ToolCall('c2', 'file_write', {'path': str(self.shared / 'out.txt'), 'content': 'from worker'}),
            )),
            ModelReply('written'),
        ])
        task = host.start_child(record['id'], worker_model)
        report = await asyncio.wait_for(task, 5)
        self.assertEqual(report['status'], 'completed')
        self.assertEqual((self.shared / 'out.txt').read_text(encoding='utf-8'), 'from worker')
        # Verify TRUSTED_APPROVAL_GUIDANCE & general role discipline entered child prompt.
        system_prompt = worker_model.requests[0].messages[0]['content']['text']
        self.assertIn(TRUSTED_APPROVAL_GUIDANCE, system_prompt)
        self.assertIn('底座纪律（general）', system_prompt)

    def test_role_validation_and_code_navigate_inheritance(self):
        self.store.enqueue(self.parent_session, 'research')
        run_id = self.store.claim(self.parent_session)
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'code_navigate', 'web_search'},
            budget_scope=lambda r: 'b:' + r,
        )
        # research keeps code_navigate, output_read, and web_search while remaining read-only
        research_args = {'task': 'find symbols and docs', 'role': 'research'}
        c1 = self._dispatch_run_call(run_id, research_args)
        rec = service.create(origin_run_id=run_id, origin_call_id=c1, profile='readonly', **research_args)
        self.assertIn('code_navigate', rec['effective_policy']['tools'])
        self.assertIn('output_read', rec['effective_policy']['tools'])
        self.assertIn('web_search', rec['effective_policy']['tools'])
        ctrl = service.make_controller(rec['id'], SimpleNamespace())
        self.assertIn('code_navigate', {t['name'] for t in ctrl.request_frame().tools})
        self.assertIn('底座纪律（research）', ctrl.request_frame().prefix.prepend([])[0]['content']['text'])
        self.store.result(c1, 'succeeded', 'confirmed', {'ok': True})

        # research cannot request writable mode
        bad_args = {'task': 'edit', 'role': 'research', 'mode': 'writable'}
        c2 = self._dispatch_run_call(run_id, bad_args)
        with self.assertRaisesRegex(ValueError, 'read-only'):
            service.create(origin_run_id=run_id, origin_call_id=c2, profile='readonly', **bad_args)
        self.store.result(c2, 'failed', 'none', {'error': 'rejected'})

        # legacy role names are rejected cleanly in pure 2-base mode
        legacy_args = {'task': 'legacy', 'role': 'explore'}
        c3 = self._dispatch_run_call(run_id, legacy_args)
        with self.assertRaisesRegex(ValueError, 'research or general'):
            service.create(origin_run_id=run_id, origin_call_id=c3, profile='readonly', **legacy_args)

    async def test_auto_mode_exposes_subagents_immediately_and_reports_real_facts(self):
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.root / 'config', workspace=self.ws,
            deny_path=[], max_steps=6, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            enable_codegraph=True, approval_mode='trusted', subagent_host_execute=True,
        )

        def make_bridge(mode):
            return DelegationTools(
                self.store, WorkerProfile('readonly', 'm1'), lambda: FakeModel([]),
                mode=mode, allow_execution=True,
            )

        # auto mode: subagents NOT deferred, facts reflect real write + execute + code_navigate
        auto_model = FakeModel([ModelReply('ok')])
        auto_model.spec = SimpleNamespace(
            context_window=128000, context_safety=2048, output_reserve=4096,
            vision=False, protocol='oai_chat', max_tokens=4096,
        )
        ctrl_auto = make_controller(self.store, self.parent_session, auto_model, args, delegation=make_bridge('auto'))
        try:
            frame = ctrl_auto.request_frame()
            tool_names = {t['name'] for t in frame.tools}
            self.assertIn('subagent_run', tool_names)
            ctrl_auto.send('do parallel work')
            await ctrl_auto.drain()
            facts_msgs = [
                json.dumps(m, ensure_ascii=False) for m in auto_model.requests[0].messages
                if '宿主子代理状态' in json.dumps(m, ensure_ascii=False)
            ]
            self.assertTrue(facts_msgs)
            self.assertIn('\\"can_write\\": true', facts_msgs[0])
            self.assertIn('\\"can_execute\\": true', facts_msgs[0])
            self.assertIn('code_run', facts_msgs[0])
        finally:
            await ctrl_auto.context_manager.aclose()

        # off mode (delegation=None): no subagents tools and zero facts injected
        s2 = self.store.create_session(self.ws)
        off_model = FakeModel([ModelReply('ok')])
        off_model.spec = auto_model.spec
        ctrl_off = make_controller(self.store, s2, off_model, args, delegation=None)
        try:
            frame2 = ctrl_off.request_frame()
            self.assertNotIn('subagent_run', {t['name'] for t in frame2.tools})
            ctrl_off.send('simple question')
            await ctrl_off.drain()
            facts_msgs2 = [
                json.dumps(m, ensure_ascii=False) for m in off_model.requests[0].messages
                if '宿主子代理状态' in json.dumps(m, ensure_ascii=False)
            ]
            self.assertEqual(facts_msgs2, [])
        finally:
            await ctrl_off.context_manager.aclose()
