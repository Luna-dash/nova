import asyncio
import json
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nova.chat import Conversation, Terminal
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.presentation import split_summary
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class SummaryTests(unittest.TestCase):
    def test_valid_and_multiple(self):
        self.assertEqual(split_summary('<summary>' + '字' * 30 + '</summary>\n正文'),
                         (['字' * 30], '正文'))
        self.assertEqual(split_summary('<summary>进展</summary>x<summary>结果</summary>'),
                         (['进展', '结果'], 'x'))

    def test_invalid_preserved(self):
        for value in ('', '字' * 31, ' x', 'x ', 'x\ny', 'x\x1by', '<b>x</b>'):
            text = '<summary>' + value + '</summary>'
            with self.subTest(value=value):
                self.assertEqual(split_summary(text), ([], text))
        self.assertEqual(split_summary('<summary>未闭合'), ([], '<summary>未闭合'))

    def test_terminal_timer_and_bounded_details(self):
        from nova.core.types import ToolProgress
        class TTY(StringIO):
            def isatty(self):
                return True
        output = TTY()
        terminal = Terminal(output)
        info = dict(run_id='r', phase='model', turn=2, elapsed_seconds=61)
        terminal.execution(info)
        terminal.execution({**info, 'elapsed_seconds': 62})
        self.assertIn('Turn 2 | 01:02', output.getvalue())
        for i in range(205):
            terminal.progress(ToolProgress('r', 'c', 'echo', str(i)))
        self.assertEqual(len(terminal.progress_details), 200)


class ExecutionDisplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(directory.name)
        self.output = []

    def conversation(self, replies, tools=()):
        model = FakeModel(replies)
        controller = Controller(self.store, self.session, model, Registry(tools))
        chat = Conversation(self.store, controller, self.output.append)
        self.addAsyncCleanup(chat.close)
        return chat, model

    async def test_folded_body_and_reasoning_expand_without_history_rewrite(self):
        async def echo(args, context):
            return {'data': 'tool detail'}
        chat, model = self.conversation([
            ModelReply(text='<summary>正在核验</summary>hidden intermediate',
                       calls=(ToolCall('c', 'echo', {}),), metadata={'reasoning_content': 'private reasoning'}),
            ModelReply(text='<summary>核验完成</summary>final answer')],
            [Tool('echo', echo, may_have_effect=False)])
        chat.submit('test')
        await chat.task
        await chat.poll()
        text = '\n'.join(self.output)
        self.assertIn('[summary] 正在核验', text)
        self.assertIn('Assistant: final answer', text)
        self.assertNotIn('hidden intermediate', text)
        self.assertNotIn('private reasoning', text)
        self.assertNotIn('tool detail', text)
        self.assertIn('hidden intermediate', str(model.requests[-1].messages))
        before = self.store.db.total_changes
        chat.submit('/details')
        self.assertEqual(self.store.db.total_changes, before)
        details = '\n'.join(self.output)
        for value in ('hidden intermediate', 'private reasoning', 'tool detail'):
            self.assertIn(value, details)
        snapshot = chat.controller.execution_status()
        self.assertEqual(snapshot['turn'], 2)
        self.assertEqual(snapshot['phase'], 'completed')
        await asyncio.sleep(.02)
        self.assertEqual(snapshot, chat.controller.execution_status())
        reconnected = Controller(self.store, self.session, model, Registry([]))
        self.assertEqual(reconnected.execution_status(), snapshot)

    async def test_no_summary_still_reports_model_tool_and_elapsed(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow(request):
            entered.set()
            await release.wait()
            return ModelReply(text='answer')
        chat, _ = self.conversation([slow])
        self.assertIsNone(chat.controller.execution_status())
        chat.submit('wait')
        await entered.wait()
        await chat.poll()
        first = chat.controller.execution_status()
        self.assertEqual((first['phase'], first['turn']), ('model', 1))
        await asyncio.sleep(.02)
        self.assertGreater(chat.controller.execution_status()['elapsed_seconds'], first['elapsed_seconds'])
        with patch('nova.chat.time.monotonic', return_value=chat._next_status + 2):
            await chat.poll()
        frames = [json.loads(x[len('[execution] '):]) for x in self.output if x.startswith('[execution] ')]
        self.assertGreaterEqual(len(frames), 2)
        self.assertEqual(frames[-1]['turn'], 1)
        release.set()
        await chat.task
        await chat.poll()
        self.assertIn('Assistant: answer', self.output)
        self.assertEqual(chat.controller.execution_status()['status'], 'completed')

    async def test_waiting_question_and_cancellation(self):
        chat, _ = self.conversation([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Wait?'}),))])
        chat.submit('ask')
        for _ in range(200):
            if chat.controller.question:
                break
            await asyncio.sleep(.005)
        self.assertIsNotNone(chat.controller.question)
        self.assertEqual(chat.controller.execution_status()['phase'], 'waiting_user')
        chat.submit('/stop')
        self.assertEqual(chat.controller.execution_status()['phase'], 'stopping')
        await chat.task
        await chat.poll()
        self.assertEqual(chat.controller.execution_status()['status'], 'cancelled')
