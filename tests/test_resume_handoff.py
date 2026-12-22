"""Explicit new intent resumes reasoning, never implicitly releases old queue."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.model.oai_chat import messages_for_chat
from nova.model.oai_responses import messages_for_responses
from nova.model.anthropic import anthropic_projection
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class ResumeHandoffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = Store(self.path)
        self.session = self.store.create_session(self.tmp.name)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_failed_direct_input_skips_old_queue_and_does_not_release_it(self):
        model = FakeModel([RuntimeError('private endpoint secret'), ModelReply(text='new done')])
        c = Controller(self.store, self.session, model, Registry())
        c.send('original')
        queued = c.send('old queued', queue=True)
        await c.drain()
        old = c.last_run
        c.send('new direction')
        await c.drain()
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(self.store.input(self.session, queued.input_id)['state'], 'queued')
        self.assertEqual(self.store.claim_next(self.session).status, 'empty')
        facts = next(m['content']['execution_facts'] for m in model.requests[-1].messages
                     if isinstance(m['content'], dict) and 'execution_facts' in m['content'])
        self.assertEqual(facts['run_id'], old)
        self.assertEqual(facts['reason'], 'execution_failed')
        self.assertNotIn('private endpoint secret', str(model.requests[-1].messages))
        self.assertEqual(model.requests[-1].messages[-1]['content'], 'new direction')
        # An explicit resume --input selection still claims exactly that task.
        self.assertEqual(self.store.claim_next(self.session, queued.input_id).input_id, queued.input_id)

    async def test_new_input_during_stop_settlement_takes_over_once(self):
        started, settling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow(request):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                settling.set()
                await release.wait()
                raise

        model = FakeModel([slow, ModelReply(text='follow done')])
        c = Controller(self.store, self.session, model, Registry())
        c.send('original')
        old_queue = c.send('do not run', queue=True)
        drain = asyncio.create_task(c.drain())
        try:
            await asyncio.wait_for(started.wait(), 3)
            old = c.active
            c.stop()
            await asyncio.wait_for(settling.wait(), 3)
            receipt = c.send('follow up', input_id='handoff-input')
            duplicate = c.send('follow up', input_id='handoff-input')
            self.assertEqual(receipt.input_id, duplicate.input_id)
            release.set()
            await asyncio.wait_for(drain, 3)
        finally:
            release.set()
            if not drain.done():
                drain.cancel()
                await asyncio.gather(drain, return_exceptions=True)
        self.assertEqual(self.store.run(old)['status'], 'cancelled')
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(self.store.input(self.session, old_queue.input_id)['state'], 'queued')

    async def test_continue_creates_linked_run_and_requires_unfinished_target(self):
        c = Controller(self.store, self.session,
                       FakeModel([RuntimeError('broken'), ModelReply(text='fixed')]), Registry())
        with self.assertRaises(ValueError):
            c.continue_queue()
        c.send('original goal')
        await c.drain()
        old = c.last_run
        receipt = c.continue_queue()
        payload = json.loads(self.store.input(self.session, receipt.input_id)['payload_json'])
        self.assertEqual(payload['continues_run'], old)
        await c.drain()
        self.assertNotEqual(c.last_run, old)
        self.assertEqual(self.store.run(old)['status'], 'failed')
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_continue_delivers_interrupted_followups_once_in_acceptance_order(self):
        store, sid = self.store, self.session
        store.enqueue(sid, 'original')
        old = store.claim(sid)
        store.start_step(old, {})
        late = store.accept(sid, old, 'message', {'text': 'LATE_MESSAGE'})
        steer = store.accept(sid, old, 'steer', {'text': 'LATE_STEER'})
        store.recover()
        self.assertIsNone(store.claim(sid))
        self.assertEqual([i['id'] for i in store.pending(old)], [late.input_id, steer.input_id])

        c = Controller(store, sid, FakeModel([ModelReply(text='done')]), Registry())
        c.continue_queue()
        await c.drain()
        self.assertEqual(len(c.model.requests), 1)
        messages = c.model.requests[0].messages
        self.assertEqual([m['content'] for m in messages[-2:]], ['LATE_MESSAGE', 'LATE_STEER'])
        self.assertEqual(str(messages).count('LATE_STEER'), 1)
        self.assertEqual(str(messages).count('LATE_MESSAGE'), 1)

        store.close()
        self.store = Store(self.path)
        self.store.recover()
        for receipt in (late, steer):
            item = self.store.input(sid, receipt.input_id)
            self.assertEqual((item['run_id'], item['state']), (c.last_run, 'applied'))
            observed, = self.store.input_receipts(sid, receipt.input_id)
            self.assertEqual(observed['run_id'], c.last_run)
            self.assertEqual(observed['observed_step_id'], observed['projected_step_id'])
        self.assertIsNone(self.store.claim(sid))

    async def test_continue_after_crash_between_claim_and_apply_keeps_pending_input(self):
        store, sid = self.store, self.session
        store.enqueue(sid, 'original')
        old = store.claim(sid)
        late = store.accept(sid, old, 'message', {'text': 'STILL_PENDING'})
        store.recover()
        store.enqueue_continuation(sid)
        resumed = store.claim(sid)
        store.recover()
        self.assertEqual([i['id'] for i in store.pending(resumed)], [late.input_id])
        self.assertEqual(store.input_receipts(sid, late.input_id), [])
        c = Controller(store, sid, FakeModel([ModelReply(text='done')]), Registry())
        c.continue_queue()
        await c.drain()
        self.assertEqual(str(c.model.requests[0].messages).count('STILL_PENDING'), 1)
        self.assertEqual(len(store.input_receipts(sid, late.input_id)), 1)

    async def test_interrupted_facts_project_without_dangling_tools_in_three_protocols(self):
        self.store.enqueue(self.session, 'original')
        old = self.store.claim(self.session)
        step = self.store.start_step(old, {})
        self.store.commit_reply(step, ModelReply(text='PARTIAL_TEXT', calls=(
            ToolCall('a', 'write', {}), ToolCall('b', 'read', {}))), {'write': '1', 'read': '1'})
        call = self.store.calls(old)[0]
        self.store.dispatch(call['id'])
        correction = self.store.accept(self.session, old, 'steer', {'text': 'UNAPPLIED_CORRECTION'})
        self.store.recover()
        c = Controller(self.store, self.session, FakeModel([ModelReply(text='checked')]), Registry())
        c.send('inspect before continuing')
        await c.drain()
        messages = c.model.requests[0].messages
        self.assertFalse(any(m['role'] == 'tool' for m in messages))
        facts = next(m['content']['execution_facts'] for m in messages
                     if isinstance(m['content'], dict) and 'execution_facts' in m['content'])
        self.assertEqual(facts['reason'], 'process_interrupted')
        self.assertIn('PARTIAL_TEXT', str(facts['interrupted_assistant_text']))
        self.assertIn(correction.input_id, str(facts['unapplied_user_corrections']))
        self.assertEqual([c['effect'] for c in facts['calls']], ['unknown', 'none'])
        self.assertIn('unresolved_execution', str(messages))
        for wire in (messages_for_chat(messages), messages_for_responses(messages),
                     anthropic_projection(messages)):
            encoded = json.dumps(wire)
            self.assertIn('PARTIAL_TEXT', encoded)
            self.assertIn('UNAPPLIED_CORRECTION', encoded)
            self.assertNotIn('"tool_use"', encoded)
            self.assertNotIn('"function_call"', encoded)
            self.assertNotIn('"tool_calls"', encoded)
        self.assertEqual(self.store.calls(old)[0]['effect'], 'unknown')
