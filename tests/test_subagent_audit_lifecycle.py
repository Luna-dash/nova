"""Independent audit Batch 2 regressions: failed resume admission, evidence cache poisoning,
crashed queued delegation recovery, cancel_child post-run teardown, concurrent Pause batch,
CLI --enable-codegraph parity, sibling ask_user wakeup, and parameter validation."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.core.hooks import HookSpec, Pass, Pause
from nova.core.plugins import HookBinding, PluginSpec
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.delegation.report import report_page
from nova.delegation.settlement import recover_application
from nova.delegation.tools import DelegationTools
from nova.model.fake import FakeModel
from nova.project.codegraph import ProjectCodeGraph
from nova.runtime import delegation_options
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class SubagentAuditLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'a.txt').write_text('alpha', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    async def test_failed_resume_admission_reports_failure_and_closes_delegation_cleanly(self):
        from unittest.mock import patch
        from nova.store.records import ClaimResult

        attempt_no = 0
        def make_worker():
            nonlocal attempt_no
            attempt_no += 1
            if attempt_no == 1:
                return FakeModel([ModelReply('attempt 1 answer')])
            return FakeModel([ModelReply('should never run')])

        delegate = DelegationTools(self.store, WorkerProfile('readonly', 'm1'), make_worker, mode='auto')
        seen_results = []
        step = 0
        orig_claim_next = self.store.claim_next
        child_claims = 0

        def flaky_claim_next(session, input_id=None, **kw):
            nonlocal child_claims
            if session != self.session:
                child_claims += 1
                if child_claims == 2:
                    # Simulate Attempt 2 admission failing inside execute() after make_controller() succeeded.
                    return ClaimResult('busy')
            return orig_claim_next(session, input_id, **kw)

        async def parent_gen(request):
            nonlocal step
            step += 1
            if step == 1:
                return ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'step 1'}),))
            if step == 2:
                r1 = next(m['content']['result'] for m in reversed(request.messages) if m.get('role') == 'tool')
                seen_results.append(r1)
                ident = r1['delegation_id']
                return ModelReply(calls=(ToolCall('c2', 'subagent_send', {'delegation_id': ident, 'text': 'step 2'}),))
            r2 = next(m['content']['result'] for m in reversed(request.messages) if m.get('role') == 'tool')
            seen_results.append(r2)
            return ModelReply('parent done')

        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()), plugins=(delegate,),
        )
        parent.send('run and resume')
        with patch.object(self.store, 'claim_next', side_effect=flaky_claim_next):
            await parent.drain()

        self.assertEqual(self.store.run(parent.last_run)['status'], 'completed')
        self.assertEqual(len(seen_results), 2)
        self.assertEqual(seen_results[0]['status'], 'completed')
        self.assertEqual(seen_results[1]['status'], 'failed')
        self.assertEqual(seen_results[1]['completion'], 'partial')
        self.assertNotIn('attempt 1 answer', seen_results[1].get('report') or '')
        # Delegation must be closed cleanly and leave zero queued orphan inputs.
        ident = seen_results[0]['delegation_id']
        rec = self.store.delegation(ident)
        self.assertIsNotNone(rec['closed_seq'])
        self.assertEqual(self.store.queued_input_ids(rec['child_session_id']), [])

    async def test_evidence_cache_not_poisoned_while_attempt2_is_queued(self):
        self.store.enqueue(self.session, 'root')
        parent_run = self.store.claim(self.session)
        step = self.store.start_step(parent_run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'p1'}),)), {})
        call_id = self.store.calls(parent_run)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS, budget_scope=lambda r: 'b:' + r,
        )
        rec = service.create(origin_run_id=parent_run, origin_call_id=call_id, profile='readonly', task='p1')
        ident = rec['id']
        # Attempt 1 completes with one tool call.
        r1 = self.store.claim_next(rec['child_session_id'], managed_root=parent_run).run_id
        s1 = self.store.start_step(r1, {})
        self.store.commit_reply(s1, ModelReply(calls=(ToolCall('w1', 'list_files', {}),)), {})
        wc1 = self.store.calls(r1)[-1]['id']
        self.store.dispatch(wc1, may_have_effect=False)
        self.store.result(wc1, 'succeeded', 'none', {'entries': ['a.txt']})
        self.store.finish(r1, 'completed')

        # Enqueue Attempt 2 (queued, not yet claimed) and read view='evidence'.
        in2 = self.store.enqueue_delegation_resume(ident, parent_run, 'part 2', dedup_key='k2')
        queued_ev = report_page(self.store, ident, view='evidence')
        self.assertEqual(queued_ev['status'], 'queued')
        self.assertIsNone(self.store.delegation_snapshot(ident, 'evidence'))

        # Duplicate resume while queued must be rejected.
        with self.assertRaisesRegex(ValueError, 'already has a queued resume'):
            self.store.enqueue_delegation_resume(ident, parent_run, 'part 3', dedup_key='k3')

        # Claim & finish Attempt 2 with a second tool call; evidence must include BOTH attempts.
        r2 = self.store.claim_next(rec['child_session_id'], in2, managed_root=parent_run).run_id
        s2 = self.store.start_step(r2, {})
        self.store.commit_reply(s2, ModelReply(calls=(ToolCall('w2', 'file_read', {'path': 'a.txt'}),)), {})
        wc2 = self.store.calls(r2)[-1]['id']
        self.store.dispatch(wc2, may_have_effect=False)
        self.store.result(wc2, 'succeeded', 'none', {'text': 'alpha'})
        self.store.finish(r2, 'completed')

        final_ev = json.loads(report_page(self.store, ident, view='evidence')['text'])
        self.assertEqual([e['tool'] for e in final_ev], ['list_files', 'file_read'])

    def test_recover_cleans_up_crashed_queued_delegation_and_settles_project_work_attempt(self):
        proj = self.store.create_project(self.ws, 'Ship', ['Pass'], source='user', reason='init')
        self.store.bind_project(self.session, proj['id'])
        item = self.store.add_work_item(proj['id'], proj['version'], 'Task 1', ['ok'], source='user', reason='plan')
        self.store.enqueue(self.session, 'do task 1')
        parent_run = self.store.claim(self.session)
        attempt = self.store.claim_work_item(
            item['id'], item['version'], proj['version'],
            owner='worker', session_id=self.session, run_id=parent_run, source='user', reason='claim',
        )
        step = self.store.start_step(parent_run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'queued worker'}),)), {})
        call_id = self.store.calls(parent_run)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS, budget_scope=lambda r: 'b:' + r,
        )
        rec = service.create(origin_run_id=parent_run, origin_call_id=call_id, profile='readonly', task='queued worker')
        self.store.db.execute('UPDATE work_attempts SET delegation_id=? WHERE id=?', (rec['id'], attempt['id']))

        # Simulate process crash while child input is still queued (unclaimed).
        recover_application(self.store)

        self.assertIsNotNone(self.store.delegation(rec['id'])['closed_seq'])
        self.assertEqual(self.store.queued_input_ids(rec['child_session_id']), [])
        self.assertTrue(self.store.work_attempt_execution_settled(attempt['id']))
        # Orphan input cannot be claimed after crash.
        self.assertEqual(self.store.claim_next(rec['child_session_id']).status, 'empty')

    async def test_concurrent_batch_pause_hook_does_not_leave_unsettled_calls(self):
        seen = []
        async def before_exec(event, ctx):
            seen.append(event.payload.get('tool'))
            if len(seen) == 2:
                return Pause('pause on second concurrent call')
            return Pass()

        plugin = PluginSpec('test.pause_second', hooks=(
            HookBinding(HookSpec('pause_second', ('tool.before_execute',), capabilities=frozenset({'Pause'})),
                        before_exec, granted=frozenset({'Pause'})),
        ))
        model = FakeModel([
            ModelReply(calls=(
                ToolCall('c1', 'list_files', {}),
                ToolCall('c2', 'file_read', {'path': 'a.txt'}),
            )),
            ModelReply('done'),
        ])
        ctrl = Controller(self.store, self.session, model, Registry(workspace_tools()), plugins=(plugin,))
        ctrl.send('read two')
        await ctrl.drain()
        run = self.store.run(ctrl.last_run)
        self.assertEqual(run['status'], 'needs_review')
        calls = self.store.calls(ctrl.last_run)
        self.assertEqual([c['state'] for c in calls], ['not_started', 'not_started'])

    async def test_parallel_foreground_sibling_wakes_when_other_asks_question(self):
        b_started = asyncio.Event()
        release_b = asyncio.Event()
        call_no = 0

        def make_worker():
            nonlocal call_no
            call_no += 1
            if call_no == 1:
                async def gen_a(request):
                    if not any(m.get('role') == 'tool' for m in request.messages):
                        return ModelReply(calls=(ToolCall('q1', 'ask_user', {'question': 'Which target?'}),))
                    return ModelReply('A got answer')
                return SimpleNamespace(generate=AsyncMock(side_effect=gen_a), aclose=AsyncMock())
            async def gen_b(request):
                b_started.set()
                await release_b.wait()
                return ModelReply('B finished')
            return SimpleNamespace(generate=AsyncMock(side_effect=gen_b), aclose=AsyncMock())

        delegate = DelegationTools(self.store, WorkerProfile('readonly', 'm1'), make_worker, mode='auto', max_workers=2)
        step = 0
        saw_question_while_b_running = False

        async def parent_gen(request):
            nonlocal step, saw_question_while_b_running
            step += 1
            if step == 1:
                return ModelReply(calls=(
                    ToolCall('s1', 'subagent_run', {'task': 'worker A'}),
                    ToolCall('s2', 'subagent_run', {'task': 'worker B'}),
                ))
            if step == 2:
                # Both foreground calls must have returned BEFORE release_b is set!
                saw_question_while_b_running = not release_b.is_set()
                release_b.set()
                tool_results = [m['content']['result'] for m in request.messages if m.get('role') == 'tool']
                asker = next(r for r in tool_results if r.get('questions'))
                q = asker['questions'][0]
                return ModelReply(calls=(ToolCall('ans', 'subagent_send', {
                    'delegation_id': asker['delegation_id'], 'envelope_id': q['envelope_id'], 'text': 'target X',
                }),))
            if delegate.host and any(not t.done() for t in delegate.host.tasks.values()):
                return ModelReply(calls=(ToolCall('w', 'subagent_wait', {}),))
            return ModelReply('all done')

        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()), plugins=(delegate,),
        )
        parent.send('parallel ask')
        await asyncio.wait_for(parent.drain(), 8)
        self.assertTrue(saw_question_while_b_running)
        self.assertEqual(self.store.run(parent.last_run)['status'], 'completed')

    def test_cli_enable_codegraph_passes_none_codegraph_to_delegation_and_param_guards(self):
        graph = ProjectCodeGraph(self.store, SimpleNamespace())
        args = SimpleNamespace(home=self.root / 'home', config_dir=self.root / 'cfg', enable_codegraph=True)
        opts = delegation_options(self.store, self.session, SimpleNamespace(), args,
                                  protected_paths=(), codegraph=graph)
        self.assertIsNone(opts['codegraph'])

        # Role general + mode readonly rejected.
        self.store.enqueue(self.session, 'check')
        run_id = self.store.claim(self.session)
        step = self.store.start_step(run_id, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'x'}),)), {})
        call_id = self.store.calls(run_id)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        svc = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'file_write', 'file_patch'},
            budget_scope=lambda r: 'b:' + r,
        )
        with self.assertRaisesRegex(ValueError, 'Role general requires'):
            svc.create(origin_run_id=run_id, origin_call_id=call_id, profile='readonly',
                       task='x', role='general', mode='readonly')
