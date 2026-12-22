import asyncio
from pathlib import Path
import tempfile
import unittest

from nova.core.types import ToolContext
from nova.tools.registry import Registry, argument_error
from nova.tools.workspace import workspace_tools


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, root, name, args, *, denied=(), cancelled=False):
        tool = Registry(workspace_tools(denied_paths=denied)).get(name)
        self.assertIsNotNone(tool)
        self.assertFalse(tool.may_have_effect)
        self.assertIsNone(argument_error(tool.schema, args))
        event = asyncio.Event()
        if cancelled:
            event.set()
        return await tool.execute(args, ToolContext(root, event))

    async def test_list_is_bounded_and_respects_explicit_denied_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'src').mkdir()
            (root / 'a.txt').write_text('a', encoding='utf-8')
            (root / '.env').write_text('fixture', encoding='utf-8')
            (root / '.git').mkdir()
            (root / '.ssh').mkdir()
            (root / '.ssh' / 'config').write_text('fixture ssh config', encoding='utf-8')
            (root / 'private').mkdir()
            result = await self.invoke(root, 'list_files', {}, denied=[root / 'private'])
            self.assertTrue(result.success)
            self.assertEqual(result.effect, 'none')
            self.assertEqual([e['path'] for e in result.content['entries']],
                             ['.env', '.git', '.ssh', 'a.txt', 'src'])
            read = await self.invoke(root, 'file_read', {'path': '.ssh/config'})
            self.assertTrue(read.success, read)
            self.assertEqual(read.content['content'], '1: fixture ssh config')
            result = await self.invoke(root, 'list_files', {'limit': 1})
            self.assertEqual(len(result.content['entries']), 1)
            self.assertTrue(result.content['truncated'])

    async def test_worktree_metadata_and_development_assets_are_accessible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.git').mkdir()
            (root / '.git' / 'HEAD').write_text('ref: refs/heads/main', encoding='utf-8')
            (root / 'state.db').write_text('fixture database', encoding='utf-8')
            (root / 'sample.key').write_text('fixture key material', encoding='utf-8')

            listing = await self.invoke(root, 'list_files', {})
            self.assertTrue(listing.success)
            self.assertEqual([entry['path'] for entry in listing.content['entries']],
                             ['.git', 'sample.key', 'state.db'])
            for path, expected in [('.git/HEAD', 'ref: refs/heads/main'),
                                   ('state.db', 'fixture database'),
                                   ('sample.key', 'fixture key material')]:
                with self.subTest(path=path):
                    result = await self.invoke(root, 'file_read', {'path': path})
                    self.assertTrue(result.success, result)
                    self.assertEqual(result.content['content'], f'1: {expected}')

    async def test_list_rejects_escape_and_sensitive_components(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in ['../', str(root.parent / 'outside-workspace'), 'C:relative', 'folder/../../x',
                         'x\\..\\..\\outside', 'a:stream', 'CON']:
                with self.subTest(path=path):
                    result = await self.invoke(root, 'list_files', {'path': path})
                    self.assertFalse(result.success)
                    self.assertEqual(result.effect, 'none')

    async def test_parent_relative_path_explains_authorized_absolute_alternative(self):
        with tempfile.TemporaryDirectory() as directory:
            result = await self.invoke(Path(directory), 'file_read', {'path': '../shared/note.txt'})
            self.assertFalse(result.success)
            self.assertEqual(result.content['code'], 'denied_path')
            self.assertEqual(result.content['reason'], 'parent_traversal')
            self.assertIn('absolute', result.content['hint'])
            self.assertIn('authorized', result.content['hint'])

    async def test_absolute_workspace_root_is_authorized(self):
        with tempfile.TemporaryDirectory() as directory:
            result = await self.invoke(Path(directory), 'list_files', {'path': str(Path(directory).resolve())})
            self.assertTrue(result.success)

    async def test_list_errors_and_cancel_are_tool_outcomes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'file').write_text('x', encoding='utf-8')
            for args, code in [({'path': 'missing'}, 'io_error'),
                               ({'path': 'file'}, 'not_directory')]:
                result = await self.invoke(root, 'list_files', args)
                self.assertEqual(result.content['code'], code)
                self.assertFalse(result.success)
            result = await self.invoke(root, 'list_files', {}, cancelled=True)
            self.assertEqual(result.content['code'], 'cancelled')

    async def test_read_pages_unicode_and_empty_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'note.txt').write_text('第一行\nsecond\nthird', encoding='utf-8')
            result = await self.invoke(root, 'file_read', {'path': 'note.txt', 'start': 2, 'count': 1})
            self.assertTrue(result.success)
            self.assertEqual(result.content['content'], '2: second')
            self.assertEqual(result.content['start_line'], 2)
            self.assertEqual(result.content['end_line'], 2)
            self.assertEqual(result.content['next_start'], 3)
            self.assertEqual(result.content['total_lines'], 3)
            self.assertTrue(result.content['truncated'])
            end = await self.invoke(root, 'file_read', {'path': 'note.txt', 'start': 3})
            self.assertEqual(end.content['next_start'], None)
            self.assertEqual(end.content['total_lines'], 3)
            self.assertFalse(end.content['truncated'])
            (root / 'empty').touch()
            empty = await self.invoke(root, 'file_read', {'path': 'empty'})
            self.assertEqual(empty.content['content'], '')
            self.assertEqual(empty.content['total_lines'], 0)

    async def test_read_rejects_nontext_oversized_private_and_nonfiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, data, code in [('binary', b'a\x00b', 'binary_file'),
                                     ('bad', b'\xff', 'unsupported_encoding'),
                                     ('large', b'a' * 1_000_001, 'file_too_large')]:
                (root / name).write_bytes(data)
                result = await self.invoke(root, 'file_read', {'path': name})
                self.assertFalse(result.success)
                self.assertEqual(result.content['code'], code)
                self.assertEqual(result.effect, 'none')
            for name in ['.', '../outside', '.env', 'missing']:
                self.assertFalse((await self.invoke(root, 'file_read', {'path': name})).success)

    async def test_read_long_line_is_explicit_and_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'long').write_text('a' * 30000 + '\nlast', encoding='utf-8')
            result = await self.invoke(root, 'file_read', {'path': 'long'})
            self.assertTrue(result.content['truncated'])
            self.assertTrue(result.content['content'].startswith('1: '))
            self.assertLess(len(str(result.content)), 20000)
            self.assertEqual(result.content['total_lines'], 2)
            self.assertEqual(result.content['next_start'], 2)
            self.assertIn('line_too_long', result.content['reason'])
            following = await self.invoke(root, 'file_read', {'path': 'long', 'start': 2})
            self.assertEqual(following.content['content'], '2: last')
            self.assertFalse(following.content['truncated'])

            (root / 'long-last').write_text('a' * 30000 + '\n', encoding='utf-8')
            last = await self.invoke(root, 'file_read', {'path': 'long-last'})
            self.assertIn('line_too_long', last.content['reason'])
            self.assertEqual(last.content['total_lines'], 1)
            self.assertIsNone(last.content['next_start'])
            self.assertTrue(last.content['truncated'])

    async def test_read_total_lines_and_continuation_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'mixed').write_bytes(b'\xef\xbb\xbffirst\r\nsecond\rthird\nlast')
            mixed = await self.invoke(root, 'file_read', {'path': 'mixed'})
            self.assertEqual(mixed.content['total_lines'], 4)
            self.assertEqual(mixed.content['content'].splitlines()[0], '1: first')
            self.assertEqual(mixed.content['line_endings'], {'crlf': 1, 'lf': 1, 'cr': 1})
            beyond = await self.invoke(root, 'file_read', {'path': 'mixed', 'start': 5})
            self.assertEqual(beyond.content['total_lines'], 4)
            self.assertEqual(beyond.content['content'], '')
            self.assertIsNone(beyond.content['next_start'])
            self.assertFalse(beyond.content['truncated'])

            (root / 'many').write_text('\n'.join('x' * 200 for _ in range(100)), encoding='utf-8')
            page = await self.invoke(root, 'file_read', {'path': 'many', 'count': 500})
            self.assertEqual(page.content['total_lines'], 100)
            self.assertEqual(page.content['reason'], ['output_limit'])
            returned_lines = page.content['content'].splitlines()
            self.assertLess(len(returned_lines), 100)
            self.assertEqual(page.content['next_start'], len(returned_lines) + 1)
            rest = await self.invoke(root, 'file_read', {'path': 'many', 'count': 500,
                                                        'start': page.content['next_start']})
            self.assertEqual(rest.content['end_line'], 100)
            self.assertIsNone(rest.content['next_start'])
            self.assertFalse(rest.content['truncated'])

    async def test_search_literal_recursive_respects_explicit_denials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'sub').mkdir()
            (root / 'sub/a.txt').write_text('needle.*\nNEEDLE.*\nother', encoding='utf-8')
            (root / '.env').write_text('needle.*', encoding='utf-8')
            (root / 'private').mkdir()
            (root / 'private/hide').write_text('needle.*', encoding='utf-8')
            (root / 'binary').write_bytes(b'needle.*\x00')
            result = await self.invoke(root, 'search_text', {'query': 'needle.*'}, denied=('private',))
            self.assertTrue(result.success)
            self.assertCountEqual([(m.split(':', 2)[0], int(m.split(':', 2)[1])) for m in result.content['matches']],
                                  [('.env', 1), ('sub/a.txt', 1)])
            self.assertFalse(any(m.startswith('private/') for m in result.content['matches']))
            self.assertGreater(result.content['skipped'], 0)
            result = await self.invoke(root, 'search_text',
                                       {'query': 'needle.*', 'case_sensitive': False})
            self.assertEqual(len(result.content['matches']), 4)
            self.assertTrue(any(m.startswith('.env:') for m in result.content['matches']))

    async def test_search_limits_snippets_and_reports_partial(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'long').write_text('x' * 20000 + 'needle\nneedle\nneedle', encoding='utf-8')
            result = await self.invoke(root, 'search_text', {'query': 'needle', 'limit': 1})
            self.assertTrue(result.content['truncated'])
            self.assertIn('match_limit', result.content['reason'])
            self.assertIn('needle', result.content['matches'][0])
            self.assertLess(len(str(result.content)), 2000)
            for i in range(5):
                (root / str(i)).write_text('other', encoding='utf-8')
            with patch('nova.tools.workspace.MAX_ENTRIES', 2):
                result = await self.invoke(root, 'search_text', {'query': 'missing'})
            self.assertTrue(result.content['truncated'])
            self.assertIn('scan_limit', result.content['reason'])

    async def test_search_time_and_byte_budgets_are_explicit(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for i in range(10):
                (root / str(i)).write_text('a' * 900000, encoding='utf-8')
            # Default 64MB search budget scans a 9MB workspace without premature truncation.
            full = await self.invoke(root, 'search_text', {'query': 'missing'})
            self.assertTrue(full.success)
            self.assertFalse(full.content['truncated'])
            self.assertEqual(full.content['bytes_considered'], 9_000_000)
            with patch('nova.tools.workspace.MAX_SEARCH_BYTES', 4_000_000):
                result = await self.invoke(root, 'search_text', {'query': 'missing'})
            self.assertTrue(result.content['truncated'])
            self.assertIn('byte_limit', result.content['reason'])
            with patch('nova.tools.workspace.SECONDS', -1):
                result = await self.invoke(root, 'search_text', {'query': 'a'})
            self.assertFalse(result.success)
            self.assertEqual(result.content['code'], 'time_limit')

    async def test_search_whole_word_and_non_utf8_prefilter_parity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'calls.py').write_text(
                'def rerun():\n'
                '    run_step = 1\n'
                '    # 调用run执行\n'
                '    return run()\n',
                encoding='utf-8',
            )
            (root / 'gbk_doc.txt').write_bytes('中文前缀 target_id 后缀\nother_target_id = 2\n'.encode('gb18030'))
            (root / 'utf16.txt').write_bytes('prefix RUN suffix\nRUNNER\n'.encode('utf-16'))

            # Literal whole_word skips 'rerun' and 'run_step', while matching 'run()' and CJK-adjacent '调用run执行'.
            ww = await self.invoke(root, 'search_text', {'query': 'run', 'whole_word': True})
            self.assertTrue(ww.success)
            self.assertEqual(
                [m.split(':', 2)[:2] for m in ww.content['matches']],
                [['calls.py', '3'], ['calls.py', '4']],
            )

            # Case-insensitive whole_word works across UTF-8 and UTF-16 BOM files.
            ww_ci = await self.invoke(
                root, 'search_text',
                {'query': 'run', 'whole_word': True, 'case_sensitive': False, 'output_mode': 'files'},
            )
            self.assertCountEqual(ww_ci.content['files'], ['calls.py', 'utf16.txt'])

            # GB18030 + whole_word matches exact identifier and excludes 'other_target_id'.
            gb_ww = await self.invoke(root, 'search_text', {'query': 'target_id', 'whole_word': True})
            self.assertEqual(len(gb_ww.content['matches']), 1)
            self.assertTrue(gb_ww.content['matches'][0].startswith('gbk_doc.txt:1:'))

            # Regex + whole_word wraps alternation cleanly.
            rx_ww = await self.invoke(
                root, 'search_text',
                {'query': 'run|target_id', 'regex': True, 'whole_word': True, 'output_mode': 'counts'},
            )
            self.assertEqual(
                rx_ww.content['counts'],
                [{'path': 'calls.py', 'count': 2}, {'path': 'gbk_doc.txt', 'count': 1}],
            )

    async def test_search_depth_and_output_limits(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = root
            for _ in range(33):
                child = child / 'd'
                child.mkdir()
            (child / 'hidden.txt').write_text('needle', encoding='utf-8')
            result = await self.invoke(root, 'search_text', {'query': 'needle'})
            self.assertIn('depth_limit', result.content['reason'])
            self.assertEqual(result.content['matches'], [])
            (root / 'note.txt').write_text('needle ' + 'y' * 200, encoding='utf-8')
            with patch('nova.tools.workspace.MAX_OUTPUT', 100):
                result = await self.invoke(root, 'search_text', {'query': 'needle'})
            self.assertIn('output_limit', result.content['reason'])
            self.assertTrue(result.content['truncated'])

    async def test_search_rejects_bad_roots_and_cancel(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.env').write_text('a', encoding='utf-8')
            for path in ('../outside', 'missing'):
                result = await self.invoke(root, 'search_text', {'query': 'a', 'path': path})
                self.assertFalse(result.success)
            result = await self.invoke(root, 'search_text', {'query': 'a', 'path': '.env'})
            self.assertTrue(result.success, result)
            self.assertTrue(result.content['matches'][0].startswith('.env:'))
            result = await self.invoke(root, 'search_text', {'query': 'a'}, cancelled=True)
            self.assertEqual(result.content['code'], 'cancelled')

    async def test_search_output_modes_files_and_counts_avoid_single_file_flood(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'noisy.py').write_text('\n'.join(f'needle = {i}  # ' + 'x' * 80 for i in range(150)), encoding='utf-8')
            (root / 'target.py').write_text('def handle():\n    return "needle"\n', encoding='utf-8')
            (root / 'clean.py').write_text('def unrelated():\n    return 1\n', encoding='utf-8')
            (root / 'secret').mkdir()
            (root / 'secret' / 'hidden.py').write_text('needle = 999\n', encoding='utf-8')

            files_res = await self.invoke(
                root, 'search_text',
                {'query': 'needle', 'output_mode': 'files', 'limit': 10},
                denied=('secret',),
            )
            self.assertTrue(files_res.success)
            self.assertEqual(files_res.content['output_mode'], 'files')
            self.assertCountEqual(files_res.content['files'], ['noisy.py', 'target.py'])
            self.assertEqual(files_res.content['file_count'], 2)
            self.assertFalse(files_res.content['truncated'])
            self.assertGreater(files_res.output_chars, 0)

            counts_res = await self.invoke(
                root, 'search_text',
                {'query': 'NEEDLE', 'case_sensitive': False, 'output_mode': 'counts', 'limit': 10},
                denied=('secret',),
            )
            self.assertTrue(counts_res.success)
            self.assertEqual(counts_res.content['output_mode'], 'counts')
            self.assertEqual(
                counts_res.content['counts'],
                [{'path': 'noisy.py', 'count': 150}, {'path': 'target.py', 'count': 1}],
            )
            self.assertEqual(counts_res.content['file_count'], 2)
            self.assertEqual(counts_res.content['match_count'], 151)
            self.assertFalse(counts_res.content['truncated'])

    async def test_list_rejects_junction_outside_workspace(self):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root, outside = base / 'root', base / 'outside'
            root.mkdir()
            outside.mkdir()
            link = root / 'link'
            if os.name == 'nt':
                r = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)],
                                   capture_output=True)
                self.assertEqual(r.returncode, 0, r.stderr)
            else:
                link.symlink_to(outside, target_is_directory=True)
            try:
                result = await self.invoke(root, 'list_files', {'path': 'link'})
                self.assertFalse(result.success)
                listed = await self.invoke(root, 'list_files', {})
                self.assertEqual(listed.content['entries'], [])
            finally:
                link.rmdir() if os.name == 'nt' else link.unlink()


class PathHintTests(unittest.TestCase):
    def test_explicit_access_grants_allow_development_asset_extensions(self):
        from nova.tools.workspace import checked_access_path
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / 'state.db', Path(directory) / 'sample.key',
                     Path(directory) / '.env']
            for path in paths:
                path.write_text('fixture', encoding='utf-8')
            self.assertEqual([checked_access_path(path) for path in paths],
                             [path.resolve() for path in paths])

    def test_windows_short_path_normalizes_link_free_prefix_only(self):
        import ctypes
        import os
        import subprocess
        import threading
        from types import SimpleNamespace
        from nova.tools.workspace import ReadError, Workspace
        if os.name != 'nt':
            self.skipTest('Windows 8.3 short path test')
        with tempfile.TemporaryDirectory(prefix='runneradmin_short_path_test_') as directory:
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.windll.kernel32.GetShortPathNameW(directory, buf, 1024)
            short_base = Path(buf.value) if n > 0 else Path(directory)
            if '~' not in str(short_base):
                self.skipTest('8.3 short names disabled on this volume')
            ws_dir = Path(directory) / 'workspace'
            ext_dir = Path(directory) / 'external_grant'
            mem_dir = Path(directory) / 'memory_store'
            outside_dir = Path(directory) / 'outside'
            for d in (ws_dir, ext_dir, mem_dir, outside_dir):
                d.mkdir()
            (ext_dir / 'data.txt').write_text('ok', encoding='utf-8')
            (outside_dir / 'secret.txt').write_text('nope', encoding='utf-8')
            junction = ws_dir / 'escape_link'
            r = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(outside_dir)],
                               capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            try:
                ctx = SimpleNamespace(
                    workspace=ws_dir,
                    files_dir=None,
                    memory_dir=mem_dir,
                    protected_paths=(),
                    access_paths=({'path': str(ext_dir), 'mode': 'write'},),
                    file_scope='workspace',
                    cancelled=threading.Event(),
                )
                ws = Workspace(ctx, (), threading.Event())
                # Short path inside write grant (existing and missing) resolves cleanly.
                self.assertEqual(ws.target(str(short_base / 'external_grant' / 'data.txt')),
                                 (ext_dir / 'data.txt').resolve())
                self.assertEqual(ws.target(str(short_base / 'external_grant' / 'new.txt'),
                                           allow_missing=True, write=True),
                                 (ext_dir / 'new.txt').resolve())
                # Short path inside memory dir triggers memory_tool_required, not denied_path.
                with self.assertRaises(ReadError) as exc:
                    ws.target(str(short_base / 'memory_store' / 'note.md'), allow_missing=True, write=True)
                self.assertEqual(str(exc.exception), 'memory_tool_required')
                # Short path reaching a junction inside workspace is still rejected as link_denied.
                with self.assertRaises(ReadError) as exc:
                    ws.target(str(short_base / 'workspace' / 'escape_link' / 'secret.txt'))
                self.assertEqual(str(exc.exception), 'link_denied')
            finally:
                junction.rmdir()
