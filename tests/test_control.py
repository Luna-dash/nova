import asyncio
import tempfile
import unittest
from pathlib import Path

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(Path(self.tmp.name))

    def controller(self, replies, tools=(), **kwargs):
        return Controller(self.store, self.session, FakeModel(replies), Registry(tools), **kwargs)

    async def test_request_receipts_are_scoped_and_not_sent_to_model(self):
        c = self.controller([ModelReply('done')])
        receipt = c.send('original')
        self.assertEqual(self.store.input_receipts(self.session, receipt.input_id), [])
        await c.drain()
        rows = self.store.input_receipts(self.session, receipt.input_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['observed_step_id'], rows[0]['projected_step_id'])
        self.assertEqual(rows[0]['run_id'], c.last_run)
        self.assertNotIn('_nova_input_id', str(c.model.requests))
        self.assertNotIn('_nova_input_id', str(self.store.context(c.last_run)))
        snapshot = self.store.db.execute('SELECT request_json FROM steps WHERE id=?',
                                         (rows[0]['projected_step_id'],)).fetchone()[0]
        self.assertNotIn('_nova_input_id', snapshot)
        other = self.store.create_session(Path(self.tmp.name))
        with self.assertRaisesRegex(ValueError, 'Unknown input'):
            self.store.input_receipts(other, receipt.input_id)

    async def test_failed_request_never_claims_input_observed(self):
        c = self.controller([RuntimeError('provider failed')], model_retries=0)
        receipt = c.send('original')
        await c.drain()
        rows = self.store.input_receipts(self.session, receipt.input_id)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]['observed_step_id'])
        self.assertEqual(self.store.run(c.last_run)['status'], 'failed')

    async def test_projected_receipt_survives_reopen_without_observation(self):
        receipt = self.store.enqueue(self.session, 'original')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {'id': 'request'}, input_ids=(receipt.input_id,))
        with Store(Path(self.tmp.name) / 'state.db') as reopened:
            rows = reopened.input_receipts(self.session, receipt.input_id)
            self.assertEqual(rows[0]['projected_step_id'], step)
            self.assertIsNone(rows[0]['observed_step_id'])
            self.assertEqual(reopened.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    async def test_cross_session_receipt_rolls_back_step_creation(self):
        receipt = self.store.enqueue(self.session, 'original')
        first_run = self.store.claim(self.session)
        self.store.finish(first_run, 'completed')
        other = self.store.create_session(Path(self.tmp.name))
        self.store.enqueue(other, 'other')
        run = self.store.claim(other)
        with self.assertRaisesRegex(ValueError, 'this session'):
            self.store.start_step(run, {}, input_ids=(receipt.input_id,))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM steps WHERE run_id=?',
                                              (run,)).fetchone()[0], 0)

    async def test_message_preserves_inflight_tool_but_replans_remaining_batch(self):
        started, release = asyncio.Event(), asyncio.Event()
        invoked = []

        async def slow(args, context):
            invoked.append(args['n'])
            started.set()
            await release.wait()
            return {'ok': True}

        c = self.controller([
            ModelReply(calls=(ToolCall('a', 'slow', {'n': 1}), ToolCall('b', 'slow', {'n': 2}))),
            ModelReply('received'),
        ], [Tool('slow', slow)])
        c.send('original')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        receipt = c.send('additional context', input_id='message-1')
        self.assertEqual(receipt.kind, 'message')
        self.assertEqual(c.send('additional context', input_id='message-1'), receipt)
        release.set()
        await asyncio.wait_for(task, 2)
        self.assertEqual(invoked, [1])
        self.assertEqual([x['state'] for x in self.store.calls(c.last_run)], ['succeeded', 'not_started'])
        self.assertEqual(c.model.requests[-1].messages[-1]['content'], 'additional context')
        self.assertEqual(self.store.input(self.session, receipt.input_id)['state'], 'applied')

    async def test_message_and_steer_apply_in_acceptance_order(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(args, context):
            started.set()
            await release.wait()
            return {'ok': True}

        c = self.controller([
            ModelReply(calls=(ToolCall('a', 'slow', {}),)), ModelReply('updated'),
        ], [Tool('slow', slow)])
        c.send('original')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        c.send('first message')
        c.send('then correction', steer=True)
        c.send('last message')
        release.set()
        await asyncio.wait_for(task, 2)
        users = [m['content'] for m in c.model.requests[-1].messages if m['role'] == 'user']
        self.assertEqual(users[-3:], ['first message', 'then correction', 'last message'])

    async def test_message_during_final_reply_requires_another_request(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def waiting(request):
            started.set()
            await release.wait()
            return ModelReply('old response')

        c = self.controller([waiting, ModelReply('response including new context')])
        c.send('original')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        c.send('additional context')
        release.set()
        await asyncio.wait_for(task, 2)
        self.assertEqual(len(c.model.requests), 2)
        self.assertIn('additional context', [m['content'] for m in c.model.requests[-1].messages])
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_steer_during_tool_supersedes_remaining_calls(self):
        started, release = asyncio.Event(), asyncio.Event()
        invoked = []
        async def slow(args, context):
            invoked.append(args['n'])
            started.set()
            await release.wait()
            return {'ok': True}
        c = self.controller([ModelReply(calls=(ToolCall('a', 'slow', {'n': 1}), ToolCall('b', 'slow', {'n': 2}))), ModelReply('changed')], [Tool('slow', slow)])
        c.send('original')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        receipt = c.send('new direction', steer=True)
        self.assertEqual(receipt.kind, 'steer')
        release.set()
        await asyncio.wait_for(task, 2)
        self.assertEqual(invoked, [1])
        self.assertEqual([x['state'] for x in self.store.calls(c.last_run)], ['succeeded', 'not_started'])
        self.assertEqual(c.model.requests[-1].messages[-1]['content'], 'new direction')

    async def test_steer_cancels_model_before_new_request(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def waiting(request):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async def changed(request):
            self.assertTrue(cancelled.is_set())
            return ModelReply('changed')
        c = self.controller([waiting, changed])
        c.send('original')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        c.send('correction', steer=True)
        await asyncio.wait_for(task, 2)
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(len(c.model.requests), 2)

    async def test_stop_tool_is_unknown_and_queue_stays_paused(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def slow(args, context):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        c = self.controller([ModelReply(calls=(ToolCall('a', 'slow'),)), ModelReply('next')], [Tool('slow', slow)])
        c.send('first')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        queued = c.send('second', queue=True)
        c.stop()
        await asyncio.wait_for(task, 2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.store.run(c.last_run)['status'], 'needs_review')
        self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'unknown')
        self.assertEqual(self.store.inputs(self.session)[1]['state'], 'queued')
        self.assertEqual(queued.kind, 'task')
        old_run = c.last_run
        c.continue_queue()
        await c.drain()
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(self.store.input(self.session, queued.input_id)['state'], 'queued')
        self.assertEqual(self.store.unresolved_reviews(self.session), [old_run])
        self.assertIn('unresolved_execution', str(c.model.requests[-1].messages))

    async def test_unknown_or_privileged_tool_never_dispatches(self):
        async def forbidden(args, context):
            self.fail('Must not execute')
        c = self.controller([ModelReply(calls=(ToolCall('x', 'missing'), ToolCall('y', 'privileged'))), ModelReply('done')], [Tool('privileged', forbidden, requires_approval=True)])
        c.send('work')
        await c.drain()
        self.assertEqual([x['state'] for x in self.store.calls(c.last_run)], ['not_started', 'not_started'])
        self.assertTrue(all(x['intent_seq'] is None for x in self.store.calls(c.last_run)))

    async def test_budget_failure_pauses_queue(self):
        c = self.controller([ModelReply(calls=(ToolCall('a', 'missing'),))], max_steps=1)
        c.send('one')
        c.send('two', queue=True)
        await c.drain()
        self.assertTrue(c.paused)
        self.assertEqual(self.store.run(c.last_run)['status'], 'failed')
        self.assertEqual(self.store.inputs(self.session)[1]['state'], 'queued')

    async def test_duplicate_provider_ids_rejected_before_dispatch(self):
        c = self.controller([ModelReply(calls=(ToolCall('a', 'x'), ToolCall('a', 'x')))])
        c.send('one')
        await c.drain()
        self.assertEqual(self.store.run(c.last_run)['status'], 'failed')
        self.assertEqual(self.store.calls(c.last_run), [])
