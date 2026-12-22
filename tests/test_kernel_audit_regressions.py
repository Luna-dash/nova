"""Phase 1 kernel audit regressions: dispatch authority, stop/budget priority, budget pause, recovery criteria."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from nova.approvals import ApprovalFacade
from nova.automation.tools import AutomationTools
from nova.core.controller import Controller
from nova.core.hooks import HookSpec, Pass
from nova.core.plugins import HookBinding, PluginSpec
from nova.core.tool_batch import PreparedCall, prepare_tool_call
from nova.core.types import ModelReply, ModelRequest, ToolCall, ToolContext, ToolResult
from nova.delegation.host import DelegationHost
from nova.delegation.service import DelegationService, READ_TOOLS, ReadonlyProfile
from nova.desktop_recovery import recovery_status
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class KernelAuditRegressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    def make_controller(self, replies, tools=(), **kwargs):
        return Controller(self.store, self.session, FakeModel(replies), Registry(tools), **kwargs)

    async def wait_until(self, predicate, timeout=3.0):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.005)

    def _latest_recovery(self):
        latest = self.store.db.execute(
            'SELECT id,status,end_reason FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
            (self.session,),
        ).fetchone()
        return recovery_status(self.store, self.session, latest)

    # --- 1. Final dispatch authority gate after approval / host resume ---

    async def test_stop_during_cleanup_only_holds_queue(self):
        ctrl = self.make_controller([ModelReply('done')])
        ctrl.send('work')
        finish = ctrl.plugins.finish_run

        async def stop_during_finish():
            self.assertEqual(self.store.run(ctrl.active)['status'], 'completed')
            ctrl.send('later')  # A pending handoff must not undo the newer stop.
            ctrl.stop()
            await finish()

        ctrl.plugins.finish_run = stop_during_finish
        await ctrl.drain()
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'completed')
        self.assertEqual(self.store.pending(ctrl.last_run, 'stop'), [])
        self.assertTrue(ctrl.paused)
        self.assertEqual([i['kind'] for i in self.store.inputs(self.session) if i['state'] == 'queued'], ['task'])
        self.assertIsNone(self.store.claim_next(self.session).run_id)

    async def test_approval_close_stop_prevents_dispatch_and_cancels_run(self):
        executed = []

        async def write_op(args, ctx):
            executed.append(args)
            return ToolResult({'ok': True}, effect='confirmed')

        async def on_approval(pending):
            if pending is None:
                await asyncio.sleep(0)
                ctrl.stop()

        ctrl = self.make_controller(
            [ModelReply(calls=(ToolCall('c1', 'write_op', {'k': 1}),)), ModelReply('done')],
            [Tool('write_op', write_op, requires_approval=True, may_have_effect=True)],
            approval_mode='ask',
            on_approval=on_approval,
        )
        ctrl.send('do write')
        task = asyncio.create_task(ctrl.drain())
        await self.wait_until(lambda: ctrl.approval is not None)
        ctrl.decide_approval(ctrl.approval['id'], True)
        await asyncio.wait_for(task, 3)

        self.assertEqual(executed, [])
        calls = self.store.calls(ctrl.last_run)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['state'], 'not_started')
        self.assertIsNone(calls[0]['intent_seq'])
        self.assertEqual(json.loads(calls[0]['result_json'])['reason'], 'stopped')
        run = self.store.run(ctrl.last_run)
        self.assertEqual((run['status'], run['end_reason']), ('cancelled', 'user_stop'))
        stop_inputs = [i for i in self.store.inputs(self.session) if i['kind'] == 'stop']
        self.assertEqual([i['state'] for i in stop_inputs], ['applied'])
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

    async def test_approval_close_steer_and_message_prevent_dispatch_and_replan(self):
        for steer in (True, False):
            with self.subTest(steer=steer):
                self.session = self.store.create_session(self.root)
                executed = []
                sent_text = 'change direction' if steer else 'extra note'

                async def write_op(args, ctx):
                    executed.append(args)
                    return ToolResult({'ok': True}, effect='confirmed')

                async def on_approval(pending):
                    if pending is None:
                        await asyncio.sleep(0)
                        ctrl.send(sent_text, steer=steer)

                ctrl = self.make_controller(
                    [
                        ModelReply(calls=(ToolCall('c1', 'write_op', {'k': 1}),)),
                        ModelReply('replanned ok'),
                    ],
                    [Tool('write_op', write_op, requires_approval=True, may_have_effect=True)],
                    approval_mode='ask',
                    on_approval=on_approval,
                )
                ctrl.send('do write')
                task = asyncio.create_task(ctrl.drain())
                await self.wait_until(lambda: ctrl.approval is not None)
                ctrl.decide_approval(ctrl.approval['id'], True)
                await asyncio.wait_for(task, 3)

                self.assertEqual(executed, [])
                calls = self.store.calls(ctrl.last_run)
                self.assertEqual(calls[0]['state'], 'not_started')
                self.assertIsNone(calls[0]['intent_seq'])
                self.assertEqual(json.loads(calls[0]['result_json'])['reason'], 'superseded')
                self.assertEqual(self.store.run(ctrl.last_run)['status'], 'completed')
                self.assertEqual(len(ctrl.model.requests), 2)
                self.assertIn(sent_text, str(ctrl.model.requests[-1].messages))

    async def test_delegation_worker_stop_during_approval_slot_resume_never_dispatches(self):
        """Real DelegationHost(workers=1) race: approved worker stopped while awaiting slot resume."""
        from nova.project.delegation import ProjectWorkContext

        allowed = set(READ_TOOLS) | {'file_write', 'file_patch'}
        service = DelegationService(
            self.store,
            [ReadonlyProfile('worker', 'fake')],
            parent_tools=lambda _: allowed,
            budget_scope=lambda _: 'test-scope',
            work_context=ProjectWorkContext(self.store),
        )
        second_started = asyncio.Event()
        release_second = asyncio.Event()
        records = []

        def make_model(generate):
            class _M:
                aclose = AsyncMock()
            m = _M()
            m.generate = generate
            return m

        child_idx = 0

        def next_child_model():
            nonlocal child_idx
            child_idx += 1
            if child_idx == 1:
                replies = iter([
                    ModelReply(calls=(ToolCall('w1', 'file_write', {'path': 'out.txt', 'content': 'must not exist'}),)),
                    ModelReply('child1 done'),
                ])
                async def gen1(req):
                    return next(replies)
                return make_model(gen1)

            async def gen2(req):
                second_started.set()
                await release_second.wait()
                return ModelReply('child2 done')
            return make_model(gen2)

        async def launch(args, ctx):
            create_kwargs = {
                'origin_run_id': ctx.run_id,
                'origin_call_id': ctx.call_id,
                'task': args['task'],
                'profile': 'worker',
                'mode': args['mode'],
            }
            if 'write_paths' in args:
                create_kwargs['write_paths'] = args['write_paths']
            record = service.create(**create_kwargs)
            records.append(record)
            host.start_child(record['id'], next_child_model())
            return {'delegation_id': record['id']}

        async def join(args, ctx):
            await host.wait()
            return {'ok': True}

        parent_replies = iter([
            ModelReply(calls=(
                ToolCall('s1', 'subagent_run', {'task': 'write', 'mode': 'file_write', 'write_paths': ['out.txt']}),
                ToolCall('s2', 'subagent_run', {'task': 'hold slot', 'mode': 'readonly'}),
                ToolCall('j', 'join', {}),
            )),
            ModelReply('parent done'),
        ])

        async def parent_gen(req):
            return next(parent_replies)

        parent = Controller(
            self.store, self.session, make_model(parent_gen),
            Registry([
                Tool('subagent_run', launch, may_have_effect=False),
                Tool('join', join, may_have_effect=False),
            ]),
            approval_mode='ask',
        )
        host = DelegationHost(service, parent, max_workers=1, max_requests=2)
        self.addAsyncCleanup(host.aclose, grace=0.5)

        parent.send('run two workers')
        parent_task = host.start_parent()

        # Worker 1 asks for file_write approval and releases the sole slot; worker 2 takes it.
        await asyncio.wait_for(second_started.wait(), 3)
        first_id = records[0]['id']
        worker1 = host.controllers[first_id]
        worker1_out = Path(self.store.workspace(worker1.session)) / 'out.txt'
        await self.wait_until(lambda: worker1.approval is not None)

        # Approve worker 1 through ApprovalFacade; it closes approval and parks in DelegationHost.resume().
        parent.plugins = type(parent.plugins)(type('A', (), {
            'items': {},
            'specs': (PluginSpec('test.workers', approval_children=lambda: (worker1,)),),
        })())
        facade = ApprovalFacade(parent)
        pending = facade.pending()
        self.assertEqual(len(pending), 1)
        facade.decide(pending[0]['approval']['id'], True)
        await self.wait_until(lambda: worker1.approval is None)
        await asyncio.sleep(0.02)
        self.assertFalse(worker1_out.exists())

        # Cancel worker 1 while parked in resume(), then release worker 2.
        host.cancel_child(first_id)
        await asyncio.wait_for(asyncio.shield(host.tasks[first_id]), 3)
        release_second.set()
        await asyncio.wait_for(parent_task, 3)

        self.assertFalse(worker1_out.exists())
        self.assertFalse((self.root / 'out.txt').exists())
        attempt = self.store.delegation_attempts(first_id)[-1]
        self.assertEqual(attempt['status'], 'cancelled')
        calls = self.store.calls(attempt['child_run_id'])
        self.assertEqual(calls[0]['state'], 'not_started')
        self.assertIsNone(calls[0]['intent_seq'])
        await host.aclose(grace=0.5)
        self.assertEqual(host._workers._value, 1)

    # --- 2. Stop / steer priority vs max_steps ---

    async def test_last_step_stop_during_generation_cancels_not_budget_exceeded(self):
        started = asyncio.Event()

        async def slow_model(request):
            started.set()
            await asyncio.Event().wait()

        ctrl = self.make_controller([slow_model], max_steps=1)
        ctrl.send('work')
        task = asyncio.create_task(ctrl.drain())
        await asyncio.wait_for(started.wait(), 2)
        ctrl.stop()
        await asyncio.wait_for(task, 2)

        run = self.store.run(ctrl.last_run)
        self.assertEqual((run['status'], run['end_reason']), ('cancelled', 'user_stop'))
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

    async def test_last_step_stop_and_steer_in_before_request_hook(self):
        # Case A: stop inside model.before_request hook at max_steps=1 -> 0 model calls, cancelled.
        async def stop_hook(event, ctx):
            ctrl.stop()
            return Pass()

        plugin = PluginSpec(
            'test.stop_hook',
            hooks=(HookBinding(HookSpec('test.stop_before_req', ('model.before_request',)), stop_hook),),
        )
        ctrl = self.make_controller([ModelReply('unreachable')], max_steps=1, plugins=(plugin,))
        ctrl.send('work')
        await asyncio.wait_for(ctrl.drain(), 2)

        self.assertEqual(len(ctrl.model.requests), 0)
        run = self.store.run(ctrl.last_run)
        self.assertEqual((run['status'], run['end_reason']), ('cancelled', 'user_stop'))

        # Case B: steer inside model.before_request hook at max_steps=1 -> does not burn step, completes in 1 request.
        self.session = self.store.create_session(self.root)
        steered = False

        async def steer_once(event, ctx):
            nonlocal steered
            if not steered:
                steered = True
                ctrl2.send('updated goal', steer=True)
            return Pass()

        plugin2 = PluginSpec(
            'test.steer_hook',
            hooks=(HookBinding(HookSpec('test.steer_before_req', ('model.before_request',)), steer_once),),
        )
        ctrl2 = self.make_controller([ModelReply('done with updated goal')], max_steps=1, plugins=(plugin2,))
        ctrl2.send('initial goal')
        await asyncio.wait_for(ctrl2.drain(), 2)

        self.assertEqual(len(ctrl2.model.requests), 1)
        self.assertIn('updated goal', str(ctrl2.model.requests[0].messages))
        self.assertEqual(self.store.run(ctrl2.last_run)['status'], 'completed')

    async def test_last_step_stop_in_tool_gap_and_before_finish_hook_cancels(self):
        # Case A: max_steps=1, stop during tool.after_execute -> cancelled, not BudgetExceeded.
        async def ro(args, ctx):
            return ToolResult({'ok': True}, effect='none')

        async def stop_after_tool(event, ctx):
            ctrl.stop()
            return Pass()

        plugin = PluginSpec(
            'test.after_tool_stop',
            hooks=(HookBinding(HookSpec('test.after_stop', ('tool.after_execute',)), stop_after_tool),),
        )
        ctrl = self.make_controller(
            [ModelReply(calls=(ToolCall('t1', 'ro', {}), ToolCall('t2', 'ro', {})))],
            [Tool('ro', ro, may_have_effect=False)],
            max_steps=1,
            plugins=(plugin,),
        )
        ctrl.send('work')
        await asyncio.wait_for(ctrl.drain(), 2)
        run = self.store.run(ctrl.last_run)
        self.assertEqual((run['status'], run['end_reason']), ('cancelled', 'user_stop'))
        self.assertEqual([c['state'] for c in self.store.calls(ctrl.last_run)], ['succeeded', 'not_started'])

        # Case B: max_steps=1, stop inside run.before_finish hook -> cancelled, not BudgetExceeded.
        self.session = self.store.create_session(self.root)

        async def stop_before_finish(event, ctx):
            ctrl2.stop()
            return Pass()

        plugin2 = PluginSpec(
            'test.before_finish_stop',
            hooks=(HookBinding(HookSpec('test.finish_stop', ('run.before_finish',)), stop_before_finish),),
        )
        ctrl2 = self.make_controller([ModelReply('final text')], max_steps=1, plugins=(plugin2,))
        ctrl2.send('work')
        await asyncio.wait_for(ctrl2.drain(), 2)
        run2 = self.store.run(ctrl2.last_run)
        self.assertEqual((run2['status'], run2['end_reason']), ('cancelled', 'user_stop'))

    async def test_unbounded_pre_step_steer_loop_hits_idle_guardrail(self):
        counter = 0

        async def always_steer(event, ctx):
            nonlocal counter
            counter += 1
            ctrl.send(f'steer {counter}', steer=True)
            return Pass()

        plugin = PluginSpec(
            'test.loop_steer',
            hooks=(HookBinding(HookSpec('test.loop_steer_hook', ('model.before_request',)), always_steer),),
        )
        ctrl = self.make_controller([ModelReply('unreachable')], max_steps=1, plugins=(plugin,))
        ctrl.send('work')
        await asyncio.wait_for(ctrl.drain(), 3)

        run = self.store.run(ctrl.last_run)
        self.assertEqual(run['status'], 'failed')
        self.assertIn('BudgetExceeded', run['end_reason'])
        self.assertEqual(len(ctrl.model.requests), 0)

    # --- 3. All stop paths consume stop input (no phantom queued stop rows) ---

    async def test_stop_in_checkpoint_and_inflight_tools_applies_stop_input(self):
        # Case A: checkpoint callback triggers stop.
        async def on_checkpoint(run, payload):
            ctrl.stop()

        async def ro(args, ctx):
            return ToolResult({'ok': True}, effect='none')

        ctrl = self.make_controller(
            [ModelReply(calls=(ToolCall('t1', 'ro', {}),)), ModelReply('second')],
            [Tool('ro', ro, may_have_effect=False)],
            checkpoint_steps=1,
            on_checkpoint=on_checkpoint,
        )
        ctrl.send('work')
        await asyncio.wait_for(ctrl.drain(), 2)
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'cancelled')
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

        # Case B: serial in-flight tool cancelled by stop.
        self.session = self.store.create_session(self.root)
        started = asyncio.Event()

        async def slow(args, ctx):
            started.set()
            await asyncio.Event().wait()

        ctrl2 = self.make_controller(
            [ModelReply(calls=(ToolCall('t1', 'slow', {}),))],
            [Tool('slow', slow, may_have_effect=True)],
        )
        ctrl2.send('work')
        task2 = asyncio.create_task(ctrl2.drain())
        await asyncio.wait_for(started.wait(), 2)
        ctrl2.stop()
        await asyncio.wait_for(task2, 2)
        self.assertEqual(self.store.run(ctrl2.last_run)['status'], 'needs_review')
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

        # Case C: parallel read-only in-flight tools cancelled by stop.
        self.session = self.store.create_session(self.root)
        ro_started = asyncio.Event()

        async def slow_ro(args, ctx):
            ro_started.set()
            await asyncio.Event().wait()

        ctrl3 = self.make_controller(
            [ModelReply(calls=(ToolCall('r1', 'slow_ro', {}), ToolCall('r2', 'slow_ro', {})))],
            [Tool('slow_ro', slow_ro, may_have_effect=False, concurrent_safe=True)],
        )
        ctrl3.send('work')
        task3 = asyncio.create_task(ctrl3.drain())
        await asyncio.wait_for(ro_started.wait(), 2)
        ctrl3.stop()
        await asyncio.wait_for(task3, 2)
        self.assertEqual(self.store.run(ctrl3.last_run)['status'], 'cancelled')
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

    # --- 4. Execution budget pause boundary & notification timeout protection ---

    async def test_approval_and_question_notifications_bounded_by_execution_timeout(self):
        # Approval open and close notifications must be bounded by run timeout, while human wait still pauses it.
        for delay_on in ('open', 'close'):
            with self.subTest(kind='approval', delay_on=delay_on):
                self.session = self.store.create_session(self.root)
                executed = []

                async def write_op(args, ctx):
                    executed.append(args)
                    return ToolResult({'ok': True}, effect='confirmed')

                async def on_approval(pending):
                    if (delay_on == 'open' and pending is not None) or (delay_on == 'close' and pending is None):
                        await asyncio.sleep(0.3)

                ctrl = self.make_controller(
                    [ModelReply(calls=(ToolCall('c1', 'write_op', {}),)), ModelReply('done')],
                    [Tool('write_op', write_op, requires_approval=True, may_have_effect=True)],
                    approval_mode='ask',
                    timeout=0.06,
                    question_timeout=0.5,
                    on_approval=on_approval,
                )
                ctrl.send('work')
                t0 = asyncio.get_running_loop().time()
                task = asyncio.create_task(ctrl.drain())
                if delay_on == 'close':
                    await self.wait_until(lambda: ctrl.approval is not None)
                    ctrl.decide_approval(ctrl.approval['id'], True)
                await asyncio.wait_for(task, 2)
                elapsed = asyncio.get_running_loop().time() - t0

                self.assertLess(elapsed, 0.25)
                self.assertEqual(executed, [])
                run = self.store.run(ctrl.last_run)
                self.assertEqual(run['status'], 'failed')
                self.assertIn('TimeoutError', run['end_reason'])

        # Question open/close notifications are also bounded by run timeout.
        for delay_on in ('open', 'close'):
            with self.subTest(kind='question', delay_on=delay_on):
                self.session = self.store.create_session(self.root)

                async def on_question(question):
                    if (delay_on == 'open' and question is not None) or (delay_on == 'close' and question is None):
                        await asyncio.sleep(0.3)

                ctrl = self.make_controller(
                    [ModelReply(calls=(ToolCall('q1', 'ask_user', {'question': 'which?'}),)), ModelReply('done')],
                    timeout=0.06,
                    question_timeout=0.5,
                    on_question=on_question,
                )
                ctrl.send('work')
                t0 = asyncio.get_running_loop().time()
                task = asyncio.create_task(ctrl.drain())
                if delay_on == 'close':
                    await self.wait_until(lambda: ctrl.question is not None)
                    ctrl.answer(ctrl.question['id'], 'opt A')
                await asyncio.wait_for(task, 2)
                elapsed = asyncio.get_running_loop().time() - t0

                self.assertLess(elapsed, 0.25)
                run = self.store.run(ctrl.last_run)
                self.assertEqual(run['status'], 'failed')
                self.assertIn('TimeoutError', run['end_reason'])

        # Human decision thinking time still pauses execution timeout.
        self.session = self.store.create_session(self.root)
        ctrl_ok = self.make_controller(
            [ModelReply(calls=(ToolCall('c1', 'write_op', {}),)), ModelReply('done')],
            [Tool('write_op', lambda a, c: asyncio.sleep(0, result=ToolResult({'ok': True}, effect='confirmed')),
                  requires_approval=True, may_have_effect=True)],
            approval_mode='ask',
            timeout=0.4,
            question_timeout=2.0,
        )
        ctrl_ok.send('work')
        task_ok = asyncio.create_task(ctrl_ok.drain())
        await self.wait_until(lambda: ctrl_ok.approval is not None)
        # Check the actual deadline as well as waiting past the original budget.
        self.assertIsNone(ctrl_ok._execution_timeout.when())
        await asyncio.sleep(0.55)
        ctrl_ok.decide_approval(ctrl_ok.approval['id'], True)
        await asyncio.wait_for(task_ok, 2)
        self.assertEqual(self.store.run(ctrl_ok.last_run)['status'], 'completed')

    async def test_approval_close_callback_error_still_restores_execution_budget(self):
        seen_when_during_close = []

        async def write_op(args, ctx):
            return ToolResult({'ok': True}, effect='confirmed')

        async def bad_close(pending):
            if pending is None:
                seen_when_during_close.append(ctrl._execution_timeout.when())
                raise RuntimeError('close notify boom')

        ctrl = self.make_controller(
            [ModelReply(calls=(ToolCall('c1', 'write_op', {}),)), ModelReply('done')],
            [Tool('write_op', write_op, requires_approval=True, may_have_effect=True)],
            approval_mode='ask',
            timeout=5.0,
            on_approval=bad_close,
        )
        ctrl.send('work')
        task = asyncio.create_task(ctrl.drain())
        await self.wait_until(lambda: ctrl.approval is not None)
        ctrl.decide_approval(ctrl.approval['id'], True)
        await asyncio.wait_for(task, 2)

        self.assertEqual(len(seen_when_during_close), 1)
        self.assertIsNotNone(seen_when_during_close[0])
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'failed')
        self.assertIn('close notify boom', self.store.run(ctrl.last_run)['end_reason'])

    # --- 5. Recovery & desktop_recovery consistency on recoverable code_run timeout ---

    def test_recover_and_recovery_status_exclude_recoverable_code_run_timeout(self):
        # Matrix across dispatch(), unresolved_reviews(), sessions(), recover(), and desktop_recovery:
        # ONLY strict JSON boolean true with reason='timeout' qualifies; false/missing/null/1 must stay conservative.
        cases = [
            ('bool_true', {'reason': 'timeout', 'process_tree_terminated': True}, True),
            ('bool_false', {'reason': 'timeout', 'process_tree_terminated': False}, False),
            ('missing_flag', {'reason': 'timeout'}, False),
            ('null_flag', {'reason': 'timeout', 'process_tree_terminated': None}, False),
            ('int_one', {'reason': 'timeout', 'process_tree_terminated': 1}, False),
            ('non_timeout', {'reason': 'tool_failed', 'process_tree_terminated': True}, False),
        ]
        for label, payload, expect_recoverable in cases:
            with self.subTest(case=label):
                ws = self.root / f'ws_{label}'
                ws.mkdir()
                self.session = self.store.create_session(ws)
                self.store.enqueue(self.session, f'run {label}')
                run = self.store.claim(self.session)
                step = self.store.start_step(run, {})
                self.store.commit_reply(
                    step,
                    ModelReply(calls=(
                        ToolCall('c1', 'code_run', {'script': 'sleep'}),
                        ToolCall('c2', 'file_read', {'path': 'a'}),
                    )),
                    {'code_run': '1', 'file_read': '1'},
                )
                calls = self.store.calls(run)
                self.store.dispatch(calls[0]['id'], may_have_effect=True)
                self.store.result(calls[0]['id'], 'failed', 'unknown', payload)

                if expect_recoverable:
                    # Subsequent dispatch is allowed, and crash while readonly is in-flight recovers as interrupted.
                    self.store.dispatch(calls[1]['id'], may_have_effect=False)
                    self.assertEqual(self.store.unresolved_reviews(self.session), [])
                    sess_row = self.store._session_summaries(session=self.session)[0]
                    self.assertEqual(sess_row['unresolved_reviews'], [])
                    self.assertEqual(self._latest_recovery()['unknown_calls']['count'], 0)
                    self.assertEqual(self.store.recover(), [run])
                    self.assertEqual(self.store.run(run)['status'], 'interrupted')
                    self.assertEqual(self.store.unresolved_reviews(self.session), [])
                    self.assertEqual(self._latest_recovery()['unknown_calls']['count'], 0)
                else:
                    # Must conservatively block subsequent dispatch, surface in reviews, and recover as needs_review.
                    with self.assertRaisesRegex(ValueError, 'uncertain result'):
                        self.store.dispatch(calls[1]['id'], may_have_effect=True)
                    self.assertEqual(self.store.unresolved_reviews(self.session), [run])
                    sess_row = self.store._session_summaries(session=self.session)[0]
                    self.assertEqual(sess_row['unresolved_reviews'], [run])
                    self.assertEqual(self._latest_recovery()['unknown_calls']['count'], 1)
                    self.assertEqual(self.store.recover(), [run])
                    self.assertEqual(self.store.run(run)['status'], 'needs_review')
                    self.assertEqual(self.store.unresolved_reviews(self.session), [run])
                    self.assertEqual(self._latest_recovery()['unknown_calls']['count'], 1)

                # Also verify project.entry.continuation_prompt enforces the exact same strict JSON-boolean rule.
                from nova.project.entry import continuation_prompt
                proj = self.store.create_project(ws, f'proj {label}', ['done'], source='user', reason='test')
                self.store.add_work_item(proj['id'], proj['version'], 'item', ['done'], source='user', reason='test')
                self.store.bind_project(self.session, proj['id'])
                if expect_recoverable:
                    prompt = continuation_prompt(self.store, self.session)
                    self.assertIn('proj', prompt)
                else:
                    with self.assertRaisesRegex(ValueError, 'Review unknown effects'):
                        continuation_prompt(self.store, self.session)

    # --- 6. Structural收口 contracts: PreparedCall & AutomationTools without Controller bind ---

    async def test_prepared_call_dataclass_and_automation_session_without_bind(self):
        async def ping(args, ctx):
            return ToolResult({'pong': True}, effect='none')

        ctrl = self.make_controller([], [Tool('ping', ping, may_have_effect=False)])
        self.store.enqueue(self.session, 'ping')
        run = self.store.claim(self.session)
        ctrl.active = run
        ctrl._hook_runner = None
        from nova.core.hooks import HookRunner
        ctrl._hook_runner = HookRunner(self.store, self.session, ctrl.hooks, ctrl._stop)
        reply = ModelReply(calls=(ToolCall('p1', 'ping', {}),))
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, reply, {'ping': '1'})
        call = self.store.calls(run)[0]
        req = ModelRequest('r1', (), ctrl._schemas(), session_id=self.session)
        ctx = ToolContext(self.root, ctrl._stop, run_id=run)

        status, prepared = await prepare_tool_call(ctrl, run, call, reply, req, ctx, 12000, 1)
        self.assertEqual(status, 'ready')
        self.assertIsInstance(prepared, PreparedCall)
        self.assertEqual(prepared.tool.name, 'ping')
        self.assertEqual(prepared.output_limit, 12000)

        # AutomationTools constructed with explicit session does not require Controller.bind().
        auto = AutomationTools(self.store, session=self.session)
        self.assertIsNone(auto.describe().bind)
        drafted = await auto.draft({
            'spec': {'name': 'Daily check', 'prompt': 'Check', 'kind': 'interval', 'interval': 60, 'mode': 'remind'},
        }, None)
        self.assertFalse(drafted['task']['spec']['enabled'])
        listed = await auto.list_tasks({}, None)
        self.assertEqual(len(listed['tasks']), 1)

    # --- 7. Review follow-up regressions: 5-way tool stop, close-wait stop, malformed JSON ---

    async def test_external_stop_settles_stop_input_across_all_five_tool_outcomes(self):
        cases = [
            ('effect_none', False, 'cancelled'),
            ('effect_confirmed', True, 'cancelled'),
            ('effect_unknown', True, 'needs_review'),
            ('runtime_error', True, 'needs_review'),
            ('cancelled_error', True, 'needs_review'),
        ]
        for mode, may_have_effect, expected_status in cases:
            with self.subTest(mode=mode):
                ws = self.root / f'ws_stop_{mode}'
                ws.mkdir()
                self.session = self.store.create_session(ws)
                entered = asyncio.Event()
                second_ran = []

                async def first_tool(args, ctx):
                    entered.set()
                    if mode == 'cancelled_error':
                        await asyncio.Event().wait()
                    # Observe external stop via ctx.cancelled (just like tools/execution.py does).
                    await ctx.cancelled.wait()
                    if mode == 'effect_none':
                        return ToolResult({'ok': True}, effect='none')
                    if mode == 'effect_confirmed':
                        return ToolResult({'ok': True}, effect='confirmed')
                    if mode == 'effect_unknown':
                        return ToolResult({'reason': 'cancelled'}, success=False, effect='unknown')
                    raise RuntimeError('tool failed after stop')

                async def second_tool(args, ctx):
                    second_ran.append(args)
                    return ToolResult({'ok': True}, effect='none')

                ctrl = self.make_controller(
                    [ModelReply(calls=(
                        ToolCall('c1', 'first_tool', {}),
                        ToolCall('c2', 'second_tool', {}),
                    )), ModelReply('unreachable')],
                    [
                        Tool('first_tool', first_tool, may_have_effect=may_have_effect),
                        Tool('second_tool', second_tool, may_have_effect=False),
                    ],
                )
                ctrl.send('run tools')
                task = asyncio.create_task(ctrl.drain())
                await asyncio.wait_for(entered.wait(), 2)
                ctrl.stop()
                await asyncio.wait_for(task, 2)

                self.assertEqual(second_ran, [])
                run = self.store.run(ctrl.last_run)
                self.assertEqual(run['status'], expected_status)
                calls = self.store.calls(ctrl.last_run)
                self.assertEqual(calls[1]['state'], 'not_started')
                if mode == 'effect_unknown':
                    self.assertEqual((calls[0]['state'], calls[0]['effect']), ('failed', 'unknown'))
                elif mode == 'runtime_error':
                    self.assertEqual((calls[0]['state'], calls[0]['effect']), ('failed', 'unknown'))
                elif mode == 'cancelled_error':
                    self.assertEqual((calls[0]['state'], calls[0]['effect']), ('unknown', 'unknown'))
                else:
                    self.assertEqual(calls[0]['state'], 'succeeded')
                stop_inputs = [i for i in self.store.inputs(self.session) if i['kind'] == 'stop']
                self.assertEqual([i['state'] for i in stop_inputs], ['applied'])
                self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

    async def test_approval_close_blocked_after_stop_cancels_cleanly_while_runtime_error_surfaces(self):
        # Case A: close callback blocks after stop -> interrupted promptly and settles as cancelled/user_stop.
        executed = []

        async def write_op(args, ctx):
            executed.append(args)
            return ToolResult({'ok': True}, effect='confirmed')

        async def blocked_close(pending):
            if pending is None:
                ctrl.stop()
                await asyncio.sleep(0.5)

        ctrl = self.make_controller(
            [ModelReply(calls=(ToolCall('c1', 'write_op', {}),)), ModelReply('done')],
            [Tool('write_op', write_op, requires_approval=True, may_have_effect=True)],
            approval_mode='ask',
            timeout=0.08,
            on_approval=blocked_close,
        )
        ctrl.send('work')
        t0 = asyncio.get_running_loop().time()
        task = asyncio.create_task(ctrl.drain())
        await self.wait_until(lambda: ctrl.approval is not None)
        ctrl.decide_approval(ctrl.approval['id'], True)
        await asyncio.wait_for(task, 2)
        elapsed = asyncio.get_running_loop().time() - t0

        self.assertLess(elapsed, 0.25)
        self.assertEqual(executed, [])
        run = self.store.run(ctrl.last_run)
        self.assertEqual((run['status'], run['end_reason']), ('cancelled', 'user_stop'))
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

        # Case B: close callback raises real RuntimeError after stop -> tool still blocked, failure not masked.
        self.session = self.store.create_session(self.root)
        executed2 = []

        async def write_op2(args, ctx):
            executed2.append(args)
            return ToolResult({'ok': True}, effect='confirmed')

        async def crashing_close(pending):
            if pending is None:
                ctrl2.stop()
                raise RuntimeError('host callback crashed')

        ctrl2 = self.make_controller(
            [ModelReply(calls=(ToolCall('c1', 'write_op', {}),)), ModelReply('done')],
            [Tool('write_op', write_op2, requires_approval=True, may_have_effect=True)],
            approval_mode='ask',
            timeout=2.0,
            on_approval=crashing_close,
        )
        ctrl2.send('work')
        task2 = asyncio.create_task(ctrl2.drain())
        await self.wait_until(lambda: ctrl2.approval is not None)
        ctrl2.decide_approval(ctrl2.approval['id'], True)
        await asyncio.wait_for(task2, 2)

        self.assertEqual(executed2, [])
        run2 = self.store.run(ctrl2.last_run)
        self.assertEqual(run2['status'], 'failed')
        self.assertIn('host callback crashed', run2['end_reason'])
        self.assertEqual(self._latest_recovery()['inputs']['queued'], 0)

    def test_malformed_result_json_is_handled_conservatively_without_query_error(self):
        from nova.project.entry import continuation_prompt

        for label, raw_json in (('malformed', '{not-json'), ('sql_null', None)):
            with self.subTest(case=label):
                ws = self.root / f'ws_badjson_{label}'
                ws.mkdir()
                self.session = self.store.create_session(ws)
                self.store.enqueue(self.session, f'run {label}')
                run = self.store.claim(self.session)
                step = self.store.start_step(run, {})
                self.store.commit_reply(
                    step,
                    ModelReply(calls=(
                        ToolCall('c1', 'code_run', {'script': 'sleep'}),
                        ToolCall('c2', 'file_write', {'path': 'x.txt', 'content': 'y'}),
                    )),
                    {'code_run': '1', 'file_write': '1'},
                )
                calls = self.store.calls(run)
                self.store.dispatch(calls[0]['id'], may_have_effect=True)
                self.store.result(calls[0]['id'], 'failed', 'unknown', {'reason': 'timeout'})
                # Corrupt result_json directly in SQLite to verify queries do not raise malformed JSON errors.
                with self.store.transaction():
                    self.store.db.execute(
                        'UPDATE calls SET result_json=? WHERE id=?',
                        (raw_json, calls[0]['id']),
                    )

                with self.assertRaisesRegex(ValueError, 'uncertain result'):
                    self.store.dispatch(calls[1]['id'], may_have_effect=True)
                self.assertEqual(self.store.unresolved_reviews(self.session), [run])
                self.assertEqual(self.store._session_summaries(session=self.session)[0]['unresolved_reviews'], [run])
                self.assertEqual(self._latest_recovery()['unknown_calls']['count'], 1)
                self.assertEqual(self.store.recover(), [run])
                self.assertEqual(self.store.run(run)['status'], 'needs_review')
                self.assertEqual(self._latest_recovery()['unknown_calls']['count'], 1)

                proj = self.store.create_project(ws, f'proj {label}', ['done'], source='user', reason='test')
                self.store.add_work_item(proj['id'], proj['version'], 'item', ['done'], source='user', reason='test')
                self.store.bind_project(self.session, proj['id'])
                with self.assertRaisesRegex(ValueError, 'Review unknown effects'):
                    continuation_prompt(self.store, self.session)


if __name__ == '__main__':
    unittest.main()
