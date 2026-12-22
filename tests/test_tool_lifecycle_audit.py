"""Real-process and controller regressions for 2A tool execution facts and process lifecycle."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.activation import ToolActivationPlugin
from nova.tools.background import BackgroundJobsPlugin, background_jobs_plugin
from nova.tools.execution import _executable, execute_code, execution_tools
from nova.tools.process_runtime import close_process_transports
from nova.tools.registry import Registry
from nova.tools.windows_job import WindowsJob


def _is_pid_alive(pid: int) -> bool:
    if os.name == 'nt':
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
        if not handle:
            return False
        try:
            # WAIT_TIMEOUT (258) means still running; WAIT_OBJECT_0 (0) means exited.
            return kernel32.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_pid_best_effort(pid: int) -> None:
    if not _is_pid_alive(pid):
        return
    if os.name == 'nt':
        subprocess.run(
            ['taskkill', '/PID', str(pid), '/T', '/F'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


class Batch1ExecutionFactsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.root))

    async def test_fail_closed_gate_prevents_script_execution_on_eof_python_and_powershell(self):
        # Directly test both wrapper gates: closing stdin without 'go\n' must exit non-zero and NOT run script.
        py_marker = self.root / 'py_should_not_exist.txt'
        py_script = self.root / 'run.py'
        py_script.write_text(f'from pathlib import Path; Path({str(py_marker)!r}).write_text("ran")\n', encoding='utf-8')
        py_proc = await asyncio.create_subprocess_exec(
            sys.executable, '-I', '-X', 'utf8', '-u', '-c',
            'import os,sys,runpy; '
            'sys.exit(1) if sys.stdin.buffer.readline() != b"go\\n" else None; '
            'p=sys.argv.pop(2); runpy.run_path(sys.argv[1], run_name="__main__")',
            str(py_script), str(self.root),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        py_proc.stdin.close()
        await asyncio.wait_for(py_proc.wait(), timeout=5)
        await close_process_transports(py_proc)
        self.assertNotEqual(py_proc.returncode, 0)
        self.assertFalse(py_marker.exists())

        ps_exe = _executable('powershell')
        if ps_exe:
            ps_marker = self.root / 'ps_should_not_exist.txt'
            (self.root / 'run.ps1').write_text(
                f"Set-Content -Path '{ps_marker}' -Value 'ran'\n", encoding='utf-8-sig',
            )
            gate = self.root / 'gate.ps1'
            gate.write_text(
                "if ([Console]::In.ReadLine() -ne 'go') { exit 1 }\n"
                "& (Join-Path $PSScriptRoot 'run.ps1')\n",
                encoding='utf-8-sig',
            )
            ps_proc = await asyncio.create_subprocess_exec(
                ps_exe, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(gate),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            ps_proc.stdin.close()
            await asyncio.wait_for(ps_proc.wait(), timeout=10)
            await close_process_transports(ps_proc)
            self.assertNotEqual(ps_proc.returncode, 0)
            self.assertFalse(ps_marker.exists())

    async def test_pre_release_failure_reports_effect_none_for_code_run_and_bg_start(self):
        # Failure during job.assign (before write(b'go\n')) must never execute user script and reports effect='none'.
        if os.name != 'nt':
            self.skipTest('WindowsJob assign fault injection test requires Windows')

        marker_fg = self.root / 'fg_pre_release.txt'
        marker_bg = self.root / 'bg_pre_release.txt'
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        with patch.object(WindowsJob, 'assign', side_effect=OSError('injected assign failure')):
            fg = await execute_code(
                {'script': f'from pathlib import Path; Path({str(marker_fg)!r}).write_text("ran")'},
                ctx,
            )
            self.assertFalse(fg.success)
            self.assertEqual(fg.effect, 'none')
            self.assertFalse(marker_fg.exists())

            plugin = background_jobs_plugin()
            self.addAsyncCleanup(plugin.manager.aclose)
            bg = await plugin.manager.start(
                {'script': f'from pathlib import Path; Path({str(marker_bg)!r}).write_text("ran")'},
                ctx,
            )
            self.assertFalse(bg.success)
            self.assertEqual(bg.effect, 'none')
            self.assertFalse(marker_bg.exists())
            self.assertEqual(plugin.manager.running_count(), 0)

    async def test_handoff_drain_error_after_signal_delivery_reports_unknown_and_triggers_review_code_run(self):
        marker = self.root / 'fg_handoff_marker.txt'
        script = f'from pathlib import Path; Path({str(marker)!r}).write_text("done", encoding="utf-8")'
        orig_exec = asyncio.create_subprocess_exec
        injected = False

        async def wrapped_exec(*args, **kwargs):
            nonlocal injected
            proc = await orig_exec(*args, **kwargs)
            # Only inject on the target gated Python process, never on cleanup helpers like taskkill.
            if not injected and proc.stdin is not None and kwargs.get('stdin') == asyncio.subprocess.PIPE:
                injected = True
                orig_drain = proc.stdin.drain

                async def failing_drain():
                    await orig_drain()
                    deadline = time.monotonic() + 5.0
                    while not marker.exists() and time.monotonic() < deadline:
                        await asyncio.sleep(0.02)
                    assert marker.exists(), 'expected real child script to write marker after go\\n'
                    raise BrokenPipeError('injected after signal delivery')

                proc.stdin.drain = failing_drain
            return proc

        model = FakeModel([
            ModelReply(calls=(ToolCall('c1', 'code_run', {'script': script}),)),
            ModelReply(text='should not continue past uncertain handoff'),
        ])
        ctrl = Controller(
            self.store, self.session, model, Registry(execution_tools()),
            approval_mode='trusted',
        )
        ctrl.send('run script')
        with patch('nova.tools.execution.asyncio.create_subprocess_exec', side_effect=wrapped_exec):
            await asyncio.wait_for(ctrl.drain(), timeout=15)

        self.assertTrue(injected)
        self.assertTrue(marker.exists())
        self.assertEqual(marker.read_text(encoding='utf-8'), 'done')
        run = self.store.run(ctrl.last_run)
        self.assertEqual(run['status'], 'needs_review')
        calls = self.store.calls(ctrl.last_run)
        self.assertEqual(calls[0]['state'], 'failed')
        self.assertEqual(calls[0]['effect'], 'unknown')
        # Verify BrokenPipeError came from execute_code's own handler (not masked by an outer finally crash).
        self.assertEqual(json.loads(calls[0]['result_json']).get('code'), 'BrokenPipeError')
        self.assertEqual(self.store.unresolved_reviews(self.session), [ctrl.last_run])
        # Controller must stop after uncertain call rather than invoking the model again.
        self.assertEqual(len(model.requests), 1)

    async def test_handoff_drain_error_after_signal_delivery_reports_unknown_and_triggers_review_bg_start(self):
        marker = self.root / 'bg_handoff_marker.txt'
        script = f'from pathlib import Path; Path({str(marker)!r}).write_text("done", encoding="utf-8")'
        orig_exec = asyncio.create_subprocess_exec
        injected = False

        async def wrapped_exec(*args, **kwargs):
            nonlocal injected
            proc = await orig_exec(*args, **kwargs)
            if not injected and proc.stdin is not None and kwargs.get('stdin') == asyncio.subprocess.PIPE:
                injected = True
                orig_drain = proc.stdin.drain

                async def failing_drain():
                    await orig_drain()
                    deadline = time.monotonic() + 5.0
                    while not marker.exists() and time.monotonic() < deadline:
                        await asyncio.sleep(0.02)
                    assert marker.exists(), 'expected real background script to write marker after go\\n'
                    raise BrokenPipeError('injected after signal delivery')

                proc.stdin.drain = failing_drain
            return proc

        plugin = BackgroundJobsPlugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        model = FakeModel([
            ModelReply(calls=(ToolCall('a1', 'activate_tools', {'groups': ['background']}),)),
            ModelReply(calls=(ToolCall('s1', 'bg_start', {'script': script}),)),
            ModelReply(text='should not complete'),
        ])
        ctrl = Controller(
            self.store, self.session, model, Registry(),
            approval_mode='trusted',
            plugins=(plugin, ToolActivationPlugin(self.store, self.session)),
        )
        ctrl.send('start background script')
        with patch('nova.tools.background.asyncio.create_subprocess_exec', side_effect=wrapped_exec):
            await asyncio.wait_for(ctrl.drain(), timeout=15)

        self.assertTrue(injected)
        self.assertTrue(marker.exists())
        self.assertEqual(marker.read_text(encoding='utf-8'), 'done')
        run = self.store.run(ctrl.last_run)
        self.assertEqual(run['status'], 'needs_review')
        calls = self.store.calls(ctrl.last_run)
        self.assertEqual(calls[1]['tool_name'], 'bg_start')
        self.assertEqual(calls[1]['state'], 'failed')
        self.assertEqual(calls[1]['effect'], 'unknown')
        self.assertEqual(json.loads(calls[1]['result_json']).get('code'), 'BrokenPipeError')
        self.assertEqual(self.store.unresolved_reviews(self.session), [ctrl.last_run])
        self.assertEqual(plugin.manager.running_count(), 0)
        self.assertEqual(len(model.requests), 2)

    async def test_code_run_timeout_confirms_real_child_tree_termination_and_allows_recovery(self):
        child_pid_file = self.root / 'child_pid.txt'
        script = (
            'import subprocess, sys, time\n'
            'from pathlib import Path\n'
            'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            f'Path({str(child_pid_file)!r}).write_text(str(child.pid), encoding="utf-8")\n'
            'time.sleep(60)\n'
        )
        model = FakeModel([
            ModelReply(calls=(ToolCall('c1', 'code_run', {'script': script, 'timeout': 0.8}),)),
            ModelReply(text='recovered cleanly'),
        ])
        ctrl = Controller(
            self.store, self.session, model, Registry(execution_tools()),
            approval_mode='trusted',
        )
        ctrl.send('spawn parent and child then timeout')
        await asyncio.wait_for(ctrl.drain(), timeout=15)

        self.assertTrue(child_pid_file.exists(), 'child should have spawned before timeout')
        child_pid = int(child_pid_file.read_text(encoding='utf-8').strip())
        self.addCleanup(_kill_pid_best_effort, child_pid)
        self.assertFalse(_is_pid_alive(child_pid), 'managed child process must be dead before reporting true')

        calls = self.store.calls(ctrl.last_run)
        res = json.loads(calls[0]['result_json'])
        self.assertEqual(res['reason'], 'timeout')
        self.assertTrue(res['process_tree_terminated'])
        self.assertIn('recovery_hint', res)
        self.assertTrue(self.store._is_recoverable_timeout_call(calls[0]))
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'completed')
        self.assertEqual(self.store.unresolved_reviews(self.session), [])

    async def test_unconfirmed_process_tree_termination_forces_needs_review_and_store_blocks_recovery(self):
        if os.name != 'nt':
            self.skipTest('WindowsJob fault injection test requires Windows')

        # Case 1: Job termination fails (or active_processes never drops to 0 before timeout), even though
        # fallback stop_tree kills the main process so proc.returncode is not None.
        for label, patch_target, patch_kwargs in [
            ('terminate_fails', 'terminate', {'return_value': False}),
            ('confirm_timeout', 'active_processes', {'return_value': 1}),
        ]:
            with self.subTest(case=label):
                ws = self.root / f'ws_{label}'
                ws.mkdir()
                sid = self.store.create_session(str(ws))
                model = FakeModel([
                    ModelReply(calls=(ToolCall('c1', 'code_run', {'script': 'import time; time.sleep(30)', 'timeout': 0.3}),)),
                    ModelReply(text='must not run'),
                ])
                ctrl = Controller(
                    self.store, sid, model, Registry(execution_tools()),
                    approval_mode='trusted',
                )
                ctrl.send('timeout with unconfirmed tree cleanup')
                with patch.object(WindowsJob, patch_target, **patch_kwargs):
                    await asyncio.wait_for(ctrl.drain(), timeout=15)

                calls = self.store.calls(ctrl.last_run)
                res = json.loads(calls[0]['result_json'])
                self.assertEqual(res['reason'], 'timeout')
                self.assertFalse(res['process_tree_terminated'])
                self.assertNotIn('recovery_hint', res)
                self.assertFalse(self.store._is_recoverable_timeout_call(calls[0]))
                self.assertEqual(self.store.run(ctrl.last_run)['status'], 'needs_review')
                self.assertEqual(self.store.unresolved_reviews(sid), [ctrl.last_run])
                self.assertEqual(len(model.requests), 1)

    async def test_bg_stop_requires_managed_tree_confirmation_for_process_tree_terminated(self):
        if os.name != 'nt':
            self.skipTest('WindowsJob fault injection test requires Windows')

        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        child_pid_file = self.root / 'bg_child_pid.txt'
        script = (
            'import subprocess, sys, time\n'
            'from pathlib import Path\n'
            'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            f'Path({str(child_pid_file)!r}).write_text(str(child.pid), encoding="utf-8")\n'
            'print("READY", flush=True)\n'
            'time.sleep(60)\n'
        )
        started = await tools['bg_start'].execute({'script': script, 'wait_ready': 1.5}, ctx)
        self.assertTrue(started.success, started.content)
        deadline = time.monotonic() + 5.0
        while not child_pid_file.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        self.assertTrue(child_pid_file.exists())
        child_pid = int(child_pid_file.read_text(encoding='utf-8').strip())
        self.addCleanup(_kill_pid_best_effort, child_pid)

        # Normal stop confirms real child death and reports confirmed; repeating stop is a no-op (none).
        stopped = await tools['bg_stop'].execute({'job_id': started.content['job_id']}, ctx)
        self.assertTrue(stopped.success, stopped.content)
        self.assertEqual(stopped.effect, 'confirmed')
        self.assertTrue(stopped.content['process_tree_terminated'])
        self.assertFalse(_is_pid_alive(child_pid))

        stopped_again = await tools['bg_stop'].execute({'job_id': started.content['job_id']}, ctx)
        self.assertTrue(stopped_again.success, stopped_again.content)
        self.assertEqual(stopped_again.effect, 'none')
        self.assertTrue(stopped_again.content['process_tree_terminated'])

        # Transient faulted Job verification must report success=False, effect='unknown',
        # cleanup_unconfirmed=True, cleanup_recoverable=True, persist evidence in bg_status,
        # hold capacity while unconfirmed, and recover ONLY when OS verification actually succeeds.
        cap_plugin = background_jobs_plugin(max_concurrent=1)
        self.addAsyncCleanup(cap_plugin.manager.aclose)
        cap_tools = {t.name: t for t in cap_plugin.describe().tools}

        started2 = await cap_tools['bg_start'].execute({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, ctx)
        self.assertTrue(started2.success, started2.content)
        jid2 = started2.content['job_id']
        with patch.object(WindowsJob, 'active_processes', return_value=None):
            stopped2 = await cap_tools['bg_stop'].execute({'job_id': jid2}, ctx)
            self.assertFalse(stopped2.success)
            self.assertEqual(stopped2.effect, 'unknown')
            self.assertFalse(stopped2.content['process_tree_terminated'])
            self.assertTrue(stopped2.content.get('cleanup_unconfirmed'))
            self.assertTrue(stopped2.content.get('cleanup_recoverable'))
            self.assertIn('retry bg_stop', stopped2.content.get('hint', ''))

            st2 = await cap_tools['bg_status'].execute({'job_id': jid2}, ctx)
            self.assertEqual(st2.content['state'], 'stopped')
            self.assertFalse(st2.content['process_tree_terminated'])
            self.assertTrue(st2.content.get('cleanup_unconfirmed'))
            self.assertTrue(st2.content.get('cleanup_recoverable'))
            self.assertEqual(cap_plugin.manager.active_count(), 1)

            listed = await cap_tools['bg_status'].execute({}, ctx)
            self.assertEqual(listed.content.get('unconfirmed_count'), 1)

            blocked = await cap_tools['bg_start'].execute({'script': 'print(1)', 'wait_ready': 0.2}, ctx)
            self.assertFalse(blocked.success)
            self.assertEqual(blocked.content['code'], 'max_background_jobs_reached')
            self.assertEqual(blocked.content.get('unconfirmed'), 1)
            self.assertEqual(blocked.content.get('unconfirmed_recoverable'), 1)
            self.assertIn('retry bg_stop', blocked.content.get('hint', ''))

            # Retrying while the fault is still active must stay unknown and keep holding capacity.
            retry_while_faulted = await cap_tools['bg_stop'].execute({'job_id': jid2}, ctx)
            self.assertFalse(retry_while_faulted.success)
            self.assertEqual(retry_while_faulted.effect, 'unknown')
            self.assertFalse(retry_while_faulted.content['process_tree_terminated'])
            self.assertTrue(retry_while_faulted.content.get('cleanup_unconfirmed'))

        # Once the transient fault clears, retrying bg_stop re-verifies with WindowsJob, closes the handle,
        # transitions to confirmed, and releases the concurrency slot.
        recovered = await cap_tools['bg_stop'].execute({'job_id': jid2}, ctx)
        self.assertTrue(recovered.success, recovered.content)
        self.assertEqual(recovered.effect, 'confirmed')
        self.assertTrue(recovered.content['process_tree_terminated'])
        self.assertTrue(recovered.content.get('cleanup_recovered'))
        self.assertNotIn('cleanup_unconfirmed', recovered.content)
        self.assertEqual(cap_plugin.manager.active_count(), 0)
        self.assertIsNone(cap_plugin.manager._jobs[jid2].windows_job)

        # Slot is genuinely free now; next start succeeds.
        started3 = await cap_tools['bg_start'].execute({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, ctx)
        self.assertTrue(started3.success, started3.content)
        jid3 = started3.content['job_id']

        # When the evidence handle is lost/unrecoverable (e.g. CloseHandle fails), retry must stay
        # unconfirmed with cleanup_recoverable=False and surface session-reset guidance.
        orig_close = WindowsJob.close
        target_win_job = cap_plugin.manager._jobs[jid3].windows_job

        def failing_close(win_self):
            if win_self is target_win_job:
                orig_close(win_self)
                return False
            return orig_close(win_self)

        with patch.object(WindowsJob, 'close', failing_close):
            unrec = await cap_tools['bg_stop'].execute({'job_id': jid3}, ctx)
        self.assertFalse(unrec.success)
        self.assertEqual(unrec.effect, 'unknown')
        self.assertFalse(unrec.content['process_tree_terminated'])
        self.assertTrue(unrec.content.get('cleanup_unconfirmed'))
        self.assertFalse(unrec.content.get('cleanup_recoverable'))
        self.assertIn('session', unrec.content.get('hint', '').lower())

        retry_unrec = await cap_tools['bg_stop'].execute({'job_id': jid3}, ctx)
        self.assertFalse(retry_unrec.success)
        self.assertEqual(retry_unrec.effect, 'unknown')
        self.assertFalse(retry_unrec.content.get('cleanup_recoverable'))

        blocked_unrec = await cap_tools['bg_start'].execute({'script': 'print(1)', 'wait_ready': 0.2}, ctx)
        self.assertFalse(blocked_unrec.success)
        self.assertEqual(blocked_unrec.content['code'], 'max_background_jobs_reached')
        self.assertEqual(blocked_unrec.content.get('unconfirmed'), 1)
        self.assertEqual(blocked_unrec.content.get('unconfirmed_recoverable'), 0)
        self.assertIn('session', blocked_unrec.content.get('hint', '').lower())

    async def test_bg_stop_concurrent_requests_share_single_cleanup_and_receipt(self):
        from nova.tools.background import BackgroundJobManager, terminate_process_tree as orig_terminate

        mgr = BackgroundJobManager(max_concurrent=2)
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)
        started = await mgr.start({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, ctx)
        self.assertTrue(started.success, started.content)
        jid = started.content['job_id']

        entered = asyncio.Event()
        resume = asyncio.Event()
        call_count = 0

        async def paused_terminate(proc, job=None, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            result = await orig_terminate(proc, job, *args, **kwargs)
            entered.set()
            await resume.wait()
            return result

        with patch('nova.tools.background.terminate_process_tree', side_effect=paused_terminate):
            first = asyncio.create_task(mgr.stop({'job_id': jid}, ctx))
            await asyncio.wait_for(entered.wait(), timeout=5)
            second = asyncio.create_task(mgr.stop({'job_id': jid}, ctx))
            await asyncio.sleep(0.15)
            # Second stop must wait on the in-flight cleanup instead of returning early as unconfirmed.
            self.assertFalse(second.done())
            self.assertEqual(call_count, 1)
            resume.set()
            res1, res2 = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)

        self.assertEqual(call_count, 1)
        for res in (res1, res2):
            self.assertTrue(res.success, res.content)
            self.assertEqual(res.effect, 'confirmed')
            self.assertEqual(res.content['state'], 'stopped')
            self.assertTrue(res.content['process_tree_terminated'])
            self.assertNotIn('cleanup_unconfirmed', res.content)
        self.assertEqual(res1.content['exit_code'], res2.content['exit_code'])
        self.assertEqual(mgr.active_count(), 0)

    async def test_bg_stop_racing_with_timeout_and_aclose_shares_single_cleanup(self):
        from nova.tools.background import BackgroundJobManager, terminate_process_tree as orig_terminate

        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        # Case 1: Active bg_stop colliding with max_runtime timeout shares one cleanup without deadlock.
        mgr1 = BackgroundJobManager(max_concurrent=2)
        self.addAsyncCleanup(mgr1.aclose)
        started1 = await mgr1.start(
            {'script': 'import time; time.sleep(30)', 'max_runtime': 1.0, 'wait_ready': 0.1},
            ctx,
        )
        self.assertTrue(started1.success, started1.content)
        jid1 = started1.content['job_id']

        entered1 = asyncio.Event()
        resume1 = asyncio.Event()
        calls1 = 0

        async def paused_timeout_cleanup(proc, job=None, *args, **kwargs):
            nonlocal calls1
            calls1 += 1
            entered1.set()
            await resume1.wait()
            return await orig_terminate(proc, job, *args, **kwargs)

        with patch('nova.tools.background.terminate_process_tree', side_effect=paused_timeout_cleanup):
            await asyncio.wait_for(entered1.wait(), timeout=5)
            stop_task = asyncio.create_task(mgr1.stop({'job_id': jid1}, ctx))
            await asyncio.sleep(0.1)
            self.assertFalse(stop_task.done())
            self.assertEqual(calls1, 1)
            resume1.set()
            stop_res = await asyncio.wait_for(stop_task, timeout=10)

        self.assertEqual(calls1, 1)
        self.assertTrue(stop_res.success, stop_res.content)
        self.assertTrue(stop_res.content['process_tree_terminated'])
        self.assertEqual(mgr1.active_count(), 0)

        # Case 2: Active bg_stop colliding with aclose(); even if first stop is unconfirmed and
        # retains the WindowsJob handle, aclose() waits for it and force-closes the handle before returning.
        mgr2 = BackgroundJobManager(max_concurrent=2)
        self.addAsyncCleanup(mgr2.aclose)
        started2 = await mgr2.start({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, ctx)
        self.assertTrue(started2.success, started2.content)
        jid2 = started2.content['job_id']
        job2 = mgr2._jobs[jid2]
        saved_win_job = job2.windows_job

        entered2 = asyncio.Event()
        resume2 = asyncio.Event()

        async def first_unconfirmed_then_real(proc, job=None, *args, **kwargs):
            if not entered2.is_set():
                entered2.set()
                await resume2.wait()
                # Simulate unconfirmed first stop that leaves handle open for retry when allowed.
                if not kwargs.get('close_job_on_unconfirmed', True):
                    return False
            return await orig_terminate(proc, job, *args, **kwargs)

        with patch('nova.tools.background.terminate_process_tree', side_effect=first_unconfirmed_then_real):
            stop2 = asyncio.create_task(mgr2.stop({'job_id': jid2}, ctx))
            await asyncio.wait_for(entered2.wait(), timeout=5)
            close_task = asyncio.create_task(mgr2.aclose())
            await asyncio.sleep(0.15)
            # aclose() must wait on the in-flight cleanup rather than returning prematurely.
            self.assertFalse(close_task.done())
            resume2.set()
            await asyncio.wait_for(asyncio.gather(stop2, close_task), timeout=10)

        self.assertTrue(mgr2._closed)
        self.assertEqual(mgr2._jobs, {})
        self.assertFalse(_is_pid_alive(job2.pid))
        if saved_win_job is not None:
            self.assertIsNone(getattr(saved_win_job, 'handle', None))

    async def test_posix_bg_stop_terminates_immediately_and_reaps_child_tree(self):
        if os.name == 'nt':
            self.skipTest('POSIX process-group regression requires POSIX')

        plugin = background_jobs_plugin(max_concurrent=1)
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        # 1. Stopping a long-running job must NOT stall for watcher timeout (~3s).
        late_marker = self.root / 'posix_long_marker.txt'
        long_script = (
            'import time\n'
            'from pathlib import Path\n'
            'print("READY", flush=True)\n'
            'time.sleep(1.5)\n'
            f'Path({str(late_marker)!r}).write_text("late", encoding="utf-8")\n'
            'time.sleep(10)\n'
        )
        s1 = await tools['bg_start'].execute({'script': long_script, 'max_runtime': 30, 'wait_ready': 1.0}, ctx)
        self.assertTrue(s1.success, s1.content)
        t0 = time.monotonic()
        r1 = await tools['bg_stop'].execute({'job_id': s1.content['job_id']}, ctx)
        elapsed = time.monotonic() - t0
        self.assertTrue(r1.success, r1.content)
        self.assertEqual(r1.effect, 'confirmed')
        self.assertTrue(r1.content['process_tree_terminated'])
        self.assertLess(elapsed, 2.0)
        await asyncio.sleep(1.8)
        self.assertFalse(late_marker.exists())
        self.assertEqual(plugin.manager.active_count(), 0)

        # 2. Parent exits early leaving a child in the process group; bg_stop must still kill child tree
        # and free the concurrency slot.
        child_marker = self.root / 'posix_child_marker.txt'
        child_code = f'import time; from pathlib import Path; time.sleep(0.8); Path({str(child_marker)!r}).write_text("child", encoding="utf-8")'
        tree_script = (
            'import subprocess, sys, time\n'
            f'subprocess.Popen([sys.executable, "-B", "-c", {child_code!r}], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n'
            'print("READY", flush=True)\n'
            'time.sleep(0.15)\n'
        )
        s2 = await tools['bg_start'].execute({'script': tree_script, 'max_runtime': 30, 'wait_ready': 0.1}, ctx)
        self.assertTrue(s2.success, s2.content)
        r2 = await tools['bg_stop'].execute({'job_id': s2.content['job_id']}, ctx)
        self.assertTrue(r2.success, r2.content)
        self.assertTrue(r2.content['process_tree_terminated'])
        self.assertEqual(plugin.manager.active_count(), 0)
        await asyncio.sleep(1.1)
        self.assertFalse(child_marker.exists())

        # 3. Concurrency slot is genuinely released after confirmed POSIX stop.
        s3 = await tools['bg_start'].execute({'script': 'print("ok", flush=True)', 'wait_ready': 1.0}, ctx)
        self.assertTrue(s3.success, s3.content)

    async def test_bg_exit_visible_at_runtime_deadline_is_not_a_timeout(self):
        from nova.tools.background import BackgroundJobManager

        mgr = BackgroundJobManager(max_concurrent=1)
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)
        wait_for = asyncio.wait_for
        max_runtime = 17.0

        async def deadline_after_exit(aw, timeout):
            result = await wait_for(aw, timeout=timeout)
            if timeout == max_runtime:
                # Deliver the deadline with the real exit code already visible, without a timing race.
                observed.append(result)
                raise asyncio.TimeoutError
            return result

        for code in (0, 7):
            with self.subTest(exit_code=code):
                observed = []
                with patch('nova.tools.background.asyncio.wait_for', new=deadline_after_exit):
                    started = await mgr.start(
                        {'script': f'raise SystemExit({code})', 'max_runtime': max_runtime, 'wait_ready': 3}, ctx,
                    )
                self.assertEqual(observed, [code])
                self.assertEqual(started.content['state'], 'exited')
                self.assertEqual(started.content['exit_code'], code)
                self.assertEqual(started.success, code == 0)
                self.assertTrue(started.content['process_tree_terminated'])
                self.assertEqual(mgr.active_count(), 0)

    async def test_bg_root_natural_exit_reaps_descendants_with_and_without_inherited_pipes(self):
        """Cross-platform regression: root exit must trigger cleanup even when descendants keep pipes open."""
        from nova.tools.background import BackgroundJobManager

        mgr = BackgroundJobManager(max_concurrent=1)
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        cases = [
            ('zero_inherited_pipes', 0, True, True),
            ('nonzero_inherited_pipes', 7, True, False),
            ('nonzero_detached_pipes', 7, False, False),
        ]
        for label, exit_code, inherit_pipes, expected_success in cases:
            with self.subTest(case=label):
                child_started = self.root / f'{label}_child_started.txt'
                late_marker = self.root / f'{label}_late_marker.txt'
                child_code = (
                    'import time\n'
                    'from pathlib import Path\n'
                    f'Path({str(child_started)!r}).write_text("up", encoding="utf-8")\n'
                    'time.sleep(0.9)\n'
                    f'Path({str(late_marker)!r}).write_text("late", encoding="utf-8")\n'
                    'time.sleep(0.2)\n'
                )
                popen_kwargs = '' if inherit_pipes else ', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL'
                parent_script = (
                    'import subprocess, sys, time\n'
                    'from pathlib import Path\n'
                    f'subprocess.Popen([sys.executable, "-B", "-c", {child_code!r}]{popen_kwargs})\n'
                    'deadline = time.monotonic() + 5.0\n'
                    f'started_flag = Path({str(child_started)!r})\n'
                    'while not started_flag.exists() and time.monotonic() < deadline:\n'
                    '    time.sleep(0.02)\n'
                    f'sys.exit({exit_code})\n'
                )
                started = await mgr.start(
                    {'script': parent_script, 'max_runtime': 30, 'wait_ready': 2.0},
                    ctx,
                )
                self.assertTrue(child_started.exists(), f'{label}: child should have started before parent exited')
                self.assertEqual(started.success, expected_success, started.content)
                self.assertEqual(started.content['state'], 'exited', started.content)
                self.assertEqual(started.content['exit_code'], exit_code, started.content)
                self.assertTrue(started.content['process_tree_terminated'], started.content)
                self.assertEqual(mgr.active_count(), 0)

                await asyncio.sleep(1.1)
                self.assertFalse(
                    late_marker.exists(),
                    f'{label}: descendant survived root exit and wrote late marker',
                )

    async def test_bg_root_natural_exit_racing_with_bg_stop_shares_single_cleanup(self):
        from nova.tools.background import BackgroundJobManager, terminate_process_tree as orig_terminate

        mgr = BackgroundJobManager(max_concurrent=1)
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        child_started = self.root / 'race_child_started.txt'
        late_marker = self.root / 'race_late_marker.txt'
        child_code = (
            'import time\n'
            'from pathlib import Path\n'
            f'Path({str(child_started)!r}).write_text("up", encoding="utf-8")\n'
            'time.sleep(0.9)\n'
            f'Path({str(late_marker)!r}).write_text("late", encoding="utf-8")\n'
            'time.sleep(0.2)\n'
        )
        parent_script = (
            'import subprocess, sys, time\n'
            'from pathlib import Path\n'
            f'subprocess.Popen([sys.executable, "-B", "-c", {child_code!r}])\n'
            'deadline = time.monotonic() + 5.0\n'
            f'started_flag = Path({str(child_started)!r})\n'
            'while not started_flag.exists() and time.monotonic() < deadline:\n'
            '    time.sleep(0.02)\n'
            'time.sleep(0.15)\n'
            'sys.exit(0)\n'
        )

        entered = asyncio.Event()
        resume = asyncio.Event()
        calls = 0

        async def paused_terminate(proc, job=None, *args, **kwargs):
            nonlocal calls
            calls += 1
            entered.set()
            await resume.wait()
            return await orig_terminate(proc, job, *args, **kwargs)

        with patch('nova.tools.background.terminate_process_tree', side_effect=paused_terminate):
            started = await mgr.start(
                {'script': parent_script, 'max_runtime': 30, 'wait_ready': 0.05},
                ctx,
            )
            self.assertTrue(started.success, started.content)
            jid = started.content['job_id']
            # Wait for root natural exit to enter watcher cleanup while child still holds inherited pipes.
            await asyncio.wait_for(entered.wait(), timeout=5)
            stop_task = asyncio.create_task(mgr.stop({'job_id': jid}, ctx))
            await asyncio.sleep(0.1)
            self.assertFalse(stop_task.done())
            self.assertEqual(calls, 1)
            resume.set()
            stop_res = await asyncio.wait_for(stop_task, timeout=10)

        self.assertEqual(calls, 1)
        self.assertTrue(child_started.exists())
        self.assertTrue(stop_res.success, stop_res.content)
        self.assertTrue(stop_res.content['process_tree_terminated'])
        self.assertEqual(stop_res.content['exit_code'], 0)
        self.assertEqual(mgr.active_count(), 0)
        st = await mgr.status({'job_id': jid}, ctx)
        self.assertEqual(st.content['state'], stop_res.content['state'])
        self.assertTrue(st.content['process_tree_terminated'])
        await asyncio.sleep(1.1)
        self.assertFalse(late_marker.exists())

    async def test_bg_stop_batch_mixed_confirmed_unconfirmed_and_controller_needs_review(self):
        if os.name != 'nt':
            self.skipTest('WindowsJob fault injection test requires Windows')

        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        j1 = await tools['bg_start'].execute({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, ctx)
        j2 = await tools['bg_start'].execute({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, ctx)
        self.assertTrue(j1.success and j2.success)
        id1, id2 = j1.content['job_id'], j2.content['job_id']

        # Inject active_processes failure only for job 2's WindowsJob; job 1 confirms cleanly.
        orig_active = WindowsJob.active_processes
        target_job = plugin.manager._jobs[id2].windows_job

        def selective_active(win_self):
            if win_self is target_job:
                return None
            return orig_active(win_self)

        model = FakeModel([
            ModelReply(calls=(ToolCall('st_all', 'bg_stop', {'all': True}),)),
            ModelReply(text='should not continue past unconfirmed batch stop'),
        ])
        ctrl = Controller(
            self.store, self.session, model, Registry(),
            approval_mode='trusted',
            plugins=(plugin, ToolActivationPlugin(self.store, self.session)),
        )
        ctrl._ensure_tool_active('bg_stop', None)
        ctrl.send('stop all jobs')
        with patch.object(WindowsJob, 'active_processes', selective_active):
            await asyncio.wait_for(ctrl.drain(), timeout=15)

        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'needs_review')
        calls = self.store.calls(ctrl.last_run)
        self.assertEqual(calls[0]['state'], 'failed')
        self.assertEqual(calls[0]['effect'], 'unknown')
        res = json.loads(calls[0]['result_json'])
        self.assertFalse(res['all_confirmed'])
        self.assertEqual(res['unconfirmed_count'], 1)
        by_id = {item['job_id']: item for item in res['stopped']}
        self.assertTrue(by_id[id1]['process_tree_terminated'])
        self.assertFalse(by_id[id2]['process_tree_terminated'])
        self.assertTrue(by_id[id2].get('cleanup_unconfirmed'))
        self.assertEqual(len(model.requests), 1)

    async def test_bg_timeout_preserves_unconfirmed_cleanup_evidence_in_status(self):
        if os.name != 'nt':
            self.skipTest('WindowsJob fault injection test requires Windows')

        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        with patch.object(WindowsJob, 'active_processes', return_value=None):
            started = await tools['bg_start'].execute(
                {'script': 'import time; time.sleep(30)', 'max_runtime': 1.0, 'wait_ready': 0.1},
                ctx,
            )
            self.assertTrue(started.success, started.content)
            jid = started.content['job_id']
            done = await tools['bg_status'].execute(
                {'job_id': jid, 'wait_seconds': 5.0, 'wait_for_output': False},
                ctx,
            )

        self.assertEqual(done.content['state'], 'timed_out')
        self.assertFalse(done.content['process_tree_terminated'])
        self.assertTrue(done.content.get('cleanup_unconfirmed'))

        # Subsequent listing still exposes unconfirmed timeout evidence.
        listed = await tools['bg_status'].execute({}, ctx)
        entry = next(j for j in listed.content['jobs'] if j['job_id'] == jid)
        self.assertEqual(entry['state'], 'timed_out')
        self.assertFalse(entry['process_tree_terminated'])
        self.assertTrue(entry.get('cleanup_unconfirmed'))


class Batch2BackgroundLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.root))

    async def test_controller_stop_during_bg_start_wait_ready_reclaims_undelivered_job_without_killing_delivered(self):
        from nova.execution import ExecutionHost

        late_marker = self.root / 'late_after_stop.txt'
        delivered_script = 'import time; print("SVC_UP", flush=True); time.sleep(60)'
        undelivered_script = (
            'import time\n'
            'from pathlib import Path\n'
            'time.sleep(0.9)\n'
            f'Path({str(late_marker)!r}).write_text("should_not_write", encoding="utf-8")\n'
            'time.sleep(30)\n'
        )
        plugin = BackgroundJobsPlugin()
        self.addAsyncCleanup(plugin.manager.aclose)

        # Run 1: deliver a legitimate background service.
        model1 = FakeModel([
            ModelReply(calls=(ToolCall('a1', 'activate_tools', {'groups': ['background']}),)),
            ModelReply(calls=(ToolCall('s1', 'bg_start', {'script': delivered_script, 'wait_ready': 0.5}),)),
            ModelReply(text='service delivered'),
        ])
        ctrl = Controller(
            self.store, self.session, model1, Registry(),
            approval_mode='trusted',
            plugins=(plugin, ToolActivationPlugin(self.store, self.session)),
        )
        host = ExecutionHost()
        self.addAsyncCleanup(host.aclose)
        host.register(ctrl)
        ctrl.send('start service 1')
        await asyncio.wait_for(host.start(self.session), timeout=15)
        self.assertEqual(plugin.manager.running_count(), 1)
        delivered_job_id = next(iter(plugin.manager._jobs))

        # Run 2: start a second bg_start with wait_ready=4.0 and click stop while it is waiting.
        ctrl.model = FakeModel([
            ModelReply(calls=(ToolCall('s2', 'bg_start', {'script': undelivered_script, 'wait_ready': 4.0}),)),
            ModelReply(text='never reached'),
        ])
        ctrl.send('start service 2 then stop')
        task = host.start(self.session)
        deadline = time.monotonic() + 5.0
        while len(plugin.manager._jobs) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertEqual(len(plugin.manager._jobs), 2)
        ctrl.stop()
        await asyncio.wait_for(task, timeout=15)

        run2 = self.store.run(ctrl.last_run)
        self.assertEqual(run2['status'], 'needs_review')
        calls2 = self.store.calls(ctrl.last_run)
        self.assertEqual(calls2[0]['state'], 'unknown')
        self.assertEqual(calls2[0]['effect'], 'unknown')

        # Undelivered job 2 must be reclaimed immediately; delivered job 1 must survive.
        self.assertEqual(list(plugin.manager._jobs.keys()), [delivered_job_id])
        self.assertEqual(plugin.manager.running_count(), 1)
        self.assertEqual(plugin.manager._jobs[delivered_job_id].state, 'running')

        # Wait past the 0.9s delay: the cancelled undelivered script must never create the marker file.
        await asyncio.sleep(1.3)
        self.assertFalse(late_marker.exists(), 'reclaimed undelivered job must not execute after stop')
        self.assertEqual(plugin.manager.running_count(), 1)

    async def test_unconfirmed_undelivered_rollback_keeps_job_trackable_in_bg_status(self):
        if os.name != 'nt':
            self.skipTest('WindowsJob fault injection test requires Windows')

        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        cancel = asyncio.Event()
        ctx = ToolContext(self.root, cancel, runtime_dir=self.root)

        async def _trigger_cancel():
            deadline = time.monotonic() + 5.0
            while not plugin.manager._jobs and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            cancel.set()

        trigger = asyncio.create_task(_trigger_cancel())
        try:
            with patch.object(WindowsJob, 'terminate', return_value=False):
                res = await tools['bg_start'].execute(
                    {'script': 'import time; time.sleep(30)', 'wait_ready': 4.0},
                    ctx,
                )
        finally:
            await trigger

        self.assertFalse(res.success)
        self.assertEqual(res.effect, 'unknown')
        self.assertFalse(res.content['process_tree_terminated'])
        tracked_id = res.content.get('job_id')
        self.assertTrue(tracked_id)
        listed = await tools['bg_status'].execute({}, ctx)
        self.assertEqual([j['job_id'] for j in listed.content['jobs']], [tracked_id])
        self.assertTrue(listed.content['jobs'][0].get('cleanup_unconfirmed'))

    async def test_background_log_write_failure_keeps_draining_large_output_and_reports_incomplete(self):
        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

        # Control vs faulted 1.2 MB stdout under tight max_runtime=4s: both must exit 0 without pipe-backpressure timeout.
        big_script = 'import sys; sys.stdout.write("A" * 1_200_000); sys.stdout.flush()'
        normal = await tools['bg_start'].execute(
            {'script': big_script, 'max_runtime': 5.0, 'wait_ready': 4.0}, ctx,
        )
        self.assertTrue(normal.success, normal.content)
        self.assertEqual(normal.content['state'], 'exited')
        self.assertEqual(normal.content['exit_code'], 0)

        real_open = open

        def failing_log_open(file, mode='r', *args, **kwargs):
            if str(file).endswith('stdout.log') and 'a' in mode:
                raise OSError('disk full injected')
            return real_open(file, mode, *args, **kwargs)

        with patch('builtins.open', side_effect=failing_log_open):
            faulted = await tools['bg_start'].execute(
                {'script': big_script, 'max_runtime': 5.0, 'wait_ready': 4.0}, ctx,
            )

        self.assertTrue(faulted.success, faulted.content)
        self.assertEqual(faulted.content['state'], 'exited')
        self.assertEqual(faulted.content['exit_code'], 0)
        self.assertTrue(faulted.content.get('log_incomplete'))
        self.assertTrue(faulted.content.get('stdout_truncated'))
        self.assertIn('disk full injected', faulted.content.get('stdout_log_error', ''))
        self.assertFalse(faulted.content['stdout_eof'])

        status = await tools['bg_status'].execute({'job_id': faulted.content['job_id']}, ctx)
        self.assertTrue(status.content.get('log_incomplete'))
        self.assertTrue(status.content.get('stdout_truncated'))
        self.assertIn('disk full injected', status.content.get('stdout_log_error', ''))
        self.assertFalse(status.content['stdout_eof'])

    async def test_concurrent_bg_start_strictly_enforces_max_concurrent_and_aclose_interleaving(self):
        from nova.tools.background import BackgroundJobManager

        mgr = BackgroundJobManager(max_concurrent=3)
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)
        script = 'import time; time.sleep(30)'
        results = await asyncio.gather(*(
            mgr.start({'script': script, 'wait_ready': 0.2}, ctx)
            for _ in range(7)
        ))
        succeeded = [r for r in results if r.success]
        rejected = [r for r in results if not r.success and r.content.get('code') == 'max_background_jobs_reached']
        self.assertEqual(len(succeeded), 3)
        self.assertEqual(len(rejected), 4)
        self.assertEqual(mgr.running_count(), 3)
        self.assertEqual(mgr._reserved, 0)

        # Interleave aclose() while a start() is suspended inside create_subprocess_exec: must not add orphan job.
        mgr2 = BackgroundJobManager(max_concurrent=2)
        orig_exec = asyncio.create_subprocess_exec
        spawn_entered = asyncio.Event()
        release_spawn = asyncio.Event()

        async def slow_exec(*args, **kwargs):
            spawn_entered.set()
            await release_spawn.wait()
            return await orig_exec(*args, **kwargs)

        with patch('nova.tools.background.asyncio.create_subprocess_exec', side_effect=slow_exec):
            start_task = asyncio.create_task(mgr2.start({'script': 'import time; time.sleep(30)', 'wait_ready': 0.1}, ctx))
            await asyncio.wait_for(spawn_entered.wait(), timeout=5)
            await mgr2.aclose()
            release_spawn.set()
            res = await asyncio.wait_for(start_task, timeout=10)

        self.assertFalse(res.success)
        self.assertEqual(res.content['code'], 'manager_closed')
        self.assertEqual(res.effect, 'none')
        self.assertEqual(mgr2._jobs, {})
        self.assertEqual(mgr2._reserved, 0)

    async def test_aclose_during_release_handoff_reclaims_released_job_before_returning(self):
        from nova.tools.background import BackgroundJobManager
        from nova.tools.process_runtime import release_gated_process as orig_release

        mgr = BackgroundJobManager(max_concurrent=2)
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)
        late_marker = self.root / 'late_after_aclose.txt'
        script = (
            'import time\n'
            'from pathlib import Path\n'
            'time.sleep(0.45)\n'
            f'Path({str(late_marker)!r}).write_text("ran_after_close", encoding="utf-8")\n'
            'time.sleep(30)\n'
        )
        released_evt = asyncio.Event()
        resume_evt = asyncio.Event()
        captured_proc = []

        async def paused_release(proc):
            captured_proc.append(proc)
            await orig_release(proc)
            released_evt.set()
            await resume_evt.wait()

        with patch('nova.tools.background.release_gated_process', side_effect=paused_release):
            start_task = asyncio.create_task(mgr.start({'script': script, 'wait_ready': 2.0}, ctx))
            await asyncio.wait_for(released_evt.wait(), timeout=5)

            # Job must already be manager-owned during release; aclose() must stop it BEFORE returning.
            self.assertEqual(len(mgr._jobs), 1)
            await asyncio.wait_for(mgr.aclose(), timeout=10)

            self.assertTrue(mgr._closed)
            self.assertEqual(mgr._jobs, {})
            self.assertIsNotNone(captured_proc[0].returncode)
            self.assertFalse(_is_pid_alive(captured_proc[0].pid))

            # Wait past the script's delay while start() is still paused: no late side effect may occur!
            await asyncio.sleep(0.75)
            self.assertFalse(late_marker.exists(), 'released script must not run after aclose() returned')

            resume_evt.set()
            res = await asyncio.wait_for(start_task, timeout=10)

        self.assertFalse(res.success)
        self.assertEqual(res.content['code'], 'manager_closed')
        self.assertEqual(res.effect, 'unknown')
        self.assertEqual(mgr._jobs, {})
        self.assertEqual(mgr._reserved, 0)

    async def test_bg_start_and_bg_status_respect_ctx_output_limit_and_output_boundary_preserves_metadata(self):
        from nova.core.output_boundary import bound_result, encoded, ENVELOPE_CHARS

        plugin = background_jobs_plugin()
        self.addAsyncCleanup(plugin.manager.aclose)
        tools = {t.name: t for t in plugin.describe().tools}
        ctx_small = ToolContext(self.root, asyncio.Event(), runtime_dir=self.root, output_limit=1000)

        noisy_script = (
            'import sys; '
            'sys.stdout.write("O" * 5000); sys.stdout.flush(); '
            'sys.stderr.write("E" * 5000); sys.stderr.flush()'
        )
        started = await tools['bg_start'].execute({'script': noisy_script, 'wait_ready': 3.0}, ctx_small)
        self.assertTrue(started.success, started.content)
        self.assertIsNotNone(started.output_chars)
        self.assertLessEqual(started.output_chars, 1000)
        self.assertLessEqual(len(started.content['stdout']) + len(started.content['stderr']), 1000)
        self.assertIn('job_id', started.content)

        status = await tools['bg_status'].execute(
            {'job_id': started.content['job_id'], 'max_chars': 16000}, ctx_small,
        )
        self.assertLessEqual(status.output_chars, 1000)
        self.assertLessEqual(len(status.content['stdout']) + len(status.content['stderr']), 1000)

        # Even if JSON escaping forces bound_result truncation, job_id/state/offsets/reason/process_tree_terminated survive.
        from nova.core.types import ToolResult
        escaped_bg = ToolResult({
            'job_id': 'bg-deadbeef',
            'state': 'running',
            'stdout_offset': 123,
            'stderr_offset': 45,
            'stdout': '\n"' * 800,
            'stderr': '',
        }, success=True, effect='confirmed', output_chars=1600)
        bounded_bg = bound_result(escaped_bg, 500, self.store, self.session, 'call-bg')
        self.assertTrue(bounded_bg.content['truncated'])
        self.assertEqual(bounded_bg.content['job_id'], 'bg-deadbeef')
        self.assertEqual(bounded_bg.content['state'], 'running')
        self.assertEqual(bounded_bg.content['stdout_offset'], 123)
        self.assertEqual(bounded_bg.content['stderr_offset'], 45)
        self.assertLessEqual(len(encoded(bounded_bg.content)), 500 + ENVELOPE_CHARS)

        escaped_timeout = ToolResult({
            'reason': 'timeout',
            'timed_out': True,
            'process_tree_terminated': True,
            'stdout': '\n"' * 800,
        }, success=False, effect='unknown', output_chars=1600)
        bounded_to = bound_result(escaped_timeout, 500, self.store, self.session, 'call-to')
        self.assertEqual(bounded_to.content['reason'], 'timeout')
        self.assertIs(bounded_to.content['process_tree_terminated'], True)

    async def test_desktop_session_owned_background_manager_survives_rebuilds_and_cleans_on_disable_delete_close(self):
        from types import SimpleNamespace
        from nova.desktop import DesktopBridge

        ws_a = self.root / 'ws_a'
        ws_b = self.root / 'ws_b'
        blocked_dir = ws_a / 'secret_sub'
        ws_a.mkdir()
        ws_b.mkdir()
        blocked_dir.mkdir()
        sid_a = self.store.create_session(str(ws_a))
        sid_b = self.store.create_session(str(ws_b))

        args = SimpleNamespace(
            home=self.root / 'home',
            config_dir=self.root / 'config',
            data_dir=self.root / 'data',
            workspace=ws_a,
            deny_path=[],
            max_tokens=1024,
            enable_code_run=True,
            enable_file_writes=True,
            approval_mode='trusted',
            no_context_notes=True,
        )
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        # Start one background job in Session A and one in Session B via bridge._make_controller.
        model_a = FakeModel([
            ModelReply(calls=(ToolCall('a1', 'activate_tools', {'groups': ['background']}),)),
            ModelReply(calls=(ToolCall('s1', 'bg_start', {
                'script': 'import time; print("A_ALIVE", flush=True); time.sleep(60)',
                'wait_ready': 0.5,
            }),)),
            ModelReply(text='A started'),
        ])
        ctrl_a1 = bridge._make_controller(self.store, sid_a, model_a, args)
        bridge.host.register(ctrl_a1)
        ctrl_a1.send('start A')
        await asyncio.wait_for(bridge.host.start(sid_a), timeout=15)
        self.assertEqual(bridge.running_background_jobs(sid_a), 1)
        job_a_id = next(iter(bridge.background_manager(sid_a)._jobs))
        job_a_pid = bridge.background_manager(sid_a)._jobs[job_a_id].pid

        model_b = FakeModel([
            ModelReply(calls=(ToolCall('b1', 'activate_tools', {'groups': ['background']}),)),
            ModelReply(calls=(ToolCall('s2', 'bg_start', {
                'script': 'import time; print("B_ALIVE", flush=True); time.sleep(60)',
                'wait_ready': 0.5,
            }),)),
            ModelReply(text='B started'),
        ])
        ctrl_b1 = bridge._make_controller(self.store, sid_b, model_b, args)
        bridge.host.register(ctrl_b1)
        ctrl_b1.send('start B')
        await asyncio.wait_for(bridge.host.start(sid_b), timeout=15)
        self.assertEqual(bridge.running_background_jobs(sid_b), 1)
        job_b_id = next(iter(bridge.background_manager(sid_b)._jobs))
        job_b_pid = bridge.background_manager(sid_b)._jobs[job_b_id].pid

        # 1) Global config invalidation discards idle controllers, yet BOTH background jobs survive!
        await bridge.invalidate_idle_controllers()
        self.assertEqual(bridge.controllers, {})
        self.assertTrue(_is_pid_alive(job_a_pid))
        self.assertTrue(_is_pid_alive(job_b_pid))
        self.assertEqual(bridge.running_background_jobs(sid_a), 1)
        self.assertEqual(bridge.running_background_jobs(sid_b), 1)

        # 2) Rebuilt controller for Session A with TIGHTENED deny_path sees existing job_a_id AND enforces NEW deny_path!
        args_tight = SimpleNamespace(**vars(args))
        args_tight.deny_path = [str(blocked_dir)]
        model_a2 = FakeModel([
            ModelReply(calls=(ToolCall('st1', 'bg_status', {'job_id': job_a_id}),)),
            ModelReply(calls=(ToolCall('deny1', 'bg_start', {'script': 'print(1)', 'cwd': 'secret_sub'}),)),
            ModelReply(text='checked and denied'),
        ])
        ctrl_a2 = bridge._make_controller(self.store, sid_a, model_a2, args_tight)
        bridge.host.register(ctrl_a2)
        ctrl_a2.send('check existing job and try denied cwd')
        await asyncio.wait_for(bridge.host.start(sid_a), timeout=15)
        calls_a2 = self.store.calls(ctrl_a2.last_run)
        st_res = json.loads(calls_a2[0]['result_json'])
        self.assertEqual(st_res['job_id'], job_a_id)
        self.assertEqual(st_res['state'], 'running')
        self.assertIn('A_ALIVE', st_res['stdout'])
        deny_res = json.loads(calls_a2[1]['result_json'])
        self.assertEqual(calls_a2[1]['state'], 'failed')
        self.assertEqual(calls_a2[1]['effect'], 'none')
        self.assertEqual(deny_res.get('code'), 'denied_path')

        # 3) Deleting Session A cleans up Session A's job without affecting Session B!
        await bridge.handle({'op': 'sessions.delete', 'args': {'session': sid_a}})
        self.assertFalse(_is_pid_alive(job_a_pid))
        self.assertEqual(bridge.running_background_jobs(sid_a), 0)
        self.assertTrue(_is_pid_alive(job_b_pid))
        self.assertEqual(bridge.running_background_jobs(sid_b), 1)

        # 4) Disabling enable_code_run immediately stops Session B's job AND re-enabling gets a fresh open manager!
        await bridge.handle({'op': 'runtime.update_options', 'args': {'options': {'enable_code_run': False}}})
        self.assertFalse(_is_pid_alive(job_b_pid))
        self.assertEqual(bridge.running_background_jobs(), 0)
        self.assertEqual(bridge._background_managers, {})

        await bridge.handle({'op': 'runtime.update_options', 'args': {'options': {'enable_code_run': True}}})
        fresh_mgr = bridge.background_manager(sid_b)
        self.assertFalse(fresh_mgr._closed)
        fresh_ctx = ToolContext(ws_b, asyncio.Event(), runtime_dir=ws_b)
        restarted = await fresh_mgr.start({'script': 'import time; time.sleep(30)', 'wait_ready': 0.2}, fresh_ctx)
        self.assertTrue(restarted.success, restarted.content)
        restarted_pid = restarted.content['pid']
        self.assertTrue(_is_pid_alive(restarted_pid))

        # 5) bridge.close() reclaims remaining background jobs after host.aclose().
        await bridge.close()
        self.assertFalse(_is_pid_alive(restarted_pid))
        self.assertEqual(bridge._background_managers, {})

    async def test_disabled_or_hook_denied_deferred_tool_does_not_activate_group(self):
        from nova.core.hook_policies import ToolAccessPolicy

        plugin_deny = BackgroundJobsPlugin()
        self.addAsyncCleanup(plugin_deny.manager.aclose)
        model_deny = FakeModel([
            ModelReply(calls=(ToolCall('c1', 'bg_start', {'script': 'print(1)'}),)),
            ModelReply(text='done'),
        ])
        ctrl_deny = Controller(
            self.store, self.session, model_deny, Registry(),
            approval_mode='deny',
            plugins=(plugin_deny, ToolActivationPlugin(self.store, self.session)),
        )
        ctrl_deny.send('try bg_start under deny mode')
        await asyncio.wait_for(ctrl_deny.drain(), timeout=10)
        self.assertTrue(ctrl_deny.tools.is_deferred('bg_start'))
        self.assertNotIn('bg_start', {t['name'] for t in model_deny.requests[1].tools})

        ws2 = self.root / 'ws_hook_deny'
        ws2.mkdir()
        sid2 = self.store.create_session(str(ws2))
        plugin_hook = BackgroundJobsPlugin()
        self.addAsyncCleanup(plugin_hook.manager.aclose)
        model_hook = FakeModel([
            ModelReply(calls=(ToolCall('c2', 'bg_start', {'script': 'print(1)'}),)),
            ModelReply(text='done'),
        ])
        ctrl_hook = Controller(
            self.store, sid2, model_hook, Registry(),
            approval_mode='trusted',
            plugins=(
                ToolAccessPolicy(('bg_start',)),
                plugin_hook,
                ToolActivationPlugin(self.store, sid2),
            ),
        )
        ctrl_hook.send('try hook-denied bg_start')
        await asyncio.wait_for(ctrl_hook.drain(), timeout=10)
        calls_hook = self.store.calls(ctrl_hook.last_run)
        self.assertEqual(json.loads(calls_hook[0]['result_json'])['reason'], 'hook_denied')
        self.assertTrue(ctrl_hook.tools.is_deferred('bg_start'))
        self.assertNotIn('bg_start', {t['name'] for t in model_hook.requests[1].tools})


if __name__ == '__main__':
    unittest.main()
