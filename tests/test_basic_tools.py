import asyncio
import hashlib
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nova.core.types import ToolContext
from nova.tools.files import file_tools
from nova.tools.execution import execution_tools
from nova.tools.registry import Registry, argument_error
from nova.tools.workspace import workspace_tools


class BasicToolsTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, root, name, args, *, denied=(), ctx=None):
        tools = Registry([*workspace_tools(denied_paths=denied),
                          *file_tools(denied_paths=denied),
                          *execution_tools(denied_paths=denied)])
        tool = tools.get(name)
        self.assertIsNone(argument_error(tool.schema, args))
        return await tool.execute(args, ctx or ToolContext(Path(root), asyncio.Event()))

    async def test_file_write_guidance_and_returned_hash_chain(self):
        write, patch = file_tools()
        self.assertIn('Default mode=create', write.description)
        self.assertIn('refuses existing files', write.description)
        for tool in (write, patch):
            guidance = ' '.join(tool.guidance)
            self.assertNotIn('Read the target first', guidance)
            self.assertIn('sha256', guidance)
            self.assertIn('expected_hash', guidance)
        with tempfile.TemporaryDirectory() as root:
            created = await self.invoke(root, 'file_write', {'path': 'a.txt', 'content': 'one'})
            result = await self.invoke(root, 'file_write', {
                'path': 'a.txt', 'content': '\ntwo', 'mode': 'append',
                'expected_hash': created.content['sha256']})
            self.assertTrue(result.success, result)
            self.assertEqual((Path(root) / 'a.txt').read_text(), 'one\ntwo')

    async def test_create_read_patch_and_modes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'a.txt'
            created = await self.invoke(root, 'file_write', {'path': 'a.txt', 'content': 'one\ntwo'})
            self.assertTrue(created.success)
            self.assertEqual(created.effect, 'confirmed')
            read = await self.invoke(root, 'file_read', {'path': 'a.txt'})
            self.assertEqual(read.content['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            result = await self.invoke(root, 'file_patch', {'path': 'a.txt', 'old_content': 'two',
                'new_content': 'three', 'expected_hash': read.content['sha256']})
            self.assertTrue(result.success)
            for mode, text, expected in [('append', '!', 'one\nthree!'),
                                         ('prepend', '#', '#one\nthree!'),
                                         ('overwrite', 'done', 'done')]:
                result = await self.invoke(root, 'file_write', {'path': 'a.txt', 'content': text,
                    'mode': mode, 'expected_hash': result.content['sha256']})
                self.assertTrue(result.success, result)
                self.assertEqual(path.read_text(encoding='utf-8'), expected)

    async def test_conflict_duplicate_and_bom_crlf(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'a'
            path.write_bytes(b'\xef\xbb\xbfalpha\r\nbeta\r\n')
            original = path.read_bytes()
            result = await self.invoke(root, 'file_patch', {'path': 'a', 'old_content': 'beta',
                'new_content': 'B', 'expected_hash': hashlib.sha256(original).hexdigest()})
            self.assertTrue(result.success)
            self.assertEqual(path.read_bytes(), b'\xef\xbb\xbfalpha\r\nB\r\n')
            stale = await self.invoke(root, 'file_patch', {'path': 'a', 'old_content': 'B',
                'new_content': 'C', 'expected_hash': hashlib.sha256(original).hexdigest()})
            self.assertEqual(stale.content['code'], 'hash_conflict')
            self.assertEqual(stale.effect, 'none')
            path.write_text('same same', encoding='utf-8')
            duplicate = await self.invoke(root, 'file_patch', {'path': 'a', 'old_content': 'same',
                'new_content': 'x', 'expected_hash': hashlib.sha256(path.read_bytes()).hexdigest()})
            self.assertEqual(duplicate.content['code'], 'replacement_not_unique')

    async def test_multiline_patch_newline_diagnostics(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'a'
            original = b'\xef\xbb\xbfalpha\r\nbeta\r\n'
            path.write_bytes(original)
            read = await self.invoke(root, 'file_read', {'path': 'a'})
            self.assertEqual(read.content['line_endings'], {'crlf': 2, 'lf': 0, 'cr': 0})
            # Pure CRLF file auto-adapts LF-only unique patch while preserving BOM and CRLF.
            args = {'path': 'a', 'old_content': 'alpha\nbeta',
                    'new_content': 'A\nB', 'expected_hash': read.content['sha256']}
            adapted = await self.invoke(root, 'file_patch', args)
            self.assertTrue(adapted.success, adapted)
            self.assertEqual(adapted.content.get('newline_adapted'), 'crlf')
            self.assertEqual(path.read_bytes(), b'\xef\xbb\xbfA\r\nB\r\n')
            # Mixed-newline files stay strict and reject mismatched terminators.
            mixed_bytes = b'a\nb\rc\r\nd'
            path.write_bytes(mixed_bytes)
            read = await self.invoke(root, 'file_read', {'path': 'a'})
            self.assertEqual(read.content['line_endings'], {'crlf': 1, 'lf': 1, 'cr': 1})
            failed = await self.invoke(root, 'file_patch', {
                'path': 'a', 'old_content': 'c\nd', 'new_content': 'C\nD',
                'expected_hash': read.content['sha256'],
            })
            self.assertFalse(failed.success)
            self.assertEqual(failed.effect, 'none')
            self.assertEqual(failed.content['matches'], 0)
            self.assertEqual(failed.content['code'], 'replacement_not_unique')
            self.assertIn('line endings', failed.content['hint'])
            self.assertEqual(path.read_bytes(), mixed_bytes)

    async def test_overlapping_patch_matches_are_not_unique(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'a'
            for text, old in [('aaa', 'aa'), ('ababa', 'aba')]:
                with self.subTest(text=text, old=old):
                    original = text.encode()
                    path.write_bytes(original)
                    result = await self.invoke(root, 'file_patch', {
                        'path': 'a', 'old_content': old, 'new_content': 'X',
                        'expected_hash': hashlib.sha256(original).hexdigest()})
                    self.assertFalse(result.success)
                    self.assertEqual(result.effect, 'none')
                    self.assertEqual(result.content['code'], 'replacement_not_unique')
                    self.assertEqual(result.content['matches'], 2)
                    self.assertEqual(path.read_bytes(), original)

    async def test_rejections_and_no_implicit_parent_creation(self):
        with tempfile.TemporaryDirectory() as root:
            for path in ['../escape', 'missing/file', 'blocked/file', 'a:stream']:
                result = await self.invoke(root, 'file_write', {'path': path, 'content': 'x'},
                                           denied=[Path(root) / 'blocked'])
                self.assertFalse(result.success, path)
                self.assertEqual(result.effect, 'none')
            self.assertFalse((Path(root) / 'missing').exists())
            env_result = await self.invoke(root, 'file_write', {'path': '.env', 'content': 'x'})
            self.assertTrue(env_result.success, env_result)
            self.assertEqual((Path(root) / '.env').read_text(encoding='utf-8'), 'x')
            result = await self.invoke(root, 'file_write', {'path': 'a', 'content': 'x'})
            again = await self.invoke(root, 'file_write', {'path': 'a', 'content': 'y'})
            self.assertEqual(again.content['code'], 'already_exists')
            ctx = ToolContext(Path(root), asyncio.Event())
            ctx.cancelled.set()
            cancelled = await self.invoke(root, 'file_write', {'path': 'b', 'content': 'x'}, ctx=ctx)
            self.assertFalse(cancelled.success)
            self.assertFalse((Path(root) / 'b').exists())

    async def test_replace_failure_has_no_published_effect(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'a'
            path.write_text('before', encoding='utf-8')
            with patch('nova.tools.files._publish_replace', side_effect=PermissionError):
                result = await self.invoke(root, 'file_write', {'path': 'a', 'content': 'after',
                    'mode': 'overwrite', 'expected_hash': hashlib.sha256(path.read_bytes()).hexdigest()})
            self.assertEqual(result.effect, 'none')
            self.assertEqual(path.read_text(), 'before')
            self.assertEqual([p.name for p in Path(root).iterdir()], ['a'])

    async def test_python_output_exit_environment_and_bounds(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.dict(os.environ, {'NOVA_TEST_SECRET': 'do-not-inherit'}):
                result = await self.invoke(root, 'code_run', {'script':
                    "import os,sys; print('中文'); print(os.getenv('NOVA_TEST_SECRET')); "
                    "print('err', file=sys.stderr); sys.exit(3)"})
            self.assertFalse(result.success)
            self.assertEqual(result.effect, 'confirmed')
            self.assertEqual(result.content['exit_code'], 3)
            self.assertIn('中文\nNone', result.content['stdout'].replace('\r\n', '\n'))
            self.assertIn('err', result.content['stderr'])
            result = await self.invoke(root, 'code_run', {'script': "print('x'*100000)"})
            self.assertTrue(result.success, result)
            self.assertTrue(result.content['truncated'])
            self.assertLessEqual(len(result.content['stdout']) + len(result.content['stderr']), 24000)

    @unittest.skipUnless(os.name == 'nt' and sys.prefix != sys.base_prefix,
                         'Windows virtual environment only')
    async def test_python_direct_launch_preserves_virtual_environment(self):
        import json
        with tempfile.TemporaryDirectory() as root:
            result = await self.invoke(root, 'code_run', {'script':
                "import sys,json; print(json.dumps([sys.executable,sys.prefix]))"})
            self.assertTrue(result.success, result)
            executable, prefix = json.loads(result.content['stdout'])
            self.assertEqual(Path(executable).resolve(), Path(sys.executable).resolve())
            self.assertEqual(Path(prefix).resolve(), Path(sys.prefix).resolve())

    async def test_powershell(self):
        import shutil
        if not (shutil.which('pwsh') or shutil.which('powershell')):
            self.skipTest('PowerShell not installed')
        with tempfile.TemporaryDirectory() as root:
            result = await self.invoke(root, 'code_run', {'type': 'powershell',
                'script': "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Write-Output 'hello'; exit 7"})
            self.assertEqual(result.content.get('exit_code'), 7, result)
            self.assertIn('hello', result.content['stdout'])
            result = await self.invoke(root, 'code_run', {'type': 'powershell', 'script': 'exit 7'})
            self.assertEqual(result.content['exit_code'], 7)
            self.assertFalse(result.success)
            result = await self.invoke(root, 'code_run', {'type': 'powershell', 'script': "throw 'test-error'"})
            self.assertFalse(result.success)
            self.assertIn('test-error', result.content['stderr'])

    async def test_powershell_unicode_output_without_script_encoding_setup(self):
        import shutil
        engines = [path for name in ('powershell', 'pwsh') if (path := shutil.which(name))]
        if not engines:
            self.skipTest('PowerShell not installed')
        spawn = asyncio.create_subprocess_exec
        with tempfile.TemporaryDirectory() as root:
            for executable in engines:
                async def legacy_console_spawn(*command, **kwargs):
                    if os.name == 'nt' and command[0] == executable:
                        # PS5.1 can inherit a code page changed by another process.
                        # Start with the legacy page before the production gate runs.
                        gate = command[-1].replace("'", "''")
                        command = (*command[:-2], '-Command',
                            "[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(936); "
                            f"& '{gate}'")
                    return await spawn(*command, **kwargs)

                with self.subTest(executable=executable), patch(
                        'nova.tools.execution.shutil.which', return_value=executable), patch(
                        'nova.tools.execution.asyncio.create_subprocess_exec', side_effect=legacy_console_spawn):
                    result = await self.invoke(root, 'code_run', {'type': 'powershell',
                        'script': "Write-Output '中文 ✓ 😀'; [Console]::Error.WriteLine('中文错误 ✓ 😀')"})
                    self.assertTrue(result.success, result)
                    self.assertEqual(result.content['exit_code'], 0)
                    self.assertEqual(result.content['stdout'].strip(), '中文 ✓ 😀')
                    self.assertEqual(result.content['stderr'].strip(), '中文错误 ✓ 😀')
                    failed = await self.invoke(root, 'code_run', {'type': 'powershell',
                        'script': "throw '中文异常 ✓ 😀'"})
                    self.assertFalse(failed.success)
                    self.assertEqual(failed.content['exit_code'], 1)
                    self.assertIn('中文异常 ✓ 😀', failed.content['stderr'])
                    self.assertNotIn('\ufffd', failed.content['stderr'])

    async def test_timeout_kills_descendant(self):
        with tempfile.TemporaryDirectory() as root:
            child = "import time; from pathlib import Path; time.sleep(1.4); Path('leaked').write_text('bad')"
            script = ("import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) +
                      "]); print('ready',flush=True); time.sleep(20)")
            result = await self.invoke(root, 'code_run', {'script': script, 'timeout': 0.5})
            self.assertEqual(result.content.get('reason'), 'timeout', result)
            self.assertEqual(result.effect, 'unknown')
            await asyncio.sleep(1.6)
            self.assertFalse((Path(root) / 'leaked').exists())

    async def test_parent_exit_kills_descendant(self):
        with tempfile.TemporaryDirectory() as root:
            child = "import time; from pathlib import Path; time.sleep(1); Path('leaked').write_text('bad')"
            script = "import subprocess,sys; subprocess.Popen([sys.executable,'-c'," + repr(child) + "])"
            result = await self.invoke(root, 'code_run', {'script': script, 'timeout': 3})
            self.assertTrue(result.success, result)
            await asyncio.sleep(1.2)
            self.assertFalse((Path(root) / 'leaked').exists())

    async def test_task_cancel_closes_process_tree(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = ToolContext(Path(root), asyncio.Event())
            task = asyncio.create_task(self.invoke(root, 'code_run', {'script':
                "import time; from pathlib import Path; Path('ready').write_text('ok'); "
                "time.sleep(1); Path('leaked').write_text('bad')"}, ctx=ctx))
            for _ in range(100):
                if (Path(root) / 'ready').exists():
                    break
                await asyncio.sleep(0.03)
            self.assertTrue((Path(root) / 'ready').exists())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(1.2)
            self.assertFalse((Path(root) / 'leaked').exists())

    async def test_cancel_event_and_bad_cwd(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = ToolContext(Path(root), asyncio.Event())
            task = asyncio.create_task(self.invoke(root, 'code_run',
                {'script': 'import time; time.sleep(20)'}, ctx=ctx))
            await asyncio.sleep(0.3)
            ctx.cancelled.set()
            result = await task
            self.assertEqual(result.content.get('reason'), 'cancelled', result)
            self.assertEqual(result.effect, 'unknown')
            result = await self.invoke(root, 'code_run', {'script': 'pass', 'cwd': '../'})
            self.assertEqual(result.effect, 'none')
            self.assertFalse(result.success)

    async def test_live_native_tool_chain(self):
        from contextlib import redirect_stderr
        from io import StringIO
        import json
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from nova.app import live
        from nova.core.types import ModelReply, ToolCall
        from nova.model.fake import FakeModel
        from nova.store.sqlite import Store

        async def patch_after_read(request):
            # FakeModel sees native persisted messages, not provider wire JSON.
            content = request.messages[-1]['content']['result']
            return ModelReply(calls=(ToolCall('patch', 'file_patch', {
                'path': 'sample.txt', 'old_content': 'before', 'new_content': 'after',
                'expected_hash': content['sha256']}),))

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            model = FakeModel([
                ModelReply(calls=(ToolCall('write', 'file_write',
                    {'path': 'sample.txt', 'content': 'before'}),)),
                ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'sample.txt'}),)),
                patch_after_read,
                ModelReply(calls=(ToolCall('run', 'code_run', {'script':
                    "from pathlib import Path; assert Path('sample.txt').read_text() == 'after'; print('verified')"}),)),
                ModelReply(text='done')])
            model.aclose = AsyncMock()
            args = SimpleNamespace(session=None, workspace=Path(root), home=Path(root) / 'home',
                deny_path=[], max_steps=8, run_timeout=10, question_timeout=5,
                max_tokens=1024, command='run', prompt='edit and verify', interactive=False,
                enable_file_writes=True, enable_code_run=True, approval_mode='auto')
            for key, value in dict(home=Path('.nova'), model='fixture', context_window=128000,
                    max_tokens=1024, context_safety=2048, enable_file_writes=False,
                    enable_code_run=False, approval_mode='ask').items():
                vars(args).setdefault(key, value)
            progress = StringIO()
            with patch('nova.runtime.make_model', return_value=model), redirect_stderr(progress):
                result = await live(store, args)
            self.assertEqual(Path(root, 'sample.txt').read_text(), 'after',
                             (result, store.messages(result['run'])))
            self.assertEqual(store.run(result['run'])['status'], 'completed', result)
            calls = store.calls(result['run'])
            self.assertEqual([c['state'] for c in calls], ['succeeded'] * 4)
            self.assertEqual(calls[-1]['tool_name'], 'code_run')
            self.assertIn('verified', json.dumps(store.messages(result['run'])))
            self.assertIn('Writing file', progress.getvalue())
            self.assertIn('Applying exact replacement', progress.getvalue())
            model.aclose.assert_awaited_once()

    async def test_search_text_regex_glob_and_list_files_depth_glob(self):
        from nova.core.types import ToolContext
        from nova.tools.workspace import workspace_tools
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base / 'sub').mkdir()
            (base / 'sub' / 'alpha.py').write_text('def alpha_fn():\n    return 42\n', encoding='utf-8')
            (base / 'sub' / 'beta.txt').write_text('def alpha_fn():\n    return 99\n', encoding='utf-8')
            tools = {t.name: t for t in workspace_tools()}
            ctx = ToolContext(base, asyncio.Event())

            res = await tools['search_text'].execute({'query': r'alpha_\w+', 'regex': True, 'glob': '*.py'}, ctx)
            self.assertTrue(res.success, res.content)
            self.assertEqual([m.split(':', 1)[0] for m in res.content['matches']], ['sub/alpha.py'])

            bad = await tools['search_text'].execute({'query': '[unclosed', 'regex': True}, ctx)
            self.assertFalse(bad.success)
            self.assertEqual(bad.content['code'], 'invalid_regex')

            listed = await tools['list_files'].execute({'max_depth': 2, 'glob': '*.py'}, ctx)
            self.assertTrue(listed.success, listed.content)
            self.assertEqual([e['path'] for e in listed.content['entries']], ['sub/alpha.py'])

    async def test_host_tracked_observed_hashes_and_relaxed_read_search_caps(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            path = base / 'doc.py'
            path.write_text('alpha = 1\nbeta = 2\n', encoding='utf-8')
            observed: dict[str, str] = {}
            ctx = ToolContext(base, asyncio.Event(), observed_file_hashes=observed)

            # Modifying an existing unread file without expected_hash fails with file_not_read.
            unread = await self.invoke(root, 'file_patch', {
                'path': 'doc.py', 'old_content': 'alpha = 1', 'new_content': 'alpha = 10'}, ctx=ctx)
            self.assertFalse(unread.success)
            self.assertEqual(unread.content['code'], 'file_not_read')

            # Reading records the file hash; subsequent patches succeed without expected_hash.
            read = await self.invoke(root, 'file_read', {'path': 'doc.py', 'count': 800}, ctx=ctx)
            self.assertTrue(read.success)
            p1 = await self.invoke(root, 'file_patch', {
                'path': 'doc.py', 'old_content': 'alpha = 1', 'new_content': 'alpha = 10'}, ctx=ctx)
            self.assertTrue(p1.success, p1.content)
            p2 = await self.invoke(root, 'file_patch', {
                'path': 'doc.py', 'old_content': 'beta = 2', 'new_content': 'beta = 20'}, ctx=ctx)
            self.assertTrue(p2.success, p2.content)
            self.assertEqual(path.read_text(encoding='utf-8'), 'alpha = 10\nbeta = 20\n')

            # External modification on disk still triggers hash_conflict.
            path.write_text('alpha = 999\nbeta = 20\n', encoding='utf-8')
            conflict = await self.invoke(root, 'file_patch', {
                'path': 'doc.py', 'old_content': 'beta = 20', 'new_content': 'beta = 30'}, ctx=ctx)
            self.assertFalse(conflict.success)
            self.assertEqual(conflict.content['code'], 'hash_conflict')

            # Creating a new file records its hash so follow-up file_patch works without re-read.
            created = await self.invoke(root, 'file_write', {'path': 'new.txt', 'content': 'hello\n'}, ctx=ctx)
            self.assertTrue(created.success)
            patched_new = await self.invoke(root, 'file_patch', {
                'path': 'new.txt', 'old_content': 'hello', 'new_content': 'world'}, ctx=ctx)
            self.assertTrue(patched_new.success, patched_new.content)
            self.assertEqual((base / 'new.txt').read_text(encoding='utf-8'), 'world\n')

            # search_text allows context_lines up to 20.
            search = await self.invoke(root, 'search_text', {'query': 'world', 'context_lines': 15}, ctx=ctx)
            self.assertTrue(search.success, search.content)
            self.assertEqual(search.content['match_count'], 1)

    async def test_live_file_patch_without_expected_hash_through_ask_approval(self):
        from nova.core.controller import Controller
        from nova.core.types import ModelReply, ToolCall
        from nova.model.fake import FakeModel
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            base = Path(root)
            (base / 'sample.txt').write_text('before\n', encoding='utf-8')
            sid = store.create_session(base)
            model = FakeModel([
                ModelReply(calls=(ToolCall('r1', 'file_read', {'path': 'sample.txt'}),)),
                ModelReply(calls=(ToolCall('p1', 'file_patch', {
                    'path': 'sample.txt', 'old_content': 'before', 'new_content': 'after'}),)),
                ModelReply(text='done'),
            ])
            tools = Registry([*workspace_tools(), *file_tools()])
            controller = Controller(store, sid, model, tools, approval_mode='ask')
            seen_previews = []

            def approve(pending):
                if pending is None:
                    return
                seen_previews.append(pending['snapshot']['preview'])
                controller.decide_approval(pending['id'], True)

            controller.on_approval = approve
            controller.send('update sample')
            await asyncio.wait_for(controller.drain(), 15)
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            self.assertEqual((base / 'sample.txt').read_text(encoding='utf-8'), 'after\n')
            self.assertEqual(len(seen_previews), 1)
            self.assertIn('-before', seen_previews[0]['diff'])
            self.assertIn('+after', seen_previews[0]['diff'])

    async def test_code_run_invalidation_aba_resistance_and_controller_reconciliation(self):
        import json
        from nova.core.controller import Controller
        from nova.core.file_observations import INVALIDATED_HASH
        from nova.core.types import ModelReply, ToolCall, ToolResult
        from nova.model.fake import FakeModel
        from nova.store.sqlite import Store
        from nova.tools.execution import execution_tools
        from nova.tools.registry import Registry, Tool

        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            mod = base / 'mod.py'
            keep = base / 'keep.py'
            mod.write_text('X = 1\n', encoding='utf-8')
            keep.write_text('K = 10\n', encoding='utf-8')
            observed: dict[str, str] = {}
            ctx = ToolContext(base, asyncio.Event(), observed_file_hashes=observed)
            exec_tool = {t.name: t for t in execution_tools()}['code_run']

            await self.invoke(root, 'file_read', {'path': 'mod.py'}, ctx=ctx)
            await self.invoke(root, 'file_read', {'path': 'keep.py'}, ctx=ctx)
            keep_hash = observed[str(keep.resolve())]

            # 1) code_run mutates mod.py (v1 -> v2): invalidates ONLY mod.py and reports relative path.
            r1 = await exec_tool.execute({
                'script': "from pathlib import Path; Path('mod.py').write_text('X = 2\\n', encoding='utf-8')",
            }, ctx)
            self.assertTrue(r1.success, r1.content)
            self.assertEqual(r1.content.get('invalidated_observations'), ['mod.py'])
            self.assertEqual(observed[str(mod.resolve())], INVALIDATED_HASH)
            self.assertEqual(observed[str(keep.resolve())], keep_hash)

            # 2) ABA revert: code_run #2 reverts mod.py back to 'X = 1\n' (v2 -> v1).
            #    Must NOT re-emit duplicate invalidated_observations AND must STILL reject blind file_patch!
            r2 = await exec_tool.execute({
                'script': "from pathlib import Path; Path('mod.py').write_text('X = 1\\n', encoding='utf-8')",
            }, ctx)
            self.assertTrue(r2.success, r2.content)
            self.assertNotIn('invalidated_observations', r2.content)
            self.assertEqual(observed[str(mod.resolve())], INVALIDATED_HASH)

            aba_patch = await self.invoke(root, 'file_patch', {
                'path': 'mod.py', 'old_content': 'X = 1', 'new_content': 'X = 99',
            }, ctx=ctx)
            self.assertFalse(aba_patch.success)
            self.assertEqual(aba_patch.content['code'], 'hash_conflict')

            # Re-reading mod.py refreshes valid hash so file_patch works cleanly again.
            await self.invoke(root, 'file_read', {'path': 'mod.py'}, ctx=ctx)
            fresh_patch = await self.invoke(root, 'file_patch', {
                'path': 'mod.py', 'old_content': 'X = 1', 'new_content': 'X = 99',
            }, ctx=ctx)
            self.assertTrue(fresh_patch.success, fresh_patch.content)

            # 3) Controller finalize_tool_result catches disk mutations from non-code_run tools (e.g. bg/subagent).
            with Store(base / 'ctrl.db') as store:
                sid = store.create_session(base)

                async def worker_mutator(_args, t_ctx):
                    (t_ctx.workspace / 'keep.py').write_text('K = 20\n', encoding='utf-8')
                    return ToolResult({'delegated': 'ok'}, effect='none')

                reg = Registry([
                    *workspace_tools(),
                    *file_tools(),
                    Tool('subagent_wait_sim', worker_mutator, may_have_effect=False, concurrent_safe=True),
                ])
                model = FakeModel([
                    ModelReply(calls=(ToolCall('c1', 'file_read', {'path': 'keep.py'}),)),
                    ModelReply(calls=(ToolCall('c2', 'subagent_wait_sim', {}),)),
                    ModelReply(calls=(ToolCall('c3', 'file_patch', {
                        'path': 'keep.py', 'old_content': 'K = 10', 'new_content': 'K = 30',
                    }),)),
                    ModelReply(text='checked'),
                ])
                ctrl = Controller(store, sid, model, reg, approval_mode='auto')
                ctrl.send('run worker')
                await asyncio.wait_for(ctrl.drain(), 15)
                calls = store.calls(ctrl.last_run)
                sim_res = json.loads(calls[1]['result_json'])
                self.assertEqual(sim_res.get('invalidated_observations'), ['keep.py'])
                patch_res = json.loads(calls[2]['result_json'])
                self.assertEqual(patch_res.get('code'), 'hash_conflict')

    async def test_cross_instance_observed_hashes_persist_and_detect_offline_edits(self):
        import json
        from nova.core.controller import Controller
        from nova.core.types import ModelReply, ToolCall
        from nova.model.fake import FakeModel
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry

        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base / 'unchanged.py').write_text('A = 1\n', encoding='utf-8')
            (base / 'offline_edited.py').write_text('B = 1\n', encoding='utf-8')
            db_path = base / 'persist.db'

            with Store(db_path) as s1:
                sid = s1.create_session(base)
                reg1 = Registry([*workspace_tools(), *file_tools()])
                m1 = FakeModel([
                    ModelReply(calls=(
                        ToolCall('r-a', 'file_read', {'path': 'unchanged.py'}),
                        ToolCall('r-b', 'file_read', {'path': 'offline_edited.py'}),
                    )),
                    ModelReply(text='turn 1 read complete'),
                ])
                c1 = Controller(s1, sid, m1, reg1, approval_mode='auto')
                c1.send('read files')
                await asyncio.wait_for(c1.drain(), 15)

            # User edits offline_edited.py externally in IDE while NOVA is closed.
            (base / 'offline_edited.py').write_text('B = 2\n', encoding='utf-8')

            with Store(db_path) as s2:
                reg2 = Registry([*workspace_tools(), *file_tools()])
                m2 = FakeModel([
                    ModelReply(calls=(
                        ToolCall('p-a', 'file_patch', {
                            'path': 'unchanged.py', 'old_content': 'A = 1', 'new_content': 'A = 2',
                        }),
                        ToolCall('p-b', 'file_patch', {
                            'path': 'offline_edited.py', 'old_content': 'B = 1', 'new_content': 'B = 3',
                        }),
                    )),
                    ModelReply(text='turn 2 done'),
                ])
                c2 = Controller(s2, sid, m2, reg2, approval_mode='auto')
                c2.send('patch both')
                await asyncio.wait_for(c2.drain(), 15)
                calls2 = s2.calls(c2.last_run)
                res_a = json.loads(calls2[0]['result_json'])
                res_b = json.loads(calls2[1]['result_json'])
                self.assertTrue(res_a.get('changed'), res_a)
                self.assertEqual((base / 'unchanged.py').read_text(encoding='utf-8'), 'A = 2\n')
                self.assertEqual(res_b.get('code'), 'hash_conflict')
                self.assertEqual((base / 'offline_edited.py').read_text(encoding='utf-8'), 'B = 2\n')
