"""Event-driven scheduler regressions; no providers, network or paid calls."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, ReadonlyProfile
from nova.delegation.host import DelegationHost
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class HostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.session = self.store.create_session(self.tmp.name)
        from nova.project.delegation import ProjectWorkContext
        self.service = DelegationService(
            self.store, [ReadonlyProfile('research', 'fake')],
            parent_tools=lambda _: READ_TOOLS, budget_scope=lambda _: 'test',
            work_context=ProjectWorkContext(self.store))
        self.started = asyncio.Queue()
        self.release = asyncio.Event()
        self.models = []
        self.records = []
        self.active_requests = self.peak = 0
        self.count = 3
        self.ready = asyncio.Event()

    async def asyncTearDown(self):
        if hasattr(self, 'host'):
            await self.host.aclose(grace=0.2)
        self.store.close()
        self.tmp.cleanup()

    async def test_admission_lease_rejects_duplicate_and_closes_idempotently(self):
        parent = Controller(self.store, self.session, self.model(AsyncMock()), Registry())
        slots = asyncio.Semaphore(2)
        claim = lambda session, input_id=None: None
        binding = parent.bind_admission(model_slots=slots, claim_next=claim)
        self.assertIs(parent.model_slots, slots)
        self.assertIs(parent.claim_next, claim)
        with self.assertRaisesRegex(ValueError, 'already belongs'):
            parent.bind_admission(model_slots=slots)
        binding.close()
        self.assertIsNone(parent.model_slots)
        self.assertIsNone(parent.claim_next)
        replacement = parent.bind_admission(model_slots=slots)
        binding.close()
        self.assertIs(parent.model_slots, slots)
        replacement.close()
        self.assertIsNone(parent.model_slots)

    async def test_host_construction_failure_does_not_bind_parent(self):
        parent = Controller(self.store, self.session, self.model(AsyncMock()), Registry())
        with patch('nova.delegation.host.ExecutionHost.register', side_effect=RuntimeError('register failed')):
            with self.assertRaisesRegex(RuntimeError, 'register failed'):
                DelegationHost(self.service, parent)
        self.assertIsNone(parent.model_slots)
        self.assertIsNone(parent.claim_next)
        host = DelegationHost(self.service, parent)
        await host.aclose()
        self.assertIsNone(parent.model_slots)

    async def test_host_shutdown_failure_releases_admission(self):
        parent = Controller(self.store, self.session, self.model(AsyncMock()), Registry())
        host = DelegationHost(self.service, parent)
        with patch.object(host, '_shutdown', AsyncMock(side_effect=RuntimeError('shutdown failed'))):
            with self.assertRaisesRegex(RuntimeError, 'shutdown failed'):
                await host.aclose()
        self.assertIsNone(parent.model_slots)
        self.assertIsNone(parent.claim_next)
        binding = parent.bind_admission(model_slots=asyncio.Semaphore(1))
        binding.close()

    async def test_cancelled_close_waits_for_shutdown_before_releasing(self):
        parent = Controller(self.store, self.session, self.model(AsyncMock()), Registry())
        host = DelegationHost(self.service, parent)
        entered, release = asyncio.Event(), asyncio.Event()

        async def shutdown(grace):
            entered.set()
            await release.wait()

        with patch.object(host, '_shutdown', shutdown):
            closing = asyncio.create_task(host.aclose())
            await asyncio.wait_for(entered.wait(), 1)
            closing.cancel()
            await asyncio.sleep(0)
            self.assertIsNotNone(parent.model_slots)
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await closing
        self.assertIsNone(parent.model_slots)
        self.assertIsNone(parent.claim_next)

    def model(self, generate):
        class Model:
            aclose = AsyncMock()
        result = Model()
        result.generate = generate
        self.models.append(result)
        return result

    def setup_host(self, *, workers=2, requests=2, pending=128, wait=True,
                   report='child report'):
        replies = iter([ModelReply(calls=tuple(
            ToolCall(f'spawn-{i}', 'subagent_run', {'task': f'research {i}', 'profile': 'research'}) for i in range(self.count))
            + (ToolCall('join', 'join', {}),)), ModelReply('parent done')])
        async def parent_generate(request):
            return next(replies)

        async def child_generate(request):
            self.active_requests += 1
            self.peak = max(self.peak, self.active_requests)
            await self.started.put(request.session_id)
            try:
                await self.release.wait()
                return ModelReply(report)
            finally:
                self.active_requests -= 1

        async def launch(args, ctx):
            record = self.service.create(origin_run_id=ctx.run_id, origin_call_id=ctx.call_id,
                                         task=args['task'], profile=args['profile'])
            self.records.append(record)
            if len(self.records) == 1 and hasattr(self, 'before_start'):
                self.before_start(record)
            self.host.start_child(record['id'], self.model(child_generate))
            return {'delegation_id': record['id']}

        async def join(args, ctx):
            self.ready.set()
            if wait:
                await self.host.wait()
            else:
                await self.release.wait()
            return {'ok': True}

        self.parent = Controller(self.store, self.session, self.model(parent_generate),
                                 Registry([Tool('subagent_run', launch, may_have_effect=False),
                                           Tool('join', join, may_have_effect=False)]))
        self.host = DelegationHost(self.service, self.parent, max_workers=workers,
                                   max_requests=requests, max_pending=pending)
        self.parent.send('research')
        return self.host.start_parent()

    async def entered(self, n):
        for _ in range(n):
            await asyncio.wait_for(self.started.get(), 2)

    def bind_project_work(self):
        project = self.store.create_project(self.tmp.name, 'Research', ['Evidence'],
                                            source='test', reason='fixture')
        attempts = []
        for record in self.records:
            item = self.store.add_work_item(project['id'], project['version'],
                'Inspect', ['Evidence'], source='test', reason='fixture')
            attempt = self.store.claim_work_item(item['id'], item['version'], project['version'],
                owner='test', session_id=self.session, run_id=record['origin_run_id'],
                source='test', reason='fixture')
            self.store.bind_work_delegation(attempt['id'], record['id'])
            attempts.append(attempt['id'])
        return attempts

    def result_mail_count(self):
        return self.store.db.execute(
            "SELECT COUNT(*) FROM mailbox_envelopes WHERE kind='result'").fetchone()[0]

    async def test_recover_unclaimed_cancel_and_start_failure(self):
        from nova.delegation.settlement import recover_project_settlements
        task = self.setup_host(workers=1)
        await asyncio.wait_for(self.ready.wait(), 2)
        attempts = self.bind_project_work()
        for record in self.records[1:]:
            binding = self.store.db.execute(
                'SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (record['id'],)).fetchone()
            self.store.cancel_input(record['child_session_id'], binding[0])
        self.store.fail_delegation_start(self.records[2]['id'], 'construction failed')
        for record in self.records[1:]:
            self.host.cancel_child(record['id'])
        self.release.set()
        await asyncio.wait_for(task, 3)
        del self.host
        self.store.close()
        self.store = Store(Path(self.tmp.name) / 'state.db')
        states = recover_project_settlements(self.store)
        self.assertEqual(states[self.records[1]['id']]['execution_status'], 'cancelled')
        self.assertEqual(states[self.records[2]['id']]['execution_status'], 'failed')
        self.assertEqual(self.store.work_attempt(attempts[1])['state'], 'blocked')
        self.assertEqual(self.store.work_attempt(attempts[2])['state'], 'blocked')

    async def test_settlement_receipt_and_ledger_rollback_then_recover_after_reopen(self):
        from nova.delegation.settlement import recover_project_settlements
        task = self.setup_host(workers=3)
        await asyncio.wait_for(self.ready.wait(), 2)
        attempts = self.bind_project_work()
        event = self.store._event

        def fail_receipt(session, run, kind, value):
            if kind == 'delegation_settlement' and value['settled']:
                raise OSError('receipt unavailable')
            return event(session, run, kind, value)

        with patch.object(self.store, '_event', side_effect=fail_receipt):
            self.release.set()
            await asyncio.wait_for(task, 3)
            for record, attempt in zip(self.records, attempts):
                self.assertFalse(self.host.finalization(record['id'])['settled'])
                self.assertEqual(self.store.work_attempt(attempt)['state'], 'active')
                state = self.host.settlement.state(record['id'],
                    self.store.delegation_attempts(record['id'])[-1]['child_run_id'])
                self.assertIn('receipt unavailable', state['error'])
        del self.host
        self.store.close()
        self.store = Store(Path(self.tmp.name) / 'state.db')
        result = recover_project_settlements(self.store)
        self.assertEqual(len(result), 3)
        self.assertTrue(all(v['settled'] for v in result.values()))
        count = self.store.db.execute("SELECT COUNT(*) FROM events WHERE kind='delegation_settlement'").fetchone()[0]
        self.assertEqual(recover_project_settlements(self.store), result)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM events WHERE kind='delegation_settlement'").fetchone()[0], count)
        for attempt in attempts:
            value = self.store.work_attempt(attempt)
            self.assertEqual(value['state'], 'active')
            self.assertNotEqual(self.store.work_item(value['item_id'])['state'], 'accepted')

    async def test_finalization_failures_are_independent_and_recover_without_rerun(self):
        task = self.setup_host(workers=3)
        await asyncio.wait_for(self.ready.wait(), 2)
        attempts = self.bind_project_work()
        first, second, third = [r['id'] for r in self.records]
        send = self.store.send_delegation_message
        settle = self.store.settle_work_delegation
        from nova.delegation.report import report_page

        def fail_delivery(ident, **kwargs):
            if ident == first and kwargs['kind'] == 'result':
                raise ValueError('delivery unavailable')
            return send(ident, **kwargs)

        def fail_settlement(ident, status):
            if ident == second:
                raise ValueError('settlement unavailable')
            return settle(ident, status)

        def fail_summary(store, ident, **kwargs):
            if ident == third:
                raise ValueError('summary unavailable')
            return report_page(store, ident, **kwargs)

        with patch.object(self.store, 'send_delegation_message', side_effect=fail_delivery), \
             patch.object(self.store, 'settle_work_delegation', side_effect=fail_settlement), \
             patch('nova.delegation.report.report_page', side_effect=fail_summary):
            self.release.set()
            await asyncio.wait_for(task, 3)
            reports = await self.host.wait()
            self.assertEqual([r['status'] for r in reports], ['completed'] * 3)
            self.assertIn('delivery unavailable', reports[0]['finalization']['errors']['delivered'])
            self.assertIn('settlement unavailable', reports[1]['finalization']['errors']['settled'])
            self.assertIn('summary unavailable', reports[2]['finalization']['errors']['delivered'])
            self.assertEqual([self.store.work_attempt(a)['state'] for a in attempts],
                             ['active', 'active', 'active'])
            for record in self.records:
                self.assertIn('child report', report_page(self.store, record['id'])['text'])
        reports = await self.host.wait()
        self.assertTrue(all(r['finalization'] == {'delivered': True, 'settled': True, 'errors': {}}
                            for r in reports))
        self.assertEqual([self.store.work_attempt(a)['state'] for a in attempts], ['active'] * 3)
        self.assertEqual(self.result_mail_count(), 3)
        self.assertEqual(len(self.store.runs(self.session)), 1)
        self.assertEqual(sum(len(self.store.runs(r['child_session_id'])) for r in self.records), 3)

    async def test_committed_finalization_retries_do_not_duplicate_effects(self):
        task = self.setup_host(workers=3)
        await asyncio.wait_for(self.ready.wait(), 2)
        attempts = self.bind_project_work()
        first = self.records[0]['id']
        send = self.store.send_delegation_message
        settle = self.store.settle_work_delegation

        def committed_delivery(ident, **kwargs):
            result = send(ident, **kwargs)
            if ident == first and kwargs['kind'] == 'result':
                raise ValueError('delivery committed before error')
            return result

        def committed_settlement(ident, status):
            result = settle(ident, status)
            if ident == first:
                raise ValueError('settlement committed before error')
            return result

        with patch.object(self.store, 'send_delegation_message', side_effect=committed_delivery), \
             patch.object(self.store, 'settle_work_delegation', side_effect=committed_settlement):
            self.release.set()
            await asyncio.wait_for(task, 3)
            self.assertEqual(set(self.host.finalization(first)['errors']), {'delivered', 'settled'})
            self.assertEqual(self.result_mail_count(), 3)
            self.assertEqual(self.store.work_attempt(attempts[0])['state'], 'active')
            version = self.store.work_item(self.store.work_attempt(attempts[0])['item_id'])['version']
        await self.host.wait()
        await self.host.wait()
        self.assertEqual(self.host.finalization(first)['errors'], {})
        self.assertEqual(self.result_mail_count(), 3)
        self.assertEqual(self.store.work_item(self.store.work_attempt(attempts[0])['item_id'])['version'], version)

    async def test_parallel_workers_durable_reports_and_parent_mailbox(self):
        task = self.setup_host()
        await self.entered(2)
        self.assertEqual(self.peak, 2)
        self.assertEqual(sum(bool(self.store.delegation_attempts(r['id']))
                             for r in self.records), 2)
        # Normal foreground still cannot claim while a managed tree is active.
        foreign = self.store.create_session(self.tmp.name)
        self.store.enqueue(foreign, 'unrelated')
        self.assertEqual(self.store.claim_next(foreign).status, 'busy')
        self.release.set()
        await asyncio.wait_for(task, 3)
        reports = await self.host.wait()
        self.assertEqual([r['status'] for r in reports], ['completed'] * 3)
        self.assertEqual(len(self.store.runs(self.session)), 1)
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'completed')
        envelopes = self.store.db.execute("SELECT * FROM mailbox_envelopes WHERE kind='result'").fetchall()
        self.assertEqual(len(envelopes), 3)
        inputs = [self.store.input(self.session, e['input_id']) for e in envelopes]
        self.assertTrue(all(i['state'] == 'applied' for i in inputs))
        self.assertEqual(self.peak, 2)

    async def test_question_releases_worker_slot_and_answer_reenters_limit(self):
        self.count = 2
        original_model = self.model
        created = 0

        def model(generate):
            nonlocal created
            created += 1
            if created == 2:  # First child; the parent model is created first.
                replies = iter([ModelReply(calls=(ToolCall('ask', 'ask_user',
                                                          {'question': 'Which target?'}),))])

                async def ask_first(request):
                    try:
                        return next(replies)
                    except StopIteration:
                        return await generate(request)

                return original_model(ask_first)
            return original_model(generate)

        self.model = model
        task = self.setup_host(workers=1)
        await self.entered(1)  # Second child runs while first waits for the user.
        first = self.records[0]['id']
        question = self.host.questions(first)[0]
        self.assertEqual('waiting_user', self.store.run(
            self.host.controllers[first].active)['status'])
        self.host.answer(first, question['envelope_id'], 'target A', 'answer')
        await asyncio.sleep(0)
        self.assertEqual(1, self.active_requests)
        self.assertEqual(1, self.peak)
        self.assertTrue(self.started.empty())
        self.release.set()
        await asyncio.wait_for(task, 3)
        await self.entered(1)
        self.assertEqual(1, self.peak)
        await self.host.aclose(grace=0.2)
        self.assertEqual(1, self.host._workers._value)

    async def test_stop_while_answer_waits_for_worker_releases_no_extra_slot(self):
        self.count = 2
        original_model = self.model
        created = 0

        def model(generate):
            nonlocal created
            created += 1
            if created == 2:  # First child; the parent model is created first.
                replies = iter([ModelReply(calls=(ToolCall('ask', 'ask_user',
                                                          {'question': 'Which target?'}),))])

                async def ask_first(request):
                    try:
                        return next(replies)
                    except StopIteration:
                        return await generate(request)

                return original_model(ask_first)
            return original_model(generate)

        self.model = model
        task = self.setup_host(workers=1)
        await self.entered(1)  # Second child runs while first waits for the user.
        first = self.records[0]['id']
        question = self.host.questions(first)[0]
        self.assertEqual('waiting_user', self.store.run(
            self.host.controllers[first].active)['status'])
        self.host.answer(first, question['envelope_id'], 'target A', 'answer')
        await asyncio.sleep(0)
        self.assertEqual(1, self.active_requests)
        self.assertEqual(1, self.peak)
        self.assertTrue(self.started.empty())
        self.host.cancel_child(first)
        await asyncio.wait_for(asyncio.shield(self.host.tasks[first]), 2)
        self.assertEqual('cancelled', self.store.delegation_attempts(first)[-1]['status'])
        self.assertEqual(0, self.host._workers._value)
        self.assertTrue(self.started.empty())
        self.release.set()
        await asyncio.wait_for(task, 3)
        await self.host.aclose(grace=0.2)
        self.assertEqual(1, self.host._workers._value)

    async def test_wait_returns_cancelled_child_without_cancelling_parent(self):
        task = self.setup_host(workers=1, requests=1)
        await self.entered(1)
        await asyncio.wait_for(self.ready.wait(), 2)
        ident = self.records[-1]['id']
        self.assertEqual([], self.store.delegation_attempts(ident))
        self.host.cancel_child(ident)
        reports = await self.host.wait(ident)
        self.assertEqual([{'delegation_id': ident, 'status': 'cancelled'}], reports)
        self.release.set()
        await asyncio.wait_for(task, 3)
        self.assertEqual('completed', self.store.runs(self.session)[0]['status'])

    async def test_request_limit_independent_of_workers_and_wait_cancellation(self):
        task = self.setup_host(workers=3, requests=1)
        await self.entered(1)
        async with asyncio.timeout(2):
            while sum(bool(self.store.delegation_attempts(r['id']))
                      for r in self.records) != 3:
                await asyncio.sleep(0.001)
        self.assertEqual(self.peak, 1)
        waiter = asyncio.create_task(self.host.wait())
        await asyncio.sleep(0)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertTrue(all(not t.cancelled() for t in self.host.tasks.values()))
        self.release.set()
        await asyncio.wait_for(task, 3)
        self.assertEqual(self.peak, 1)

    async def test_tree_stop_cancels_queued_and_settles_active_runs(self):
        task = self.setup_host(workers=1, requests=1)
        await asyncio.wait_for(self.ready.wait(), 2)
        await self.entered(1)
        await self.host.aclose(grace=0.2)
        self.assertTrue(task.done())
        self.assertTrue(all(t.done() for t in self.host.tasks.values()))
        self.assertEqual([self.store.input(r['child_session_id'], self.store.db.execute(
            'SELECT input_id FROM delegation_inputs WHERE delegation_id=?',
            (r['id'],)).fetchone()[0])['state']
                          for r in self.records[1:]], ['rejected', 'rejected'])
        self.assertFalse(self.store.db.execute(
            "SELECT 1 FROM runs WHERE status IN ('running','stopping','waiting_user','waiting_approval')").fetchone())
        for model in self.models:
            model.aclose.assert_awaited_once()

    async def test_cancel_before_coroutine_entry_and_duplicate_start(self):
        task = self.setup_host(workers=1, wait=False)
        await asyncio.wait_for(self.ready.wait(), 2)
        record = self.records[-1]
        original = self.host.tasks[record['id']]
        self.assertIs(self.host.start_child(record['id'], object()), original)
        self.host.cancel_child(record['id'])
        self.assertEqual(self.store.input(record['child_session_id'], self.store.db.execute('SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (record['id'],)).fetchone()[0])['state'],
                         'rejected')
        self.release.set()
        await asyncio.wait_for(task, 3)
        await asyncio.gather(*self.host.tasks.values(), return_exceptions=True)

    async def test_large_result_is_valid_bounded_peer_data(self):
        task = self.setup_host(report='\x00"\\' * 20000)
        await asyncio.wait_for(self.ready.wait(), 2)
        self.release.set()
        await asyncio.wait_for(task, 3)
        reports = await self.host.wait()
        self.assertEqual(len(reports), 3)
        rows = self.store.db.execute(
                "SELECT i.payload_json FROM mailbox_envelopes e JOIN inputs i ON i.id=e.input_id "
                "WHERE e.kind='result'").fetchall()
        self.assertEqual(len(rows), 3)
        for row in rows:
            text = json.loads(row[0])['text']
            self.assertLessEqual(len(text), 16000)
            self.assertTrue(json.loads(text)['truncated'])

    async def test_queue_capacity_does_not_claim_overflow(self):
        task = self.setup_host(workers=1, pending=1)
        await asyncio.wait_for(self.ready.wait(), 2)
        self.assertEqual(len(self.records), 3)
        self.assertEqual(len(self.host.tasks), 1)
        self.assertTrue(all(not self.store.delegation_attempts(r['id'])
                            for r in self.records[1:]))
        calls = self.store.calls(self.parent.active)
        self.assertEqual([c['state'] for c in calls[:3]],
                         ['succeeded', 'failed', 'failed'])
        self.release.set()
        await asyncio.wait_for(task, 3)

    async def test_corrupt_policy_is_rejected_without_run(self):
        def corrupt(record):
            policy = {'version': 1, 'tools': ['code_run'], 'write': False,
                      'delegate': False, 'ask_user': False, 'external_paths': False}
            self.store.db.execute('UPDATE delegations SET effective_policy_json=? WHERE id=?',
                                  (json.dumps(policy), record['id']))
        self.before_start = corrupt
        task = self.setup_host(wait=False)
        await asyncio.wait_for(self.ready.wait(), 2)
        self.assertNotIn(self.records[0]['id'], self.host.tasks)
        self.assertEqual(self.store.calls(self.parent.active)[0]['state'], 'failed')
        self.assertEqual(self.store.runs(self.records[0]['child_session_id']), [])
        self.assertEqual(self.store.delegation_attempts(self.records[0]['id']), [])
        self.release.set()
        await asyncio.wait_for(task, 3)

    async def test_async_admission_failure_has_durable_report_and_one_receipt(self):
        from nova.delegation.report import report_page
        claim = self.store.claim_next
        failed = []
        def fail_first_child(session, input_id=None, **kwargs):
            if self.records and session == self.records[0]['child_session_id']:
                failed.append(session)
                raise ValueError('admission rejected fixture')
            return claim(session, input_id, **kwargs)
        with patch.object(self.store, 'claim_next', side_effect=fail_first_child):
            task = self.setup_host(wait=False)
            await asyncio.wait_for(self.ready.wait(), 2)
            await self.entered(2)
            self.release.set()
            await asyncio.wait_for(task, 3)
            reports = await self.host.wait()
        self.assertTrue(failed)
        record = self.records[0]
        ident = record['id']
        self.assertEqual(self.store.delegation_attempts(ident), [])
        self.assertEqual(self.store.runs(record['child_session_id']), [])
        page = report_page(self.store, ident)
        self.assertEqual(page['status'], 'failed')
        self.assertIn('admission rejected fixture', page['text'])
        self.assertIn('admission rejected fixture', page['reason'])
        final = self.host.finalization(ident)
        self.assertTrue(final['delivered'])
        self.assertTrue(final['settled'])
        self.assertEqual(final['errors'], {})
        self.assertEqual(reports[0]['status'], 'failed')
        self.assertIsNotNone(self.store.delegation(ident)['closed_seq'])
        self.store.fail_delegation_start(ident, 'duplicate must not replace original')
        rows = self.store.db.execute(
            "SELECT input_id FROM mailbox_envelopes WHERE delegation_id=? AND kind='result'",
            (ident,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(report_page(self.store, ident), page)
        reopened = Store(Path(self.tmp.name) / 'state.db')
        try:
            self.assertEqual(report_page(reopened, ident), page)
            self.assertEqual(reopened.db.execute(
                "SELECT state FROM inputs WHERE session_id=? AND kind='task'",
                (record['child_session_id'],)).fetchone()['state'], 'rejected')
        finally:
            reopened.close()
