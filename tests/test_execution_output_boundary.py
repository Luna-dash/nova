"""Execution facts survive output failures; final requests respect input limits."""
import json
from pathlib import Path
import tempfile
import unittest

from nova.context.contracts import ContextBudget
from nova.context.manager import ContextManager
from nova.context.media import MediaProjector
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class ExecutionOutputBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_unrenderable_results_preserve_execution_and_do_not_replay(self):
        for body in ('x' * 100001, object(), float('nan')):
            for effect, success in [('confirmed', True), ('confirmed', False),
                                    ('none', True), ('unknown', False)]:
                with self.subTest(body=type(body).__name__, effect=effect, success=success):
                    with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
                        executions = []
                        artifact = Path(directory) / 'effect.txt'
                        async def execute(args, ctx):
                            executions.append(ctx.call_id)
                            artifact.write_text('committed', encoding='utf-8')
                            return ToolResult({'body': body}, success=success, effect=effect)
                        session = store.create_session(directory)
                        model = FakeModel([ModelReply(calls=(ToolCall('write', 'write'),)),
                                           ModelReply(text='Read the artifact; do not repeat the write.')])
                        controller = Controller(store, session, model, Registry([Tool('write', execute)]))
                        controller.send('perform once')
                        await controller.drain()
                        call = store.calls(controller.last_run)[0]
                        self.assertEqual(call['effect'], effect)
                        self.assertEqual(call['state'], 'succeeded' if success else 'failed')
                        result = json.loads(call['result_json'])
                        if isinstance(body, str):
                            self.assertTrue(result['truncated'])
                            self.assertEqual(result['success'], success)
                            saved = store.code_output(session, result['output_archive']['output_id'])
                            self.assertEqual(json.loads(saved['streams']['stdout']), {'body': body})
                        else:
                            self.assertEqual(result['reason'], 'tool_output_unavailable')
                            self.assertEqual(result['execution_success'], success)
                        self.assertEqual(result['effect'], effect)
                        self.assertEqual(len(executions), 1)
                        self.assertEqual(artifact.read_text(encoding='utf-8'), 'committed')
                        await controller.drain()
                        self.assertEqual(len(executions), 1)
                        self.assertEqual(store.run(controller.last_run)['status'],
                                         'needs_review' if effect == 'unknown' else 'completed')

    async def test_final_budget_includes_appended_reviews_with_or_without_media(self):
        for with_media in (False, True):
            for review_count, expected_calls in [(0, 1), (60, 0)]:
                with self.subTest(media=with_media, reviews=review_count):
                    with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
                        old = store.create_session(directory)
                        for i in range(review_count):
                            store.enqueue(old, 'uncertain action')
                            run = store.claim(old)
                            step = store.start_step(run, {})
                            store.commit_reply(step, ModelReply(calls=(ToolCall(str(i), 'write'),)), {'write': '1'})
                            call = store.calls(run)[0]['id']
                            store.dispatch(call)
                            store.result(call, 'failed', 'unknown', {'simulation': True})
                            store.finish(run, 'needs_review', 'simulation')
                        session = store.create_session(directory)
                        budget = ContextBudget(note=10, target=100, prepare=400, trigger=600,
                                               window=1000, output=100, safety=100)
                        cm = ContextManager(store, session, budget=budget)
                        model = FakeModel([ModelReply(text='done')])
                        controller = Controller(store, session, model, Registry(), context_manager=cm,
                                                media=MediaProjector(None, meter=cm.meter) if with_media else None)
                        controller.send('read current status')
                        await controller.drain()
                        self.assertEqual(len(model.requests), expected_calls)
                        self.assertEqual(store.run(controller.last_run)['status'],
                                         'completed' if expected_calls else 'interrupted')
                        await cm.aclose()
