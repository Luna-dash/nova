"""Bounded code previews retain conclusions without adding execution modes."""
import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nova.core.types import ToolContext
from nova.store.sqlite import Store
from nova.tools.execution import MAX_OUTPUT, _OutputPreview, _TerminalStreamFilter, execute_code
from nova.tools.output import OutputCapture, output_tools


class CodePreviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(str(self.root))
        self.ctx = ToolContext(self.root, asyncio.Event(), call_id='preview')

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def run_code(self, script, *, capture=False):
        return await execute_code({'script': script}, self.ctx,
            capture_factory=(lambda cid: OutputCapture(self.store, self.session, cid)) if capture else None)

    def assert_bounded(self, result):
        self.assertLessEqual(sum(len(result.content[s]) for s in ('stdout', 'stderr')), MAX_OUTPUT)

    def test_preview_cache_is_bounded_across_chunk_boundaries(self):
        text = ''.join(chr(0x4e00 + i % 5000) for i in range(100003))
        for chunk_size in (1, 4096, 11999, 12000, 24001):
            with self.subTest(chunk_size=chunk_size):
                preview = _OutputPreview()
                for offset in range(0, len(text), chunk_size):
                    preview.feed(text[offset:offset + chunk_size])
                    self.assertLessEqual(len(preview.head) + len(preview.tail), MAX_OUTPUT)
                self.assertEqual(preview.count, len(text))
                for limit in (12000, 17003, MAX_OUTPUT):
                    rendered = preview.render(limit, 'not archived')
                    self.assertEqual(len(rendered), limit)
                    head, tail = rendered.split('\n[... output omitted; not archived ...]\n')
                    self.assertEqual(head, text[:len(head)])
                    self.assertEqual(tail, text[-len(tail):])

    async def test_short_output_is_unchanged(self):
        result = await self.run_code("import sys; sys.stdout.write('中文'); sys.stderr.write('error')")
        self.assertTrue(result.success)
        self.assertEqual(result.content['stdout'], '中文')
        self.assertEqual(result.content['stderr'], 'error')
        self.assertFalse(result.content['truncated'])
        self.assertNotIn('output_archive', result.content)

    async def test_each_stream_keeps_head_and_tail_in_either_arrival_order(self):
        for first in ('stdout', 'stderr'):
            with self.subTest(first=first):
                second = 'stderr' if first == 'stdout' else 'stdout'
                result = await self.run_code(
                    f"import sys,time; sys.{first}.write('{first}-HEAD' + '中'*70000 + '{first}-TAIL'); "
                    f"sys.{first}.flush(); time.sleep(.05); "
                    f"sys.{second}.write('{second}-HEAD' + '文'*70000 + '{second}-TAIL'); sys.exit(3)")
                self.assertFalse(result.success)
                self.assertEqual(result.effect, 'confirmed')
                self.assertEqual(result.content['exit_code'], 3)
                self.assertTrue(result.content['truncated'])
                self.assert_bounded(result)
                for stream in ('stdout', 'stderr'):
                    text = result.content[stream]
                    self.assertTrue(text.startswith(stream + '-HEAD'))
                    self.assertTrue(text.endswith(stream + '-TAIL'))
                    self.assertIn('omitted', text)
                    self.assertIn('not archived', text)
                    self.assertIn('unavailable', text)
                    self.assertNotIn('\ufffd', text)
                    self.assertEqual(len(text), MAX_OUTPUT // 2)

    async def test_short_stream_leaves_budget_for_large_stream(self):
        for stream, other in [('stdout', 'stderr'), ('stderr', 'stdout')]:
            with self.subTest(stream=stream):
                result = await self.run_code(f"import sys; sys.{stream}.write('HEAD' + 'x'*50000 + 'TAIL'); "
                                             f"sys.{other}.write('small')")
                self.assert_bounded(result)
                self.assertEqual(result.content[other], 'small')
                self.assertEqual(len(result.content[stream]), MAX_OUTPUT - 5)
                self.assertTrue(result.content[stream].endswith('TAIL'))
        empty = await self.run_code("print('HEAD' + 'x'*50000 + 'TAIL', end='')")
        self.assertEqual(len(empty.content['stdout']), MAX_OUTPUT)
        self.assertEqual(empty.content['stderr'], '')

    async def test_output_at_limit_is_not_changed(self):
        result = await self.run_code(f"import sys; sys.stdout.write('a'*{MAX_OUTPUT - 5}); sys.stderr.write('small')")
        self.assertEqual(result.content['stdout'], 'a' * (MAX_OUTPUT - 5))
        self.assertEqual(result.content['stderr'], 'small')
        self.assertFalse(result.content['truncated'])
        self.assert_bounded(result)

    async def test_complete_archive_keeps_middle_retrievable(self):
        result = await self.run_code("import sys; sys.stdout.write('HEAD'+'x'*30000+'MIDDLE'+'y'*30000+'TAIL')", capture=True)
        self.assert_bounded(result)
        text = result.content['stdout']
        self.assertTrue(text.startswith('HEAD'))
        self.assertTrue(text.endswith('TAIL'))
        self.assertNotIn('MIDDLE', text)
        self.assertIn('output_read', text)
        self.assertIn('archive complete', text)
        archive = result.content['output_archive']
        self.assertTrue(archive['complete'])
        restored = await output_tools(self.store, self.session)[0].execute(
            {'output_id': archive['output_id'], 'query': 'MIDDLE'}, self.ctx)
        self.assertTrue(restored.content['found'])

    async def test_partial_archive_and_failed_save_are_not_full_recovery(self):
        script = "import sys; sys.stdout.write('HEAD' + 'x'*50000 + 'TAIL'); sys.exit(3)"
        with patch('nova.tools.output.CAPTURE_CHARS', 6500):
            partial = await self.run_code(script, capture=True)
        self.assertFalse(partial.content['output_archive']['complete'])
        self.assertIn('archive partial', partial.content['stdout'])
        self.assertIn('unavailable', partial.content['stdout'])
        self.assertTrue(partial.content['stdout'].endswith('TAIL'))
        with patch('nova.tools.output.SESSION_CHARS', 1):
            failed = await self.run_code(script, capture=True)
        self.assertNotIn('output_archive', failed.content)
        self.assertIn('output_archive_error', failed.content)
        self.assertIn('archive save failed', failed.content['stdout'])
        self.assertIn('unavailable', failed.content['stdout'])
        for result in (partial, failed):
            self.assertFalse(result.success)
            self.assertEqual(result.effect, 'confirmed')
            self.assertEqual(result.content['exit_code'], 3)
            self.assert_bounded(result)

    def test_terminal_stream_filter_handles_split_ansi_crlf_progress_and_short_repeats(self):
        raw = (
            '\x1b[1;32mBuild start\x1b[0m\r\n'
            + ''.join(f'\x1b[2KDownloading {i}/200\r' for i in range(1, 200))
            + '\x1b[2KDownloading 200/200\r\n'
            + 'ok\r\n' * 5
            + '[WARN] retrying upstream socket connection on port 5432\r\n' * 40
            + '\x1b[31mAssertionError: expected 42\x1b[0m\r\n'
        )
        for chunk_size in (1, 3, 17, 128, len(raw)):
            with self.subTest(chunk_size=chunk_size):
                flt = _TerminalStreamFilter()
                pieces = []
                for pos in range(0, len(raw), chunk_size):
                    end = pos + chunk_size
                    pieces.append(flt.feed(raw[pos:end], final=(end >= len(raw))))
                cleaned = ''.join(pieces)
                self.assertNotIn('\x1b', cleaned)
                self.assertNotIn('Downloading 1/200', cleaned)
                self.assertIn('Build start\r\nDownloading 200/200\r\n', cleaned)
                # Short "ok\r\n" x 5 must NOT expand into a longer marker.
                self.assertIn('ok\r\n' * 5, cleaned)
                self.assertIn('[... repeated 37 identical lines ...]\r\n', cleaned)
                self.assertTrue(cleaned.endswith('AssertionError: expected 42\r\n'))
                self.assertGreater(flt.filtered_chars, 3000)

    async def test_execution_filters_noisy_preview_while_preserving_verbatim_archive(self):
        script = (
            "import sys\n"
            "sys.stdout.write('\\x1b[32mSTART\\x1b[0m\\n')\n"
            "for i in range(600):\n"
            "    sys.stdout.write(f'Progress frame {i:04d}/0600 [' + '=' * 20 + ']\\r')\n"
            "sys.stdout.write('Progress frame 0600/0600 [====================]\\n')\n"
            "for _ in range(120):\n"
            "    sys.stdout.write('[INFO] polling worker heartbeat status...\\n')\n"
            "sys.stdout.write('\\x1b[31mFINAL_ERROR: boom\\x1b[0m\\n')\n"
        )
        result = await self.run_code(script, capture=True)
        self.assertTrue(result.success)
        self.assertTrue(result.content.get('terminal_filtered'))
        self.assertFalse(result.content['truncated'])
        stdout = result.content['stdout']
        self.assertNotIn('\x1b', stdout)
        self.assertNotIn('Progress frame 0001', stdout)
        self.assertIn('START', stdout)
        self.assertIn('Progress frame 0600/0600', stdout)
        self.assertIn('repeated 117 identical lines', stdout)
        self.assertIn('FINAL_ERROR: boom', stdout)
        self.assertLess(len(stdout), 600)
        # Raw archive (>6000 raw chars) remains 100% verbatim including ANSI and \r frames.
        archive = result.content['output_archive']
        saved = self.store.code_output(self.session, archive['output_id'])['streams']['stdout']
        self.assertIn('\x1b[32mSTART\x1b[0m', saved)
        self.assertIn('Progress frame 0001/0600', saved)


if __name__ == '__main__':
    unittest.main()
