"""GA-style run budgets: bounded requests/steps, optional whole-run deadline."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.execution import execution_tools
from nova.tools.registry import Registry


class AgentDefaultsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    def controller(self, model, **kwargs):
        return Controller(self.store, self.session, model, Registry(execution_tools()),
                          approval_mode='auto', **kwargs)

    async def test_default_unlimited_run_executes_real_python(self):
        c = self.controller(FakeModel([
            ModelReply(calls=(ToolCall('python', 'code_run', {
                'script': "print('default-agent-execution-ok')"}),)),
            ModelReply('done'),
        ]))
        self.assertEqual((c.timeout, c.max_steps), (0, 180))
        c.send('execute')
        await asyncio.wait_for(c.drain(), 10)
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        call = self.store.calls(c.last_run)[0]
        self.assertEqual(call['state'], 'succeeded')
        self.assertIn('default-agent-execution-ok', str(json.loads(call['result_json'])))
        self.assertIsNone(c._execution_timeout)

    async def test_explicit_deadline_still_interrupts_request(self):
        c = self.controller(FakeModel([ModelReply('late')], delay=.2), timeout=.03)
        c.send('work')
        await asyncio.wait_for(c.drain(), 2)
        self.assertEqual(self.store.run(c.last_run)['status'], 'failed')
        self.assertTrue(c.paused)

    async def test_stop_works_without_deadline(self):
        c = self.controller(FakeModel([ModelReply('late')], delay=5))
        c.send('work')
        task = asyncio.create_task(c.drain())
        try:
            async with asyncio.timeout(2):
                while c.active is None:
                    await asyncio.sleep(.001)
            c.stop()
            await asyncio.wait_for(task, 2)
            self.assertNotEqual(self.store.run(c.last_run)['status'], 'completed')
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def test_invalid_deadlines_are_rejected(self):
        for timeout in (-1, float('inf'), float('nan')):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self.controller(FakeModel([]), timeout=timeout)
