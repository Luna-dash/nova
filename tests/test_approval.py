import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.files import file_tools
from nova.tools.execution import execution_tools
from nova.tools.registry import Registry


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    def controller(self, calls=None, **kw):
        calls = calls or (ToolCall('a', 'file_write', {'path': 'a.txt', 'content': 'hello\n'}),)
        return Controller(self.store, self.session,
                          FakeModel([ModelReply(calls=calls), ModelReply('done')]),
                          Registry([*file_tools(), *execution_tools()]),
                          approval_mode=kw.pop('approval_mode', 'ask'), **kw)

    async def start(self, c):
        c.send('work')
        task = asyncio.create_task(c.drain())
        self.addAsyncCleanup(self.finish, task)
        async with asyncio.timeout(3):
            while c.approval is None:
                if task.done():
                    await task
                    self.fail('No approval requested')
                await asyncio.sleep(.001)
        return task

    async def finish(self, task):
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def reason(self, c):
        return json.loads(self.store.calls(c.last_run)[0]['result_json'])

    async def test_approval_precedes_dispatch_and_is_single_use(self):
        c = self.controller()
        task = await self.start(c)
        call_id = c.approval['id']
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertEqual(self.store.calls(c.active)[0]['state'], 'planned')
        self.assertEqual(self.store.run(c.active)['status'], 'waiting_approval')
        self.assertIn('+hello', c.approval['snapshot']['preview']['diff'])
        with self.assertRaises(ValueError):
            c.decide_approval('wrong', True)
        c.decide_approval(call_id, True)
        with self.assertRaises(ValueError):
            c.decide_approval(call_id, True)
        await asyncio.wait_for(task, 3)
        self.assertEqual((self.root / 'a.txt').read_text(), 'hello\n')
        self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'succeeded')
        with self.assertRaises(ValueError):
            c.decide_approval(call_id, True)

    async def test_large_preview_is_bounded_but_hashes_full_content(self):
        import hashlib
        from nova.tools.files import preview_diff
        content = 'x' * 60000
        c = self.controller((ToolCall('large', 'file_write',
                                     {'path': 'large.txt', 'content': content}),))
        task = await self.start(c)
        try:
            preview = c.approval['snapshot']['preview']
            self.assertLessEqual(len(preview['diff']), 16000)
            self.assertIn('truncated', preview['diff'])
            self.assertEqual(preview['after_sha256'], hashlib.sha256(content.encode()).hexdigest())
            self.assertFalse((self.root / 'large.txt').exists())
            c.decide_approval(c.approval['id'], True)
            await asyncio.wait_for(task, 3)
            self.assertEqual((self.root / 'large.txt').read_text(), content)
            normal = preview_diff(b'old\n', b'new\n', 'a.txt')
            self.assertIn('-old', normal)
            self.assertIn('+new', normal)
            clipped = preview_diff(b'a' * 9000, b'b' * 9000, 'a.txt')
            self.assertLessEqual(len(clipped), 16000)
            self.assertIn('truncated', clipped)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_chat_approval_commands(self):
        from nova.chat import Conversation
        for allow in (False, True):
            c = self.controller()
            output = []
            chat = Conversation(self.store, c, output.append)
            chat.submit('work')
            async with asyncio.timeout(3):
                while c.approval is None:
                    await asyncio.sleep(.001)
            await chat.poll()
            call_id = c.approval['id']
            self.assertIn('[approval ' + call_id + ']', '\n'.join(output))
            with self.assertRaises(ValueError):
                chat.submit('/approve wrong')
            self.assertIsNone(c.approval['decision'])
            chat.submit(('/approve ' if allow else '/deny ') + call_id)
            await asyncio.wait_for(chat.task, 3)
            await chat.poll()
            self.assertEqual((self.root / 'a.txt').exists(), allow)
            await chat.close()

    async def test_noninteractive_live_denies_default_ask(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from nova.app import live
        model = self.controller().model
        model.aclose = AsyncMock()
        args = SimpleNamespace(session=None, workspace=self.root, home=self.root / 'home',
            deny_path=[], max_steps=3, run_timeout=5, question_timeout=1,
            max_tokens=1024, command='run', prompt='write', interactive=False,
            enable_file_writes=True, enable_code_run=False)
        for key, value in dict(home=Path('.nova'), model='fixture', context_window=128000,
                max_tokens=1024, context_safety=2048, enable_file_writes=False,
                enable_code_run=False, approval_mode='ask').items():
            vars(args).setdefault(key, value)
        output = StringIO()
        with patch('nova.runtime.make_model', return_value=model), \
                patch('sys.stdin.isatty', return_value=False), redirect_stderr(output):
            result = await live(self.store, args)
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertEqual(self.store.calls(result['run'])[0]['state'], 'not_started')
        self.assertIn('denied', output.getvalue())

    async def test_implementation_change_invalidates_pending_approval(self):
        for field, value in [('execute', lambda *_: None), ('requires_user_approval', True)]:
            with self.subTest(field=field):
                c = self.controller()
                task = await self.start(c)
                object.__setattr__(c.tools.get('file_write'), field, value)
                c.decide_approval(c.approval['id'], True)
                await asyncio.wait_for(task, 3)
                self.assertFalse((self.root / 'a.txt').exists())
                self.assertEqual(self.reason(c)['reason'], 'approval_stale')
                self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'not_started')

    async def test_deny_has_no_effect(self):
        c = self.controller()
        task = await self.start(c)
        c.decide_approval(c.approval['id'], False)
        await asyncio.wait_for(task, 3)
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'not_started')
        self.assertIn('approval_denied', str(self.reason(c)))

    async def test_timeout_has_no_effect(self):
        c = self.controller(question_timeout=.03)
        task = await self.start(c)
        await asyncio.wait_for(task, 3)
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertIn('approval_timeout', str(self.reason(c)))

    async def test_wait_does_not_consume_run_budget(self):
        c = self.controller(timeout=.15, question_timeout=3)
        task = await self.start(c)
        await asyncio.sleep(.2)
        c.decide_approval(c.approval['id'], True)
        await asyncio.wait_for(task, 3)
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_file_change_invalidates_approval(self):
        c = self.controller()
        task = await self.start(c)
        (self.root / 'a.txt').write_text('external')
        c.decide_approval(c.approval['id'], True)
        await asyncio.wait_for(task, 3)
        self.assertEqual((self.root / 'a.txt').read_text(), 'external')
        self.assertIn('approval_stale', str(self.reason(c)))

    async def test_workspace_change_invalidates_approval(self):
        other = self.root / 'other'
        other.mkdir()
        c = self.controller()
        task = await self.start(c)
        self.store.db.execute('UPDATE sessions SET workspace=? WHERE id=?', (str(other), self.session))
        c.decide_approval(c.approval['id'], True)
        await asyncio.wait_for(task, 3)
        self.assertIn('approval_stale', str(self.reason(c)))
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertFalse((other / 'a.txt').exists())

    async def test_directory_revision_invalidates_approval_even_when_paths_match(self):
        c = self.controller()
        task = await self.start(c)
        self.store._event(self.session, None, 'delegation_directories_changed',
                          {'directory_context': {'revision': 2}})
        c.decide_approval(c.approval['id'], True)
        await asyncio.wait_for(task, 3)
        self.assertIn('approval_stale', str(self.reason(c)))
        self.assertFalse((self.root / 'a.txt').exists())

    async def test_argument_change_invalidates_approval(self):
        c = self.controller()
        task = await self.start(c)
        self.store.db.execute('UPDATE calls SET args_json=? WHERE id=?',
                              (json.dumps({'path': 'b.txt', 'content': 'changed'}), c.approval['id']))
        c.decide_approval(c.approval['id'], True)
        await asyncio.wait_for(task, 3)
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertFalse((self.root / 'b.txt').exists())
        self.assertIn('approval_stale', str(self.reason(c)))

    async def test_stop_beats_received_approval(self):
        c = self.controller()
        task = await self.start(c)
        c.decide_approval(c.approval['id'], True)
        c.stop()
        await asyncio.wait_for(task, 3)
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertIsNone(c.approval)

    async def test_plain_text_is_message_not_approval(self):
        c = self.controller()
        task = await self.start(c)
        receipt = c.send('yes, approve')
        self.assertEqual(receipt.kind, 'message')
        await asyncio.wait_for(task, 3)
        self.assertEqual(self.reason(c)['reason'], 'approval_interrupted')
        self.assertFalse((self.root / 'a.txt').exists())
        self.assertIsNone(c.approval)

    async def test_failed_decision_receipt_grants_nothing(self):
        c = self.controller()
        task = await self.start(c)
        with patch.object(self.store, 'approval_event', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                c.decide_approval(c.approval['id'], True)
        self.assertIsNone(c.approval['decision'])
        c.decide_approval(c.approval['id'], False)
        await asyncio.wait_for(task, 3)
        self.assertFalse((self.root / 'a.txt').exists())

    async def test_invalid_preview_does_not_wait(self):
        c = self.controller((ToolCall('a', 'file_write', {'path': '../escape', 'content': 'x'}),))
        c.send('work')
        await asyncio.wait_for(c.drain(), 3)
        self.assertIsNone(c.approval)
        self.assertIn('approval_preview_failed', str(self.reason(c)))

    async def test_invalid_code_cwd_is_feedback_without_dispatch(self):
        calls = (ToolCall('a', 'code_run', {
            'cwd': str(self.root.resolve().parent / 'outside-workspace'),
            'script': "from pathlib import Path; Path('marker').write_text('bad')"}),)
        c = self.controller(calls)
        c.send('work')
        await asyncio.wait_for(c.drain(), 3)
        self.assertIsNone(c.approval)
        self.assertFalse((self.root / 'marker').exists())
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'not_started')
        self.assertEqual(self.reason(c)['reason'], 'approval_preview_failed')
        self.assertIn('denied_path', self.reason(c)['detail'])

    async def test_preview_path_error_after_allow_is_stale(self):
        from nova.tools.workspace import ReadError
        c = self.controller((ToolCall('a', 'code_run', {'script': 'print(1)'}),))
        task = await self.start(c)
        call_id = c.approval['id']
        with patch('nova.core.approval.snapshot', side_effect=ReadError('file_not_found')):
            c.decide_approval(call_id, True)
            await task
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'not_started')
        self.assertEqual(self.reason(c)['reason'], 'approval_stale')

    async def test_auto_requires_explicit_mode(self):
        c = self.controller(approval_mode='auto')
        c.send('work')
        await asyncio.wait_for(c.drain(), 3)
        self.assertEqual((self.root / 'a.txt').read_text(), 'hello\n')

    async def test_code_is_not_started_before_approval(self):
        c = self.controller((ToolCall('a', 'code_run', {'script': "from pathlib import Path; Path('marker').write_text('ok')"}),))
        task = await self.start(c)
        self.assertIn('NOT a sandbox', c.approval['snapshot']['preview']['warning'])
        self.assertFalse((self.root / 'marker').exists())
        c.decide_approval(c.approval['id'], True)
        await asyncio.wait_for(task, 10)
        self.assertEqual((self.root / 'marker').read_text(), 'ok')

    async def test_recovery_of_approval_wait_never_dispatches(self):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'file_write'),)), {'file_write': '1'})
        call_id = self.store.calls(run)[0]['id']
        self.store.approval_event(run, 'approval_requested', {'id': call_id})
        self.store.approval_event(run, 'approval_decided', {'id': call_id, 'allow': True})
        self.assertEqual(self.store.recover(), [run])
        self.assertEqual(self.store.run(run)['status'], 'interrupted')
        self.assertEqual(self.store.calls(run)[0]['state'], 'not_started')
        self.assertEqual(self.store.recover(), [])
