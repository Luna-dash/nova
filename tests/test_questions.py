import asyncio
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class QuestionTests(unittest.IsolatedAsyncioTestCase):
    async def check_question(self, steer):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(Path(directory))
            model = FakeModel([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Which file?'}),)),
                               ModelReply('done')])
            c = Controller(store, session, model, Registry())
            c.send('work')
            task = asyncio.create_task(c.drain())
            try:
                async with asyncio.timeout(2):
                    while c.question is None:
                        await asyncio.sleep(0.001)
                question_id = c.question['id']
                self.assertEqual(store.run(c.active)['status'], 'waiting_user')
                receipt = c.send('new direction' if steer else 'a.txt', steer=steer)
                await asyncio.wait_for(task, 2)
                call = store.calls(c.last_run)[0]
                self.assertEqual(call['state'], 'cancelled' if steer else 'succeeded')
                item = next(i for i in store.inputs(session) if i['id'] == receipt.input_id)
                self.assertEqual(item['kind'], 'steer' if steer else 'answer')
                if not steer:
                    import json
                    self.assertEqual(json.loads(item['payload_json'])['question_id'], question_id)
                from nova.model.oai_chat import messages_for_chat
                projected = messages_for_chat(model.requests[-1].messages)
                self.assertEqual([m['role'] for m in projected],
                                 ['user', 'assistant', 'tool'] + (['user'] if steer else []))
                self.assertEqual([m['tool_call_id'] for m in projected if m['role'] == 'tool'],
                                 ['q'])
                if steer:
                    self.assertEqual(projected[-1]['content'], 'new direction')
                else:
                    self.assertIn('a.txt', projected[2]['content'])
                with self.assertRaises(ValueError):
                    c.answer(question_id, 'stale answer')
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_plain_input_answers_current_question(self):
        await self.check_question(False)

    async def test_explicit_steer_closes_question_without_fake_answer(self):
        await self.check_question(True)
