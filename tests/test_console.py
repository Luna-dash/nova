import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nova.console import command_args, main


class ConsoleTests(unittest.TestCase):
    def test_command_routing(self):
        cases = [
            (['--model', 'sessions'], ['chat', '--model', 'sessions']),
            (['--home', 'chat', '--model', 'fixture'],
             ['--home', 'chat', 'chat', '--model', 'fixture']),
            (['--data-dir=data dir', '--config-dir', 'config', '--main-model', 'm'],
             ['--data-dir=data dir', '--config-dir', 'config', 'chat', '--main-model', 'm']),
            (['--home', 'state', 'sessions'], ['--home', 'state', 'sessions']),
            (['chat', '--help'], ['chat', '--help']),
            (['--help'], ['--help']),
            (['models', 'list', '--config-dir', 'config'],
             ['models', 'list', '--config-dir', 'config']),
        ]
        for original, expected in cases:
            with self.subTest(args=original):
                self.assertEqual(command_args(original), expected)

    def test_launcher_approval_default(self):
        cases = [
            (['--main-model', 'm'], ['chat', '--main-model', 'm', '--approval-mode', 'auto']),
            (['run', 'draw'], ['run', 'draw', '--approval-mode', 'auto']),
            (['--main-model', 'm', '--approval-mode', 'trusted'],
             ['chat', '--main-model', 'm', '--approval-mode', 'trusted']),
            (['chat', '--approval-mode=ask'], ['chat', '--approval-mode=ask']),
            (['sessions'], ['sessions']),
            (['chat', '--help'], ['chat', '--help']),
            (['--help'], ['--help']),
        ]
        for original, expected in cases:
            with self.subTest(args=original):
                self.assertEqual(command_args(original, approval_mode='auto'), expected)
        self.assertEqual(command_args(['--main-model', 'm']), ['chat', '--main-model', 'm'])

    def test_empty_main_starts_chat(self):
        with patch('nova.console.app_main', return_value=0) as cli, \
                patch.dict(os.environ, {'NOVA_APPROVAL_MODE': 'auto'}):
            self.assertEqual(main([]), 0)
        cli.assert_called_once_with(['chat', '--approval-mode', 'auto'])

    @unittest.skipUnless(os.name == 'nt', 'Windows CMD launcher')
    def test_bare_cmd_creates_new_auto_sessions(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='nova bare cmd ') as directory:
            home = Path(directory)
            # Real CMD discovers an independent three-file configuration in its data root.
            config = home / 'data' / 'config'
            config.mkdir(parents=True)
            (config / 'channels.toml').write_text('''[channels.local]
base_url = "http://127.0.0.1:1/v1"
api_key = "test-only"
''', encoding='utf-8')
            (config / 'models.toml').write_text('''[models.fixture]
protocol = "oai_chat"
channel = "local"
model_id = "fixture"
context_window = 128000
max_tokens = 4096
''', encoding='utf-8')
            (config / 'settings.toml').write_text('''[selection]
main = "fixture"
''', encoding='utf-8')
            env = dict(os.environ, NOVA_PYTHON=sys.executable, USERPROFILE=str(home),
                       NOVA_TEMP_DIR=str(home / 'temp'),
                       PATH=str(root) + os.pathsep + os.environ['PATH'])
            env.pop('NOVA_APPROVAL_MODE', None)

            def launch(extra=(), mode=None):
                current = env.copy()
                if mode:
                    current['NOVA_APPROVAL_MODE'] = mode
                result = subprocess.run(
                    ['cmd.exe', '/d', '/c', 'nova ' + subprocess.list2cmdline(
                        ['--data-dir', 'data', *extra])],
                    cwd=home, env=current, input='/exit\n', capture_output=True,
                    text=True, encoding='utf-8', timeout=25)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            def session(output):
                return next(line.split('Session: ', 1)[1].strip()
                            for line in output.splitlines() if 'Session: ' in line)

            first, second = launch(), launch()
            self.assertIn('Approval: auto', first)
            self.assertIn('Approval: auto', second)
            self.assertNotEqual(session(first), session(second))
            resumed = launch(['--session', session(first), '--approval-mode', 'trusted'])
            self.assertEqual(session(resumed), session(first))
            self.assertIn('Approval: trusted', resumed)
            self.assertIn('Approval: trusted', launch(mode='trusted'))
            self.assertIn('usage:', launch(['--help']).lower())

    @unittest.skipUnless(os.name == 'nt', 'Windows CMD launcher')
    def test_cmd_task_output_root_defaults_and_overrides(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='nova cmd output ') as directory:
            home = Path(directory).resolve()
            checkout = home / 'checkout with spaces'
            checkout.mkdir()
            launcher = checkout / 'nova.cmd'
            launcher.write_bytes((root / 'nova.cmd').read_bytes())
            env = dict(os.environ, NOVA_PYTHON=sys.executable,
                       PYTHONPATH=str(root / 'src'),
                       PATH=str(checkout) + os.pathsep + os.environ['PATH'])
            env.pop('NOVA_TEMP_DIR', None)
            env.pop('NOVA_APPROVAL_MODE', None)

            def launch(name, *, cwd=checkout, extra=(), temp=None, absolute=False):
                data = home / ('data-' + name)
                selected_env = dict(env)
                if temp is not None:
                    selected_env['NOVA_TEMP_DIR'] = str(temp)
                command = str(launcher) if absolute else 'nova'
                result = subprocess.run(
                    ['cmd.exe', '/d', '/c', 'call', command,
                     '--data-dir', str(data), *map(str, extra), 'demo'],
                    cwd=cwd, env=selected_env, text=True, encoding='utf-8',
                    capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output['status'], 'completed')
                workspace = Path(output['workspace'])
                self.assertTrue((workspace / 'working-files').is_dir())
                self.assertTrue((workspace / 'results').is_dir())
                self.assertTrue((data / 'state' / 'state.db').is_file())
                self.assertFalse((data / 'temp').exists())
                return workspace

            # CMD finds the current-directory entry before PATH's machine wrapper.
            self.assertEqual(launch('bare').parent, home / 'data-bare' / 'tasks')
            self.assertEqual(launch('absolute', cwd=home, absolute=True).parent,
                             home / 'data-absolute' / 'tasks')
            selected = home / 'environment output'
            self.assertEqual(launch('env', temp=selected).parent, selected / 'tasks')
            explicit = home / 'explicit output'
            self.assertEqual(launch('explicit', temp=selected,
                                    extra=('--temp-dir', explicit)).parent,
                             explicit / 'tasks')

    @unittest.skipUnless(os.name == 'nt', 'Windows CMD launcher')
    def test_cmd_chinese_conversation_and_resume(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for delta, finish in [({'content': f'中文回复{len(requests)}'}, None), ({}, 'stop')]:
                    event = {'id': 'cmd-fixture', 'object': 'chat.completion.chunk',
                             'created': 0, 'model': 'fixture', 'choices': [
                                 {'index': 0, 'delta': delta, 'finish_reason': finish}]}
                    self.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, NOVA_PYTHON=sys.executable)
        try:
            with tempfile.TemporaryDirectory(prefix='nova 中文 cmd ') as directory:
                home = Path(directory) / 'state dir'
                env['NOVA_TEMP_DIR'] = str(Path(directory) / 'task output')
                from model_fixture import data, write_config
                config = data()
                # This console protocol test expects only foreground model replies.
                config['memory_review_enabled'] = False
                config['channels']['gateway']['base_url'] = f'http://127.0.0.1:{server.server_port}/v1'
                folder = write_config(Path(directory) / 'config', config)
                args = ['--home', str(home), '--workspace', directory,
                        '--config-dir', str(folder), '--main-model', 'main']
                # cmd /s requires outer quotes in addition to the executable's quotes.
                def command(extra=()):
                    return ('cmd.exe /d /s /c ""' + str(root / 'nova.cmd') + '" '
                            + subprocess.list2cmdline([*args, *extra]) + '"')

                process = subprocess.Popen(command(), cwd=directory, env=env,
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True, encoding='utf-8')
                lines = queue.Queue()
                transcript = []
                def read():
                    for line in process.stdout:
                        transcript.append(line)
                        lines.put(line)
                reader = threading.Thread(target=read, daemon=True)
                reader.start()
                def wait_for(text):
                    import time
                    deadline = time.monotonic() + 20
                    while True:
                        line = lines.get(timeout=max(.01, deadline - time.monotonic()))
                        if text in line:
                            return line
                try:
                    session = wait_for('Session: ').split('Session: ', 1)[1].strip()
                    for number in (1, 2):
                        process.stdin.write(f'你好，第{number}轮\n')
                        process.stdin.flush()
                        wait_for(f'Assistant: 中文回复{number}')
                    process.stdin.write('/status\n/exit\n')
                    process.stdin.flush()
                    self.assertEqual(process.wait(timeout=20), 0, process.stderr.read())
                    reader.join(timeout=2)
                    self.assertIn(f'Workspace: {Path(directory).resolve()}', ''.join(transcript))
                    self.assertEqual(len(requests), 2)
                    self.assertIn('你好，第1轮', json.dumps(requests[1], ensure_ascii=False))
                    resumed = subprocess.run(command(['--session', session]), cwd=directory,
                                             env=env, input='/status\n/exit\n', text=True,
                                             encoding='utf-8', capture_output=True, timeout=20)
                    self.assertEqual(resumed.returncode, 0, resumed.stderr)
                    self.assertIn(f'Session: {session}', resumed.stdout)
                    self.assertEqual(len(requests), 2)  # Reopening never replays a request.
                finally:
                    if process.poll() is None:
                        process.stdin.write('/exit\n')
                        process.stdin.flush()
                        process.wait(timeout=20)
                    for stream in (process.stdin, process.stdout, process.stderr):
                        stream.close()
                    reader.join(timeout=2)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)
