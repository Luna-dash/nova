"""Single-question choices and pre-dispatch batch barrier regressions."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class ChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(Path(self.tmp.name))

    async def start_question(self, candidates=('Alpha', 'Beta')):
        args = {'question': 'Choose a target'}
        if candidates is not None:
            args['candidates'] = list(candidates)
        self.model = FakeModel([ModelReply(calls=(ToolCall('q', 'ask_user', args),)),
                                ModelReply(text='done')])
        self.c = Controller(self.store, self.session, self.model, Registry())
        self.c.send('work')
        self.task = asyncio.create_task(self.c.drain())
        self.addAsyncCleanup(self.close_task)
        async with asyncio.timeout(2):
            while self.c.question is None:
                if self.task.done():
                    await self.task
                    self.fail('question did not open')
                await asyncio.sleep(0.001)
        return self.c.question

    async def close_task(self):
        if not self.task.done():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def test_structured_choice_receipt_and_result(self):
        q = await self.start_question()
        self.assertEqual(q['options'], [{'id': '1', 'label': 'Alpha'}, {'id': '2', 'label': 'Beta'}])
        self.assertEqual(q['selection_mode'], 'single')
        self.assertTrue(q['allow_free_text'])
        receipt = self.c.answer(q['id'], option_id='2')
        with self.assertRaises(ValueError):
            self.c.answer(q['id'], option_id='1')
        await self.task
        row = next(i for i in self.store.inputs(self.session) if i['id'] == receipt.input_id)
        self.assertEqual(json.loads(row['payload_json']),
                         {'question_id': q['id'], 'text': 'Beta', 'selected_option_id': '2'})
        result = json.loads(self.store.calls(self.c.last_run)[0]['result_json'])
        self.assertEqual(result, {'question_id': q['id'], 'answer': 'Beta', 'selected_option_id': '2'})
        self.assertIn('Beta', str(self.model.requests[1].messages))
        with self.assertRaises(ValueError):
            self.c.answer(q['id'], option_id='2')

    async def test_invalid_choices_leave_question_open(self):
        q = await self.start_question()
        for args in ({'option_id': '0'}, {'option_id': '3'}, {'option_id': 1},
                     {'option_id': True}, {'option_id': '1', 'text': 'conflict'}, {}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.c.answer(q['id'], **args)
        with self.assertRaises(ValueError):
            self.c.answer('stale', option_id='1')
        self.assertFalse(self.store.pending(self.c.active, 'answer'))
        self.c.answer(q['id'], 'Other target')
        await self.task
        result = json.loads(self.store.calls(self.c.last_run)[0]['result_json'])
        self.assertEqual(result['answer'], 'Other target')
        self.assertNotIn('selected_option_id', result)

    async def test_text_number_is_not_implicitly_a_choice(self):
        q = await self.start_question()
        self.c.answer(q['id'], '2')
        await self.task
        result = json.loads(self.store.calls(self.c.last_run)[0]['result_json'])
        self.assertEqual(result['answer'], '2')
        self.assertNotIn('selected_option_id', result)

    async def test_choice_after_stop_rejected(self):
        q = await self.start_question()
        self.c.stop()
        with self.assertRaises(ValueError):
            self.c.answer(q['id'], option_id='1')
        await self.task
        self.assertEqual(self.store.run(self.c.last_run)['status'], 'cancelled')

    async def test_mixed_batches_are_rejected_before_any_dispatch(self):
        effects = []
        async def marker(args, ctx):
            effects.append('ran')
            return {'ok': True}
        q = ToolCall('q', 'ask_user', {'question': 'Proceed?'})
        m = ToolCall('m', 'marker', {})
        batches = [(m, q), (q, m), (q, ToolCall('q2', 'ask_user', {'question': 'Again?'})),
                   (m, ToolCall('bad', 'ask_user', {'question': ''}))]
        for calls in batches:
            with self.subTest(calls=calls):
                model = FakeModel([ModelReply(calls=calls), ModelReply(text='corrected')])
                c = Controller(self.store, self.session, model,
                               Registry([Tool('marker', marker, may_have_effect=True)]), question_timeout=0.01)
                c.send('work')
                await c.drain()
                rows = self.store.calls(c.last_run)
                self.assertEqual([r['state'] for r in rows], ['not_started'] * len(calls))
                self.assertTrue(all(json.loads(r['result_json'])['reason'] == 'question_requires_own_batch'
                                    for r in rows))
                self.assertEqual(len(model.requests), 2)
                from nova.model.oai_chat import messages_for_chat
                projected = messages_for_chat(model.requests[1].messages)
                self.assertEqual([x['tool_call_id'] for x in projected if x['role'] == 'tool'][-len(calls):],
                                 [x.id for x in calls])
        self.assertEqual(effects, [])

    async def test_invalid_candidates_do_not_open_question(self):
        for candidates in ([''], ['  '], ['A', 'A'], ['A', 1], 'A', ['x' * 1001], ['x'] * 13):
            with self.subTest(candidates=candidates):
                model = FakeModel([ModelReply(calls=(ToolCall('q', 'ask_user', {
                    'question': 'Choose', 'candidates': candidates}),)), ModelReply(text='done')])
                c = Controller(self.store, self.session, model, Registry(), question_timeout=0.01)
                c.send('work')
                await c.drain()
                self.assertIsNone(c.question)
                self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'not_started')

    async def test_no_candidates_remains_text_question(self):
        for candidates in (None, []):
            q = await self.start_question(candidates)
            self.assertEqual(q['options'], [])
            self.assertEqual(q['selection_mode'], 'text')
            with self.assertRaises(ValueError):
                self.c.answer(q['id'], option_id='1')
            self.c.answer(q['id'], 'plain answer')
            await self.task
