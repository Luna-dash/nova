"""Regression tests for Phase 2: workspace search/read, file_patch preview/CRLF, code_run env/progress/timeout."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.activation import ToolActivationPlugin
from nova.tools.execution import execution_tools
from nova.tools.files import file_tools, preview_diff
from nova.tools.output import OutputCapture, output_tools
from nova.tools.progress import ProgressChannel
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class Phase2CoreToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_multiline_log_stream_read_tail_and_gbk_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1.4 MB multi-line log file (> 1 MB MAX_FILE) streams cleanly with start/tail.
            big_log = root / 'app.log'
            lines = [f'line-{i:05d}: ' + ('x' * 60) for i in range(1, 20001)]
            big_log.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            self.assertGreater(big_log.stat().st_size, 1_000_000)

            gbk_file = root / 'gbk.txt'
            gbk_file.write_bytes('中文GBK日志第一行\r\n第二行内容\r\n'.encode('gb18030'))

            reg = Registry(workspace_tools())
            ctx = ToolContext(root, asyncio.Event())

            head = await reg.get('file_read').execute({'path': 'app.log', 'start': 5, 'count': 3}, ctx)
            self.assertTrue(head.success, head)
            self.assertTrue(head.content['read_only_large_file'])
            self.assertIsNone(head.content['sha256'])
            self.assertEqual(head.content['total_lines'], 20000)
            self.assertIn('5: line-00005:', head.content['content'])

            tail = await reg.get('file_read').execute({'path': 'app.log', 'tail': True, 'count': 2}, ctx)
            self.assertTrue(tail.success, tail)
            self.assertIn('20000: line-20000:', tail.content['content'])
            self.assertNotIn('19998:', tail.content['content'])

            gbk = await reg.get('file_read').execute({'path': 'gbk.txt'}, ctx)
            self.assertTrue(gbk.success, gbk)
            self.assertEqual(gbk.content['encoding'], 'gb18030')
            self.assertIn('中文GBK日志第一行', gbk.content['content'])

    async def test_search_respects_gitignore_context_lines_and_skips_build_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.gitignore').write_text('ignored_dir/\n*.generated.txt\n', encoding='utf-8')
            (root / 'ignored_dir').mkdir()
            (root / 'ignored_dir' / 'a.txt').write_text('needle_hit\n', encoding='utf-8')
            (root / 'dist').mkdir()
            (root / 'dist' / 'bundle.js').write_text('needle_hit\n', encoding='utf-8')
            (root / 'skip.generated.txt').write_text('needle_hit\n', encoding='utf-8')
            (root / 'src.py').write_text('before_line\nneedle_hit = 1\nafter_line\n', encoding='utf-8')

            reg = Registry(workspace_tools())
            ctx = ToolContext(root, asyncio.Event())

            res = await reg.get('search_text').execute({'query': 'needle_hit', 'context_lines': 1}, ctx)
            self.assertTrue(res.success, res)
            self.assertEqual(res.content['match_count'], 1)
            self.assertIn('before_line', res.content['matches'][0])
            self.assertIn('after_line', res.content['matches'][0])

            # Explicit respect_gitignore=False includes gitignored files (still skips SEARCH_IGNORED dist).
            all_res = await reg.get('search_text').execute({'query': 'needle_hit', 'respect_gitignore': False}, ctx)
            self.assertEqual(all_res.content['match_count'], 3)

    async def test_file_patch_large_preview_diff_hash_conflict_hint_and_replace_all(self):
        # >32KB file still produces a real bounded unified diff instead of "[diff omitted]".
        before_lines = [f'row {i:04d}: payload text here\n' for i in range(1200)]
        after_lines = list(before_lines)
        after_lines[600] = 'row 0600: MODIFIED VALUE\n'
        before = ''.join(before_lines).encode('utf-8')
        after = ''.join(after_lines).encode('utf-8')
        self.assertGreater(len(before) + len(after), 32000)
        diff = preview_diff(before, after, 'big.py')
        self.assertIn('-row 0600: payload text here', diff)
        self.assertIn('+row 0600: MODIFIED VALUE', diff)
        self.assertNotIn('[diff omitted', diff)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / 'code.py'
            p.write_text('foo = 1\nbar = foo + foo\n', encoding='utf-8')
            real_hash = hashlib.sha256(p.read_bytes()).hexdigest()
            reg = Registry(file_tools())
            ctx = ToolContext(root, asyncio.Event())

            # hash_conflict returns current_sha256 & current_bytes.
            conflict = await reg.get('file_patch').execute({
                'path': 'code.py', 'expected_hash': '0' * 64,
                'old_content': 'foo', 'new_content': 'baz',
            }, ctx)
            self.assertFalse(conflict.success)
            self.assertEqual(conflict.content['code'], 'hash_conflict')
            self.assertEqual(conflict.content['current_sha256'], real_hash)
            self.assertEqual(conflict.content['current_bytes'], len(p.read_bytes()))

            # replace_all replaces every occurrence cleanly.
            replaced = await reg.get('file_patch').execute({
                'path': 'code.py', 'expected_hash': real_hash,
                'old_content': 'foo', 'new_content': 'baz', 'replace_all': True,
            }, ctx)
            self.assertTrue(replaced.success, replaced)
            self.assertEqual(replaced.content['replacements'], 3)
            self.assertEqual(p.read_text(encoding='utf-8'), 'baz = 1\nbar = baz + baz\n')

    async def test_code_run_env_proxy_cwd_import_and_chunked_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'local_helper.py').write_text('VALUE = 42\n', encoding='utf-8')
            reg = Registry(execution_tools())
            emitted = []
            cancel = asyncio.Event()
            channel = ProgressChannel(lambda ev: emitted.append(ev.text), 'r1', 'c1', 'code_run', cancel)
            channel.task = asyncio.current_task()
            ctx = ToolContext(root, cancel, run_id='r1', call_id='c1', tool_name='code_run',
                              emit=channel.emit)

            with patch.dict(os.environ, {'HTTPS_PROXY': 'http://127.0.0.1:7890', 'NOVA_SECRET_KEY': 'hidden'}):
                res = await reg.get('code_run').execute({
                    'script': (
                        "import os, local_helper; "
                        "print('P=' + str(os.getenv('HTTPS_PROXY'))); "
                        "print('S=' + str(os.getenv('NOVA_SECRET_KEY'))); "
                        "print('H=' + str(local_helper.VALUE)); "
                        "print('Z' * 3500)"
                    ),
                    'timeout': 30,
                }, ctx)
            self.assertTrue(res.success, res)
            self.assertIn('P=http://127.0.0.1:7890', res.content['stdout'])
            self.assertIn('S=None', res.content['stdout'])
            self.assertIn('H=42', res.content['stdout'])
            # Progress >2000 chars must be chunked and delivered instead of silently dropped.
            self.assertGreaterEqual(sum(len(t) for t in emitted), 3500)
            self.assertTrue(all(len(t) <= ProgressChannel.MAX_TEXT for t in emitted))
            # Schema timeout upper bound is 900s.
            self.assertEqual(reg.get('code_run').schema['properties']['timeout']['maximum'], 900)

    async def test_b1_recoverable_code_run_timeout_continues_run_and_auto_activates_output_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'work'
            ws.mkdir()
            store = Store(root / 'state.db')
            try:
                sid = store.create_session(str(ws))
                capture_factory = lambda call_id: OutputCapture(store, sid, call_id)
                tools = [*workspace_tools(), *output_tools(store, sid), *execution_tools(capture_factory=capture_factory)]
                model = FakeModel([
                    # Step 1: code_run times out after printing partial progress + large output triggering archive.
                    ModelReply(text='', calls=(
                        ToolCall('c1', 'code_run', {
                            'script': "import time; print('partial_ok'); print('L' * 7000, flush=True); time.sleep(10)",
                            'timeout': 0.5,
                        }),
                    )),
                    # Step 2: model sees timeout output in same run (NOT locked into needs_review) and retries cleanly.
                    ModelReply(text='', calls=(
                        ToolCall('c2', 'code_run', {'script': "print('retry_done')", 'timeout': 10}),
                    )),
                    ModelReply(text='recovered after timeout'),
                ])
                activator = ToolActivationPlugin(store, sid)
                ctrl = Controller(
                    store, sid, model, Registry(tools),
                    approval_mode='trusted',
                    plugins=(activator,),
                )
                # Before execution, output_read is deferred.
                self.assertTrue(ctrl.tools.is_deferred('output_read'))

                ctrl.send('run slow then recover')
                await ctrl.drain()

                runs = store.runs(sid)
                self.assertEqual(runs[0]['status'], 'completed')
                calls = store.calls(runs[0]['id'])
                self.assertEqual(calls[0]['effect'], 'unknown')
                self.assertEqual(calls[0]['state'], 'failed')
                self.assertEqual(calls[1]['state'], 'succeeded')
                # output_read was automatically activated right after the archived code_run output.
                self.assertFalse(ctrl.tools.is_deferred('output_read'))
                # Model saw output_read in its step-2 tool schemas without manual activate_tools.
                step2_tools = {t['name'] for t in model.requests[1].tools}
                self.assertIn('output_read', step2_tools)
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
