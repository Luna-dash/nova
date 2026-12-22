import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import urllib.error
import urllib.request

from nova.core.controller import Controller
from nova.core.guardrail import evaluate_guardrail
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.execution import ExecutionHost
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.activation import ToolActivationPlugin
from nova.tools.background import BackgroundJobsPlugin, background_jobs_plugin
from nova.tools.registry import Registry, argument_error
from nova.tools.trust import approval_kind


class BackgroundJobsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.root))

    async def test_deferred_visibility_and_activation_without_default_bloat(self):
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.root / 'config', workspace=self.root,
            deny_path=[], max_tokens=1024, enable_code_run=True, enable_file_writes=True,
            approval_mode='trusted', no_context_notes=True,
        )
        model = FakeModel([])
        ctrl = make_controller(self.store, self.session, model, args)
        self.addAsyncCleanup(ctrl.plugins.aclose)

        # Hidden by default when ToolActivationPlugin is active (0 visible tool bloat).
        frame_before = ctrl.request_frame()
        visible_before = {t['name'] for t in frame_before.tools}
        for name in ('bg_start', 'bg_status', 'bg_stop'):
            self.assertNotIn(name, visible_before)
            self.assertTrue(ctrl.tools.is_deferred(name))
        sys_before = frame_before.prefix.prepend([])[0]['content']['text']
        self.assertIn('- background:', sys_before)
        self.assertNotIn('受管后台作业：', sys_before)

        # Activating background group exposes all 3 tools and prompt guidance.
        ctrl._ensure_tool_active('bg_start', None)
        frame_after = ctrl.request_frame()
        visible_after = {t['name'] for t in frame_after.tools}
        for name in ('bg_start', 'bg_status', 'bg_stop'):
            self.assertIn(name, visible_after)
        sys_after = frame_after.prefix.prepend([])[0]['content']['text']
        self.assertIn('受管后台作业：', sys_after)

    async def test_http_server_start_incremental_logs_request_and_stop(self):
        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        server_script = (
            'import http.server, socketserver, sys\n'
            'class H(http.server.BaseHTTPRequestHandler):\n'
            '    def do_GET(self):\n'
            '        print(f"REQ:{self.path}", flush=True)\n'
            '        body = b"pong:" + self.path.encode()\n'
            '        self.send_response(200)\n'
            '        self.send_header("Content-Length", str(len(body)))\n'
            '        self.end_headers()\n'
            '        self.wfile.write(body)\n'
            '    def log_message(self, *a): pass\n'
            'srv = socketserver.TCPServer(("127.0.0.1", 0), H)\n'
            'print(f"READY:{srv.server_address[1]}", flush=True)\n'
            'srv.serve_forever()\n'
        )
        start_args = {'script': server_script, 'summary': 'test http server', 'wait_ready': 2.0}
        self.assertIsNone(argument_error(tools['bg_start'].schema, start_args))
        started = await tools['bg_start'].execute(start_args, ctx)
        self.assertTrue(started.success, started.content)
        self.assertEqual(started.content['state'], 'running')
        job_id = started.content['job_id']

        # Wait until READY:<port> appears in stdout.
        stdout = started.content['stdout']
        offset = started.content['stdout_offset']
        for _ in range(10):
            if 'READY:' in stdout:
                break
            st = await tools['bg_status'].execute(
                {'job_id': job_id, 'stdout_offset': offset, 'wait_seconds': 2.0}, ctx,
            )
            stdout += st.content['stdout']
            offset = st.content['stdout_offset']
        self.assertIn('READY:', stdout)
        port = int(stdout.split('READY:', 1)[1].splitlines()[0].strip())

        # Hit the running background server.
        def fetch():
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5) as resp:
                return resp.read().decode('utf-8')

        body = await asyncio.to_thread(fetch)
        self.assertEqual(body, 'pong:/health')

        # Incremental log read sees only the new REQ:/health line (not READY again).
        delta = await tools['bg_status'].execute(
            {'job_id': job_id, 'stdout_offset': offset, 'wait_seconds': 2.0}, ctx,
        )
        self.assertTrue(delta.success)
        self.assertIn('REQ:/health', delta.content['stdout'])
        self.assertNotIn('READY:', delta.content['stdout'])

        # Listing with no job_id reports the running job.
        listed = await tools['bg_status'].execute({}, ctx)
        self.assertEqual(listed.content['running_count'], 1)
        self.assertEqual(listed.content['jobs'][0]['job_id'], job_id)

        # Stop terminates the process cleanly.
        stopped = await tools['bg_stop'].execute({'job_id': job_id}, ctx)
        self.assertTrue(stopped.success, stopped.content)
        self.assertEqual(stopped.content['state'], 'stopped')
        self.assertTrue(stopped.content['process_tree_terminated'])
        self.assertEqual(stopped.content['remaining_running'], 0)

        with self.assertRaises((urllib.error.URLError, OSError)):
            await asyncio.to_thread(fetch)

    async def test_timeout_capacity_early_failure_and_bad_cwd(self):
        plugin = background_jobs_plugin(max_concurrent=1)
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event())

        # Bad cwd rejected before launch.
        bad_cwd = await tools['bg_start'].execute({'script': 'print(1)', 'cwd': '../'}, ctx)
        self.assertFalse(bad_cwd.success)
        self.assertEqual(bad_cwd.effect, 'none')

        # Immediate non-zero exit reports failure with stderr.
        crash = await tools['bg_start'].execute(
            {'script': 'import sys; print("boom", file=sys.stderr); sys.exit(3)', 'wait_ready': 3.0}, ctx,
        )
        self.assertFalse(crash.success)
        self.assertEqual(crash.content['state'], 'exited')
        self.assertEqual(crash.content['exit_code'], 3)
        self.assertIn('boom', crash.content['stderr'])

        # Capacity limit blocks 2nd concurrent job; max_runtime terminates 1st automatically.
        first = await tools['bg_start'].execute(
            {'script': 'import time; print("hi", flush=True); time.sleep(30)', 'max_runtime': 1.2, 'wait_ready': 0.2}, ctx,
        )
        self.assertTrue(first.success, first.content)
        self.assertEqual(first.content['state'], 'running')

        second = await tools['bg_start'].execute({'script': 'import time; time.sleep(5)'}, ctx)
        self.assertFalse(second.success)
        self.assertEqual(second.content['code'], 'max_background_jobs_reached')

        # Waiting for exit observes timed_out state.
        done = await tools['bg_status'].execute(
            {'job_id': first.content['job_id'], 'wait_seconds': 5.0, 'wait_for_output': False}, ctx,
        )
        self.assertEqual(done.content['state'], 'timed_out', done.content)

    async def test_guardrail_governs_bg_start_and_execution_host_closes_jobs(self):
        plugin = BackgroundJobsPlugin()
        tools = {t.name: t for t in plugin.describe().tools}
        bg_start = tools['bg_start']
        self.assertEqual(approval_kind(bg_start), 'code_execution')

        # Routine server allowed in trusted mode; destructive rm -rf intercepted by guardrail.
        self.assertIsNone(evaluate_guardrail(bg_start, {'script': 'import time; time.sleep(1)', 'type': 'python'}))
        danger = evaluate_guardrail(bg_start, {'script': 'rm -rf /tmp/foo', 'type': 'powershell'})
        self.assertIsNotNone(danger)
        self.assertEqual(danger['decision'], 'ask')
        self.assertFalse(danger['allow_session_grant'])

        # ExecutionHost.aclose() stops lingering background jobs via plugin Lifecycle.close.
        host = ExecutionHost()
        model = FakeModel([
            ModelReply(calls=(ToolCall('a1', 'activate_tools', {'groups': ['background']}),)),
            ModelReply(calls=(ToolCall('s1', 'bg_start', {
                'script': 'import time; print("alive", flush=True); time.sleep(60)',
                'wait_ready': 0.5,
            }),)),
            ModelReply(text='server started'),
        ])
        ctrl = Controller(
            self.store, self.session, model, Registry(),
            approval_mode='trusted',
            plugins=(plugin, ToolActivationPlugin(self.store, self.session)),
        )
        host.register(ctrl)
        ctrl.send('start server')
        await asyncio.wait_for(host.start(self.session), 15)
        self.assertEqual(plugin.manager.running_count(), 1)
        await host.aclose()
        self.assertEqual(plugin.manager.running_count(), 0)
        self.assertEqual(plugin.manager._jobs, {})


if __name__ == '__main__':
    unittest.main()
