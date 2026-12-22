import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from model_fixture import cli_config

from io import StringIO

from nova.chat import Conversation, Terminal
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class LineInputTests(unittest.TestCase):
    def test_binding_uses_first_character_and_survives_question_change(self):
        import queue
        import threading
        from nova.chat import LineInput
        reader = LineInput.__new__(LineInput)
        reader.lines, reader.closed = queue.Queue(), threading.Event()
        reader.question_id = None
        keys = iter([(None, 'x'), ('q1', '\r'), ('q1', '1'), ('q2', '\r'),
                     ('q2', '2'), ('q2', '\b'), ('q3', '3'), ('q3', '\r'), ('q3', '\x04')])
        def get_key():
            reader.question_id, char = next(keys)
            return char
        reader._read_keys(get_key, lambda _: None)
        self.assertEqual(reader.lines.get_nowait(), ('x', None))
        self.assertEqual(reader.lines.get_nowait(), ('1', 'q1'))
        self.assertEqual(reader.lines.get_nowait(), ('3', 'q3'))
        self.assertIsNone(reader.lines.get_nowait())


class TerminalTests(unittest.TestCase):
    def test_readable_events_keep_failures_and_escape_progress(self):
        from nova.core.types import ToolProgress
        output = StringIO()
        terminal = Terminal(output)
        terminal('[accepted task] internal-input-id')
        terminal('[tool planned] echo (internal-call-id)')
        terminal('[tool succeeded] internal-call-id effect=none')
        terminal('Assistant: hello\nworld')
        terminal('[failed] internal-run-id — request timed out')
        terminal.progress(ToolProgress('r', 'c', 'echo', 'line\n\x1b[2J'))
        text = output.getvalue()
        self.assertNotIn('internal-', text)
        self.assertIn('Tool: echo - succeeded', text)
        self.assertIn('\nAssistant: hello\nworld\n\n', text)
        self.assertIn('[failed] request timed out', text)
        self.assertNotIn('\x1b', text)
        self.assertNotIn('\\u001b', text)
        terminal.expand_progress('r')
        self.assertIn('\\u001b', output.getvalue())

    def test_status_and_context_are_readable_and_approval_is_preserved(self):
        output = StringIO()
        terminal = Terminal(output)
        terminal('[status] active=- paused=False halted=False question=- queued=-')
        terminal('[session] {"id":"session-1","last_run_status":null,"queued_count":0}')
        terminal('[context] {"job_state":"idle","limit":120000,"error":null}')
        terminal('[approval] use /approve approval-1')
        text = output.getvalue()
        self.assertIn('[status] idle', text)
        self.assertIn('Session: session-1', text)
        self.assertIn('120,000 tokens', text)
        self.assertIn('[approval] use /approve approval-1', text)
        self.assertNotIn('{', text)

    def test_prompt_is_interactive_only_and_not_repeated(self):
        class TTY(StringIO):
            def isatty(self):
                return True
        output = TTY()
        terminal = Terminal(output)
        terminal.prompt()
        terminal.prompt()
        self.assertEqual(output.getvalue().count('You > '), 1)
        terminal('[running] run-1')
        self.assertIn('You > \n[running] Working...', output.getvalue())
        terminal.prompt()
        terminal.submitted()
        terminal.prompt()
        self.assertEqual(output.getvalue().count('You > '), 3)
        pipe = StringIO()
        Terminal(pipe).prompt()
        self.assertEqual(pipe.getvalue(), '')


class ChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(Path(self.directory.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.directory.name)
        self.output = []

    def conversation(self, replies, tools=()):
        model = FakeModel(replies)
        controller = Controller(self.store, self.session, model, Registry(tools))
        return Conversation(self.store, controller, self.output.append), model

    async def settle(self, chat):
        await asyncio.wait_for(asyncio.shield(chat.task), 2)
        await chat.poll()

    async def wait_until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(.001)

    async def test_compaction_failure_still_closes_execution_resources(self):
        from unittest.mock import AsyncMock
        chat, model = self.conversation([])
        model.aclose = AsyncMock()
        async def fail():
            raise OSError('compaction failed')
        chat.compaction = asyncio.create_task(fail())
        await asyncio.sleep(0)
        with self.assertRaisesRegex(OSError, 'compaction failed'):
            await chat.close()
        model.aclose.assert_awaited_once()
        self.assertIsNone(chat.compaction)

    async def test_context_preview_after_run_is_read_only(self):
        from nova.context.manager import ContextManager
        chat, model = self.conversation([ModelReply(text='done')])
        chat.controller.context_manager = ContextManager(self.store, self.session)
        chat.submit('task')
        await self.settle(chat)
        before = len(model.requests)
        chat.submit('/context')
        self.assertTrue(self.output[-1].startswith('[context preview]'), self.output[-1])
        self.assertEqual(len(model.requests), before)
        self.assertEqual(len(self.store.runs(self.session)), 1)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        await chat.close()

    async def test_multiple_turns_and_restored_session_history(self):
        chat, model = self.conversation([ModelReply(text='first answer'), ModelReply(text='second answer')])
        chat.submit('first task')
        await self.settle(chat)
        chat.submit('second task')
        await self.settle(chat)
        self.assertEqual(len(self.store.runs(self.session)), 2)
        self.assertIn('first task', str(model.requests[1].messages))
        self.assertIn('first answer', str(model.requests[1].messages))
        self.assertEqual(self.output.count('Assistant: first answer'), 1)
        restored, restored_model = self.conversation([ModelReply(text='third answer')])
        restored.submit('third task')
        await self.settle(restored)
        self.assertIn('second answer', str(restored_model.requests[0].messages))
        self.assertEqual(self.output.count('Assistant: first answer'), 1)

    async def test_tool_display_and_final_answer(self):
        async def echo(args, context):
            return {'text': 'large content not printed'}
        tool = Tool('echo', echo, may_have_effect=False)
        chat, _ = self.conversation([ModelReply(calls=(ToolCall('c1', 'echo', {}),)),
                                     ModelReply(text='done')], [tool])
        chat.submit('use tool')
        await self.settle(chat)
        self.assertNotIn('[tool planned] echo (c1)', self.output)
        self.assertNotIn('[tool succeeded] c1 effect=none', self.output)
        self.assertIn('Assistant: done', self.output)
        self.assertNotIn('large content not printed', '\n'.join(self.output))

    async def test_exit_stops_current_and_preserves_queued(self):
        entered = asyncio.Event()
        async def slow(request):
            entered.set()
            await asyncio.Event().wait()
        chat, _ = self.conversation([slow])
        chat.submit('active')
        await entered.wait()
        chat.submit('/task queued')
        self.assertFalse(chat.submit('/exit'))
        await asyncio.wait_for(chat.close(), 2)
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'cancelled')
        tasks = [i for i in self.store.inputs(self.session) if i['kind'] == 'task']
        self.assertEqual([i['state'] for i in tasks], ['applied', 'queued'])
        self.assertTrue(chat.task.done())
        restored, model = self.conversation([ModelReply(text='queued finished')])
        await restored.poll()
        self.assertEqual(len(model.requests), 0)
        restored.submit('/continue')
        await self.settle(restored)
        self.assertEqual(len(model.requests), 1)

    async def test_explicit_steer_interrupts_but_task_does_not(self):
        entered = asyncio.Event()
        interrupted = asyncio.Event()
        async def slow(request):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                interrupted.set()
        chat, model = self.conversation([slow, ModelReply(text='corrected'),
                                          ModelReply(text='queued answer')])
        chat.submit('initial')
        await entered.wait()
        chat.submit('+task separate')
        self.assertFalse(interrupted.is_set())
        chat.submit('/steer correction')
        await self.settle(chat)
        self.assertTrue(interrupted.is_set())
        self.assertEqual(len(self.store.runs(self.session)), 2)
        self.assertIn('correction', str(model.requests[1].messages))
        self.assertNotIn('separate', str(model.requests[1].messages))
        self.assertIn('separate', str(model.requests[2].messages))
        self.assertEqual([i['kind'] for i in self.store.inputs(self.session)],
                         ['task', 'task', 'steer'])

    async def test_bound_plain_answer_rejects_stale_question(self):
        chat, model = self.conversation([
            ModelReply(calls=(ToolCall('q1', 'ask_user', {'question': 'First?'}),)),
            ModelReply(calls=(ToolCall('q2', 'ask_user', {'question': 'Second?'}),)),
            ModelReply(text='answered')])
        chat.submit('ask twice')
        await self.wait_until(lambda: chat.controller.question is not None)
        first = chat.controller.question['id']
        chat.submit('first answer', question_id=first)
        await self.wait_until(lambda: chat.controller.question is not None and
                              chat.controller.question['id'] != first)
        with self.assertRaises(ValueError):
            chat.submit('stale answer', question_id=first)
        chat.submit('second answer', question_id=chat.controller.question['id'])
        await self.settle(chat)
        self.assertIn('second answer', str(model.requests[-1].messages))
        self.assertNotIn('stale answer', str(model.requests[-1].messages))

    async def test_task_declaration_is_durable_but_not_independent_verification(self):
        import json
        from nova.tools.outcome import outcome_tool
        declaration = dict(status='partial', summary='Created draft', artifacts=['draft.md'],
                           evidence=['syntax checked'], remaining=['integration check'])
        chat, model = self.conversation([
            ModelReply(calls=(ToolCall('report', 'report_task', declaration),)),
            ModelReply(text='Draft ready; integration check remains')], [outcome_tool()])
        chat.submit('create draft')
        await self.settle(chat)
        events = self.store.session_events(self.session, 0)
        ended = [json.loads(e['payload_json']) for e in events if e['kind'] == 'run_ended'][-1]
        self.assertEqual(ended['status'], 'completed')
        self.assertEqual(ended['outcome']['status'], 'partial')
        self.assertEqual(ended['outcome']['artifacts'], ['draft.md'])
        self.assertEqual(ended['outcome']['source'], 'model_declaration')
        self.assertFalse(ended['outcome']['verified'])

    async def test_question_answers_are_explicit_bound_and_not_reused(self):
        chat, model = self.conversation([
            ModelReply(calls=(ToolCall('q1', 'ask_user', {'question': 'First?'}),)),
            ModelReply(calls=(ToolCall('q2', 'ask_user', {'question': 'Second?'}),)),
            ModelReply(text='answered')])
        chat.submit('ask twice')
        await self.wait_until(lambda: chat.controller.question is not None)
        first = chat.controller.question['id']
        await chat.poll()
        with self.assertRaises(ValueError):
            chat.submit('unbound answer')
        with self.assertRaises(ValueError):
            chat.submit('/answer wrong answer')
        chat.submit(f'/answer {first} first answer')
        with self.assertRaises(ValueError):
            chat.submit(f'/answer {first} duplicate')
        await self.wait_until(lambda: chat.controller.question is not None and
                              chat.controller.question['id'] != first)
        with self.assertRaises(ValueError):
            chat.submit(f'/answer {first} stale')
        second = chat.controller.question['id']
        chat.submit(f'/answer {second} second answer')
        await self.settle(chat)
        self.assertIn('first answer', str(model.requests[1].messages))
        self.assertIn('second answer', str(model.requests[2].messages))
        self.assertEqual(len([i for i in self.store.inputs(self.session) if i['kind'] == 'answer']), 2)

    async def test_choose_command_displays_and_binds_one_option(self):
        import json
        chat, model = self.conversation([
            ModelReply(calls=(ToolCall('q', 'ask_user', {
                'question': 'Target?', 'candidates': ['Alpha', 'Beta']}),)),
            ModelReply(text='selected')])
        chat.submit('choose target')
        await self.wait_until(lambda: chat.controller.question is not None)
        ident = chat.controller.question['id']
        await chat.poll()
        shown = '\n'.join(self.output)
        self.assertIn('1. Alpha', shown)
        self.assertIn('2. Beta', shown)
        self.assertIn(f'/choose {ident} OPTION_ID', shown)
        for command in ('/choose', f'/choose {ident}', f'/choose {ident} 3', '/choose stale 1'):
            with self.assertRaises(ValueError):
                chat.submit(command)
        chat.submit(f'/choose {ident} 2')
        with self.assertRaises(ValueError):
            chat.submit(f'/choose {ident} 1')
        await self.settle(chat)
        result = json.loads(self.store.calls(chat.controller.last_run)[0]['result_json'])
        self.assertEqual(result, {'question_id': ident, 'answer': 'Beta', 'selected_option_id': '2'})
        self.assertIn('Beta', str(model.requests[-1].messages))

    async def test_stop_pending_question_and_continue_queue(self):
        chat, _ = self.conversation([
            ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Wait?'}),)),
            ModelReply(text='next')])
        chat.submit('ask')
        await self.wait_until(lambda: chat.controller.question is not None)
        question_id = chat.controller.question['id']
        chat.submit('/task next task')
        chat.submit('/stop')
        with self.assertRaises(ValueError):
            chat.submit(f'/answer {question_id} too late')
        await self.settle(chat)
        self.assertTrue(chat.controller.paused)
        self.assertEqual(len(self.store.runs(self.session)), 1)
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'cancelled')
        chat.submit('/continue')
        await self.settle(chat)
        self.assertEqual(self.store.runs(self.session)[1]['status'], 'completed')

    async def test_failed_task_pauses_until_explicit_continue(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def fail(request):
            entered.set()
            await release.wait()
            raise RuntimeError('fixture failure')
        chat, model = self.conversation([fail, ModelReply(text='recovered')])
        chat.submit('fail')
        await entered.wait()
        chat.submit('/task saved')
        release.set()
        await self.settle(chat)
        self.assertEqual(len(model.requests), 1)
        self.assertIn('fixture failure', '\n'.join(self.output))
        chat.submit('/continue')
        await self.settle(chat)
        self.assertEqual(len(model.requests), 2)

    async def test_main_loop_cancellation_closes_model_and_stops_run(self):
        import queue
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from nova.chat import chat as run_chat

        entered = asyncio.Event()
        async def slow(request):
            entered.set()
            await asyncio.Event().wait()
        model = FakeModel([slow])
        model.aclose = AsyncMock()
        controller = Controller(self.store, self.session, model, Registry([]))
        reader = SimpleNamespace(lines=queue.Queue(), close=lambda: None)
        reader.lines.put('work')
        args = SimpleNamespace(session=self.session, home=Path(self.directory.name) / 'state',
                               model='fixture', context_window=10000, max_tokens=1000,
                               context_safety=100, enable_file_writes=False,
                               enable_code_run=False, approval_mode='ask')
        with patch('nova.chat.make_model', return_value=model), \
                patch('nova.chat.make_controller', return_value=controller), \
                patch('nova.chat.LineInput', return_value=reader), \
                patch('builtins.print'):
            task = asyncio.create_task(run_chat(self.store, args))
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()  # asyncio.run uses main-task cancellation for the first Ctrl+C.
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        model.aclose.assert_awaited_once()
        self.assertIsNone(controller.active)
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'cancelled')

    async def test_invalid_commands_do_not_submit(self):
        chat, _ = self.conversation([ModelReply(text='literal slash')])
        for command in ['/oops', '/stop extra', '/exit extra', '/task', '/answer stale x', '/steer x']:
            with self.subTest(command=command), self.assertRaises(ValueError):
                chat.submit(command)
        self.assertEqual(self.store.inputs(self.session), [])
        chat.submit('//literal')
        await self.settle(chat)
        self.assertEqual(self.store.messages(chat.controller.last_run)[0]['content'], '/literal')


    async def compact_fixture(self, build):
        from nova.context.manager import ContextManager
        from nova.context.contracts import ContextBudget
        from types import SimpleNamespace
        chat, model = self.conversation([ModelReply(text='finished ' * 3000),
                                         ModelReply(text='latest reply')])
        chat.submit('history ' * 100)
        await self.settle(chat)
        chat.submit('latest task')
        await self.settle(chat)
        manager = ContextManager(self.store, self.session,
            builder=SimpleNamespace(build=build),
            budget=ContextBudget(trigger=10000, prepare=8000, target=5000, note=600))
        chat.controller.context_manager = manager
        return chat, model, manager

    async def settle_compact(self, chat):
        for _ in range(100):
            await asyncio.sleep(0.001)
            await chat.poll()
            if chat.compaction is None:
                return
        self.fail('compaction did not settle')

    async def test_manual_compact_reopened_session_and_readonly_preview(self):
        jobs = []
        async def build(job):
            jobs.append(job)
            return {'job_id': job['id'], 'note': 'history preserved'}
        chat, model, manager = await self.compact_fixture(build)
        chat.controller.last_run = None  # Same persisted history after reopening.
        before_inputs = self.store.inputs(self.session)
        chat.submit('/context')
        self.assertFalse(jobs)
        chat.submit('/compact')
        await self.settle_compact(chat)
        checkpoint = self.store.context_checkpoint(self.session)
        self.assertEqual(checkpoint['note'], 'history preserved')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(model.requests), 2)
        self.assertEqual(before_inputs, self.store.inputs(self.session))
        chat.submit('/status')
        self.assertIn('trimmed_seq', self.output[-1])
        self.assertTrue(manager.status()['target_reached'])
        await chat.close()

    async def test_manual_compact_failure_requires_explicit_retry(self):
        calls = []
        async def build(job):
            calls.append(job)
            if len(calls) == 1:
                raise RuntimeError('private provider detail')
            return {'job_id': job['id'], 'note': 'recovered'}
        chat, _, manager = await self.compact_fixture(build)
        before = self.store.context_checkpoint(self.session)
        chat.submit('/compact')
        await self.settle_compact(chat)
        self.assertEqual(manager.status()['job_state'], 'failed')
        self.assertEqual(before, self.store.context_checkpoint(self.session))
        with self.assertRaisesRegex(ValueError, 'retry'):
            chat.submit('/compact')
        self.assertEqual(len(calls), 1)
        chat.submit('/status')
        self.assertNotIn('private provider detail', '\n'.join(self.output))
        chat.submit('/compact retry')
        await self.settle_compact(chat)
        self.assertEqual(len(calls), 2)
        self.assertEqual(manager.status()['job_state'], 'idle')
        self.assertEqual(self.store.context_checkpoint(self.session)['note'], 'recovered')
        await chat.close()

    async def test_manual_compact_cancel_and_exclusive_input(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def build(job):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        chat, model, manager = await self.compact_fixture(build)
        before = self.store.context_checkpoint(self.session)
        chat.submit('/compact')
        await asyncio.wait_for(entered.wait(), 2)
        self.assertEqual(manager.status()['job_state'], 'running')
        for command in ['/compact', '/continue', '/task queued', 'new task', '/steer correction']:
            with self.subTest(command=command), self.assertRaises(ValueError):
                chat.submit(command)
        chat.submit('/context')
        chat.submit('/status')
        chat.submit('/stop')
        chat.submit('/stop')  # Repeated cancellation must not interrupt cleanup.
        await self.settle_compact(chat)
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(manager.task)
        self.assertEqual(before, self.store.context_checkpoint(self.session))
        self.assertEqual(len(model.requests), 2)
        await chat.close()

    async def test_exit_joins_manual_compaction(self):
        entered = asyncio.Event()
        async def build(job):
            entered.set()
            await asyncio.Event().wait()
        chat, _, manager = await self.compact_fixture(build)
        chat.submit('/compact')
        await asyncio.wait_for(entered.wait(), 2)
        self.assertFalse(chat.submit('/exit'))
        await asyncio.wait_for(chat.close(), 2)
        self.assertIsNone(manager.task)
        self.assertIsNone(chat.compaction)

    async def test_manual_compact_rejects_active_and_disabled(self):
        chat, _ = self.conversation([ModelReply(text='done')])
        with self.assertRaisesRegex(ValueError, 'disabled'):
            chat.submit('/compact')
        with self.assertRaisesRegex(ValueError, 'Usage'):
            chat.submit('/compact typo')
        chat.submit('work')
        with self.assertRaisesRegex(ValueError, 'idle'):
            chat.submit('/compact')
        await self.settle(chat)
        await chat.close()

    async def test_manual_compact_storage_failure_surfaces(self):
        from unittest.mock import patch
        import sqlite3
        async def build(job):
            return {'job_id': job['id'], 'note': 'ok'}
        chat, _, manager = await self.compact_fixture(build)
        before = self.store.context_checkpoint(self.session)
        with patch.object(self.store, 'publish_context', side_effect=sqlite3.OperationalError('fixture')):
            chat.submit('/compact')
            with self.assertRaises(sqlite3.OperationalError):
                await self.settle_compact(chat)
        self.assertEqual(manager.status()['publication'], 'failed')
        self.assertEqual(manager.status()['job_state'], 'failed')
        self.assertEqual(before, self.store.context_checkpoint(self.session))
        self.assertIsNone(manager.task)
        await chat.close()


class ChatProcessTests(unittest.TestCase):
    def test_chat_http_multi_turn_and_exit_during_request(self):
        import json
        import queue
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        requests = []
        entered, release = threading.Event(), threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(payload)
                number = len(requests)
                if number == 3:
                    entered.set()
                    release.wait(5)
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    for delta, finish in [({'content': f'answer {number}'}, None), ({}, 'stop')]:
                        event = {'id': 'chat-fixture', 'object': 'chat.completion.chunk',
                                 'created': 0, 'model': 'fixture', 'choices': [
                                     {'index': 0, 'delta': delta, 'finish_reason': finish}]}
                        self.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                    self.wfile.write(b'data: [DONE]\n\n')
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass  # Expected when the foreground client cancels its request.

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                home = Path(directory) / 'home'
                env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'),
                           NOVA_CHAT_FIXTURE_KEY='local-fixture-not-a-secret')
                command = [sys.executable, '-X', 'utf8', '-m', 'nova', '--home', str(home),
                           'chat', '--workspace', directory,
                           *cli_config(directory, base_url=f'http://127.0.0.1:{server.server_port}/v1')]
                process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env)
                output, lines = [], queue.Queue()
                def collect():
                    for line in process.stdout:
                        output.append(line)
                        lines.put(line)
                reader = threading.Thread(target=collect, daemon=True)
                reader.start()
                def wait_for(text):
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        try:
                            if text in lines.get(timeout=.1):
                                return
                        except queue.Empty:
                            pass
                    self.fail(f'No {text!r}; output={output!r}; rc={process.poll()}')
                def send(line):
                    process.stdin.write(line + '\n')
                    process.stdin.flush()
                try:
                    wait_for('Type a message to start.')
                    send('first task')
                    wait_for('[completed]')
                    send('second task')
                    wait_for('[completed]')
                    send('cancel this request')
                    self.assertTrue(entered.wait(5))
                    send('/task preserved')
                    wait_for('[accepted task]')
                    send('/exit')
                    process.wait(timeout=5)
                    reader.join(timeout=2)
                    error = process.stderr.read()
                    self.assertEqual(process.returncode, 0, error)
                    self.assertEqual(error, '')
                    self.assertIn('Assistant: answer 1', ''.join(output))
                    self.assertIn('Assistant: answer 2', ''.join(output))
                    self.assertNotIn('Assistant: answer 3', ''.join(output))
                    self.assertIn('answer 1', str(requests[1]['messages']))
                    self.assertEqual(len(requests), 3)
                    with Store(home / 'state.db') as store:
                        session = store.sessions()[0]['id']
                        self.assertEqual([r['status'] for r in store.runs(session)],
                                         ['completed', 'completed', 'cancelled'])
                        tasks = [i for i in store.inputs(session) if i['kind'] == 'task']
                        self.assertEqual(tasks[-1]['state'], 'queued')
                        self.assertEqual(json.loads(tasks[-1]['payload_json'])['text'], 'preserved')
                finally:
                    release.set()
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
                    for stream in (process.stdin, process.stdout, process.stderr):
                        stream.close()
                    reader.join(timeout=2)
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_eof_exit_and_explicit_session_without_credentials(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'),
                   PYTHONDONTWRITEBYTECODE='1')
        def invoke(home, *args, text=''):
            return subprocess.run([sys.executable, '-X', 'utf8', '-m', 'nova', '--home',
                                   str(home), 'chat', *cli_config(home, key=''), *args],
                                  input=text, text=True, encoding='utf-8', capture_output=True,
                                  env=env, timeout=8)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'
            first = invoke(home, '--workspace', directory, text='/status\n/exit\n')
            self.assertEqual(first.returncode, 0, first.stderr)
            with Store(home / 'state.db') as store:
                session = store.sessions()[0]['id']
                self.assertEqual(store.runs(session), [])
            second = invoke(home, '--session', session)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn(f'Session: {session}', second.stdout)
            self.assertIn(f'Workspace: {Path(directory).resolve()}', second.stdout)
            with Store(home / 'state.db') as store:
                self.assertEqual(len(store.sessions()), 1)
            invalid = invoke(home, '--session', 'missing')
            self.assertNotEqual(invalid.returncode, 0)
