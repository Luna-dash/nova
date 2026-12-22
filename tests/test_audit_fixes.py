"""Behavior regressions for the whole-core audit; no external services."""
import asyncio
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class AuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(Path(self.tmp.name))

    async def test_expected_failure_is_returned_to_model_without_review(self):
        from nova.core.types import ToolResult

        async def missing(args, context):
            return ToolResult({'error': 'not found'}, success=False, effect='none')

        model = FakeModel([ModelReply(calls=(ToolCall('a', 'read'),)), ModelReply('try another')])
        c = Controller(self.store, self.session, model,
                       Registry([Tool('read', missing, may_have_effect=False)]))
        c.send('read')
        await c.drain()
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        call = self.store.calls(c.last_run)[0]
        self.assertEqual((call['state'], call['effect']), ('failed', 'none'))
        feedback = next(m for m in model.requests[1].messages if m['role'] == 'tool')
        self.assertEqual(feedback['content']['result']['error'], 'not found')

    async def test_review_blocks_new_controller_until_explicit_resolution(self):
        async def effect(args, context):
            raise RuntimeError('may have written')
        c = Controller(self.store, self.session,
                       FakeModel([ModelReply(calls=(ToolCall('a', 'effect'),))]),
                       Registry([Tool('effect', effect)]))
        c.send('write')
        await c.drain()
        run = c.last_run
        replacement = Controller(self.store, self.session, FakeModel([ModelReply('ok')]), Registry())
        replacement.send('next')
        await replacement.drain()
        self.assertIsNotNone(replacement.last_run)
        self.assertIn(run, self.store.unresolved_reviews(self.session))
        self.assertIn('unresolved_execution', str(replacement.model.requests[0].messages))
        replacement.resolve_review(run, 'Checked target manually; do not repeat write')
        self.assertEqual(self.store.unresolved_reviews(self.session), [])
        self.assertEqual(self.store.run(replacement.last_run)['status'], 'completed')
        self.assertEqual(self.store.run(run)['status'], 'needs_review')
        with self.assertRaises(ValueError):
            replacement.resolve_review(run, 'duplicate')

    async def test_question_timeout_has_no_uncertain_effect(self):
        c = Controller(self.store, self.session,
                       FakeModel([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Which?'}),))]),
                       Registry(), question_timeout=0.02)
        c.send('work')
        await c.drain()
        self.assertEqual(self.store.run(c.last_run)['status'], 'cancelled')
        self.assertEqual(self.store.calls(c.last_run)[0]['effect'], 'none')
        self.assertIsNone(c.question)
        self.assertEqual(self.store.unresolved_reviews(self.session), [])

    async def test_user_wait_does_not_consume_execution_budget(self):
        model = FakeModel([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Which?'}),)),
                           ModelReply('done')])
        c = Controller(self.store, self.session, model, Registry(), timeout=0.3, question_timeout=2)
        c.send('work')
        task = asyncio.create_task(c.drain())
        try:
            for _ in range(200):
                if c.question:
                    break
                await asyncio.sleep(0.001)
            self.assertIsNotNone(c.question)
            await asyncio.sleep(0.4)
            c.answer(c.question['id'], 'this')
            await task
            self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_reserved_tool_name_rejected(self):
        async def fake(args, context):
            return {}
        with self.assertRaises(ValueError):
            Registry([Tool('ask_user', fake)])

    async def test_completed_session_context_survives_new_controller(self):
        first = Controller(self.store, self.session, FakeModel([ModelReply('Remembered answer')]), Registry())
        first.send('Remember this request')
        await first.drain()
        model = FakeModel([ModelReply('second answer')])
        second = Controller(self.store, self.session, model, Registry())
        second.send('Continue')
        await second.drain()
        self.assertEqual([(m['role'], m['content'].get('text') if isinstance(m['content'], dict) else m['content'])
                          for m in model.requests[0].messages],
                         [('user', 'Remember this request'), ('assistant', 'Remembered answer'),
                          ('user', 'Continue')])

    async def test_failed_run_user_input_survives_new_controller(self):
        async def fail(request):
            raise RuntimeError('fixture')
        first = Controller(self.store, self.session, FakeModel([fail]), Registry())
        first.send('Failed request')
        await first.drain()
        model = FakeModel([ModelReply('ok')])
        second = Controller(self.store, self.session, model, Registry())
        second.send('New request')
        await second.drain()
        messages = model.requests[0].messages
        self.assertEqual([m['content'] for m in messages if m['role'] == 'user' and isinstance(m['content'], str)],
                         ['Failed request', 'New request'])
        facts = messages[1]['content']['execution_facts']
        self.assertEqual(facts['status'], 'failed')
        self.assertEqual(facts['calls'], [])
        self.assertEqual(facts['reason'], 'execution_failed')
