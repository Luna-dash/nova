import tempfile
import unittest
from pathlib import Path

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class LoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_then_final_is_durable(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            effects = []

            async def execute(args, context):
                effects.append(args['value'])
                return {'value': args['value']}

            tools = Registry([Tool('echo', execute)])
            model = FakeModel([
                ModelReply(calls=(ToolCall('c1', 'echo', {'value': 42}),)),
                ModelReply(text='完成'),
            ])
            controller = Controller(store, session, model, tools)
            controller.send('测试工具')
            await controller.drain()
            self.assertEqual(effects, [42])
            run = controller.last_run
            self.assertEqual(store.run(run)['status'], 'completed')
            self.assertEqual([m['role'] for m in store.messages(run)],
                             ['user', 'assistant', 'tool', 'assistant'])
            self.assertEqual(store.calls(run)[0]['state'], 'succeeded')
            self.assertEqual(model.requests[1].messages[2]['content']['call_id'], 'c1')


if __name__ == '__main__':
    unittest.main()
