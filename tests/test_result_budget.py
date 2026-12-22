"""Batch preview limits must retain status and lossless recovery paths."""
import asyncio
import json
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolContext, ToolResult
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.execution import execute_code
from nova.tools.output import OutputCapture, output_tools
from nova.tools.registry import Registry, Tool
from nova.tools.workspace import workspace_tools


class ResultBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_controller_divides_batch_and_resets_next_turn(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            seen = []
            async def probe(args, ctx):
                seen.append(ctx.output_limit)
                return {'ok': True}
            session = store.create_session(directory)
            model = FakeModel([
                ModelReply(calls=tuple(ToolCall(f'c{i}', 'probe', {}) for i in range(4))),
                ModelReply(calls=(ToolCall('solo', 'probe', {}),)),
                ModelReply(text='done')])
            controller = Controller(store, session, model, Registry([Tool('probe', probe)]))
            controller.send('go')
            await controller.drain()
            self.assertEqual(seen, [3000] * 4 + [12000])
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')

    async def test_forward_reuse_fairness_order_and_turn_reset(self):
        for sizes, expected in [([100, 100, 20000], [4000, 5950, 11800]),
                                ([20000, 100, 100], [4000, 4000, 7900]),
                                ([20000] * 3, [4000] * 3),
                                ([0] * 3, [4000, 6000, 12000])]:
            with self.subTest(sizes=sizes), tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
                seen, used = [], []
                async def probe(args, ctx):
                    seen.append(ctx.output_limit)
                    n = min(args['size'], ctx.output_limit)
                    used.append(n)
                    return ToolResult({'text': 'x' * n}, output_chars=n)
                session = store.create_session(directory)
                model = FakeModel([
                    ModelReply(calls=tuple(ToolCall(str(i), 'probe', {'size': n}) for i, n in enumerate(sizes))),
                    ModelReply(calls=(ToolCall('solo', 'probe', {'size': 1}),)),
                    ModelReply(text='done')])
                controller = Controller(store, session, model, Registry([Tool('probe', probe)]))
                controller.send('go')
                await controller.drain()
                self.assertEqual(seen, expected + [12000])
                self.assertLessEqual(sum(used[:-1]), 12000)
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')

    async def test_real_read_batch_reuses_short_results_without_losing_tail(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            root = Path(directory)
            for name, text in [('short', 'ok'), ('large', 'z' * 15000)]:
                (root / name).write_text(text, encoding='utf-8')
            read = Registry(workspace_tools()).get('file_read')
            seen = []
            async def probe(args, ctx):
                result = await read.execute(args, ctx)
                seen.append((ctx.output_limit, result))
                return result
            session = store.create_session(directory)
            model = FakeModel([
                ModelReply(calls=tuple(ToolCall(str(i), 'read', {'path': name})
                                      for i, name in enumerate(['short', 'missing', 'large']))),
                ModelReply(text='done')])
            controller = Controller(store, session, model, Registry([Tool('read', probe)]))
            controller.send('go')
            await controller.drain()
            self.assertEqual(seen[0][0], 4000)
            self.assertGreater(seen[1][0], 5980)
            self.assertGreater(seen[2][0], 11960)
            self.assertLessEqual(sum(r.output_chars for _, r in seen), 12000)
            large = seen[-1][1].content
            head_text = large['content'].split(': ', 1)[1]
            self.assertGreater(len(head_text), 10000)
            tail = await read.execute(large['next_read'], ToolContext(root, asyncio.Event(), output_limit=12000))
            tail_text = tail.content['content'].split(': ', 1)[1]
            self.assertEqual(head_text + tail_text, 'z' * 15000)
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')

    async def test_multiline_json_cost_and_escaped_long_line_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            read = Registry(workspace_tools()).get('file_read')
            lines = ['x' * 40 for _ in range(200)]
            (root / 'multi').write_text('\n'.join(lines), encoding='utf-8')
            result = await read.execute({'path': 'multi'}, ToolContext(root, asyncio.Event(), output_limit=12000))
            self.assertEqual(len(result.content['content'].splitlines()), 200)
            self.assertEqual(result.output_chars, len(json.dumps(result.content['content'], ensure_ascii=False)))
            self.assertLessEqual(result.output_chars, 12000)
            text = ('中文\t"\\' * 400)
            (root / 'escaped').write_text(text, encoding='utf-8')
            for budget in (60, 101, 1000, 15000):
                args, parts = {'path': 'escaped'}, []
                for _ in range(1000):
                    page = await read.execute(args, ToolContext(root, asyncio.Event(), output_limit=budget))
                    content_str = page.content['content']
                    self.assertTrue(content_str)
                    self.assertEqual(page.output_chars, len(json.dumps(content_str, ensure_ascii=False)))
                    self.assertLessEqual(page.output_chars, budget)
                    parts.append(content_str.split(': ', 1)[1])
                    args = page.content['next_read']
                    if args is None:
                        break
                self.assertIsNone(args)
                self.assertEqual(''.join(parts), text)
            for budget in (0, 1, 5):
                page = await read.execute({'path': 'escaped'}, ToolContext(root, asyncio.Event(), output_limit=budget))
                self.assertEqual(page.content['content'], '')
                self.assertEqual(page.output_chars, 0)
                self.assertEqual(page.content['next_read'], {'path': 'escaped', 'start': 1})

    async def test_configured_caps_leave_budget_for_later_calls(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            seen = []
            async def probe(args, ctx):
                seen.append(ctx.output_limit)
                return ToolResult({}, output_chars=ctx.output_limit)
            session = store.create_session(directory)
            model = FakeModel([
                ModelReply(calls=(ToolCall('a', 'code_run', {}), ToolCall('b', 'file_read', {}))),
                ModelReply(calls=(ToolCall('c', 'file_read', {}),)), ModelReply(text='done')])
            controller = Controller(store, session, model,
                Registry([Tool('code_run', probe), Tool('file_read', probe)]),
                tool_batch_chars=15000, file_read_chars=13000, code_run_chars=2000)
            controller.send('go')
            await controller.drain()
            self.assertEqual(seen, [2000, 13000, 13000])
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')

    def test_invalid_configured_caps(self):
        for name in ('tool_batch_chars', 'file_read_chars', 'code_run_chars'):
            for value in (0, -1, True, 1.5, '100'):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    Controller(None, None, None, None, **{name: value})

    def test_accounting_rejects_invalid_values(self):
        for value in (-1, True, 1.5, '3'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ToolResult({}, output_chars=value)

    async def test_small_execution_is_archived_if_batch_preview_clips_it(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            root = Path(directory)
            session = store.create_session(directory)
            ctx = ToolContext(root, asyncio.Event(), call_id='small', output_limit=1000)
            result = await execute_code({'script': "print('HEAD'+'x'*4000+'TAIL', end='')"}, ctx,
                capture_factory=lambda cid: OutputCapture(store, session, cid))
            self.assertTrue(result.success)
            self.assertEqual(result.output_chars, 1000)
            self.assertEqual(result.content['exit_code'], 0)
            self.assertLessEqual(len(result.content['stdout']) + len(result.content['stderr']), 1000)
            self.assertTrue(result.content['stdout'].endswith('TAIL'))
            archive = result.content['output_archive']
            self.assertTrue(archive['complete'])
            page = await output_tools(store, session)[0].execute(
                {'output_id': archive['output_id'], 'limit': 12000}, ctx)
            self.assertEqual(len(page.content['text']), 1000)
            self.assertEqual(page.content['next_offset'], 1000)
            recovered = page.content['text']
            offset = page.content['next_offset']
            while offset is not None:
                page = await output_tools(store, session)[0].execute(
                    {'output_id': archive['output_id'], 'offset': offset, 'limit': 12000}, ctx)
                self.assertLessEqual(len(page.content['text']), 1000)
                recovered += page.content['text']
                offset = page.content['next_offset']
            self.assertEqual(recovered, 'HEAD' + 'x' * 4000 + 'TAIL')
            self.assertEqual(store.code_output(session, archive['output_id'])['streams']['stdout'],
                             'HEAD' + 'x' * 4000 + 'TAIL')
            tiny = await execute_code({'script': "print('x'*1000)"}, replace(ctx, output_limit=1))
            self.assertLessEqual(len(tiny.content['stdout']), 1)
            self.assertTrue(tiny.content['truncated'])

    async def test_odd_and_tiny_allowances_bound_both_streams(self):
        with tempfile.TemporaryDirectory() as directory:
            ctx = ToolContext(Path(directory), asyncio.Event())
            for limit in (0, 1, 999):
                with self.subTest(limit=limit):
                    result = await execute_code(
                        {'script': "import sys; print('a'*2000); print('b'*2000, file=sys.stderr)"},
                        replace(ctx, output_limit=limit))
                    self.assertTrue(result.success)
                    self.assertTrue(result.content['truncated'])
                    self.assertLessEqual(sum(len(result.content[s]) for s in ('stdout', 'stderr')), limit)

    async def test_file_pages_and_long_line_recovery_under_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            text = 'a' * 5000
            (root / 'code').write_text(text + '\nlast', encoding='utf-8')
            ctx = ToolContext(root, asyncio.Event(), output_limit=1000)
            read = Registry(workspace_tools()).get('file_read')
            args = {'path': 'code'}
            recovered = ''
            for _ in range(20):
                result = await read.execute({**args, 'count': 1}, ctx)
                self.assertTrue(result.success)
                part_text = result.content['content'].split(': ', 1)[1]
                self.assertLessEqual(len(part_text), 1000)
                recovered += part_text
                args = result.content.get('next_read')
                if not args or args['start'] != 1:
                    break
            self.assertEqual(recovered, text)
            self.assertEqual(args, {'path': 'code', 'start': 2})
            result = await read.execute(args, ctx)
            self.assertEqual(result.content['content'], '2: last')
            self.assertIsNone(result.content['next_read'])

    async def test_search_and_listing_respect_small_context_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for i in range(20):
                (root / f'f{i}').write_text(('needle' + 'x' * 1000 + '\n') * 10, encoding='utf-8')
            tools = Registry(workspace_tools())
            ctx = ToolContext(root, asyncio.Event(), output_limit=1000)
            found = await tools.get('search_text').execute({'query': 'needle'}, ctx)
            self.assertTrue(found.success)
            self.assertEqual(found.output_chars, sum(len(x) + 8 for x in found.content['matches']))
            self.assertLessEqual(found.output_chars, 1000)
            self.assertTrue(found.content['truncated'])
            listed = await tools.get('list_files').execute({}, ctx)
            self.assertLessEqual(sum(len(x['path']) + 100 for x in listed.content['entries']), 1000)
            self.assertTrue(listed.content['truncated'])
