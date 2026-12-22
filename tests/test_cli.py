import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from model_fixture import cli_config


class CliTests(unittest.TestCase):
    def invoke(self, *args, input_text=None, timeout=10):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        return subprocess.run([sys.executable, '-X', 'utf8', '-m', 'nova', *args],
                              capture_output=True, text=True, encoding='utf-8', env=env,
                              timeout=timeout, input=input_text)

    def test_project_continue_binds_and_checks_before_model_execution(self):
        from nova.store.sqlite import Store
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / 'home'; home.mkdir()
            workspace = root / 'workspace'; workspace.mkdir()
            with Store(home / 'state.db') as store:
                session = store.create_session(str(workspace))
                project = store.create_project(workspace, 'ship', ['deliverable'],
                                               source='user', reason='fixture')
                store.add_work_item(project['id'], 1, 'write', ['deliverable'],
                                    source='user', reason='fixture')
            config = cli_config(root, key='')
            disabled = self.invoke('--home', str(home), 'run', '--session', session,
                                   '--project', project['id'], '--continue-project', *config)
            self.assertEqual(disabled.returncode, 1)
            self.assertIn('projects_disabled', disabled.stderr)
            result = self.invoke('--home', str(home), 'run', '--session', session,
                                 '--enable-projects', '--project', project['id'], '--continue-project', *config)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertTrue(json.loads(result.stdout)['accepted'])
            with Store(home / 'state.db') as store:
                self.assertEqual(store.session_project(session)['id'], project['id'])
                inputs = store.inputs(session)
                self.assertEqual(len(inputs), 1)
                self.assertIn('Explicitly continue project ' + project['id'], json.loads(inputs[0]['payload_json'])['text'])
                store.revise_project(project['id'], 1, control='paused', source='user', reason='pause')
            blocked = self.invoke('--home', str(home), 'run', '--session', session,
                                  '--enable-projects', '--continue-project', *config)
            self.assertEqual(blocked.returncode, 1)
            self.assertIn('paused', blocked.stderr)
            with Store(home / 'state.db') as store:
                self.assertEqual(len(store.inputs(session)), 1)

    def test_older_failure_preserves_new_submission_receipt(self):
        from nova.store.sqlite import Store
        from nova.core.controller import Controller
        from nova.tools.registry import Registry
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / 'state.db') as store:
                session = store.create_session(directory)
                Controller(store, session, None, Registry([])).send('older task')
            result = self.invoke('--home', directory, 'run', '--session', session,
                                 '--prompt', 'new task', *cli_config(directory, key=''))
            self.assertEqual(result.returncode, 1)
            self.assertNotIn('KeyError', result.stderr)
            data = json.loads(result.stdout)
            self.assertTrue(data['accepted'])
            self.assertEqual(data['status'], 'queued')
            self.assertEqual(data['input_state'], 'queued')
            self.assertIsNone(data['run'])
            self.assertEqual(data['reason'], 'controller_paused')
            self.assertEqual(data['preceding_run']['status'], 'failed')
            self.assertIn('has no credential', data['preceding_run']['reason'])
            with Store(Path(directory) / 'state.db') as store:
                self.assertEqual(store.inputs(session)[1]['id'], data['input_id'])
                self.assertEqual(len(store.runs(session)), 1)

    def test_receipt_after_new_input_releases_terminal_pause(self):
        from nova.app import task_result
        from nova.store.sqlite import Store
        from nova.core.controller import Controller
        from nova.tools.registry import Registry
        for terminal in ('failed', 'cancelled', 'needs_review'):
            with self.subTest(terminal=terminal), tempfile.TemporaryDirectory() as directory:
                with Store(Path(directory) / 'state.db') as store:
                    session = store.create_session(directory)
                    controller = Controller(store, session, None, Registry([]))
                    controller.send('older')
                    controller.last_claim = store.claim_next(session)
                    store.finish(controller.last_claim.run_id, terminal, 'fixture termination')
                    controller.paused = True
                    receipt = controller.send('new')
                    data = task_result(store, controller, receipt, 'fixture')
                    self.assertEqual(data['status'], 'queued')
                    self.assertEqual(data['input_id'], receipt.input_id)
                    self.assertIsNone(data['run'])
                    self.assertNotIn('preceding_run', data)
                    self.assertFalse(controller.paused)
                    self.assertEqual(data['messages'], [])
                    self.assertEqual(data['calls'], [])

    def test_cancel_input_is_scoped_idempotent_and_visible(self):
        from nova.store.sqlite import Store
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / 'state.db') as store:
                session = store.create_session(directory)
                other = store.create_session(directory)
                item = store.enqueue(session, 'cancel me')
            bad = self.invoke('--home', directory, 'cancel-input', '--session', other,
                              '--input', item.input_id)
            self.assertNotEqual(bad.returncode, 0)
            for _ in range(2):
                result = self.invoke('--home', directory, 'cancel-input', '--session', session,
                                     '--input', item.input_id)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['input_state'], 'rejected')
            data = json.loads(self.invoke('--home', directory, 'inspect').stdout)
            own = next(s for s in data['sessions'] if s['id'] == session)
            self.assertEqual(own['inputs'][0]['state'], 'rejected')
            self.assertEqual(own['runs'], [])

    def test_demo_then_inspect_does_not_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.invoke('--home', directory, 'demo', '--prompt', '你好 NOVA')
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data['status'], 'completed')
            self.assertEqual(data['messages'][-1]['content']['text'], 'Demo complete: 你好 NOVA')
            self.assertEqual(data['calls'][0]['state'], 'succeeded')
            inspected = self.invoke('--home', directory, 'inspect')
            self.assertEqual(inspected.returncode, 0, inspected.stderr)
            sessions = json.loads(inspected.stdout)['sessions']
            self.assertEqual(len(sessions), 1)
            self.assertEqual(len(sessions[0]['runs']), 1)

    def test_workspace_tools_over_http_and_persisted_replay(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from unittest.mock import patch
        from nova.store.sqlite import Store

        requests = []
        actions = [
            ('list_files', {}),
            ('file_read', {'path': 'note.txt', 'start': 2, 'count': 1}),
            ('search_text', {'query': 'needle.*'}),
            ('file_read', {'path': 'runtime/audit.txt'}),
            ('file_read', {'path': 'private/note.txt'}),
            ('file_read', {'path': '.env'}),
            ('file_read', {'path': '../outside.txt'}),
        ]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                calls = [{'index': i, 'id': f'w{i}', 'type': 'function', 'function': {
                    'name': name, 'arguments': json.dumps(args)}}
                    for i, (name, args) in enumerate(actions)] if len(requests) == 1 else []
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                delta = {'tool_calls': calls} if calls else {'content': 'workspace complete'}
                for value, finish in [(delta, None), ({}, 'tool_calls' if calls else 'stop')]:
                    event = {'id': 'workspace-fixture', 'object': 'chat.completion.chunk',
                             'created': 0, 'model': 'fixture', 'choices': [
                                 {'index': 0, 'delta': value, 'finish_reason': finish}]}
                    self.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'NOVA_LOCAL_FIXTURE_KEY': 'local-fixture-not-a-secret'}):
                root = Path(directory)
                home = root / 'runtime'
                home.mkdir()
                (root / 'private').mkdir()
                originals = {'note.txt': 'first\nneedle.* 中文\nlast',
                             'runtime/audit.txt': 'synthetic audit excluded',
                             'private/note.txt': 'synthetic private excluded',
                             '.env': 'synthetic excluded; not a credential'}
                for name, text in originals.items():
                    (root / name).write_text(text, encoding='utf-8')
                config = (*cli_config(directory, base_url=f'http://127.0.0.1:{server.server_port}/v1'),
                          '--deny-path', 'private', '--disable-code-run')
                result = self.invoke('--home', str(home), 'run', '--workspace', str(root),
                                     '--prompt', 'read workspace', *config)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data['status'], 'completed')
                self.assertEqual([c['state'] for c in data['calls']],
                                 ['succeeded'] * 3 + ['failed'] * 2 + ['succeeded', 'failed'])
                self.assertTrue(all(c['effect'] == 'none' for c in data['calls']))
                self.assertEqual(len(requests), 2)
                names = {t['function']['name'] for t in requests[0]['tools']}
                self.assertTrue({'list_files', 'file_read', 'search_text'} <= names)
                results = {m['tool_call_id']: json.loads(m['content'])['result']
                           for m in requests[1]['messages'] if m['role'] == 'tool'}
                self.assertEqual([e['path'] for e in results['w0']['entries']], ['.env', 'note.txt', 'runtime-data'])
                self.assertEqual(results['w1']['content'], '2: needle.* 中文')
                self.assertEqual([(m.split(':', 2)[0], int(m.split(':', 2)[1])) for m in results['w2']['matches']],
                                 [('note.txt', 2)])
                self.assertTrue(all(results[f'w{i}']['code'] == 'denied_path'
                                    for i in (3, 4, 6)))
                for name, text in originals.items():
                    self.assertEqual((root / name).read_text(encoding='utf-8'), text)
                session = data['session']
                result = self.invoke('--home', str(home), 'run', '--session', session,
                                     '--prompt', 'follow up', *config)
                self.assertEqual(result.returncode, 0, result.stderr)
                replay = {m['tool_call_id']: json.loads(m['content'])['result']
                          for m in requests[-1]['messages'] if m['role'] == 'tool'}
                self.assertEqual(replay, results)
                with Store(home / 'state.db') as store:
                    receipt = store.enqueue(session, 'resume queued read-only task')
                result = self.invoke('--home', str(home), 'resume', '--session', session,
                                     '--input', receipt.input_id, *config)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['input_id'], receipt.input_id)
                self.assertEqual(len(requests), 4)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_run_against_local_http_server(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread

        requests = []
        scenario = ['mixed']

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(payload)
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                if scenario[0] in ('question', 'choice') and payload['messages'][-1]['role'] == 'user':
                    arguments = {'question': 'Continue?'}
                    if scenario[0] == 'choice':
                        arguments['candidates'] = ['Yes', 'No']
                    calls = [{'index': 0, 'id': 'q', 'type': 'function', 'function': {
                        'name': 'ask_user', 'arguments': json.dumps(arguments)}}]
                elif len(requests) == 1:
                    calls = [{'index': i, 'id': f'c{i}', 'type': 'function', 'function': {
                        'name': 'file_read', 'arguments': args}}
                        for i, args in enumerate(['{"path":"fixture.txt"}', '{broken'])]
                else:
                    calls = []
                delta = {'tool_calls': calls} if calls else {'content': 'local complete'}
                for d, finish in [(delta, None), ({}, 'tool_calls' if calls else 'stop')]:
                    event = {'id': 'fixture', 'object': 'chat.completion.chunk', 'created': 0,
                             'model': 'fixture', 'choices': [{'index': 0, 'delta': d,
                                                             'finish_reason': finish}]}
                    self.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            from unittest.mock import patch
            with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                    'NOVA_LOCAL_FIXTURE_KEY': 'local-fixture-not-a-secret'}):
                workspace = Path(directory) / 'workspace'
                workspace.mkdir()
                (workspace / 'fixture.txt').write_text('hello', encoding='utf-8')
                args = ('--home', str(Path(directory) / 'runtime'), 'run',
                        '--workspace', str(workspace),
                        *cli_config(directory, base_url=f'http://127.0.0.1:{server.server_port}/v1'), '--prompt', 'hello')
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data['status'], 'completed')
                self.assertEqual([c['state'] for c in data['calls']], ['succeeded', 'not_started'])
                self.assertEqual(data['messages'][-1]['content']['text'], 'local complete')
                assistant = next(m for m in requests[1]['messages'] if m['role'] == 'assistant')
                self.assertEqual(assistant['tool_calls'][1]['function']['arguments'], '{broken')
                self.assertEqual(len(requests), 2)
                previous_session = data['session']
                result = self.invoke(*args, '--session', previous_session)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['session'], previous_session)
                wire = requests[-1]['messages']
                self.assertEqual(wire[0]['role'], 'system')
                from nova.personas import DEFAULT_PROMPT
                self.assertIn(DEFAULT_PROMPT, wire[0]['content'])
                self.assertEqual(wire[1]['role'], 'user')
                self.assertIn('runtime_environment', wire[1]['content'])
                self.assertEqual(sum(m['role'] == 'system' for m in wire), 1)
                self.assertEqual(sum(m['role'] == 'user' for m in wire[2:]), 2)
                from nova.store.sqlite import Store
                with Store(Path(directory) / 'runtime' / 'state.db') as store:
                    before = store.enqueue(previous_session, 'leave earlier queued')
                    target = store.enqueue(previous_session, 'resume only this')
                    after = store.enqueue(previous_session, 'leave later queued')
                    count = len(store.inputs(previous_session))
                resume_args = ('--home', str(Path(directory) / 'runtime'), 'resume', '--session', previous_session,
                               '--input', target.input_id,
                               *cli_config(directory, base_url=f'http://127.0.0.1:{server.server_port}/v1'))
                result = self.invoke(*resume_args)
                self.assertEqual(result.returncode, 0, result.stderr)
                resumed = json.loads(result.stdout)
                self.assertEqual(resumed['input_id'], target.input_id)
                self.assertEqual(resumed['status'], 'completed')
                self.assertEqual(requests[-1]['messages'][-1]['content'], 'resume only this')
                request_count = len(requests)
                self.assertNotEqual(self.invoke(*resume_args).returncode, 0)
                self.assertEqual(len(requests), request_count)
                with Store(Path(directory) / 'runtime' / 'state.db') as store:
                    self.assertEqual(len(store.inputs(previous_session)), count)
                    self.assertEqual(store.input(previous_session, before.input_id)['state'], 'queued')
                    self.assertEqual(store.input(previous_session, after.input_id)['state'], 'queued')
                scenario[0] = 'question'
                result = self.invoke(*args, timeout=20)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(json.loads(result.stdout)['status'], 'cancelled')
                result = self.invoke(*args, '--interactive', input_text='yes\n')
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(data['status'], 'completed')
                self.assertIn('Continue?', result.stderr)
                self.assertEqual(json.loads(requests[-1]['messages'][-1]['content'])['result']['answer'], 'yes')
                scenario[0] = 'choice'
                import re
                from threading import Event
                env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
                proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-m', 'nova',
                                         *args, '--interactive'], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding='utf-8', env=env)
                ready, prompt = Event(), []
                def read_prompt():
                    try:
                        for line in iter(proc.stderr.readline, ''):
                            prompt.append(line)
                            if 'Use /answer ' in line:
                                break
                    finally:
                        ready.set()
                reader = Thread(target=read_prompt, daemon=True)
                reader.start()
                try:
                    self.assertTrue(ready.wait(8), ''.join(prompt))
                    reader.join(timeout=1)
                    shown = ''.join(prompt)
                    match = re.search(r'\[question ([^\]]+)\]', shown)
                    self.assertIsNotNone(match, shown)
                    ident = match.group(1)
                    stdout, stderr = proc.communicate(
                        input=f'/choose wrong 1\n/choose {ident} 2\n', timeout=8)
                    self.assertEqual(proc.returncode, 0, shown + stderr)
                    self.assertEqual(json.loads(stdout)['status'], 'completed')
                    self.assertIn('1. Yes', shown)
                    self.assertIn('2. No', shown)
                    selected = json.loads(requests[-1]['messages'][-1]['content'])['result']
                    self.assertEqual(selected, {'question_id': ident, 'answer': 'No', 'selected_option_id': '2'})
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
                    reader.join(timeout=2)
                scenario[0] = 'question'
                result = self.invoke(*args, '--interactive', input_text='')
                self.assertEqual(json.loads(result.stdout)['status'], 'cancelled')
                env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
                proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-m', 'nova',
                                         *args, '--interactive', '--question-timeout', '0.1'],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env)
                try:
                    code = proc.wait(timeout=8)  # Keep stdin open: human never answers.
                    stdout, stderr = proc.communicate(timeout=2)
                    self.assertEqual(code, 1, stderr)
                    self.assertEqual(json.loads(stdout)['status'], 'cancelled')
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()

        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_interactive_steer_while_question_pending(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch
        from nova.app import live
        from nova.core.controller import Controller
        from nova.core.types import ModelReply, ToolCall
        from nova.model.fake import FakeModel
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / 'state.db') as store:
                session = store.create_session(directory)
                controller = Controller(store, session, FakeModel([
                    ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which?'}),)),
                    ModelReply(text='steered'),
                ]), Registry())
                args = SimpleNamespace(session=session, workspace=directory, command='run',
                                       prompt='start', image=(), interactive=True)
                with patch('nova.runtime.make_model', return_value=controller.model), \
                     patch('nova.runtime.make_controller', return_value=controller), \
                     patch('nova.config.startup', return_value={}), \
                     patch('nova.app.open_session', return_value=session), \
                     patch('sys.stdin', __import__('io').StringIO('/steer take another path\n')), \
                     patch('builtins.print'):
                    result = asyncio.run(live(store, args))
                    self.assertEqual(result['status'], 'completed')
                steer = [item for item in store.inputs(session) if item['kind'] == 'steer']
                self.assertEqual(len(steer), 1)
                self.assertEqual(steer[0]['state'], 'applied')
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')

    def test_help_does_not_require_model_credentials(self):
        result = self.invoke('--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('demo', result.stdout)


    def test_unknown_effect_allows_run_and_explicit_resume(self):
        from nova.core.types import ModelReply, ToolCall
        from nova.store.sqlite import Store
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / 'project'
            workspace.mkdir()
            home = Path(directory) / 'state'
            home.mkdir()
            with Store(home / 'state.db') as store:
                session = store.create_session(workspace)
                store.enqueue(session, 'uncertain')
                run = store.claim(session)
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(ToolCall('effect', 'write'),)), {'write': '1'})
                store.dispatch(store.calls(run)[0]['id'])
                store.recover()
            for entry in [('demo', '--workspace', str(workspace)),
                          ('run', '--workspace', str(workspace)), ('run', '--session', session)]:
                with self.subTest(entry=entry):
                    args = cli_config(directory, key='') if entry[0] == 'run' else ()
                    result = self.invoke('--home', str(home), *entry, *args, '--prompt', 'inspect')
                    data = json.loads(result.stdout)
                    self.assertEqual(result.returncode, 0 if entry[0] == 'demo' else 1, result.stderr)
                    self.assertEqual(data['status'], 'completed' if entry[0] == 'demo' else 'failed')
                    self.assertIsNotNone(data['run'])
                    if entry[0] == 'run':
                        self.assertIn('has no credential', str(data))
                    with Store(home / 'state.db') as store:
                        receipt = store.enqueue(data['session'], 'explicit inspection', release=False)
                    resumed = self.invoke('--home', str(home), 'resume',
                                          '--session', data['session'], '--input', receipt.input_id,
                                          *cli_config(directory, key=''))
                    self.assertEqual(resumed.returncode, 1, resumed.stderr)
                    resumed_data = json.loads(resumed.stdout)
                    self.assertEqual(resumed_data['status'], 'failed')
                    self.assertEqual(resumed_data['input_id'], receipt.input_id)
                    self.assertIn('has no credential', str(resumed_data))
                    with Store(home / 'state.db') as store:
                        self.assertEqual(store.input(data['session'], receipt.input_id)['state'], 'applied')
                        self.assertEqual(store.calls(run)[0]['effect'], 'unknown')
                        self.assertIn(run, store.unresolved_reviews(session))

    def test_review_resolution_cli_is_explicit_and_does_not_replay(self):
        from nova.core.types import ModelReply, ToolCall
        from nova.store.sqlite import Store
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / 'state.db') as store:
                session = store.create_session(directory)
                store.enqueue(session, 'uncertain')
                run = store.claim(session)
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(ToolCall('effect', 'write'),)), {'write': '1'})
                store.dispatch(store.calls(run)[0]['id'])
                store.recover()
            result = self.invoke('--home', directory, 'inspect')
            self.assertEqual(json.loads(result.stdout)['sessions'][0]['unresolved_reviews'], [run])
            result = self.invoke('--home', directory, 'resolve-review', '--session', session,
                                 '--run', run, '--note', 'Verified externally; no replay needed')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)['review_resolved'])
            with Store(Path(directory) / 'state.db') as store:
                self.assertEqual(store.unresolved_reviews(session), [])
                self.assertEqual(store.calls(run)[0]['state'], 'unknown')
                self.assertEqual(store.run(run)['status'], 'needs_review')
                self.assertEqual(len(store.runs(session)), 1)
            result = self.invoke('--home', directory, 'resolve-review', '--session', session,
                                 '--run', run, '--note', 'Duplicate')
            self.assertNotEqual(result.returncode, 0)
