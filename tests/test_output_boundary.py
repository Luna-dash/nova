"""Controller fallback must not trust result size claims or replay effects."""
import asyncio
from contextlib import ExitStack
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.output_boundary import bound_result, encoded, ENVELOPE_CHARS
from nova.core.types import ModelReply, ToolCall, ToolResult, ToolContext
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool
from nova.tools.output import output_tools
def context(root, limit):
    return ToolContext(root, asyncio.Event(), output_limit=limit)


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_success_batch_is_bounded_archived_and_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = Store(Path(directory) / 'state.db')
            stack.callback(store.close)
            session = store.create_session(directory)
            model = FakeModel([ModelReply(calls=[ToolCall('a', 'large', {}), ToolCall('b', 'large', {})]),
                               ModelReply(text='done')])
            executions = []
            raw = {'stdout': '中\\\"\n' * 19000, 'exit_code': 0}
            async def execute(args, ctx):
                executions.append(ctx.output_limit)
                return ToolResult(raw, effect='confirmed', output_chars=0)
            registry = Registry([Tool('large', execute, may_have_effect=True)])
            controller = Controller(store, session, model, registry)
            controller.send('run')
            await controller.drain()
            self.assertEqual(len(executions), 2)
            results = [m['content']['result'] for m in model.requests[-1].messages
                       if m['role'] == 'tool']
            self.assertLessEqual(sum(len(encoded(x)) for x in results), 12000 + 2 * ENVELOPE_CHARS)
            for result in results:
                self.assertTrue(result['success'])
                self.assertEqual(result['effect'], 'confirmed')
                self.assertEqual(result['exit_code'], 0)
                saved = store.code_output(session, result['output_archive']['output_id'])
                self.assertEqual(json.loads(saved['streams']['stdout']), raw)
                self.assertTrue(saved['complete'])
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            store.close()

    async def test_escaped_single_line_continuation_is_lossless(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            store = Store(root / 'state.db')
            stack.callback(store.close)
            session = store.create_session(directory)
            raw = {'body': ('中\n\\\"' * 18000) + 'NEEDLE'}
            result = bound_result(ToolResult(raw), 12000, store, session, "test-call")
            ident = result.content['output_archive']['output_id']
            read = output_tools(store, session)[0]
            offset, pieces = 0, []
            for _ in range(200):
                page = await read.execute({'output_id': ident, 'offset': offset}, context(root, 12000))
                bounded = bound_result(page, 12000, store, session, "test-call")
                self.assertIn('text', bounded.content)
                self.assertLessEqual(len(encoded(bounded.content)), 12000 + ENVELOPE_CHARS)
                pieces.append(bounded.content['text'])
                next_offset = bounded.content['next_offset']
                if next_offset is None:
                    break
                self.assertGreater(next_offset, offset)
                offset = next_offset
            else:
                self.fail('pagination did not terminate')
            self.assertEqual(json.loads(''.join(pieces)), raw)
            page = await read.execute({'output_id': ident, 'query': 'NEEDLE'}, context(root, 100))
            self.assertTrue(page.content['found'])
            store.close()

    def test_archive_failure_preserves_execution_truth(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = Store(Path(directory) / 'state.db')
            stack.callback(store.close)
            session = store.create_session(directory)
            with patch.object(store, 'save_code_output', side_effect=OSError('full')):
                result = bound_result(ToolResult({'stdout': 'x' * 74000, 'exit_code': 0},
                                                effect='confirmed'), 200, store, session, "test-call")
            self.assertTrue(result.success)
            self.assertEqual(result.effect, 'confirmed')
            self.assertIn('output_archive_error', result.content)
            self.assertNotIn('next_read', result.content)
            self.assertLessEqual(len(encoded(result.content)), 200 + ENVELOPE_CHARS)
            store.close()

    def test_partial_archive_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            store = Store(Path(directory) / 'state.db')
            stack.callback(store.close)
            session = store.create_session(directory)
            with patch('nova.core.output_boundary.ARCHIVE_CHARS', 50):
                result = bound_result(ToolResult({'text': 'x' * 74000}), 100, store, session, "test-call")
            self.assertFalse(result.content['output_archive']['complete'])
            store.close()
