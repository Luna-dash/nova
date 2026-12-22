import tempfile
import unittest
from pathlib import Path

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class ValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_item_does_not_block_valid_items(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            effects = []

            async def execute(args, context):
                effects.append(args['n'])
                return {'n': args['n']}

            schema = {'type': 'object', 'properties': {'n': {'type': 'integer'}},
                      'required': ['n'], 'additionalProperties': False}
            model = FakeModel([
                ModelReply(calls=(ToolCall('a', 'effect', {'n': 1}),
                                  ToolCall('b', 'effect', {'n': 'wrong'}),
                                  ToolCall('c', 'effect', {'n': 3}))),
                ModelReply(calls=(ToolCall('d', 'effect', {'n': 2}),)),
                ModelReply(text='done'),
            ])
            session = store.create_session(directory)
            controller = Controller(store, session, model, Registry([Tool('effect', execute, schema=schema)]))
            controller.send('work')
            await controller.drain()
            self.assertEqual(effects, [1, 3, 2])
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            calls = store.calls(controller.last_run)
            self.assertEqual([c['state'] for c in calls], ['succeeded', 'not_started', 'succeeded', 'succeeded'])
            results = [m['content'] for m in model.requests[1].messages if m['role'] == 'tool']
            self.assertEqual(results[1]['call_id'], 'b')
            self.assertEqual(results[1]['effect'], 'none')
            self.assertEqual(results[1]['result']['reason'], 'invalid_arguments')
            self.assertIn('integer', results[1]['result']['error'])
