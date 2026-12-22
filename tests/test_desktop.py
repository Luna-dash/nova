"""Desktop adapter regressions using the existing controller, not a second runtime."""
import asyncio
import json
import io
from unittest.mock import patch, AsyncMock
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.workspace import workspace_tools
from nova.tools.files import file_tools
from nova.tools.registry import Registry


class _PipeStdin:
    """Thread-safe line queue simulating persistent stdio for nova-bridge-2 serve() tests."""

    def __init__(self, initial_lines=()):
        import queue

        self._q: queue.Queue[str] = queue.Queue()
        for line in initial_lines:
            self._q.put(line)

    def push(self, frame_or_line):
        if isinstance(frame_or_line, dict):
            self._q.put(json.dumps(frame_or_line) + '\n')
        else:
            self._q.put(frame_or_line if frame_or_line.endswith('\n') else frame_or_line + '\n')

    def close(self):
        self._q.put('')

    def readline(self):
        return self._q.get()


class StartupTests(unittest.TestCase):
    def test_locked_home_sends_only_the_fixed_startup_error_before_eof(self):
        import os
        import subprocess
        import sys
        from nova.store.lock import HomeLock

        source = Path(__file__).resolve().parents[1] / 'src'
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            with HomeLock(data / 'state'):
                child = subprocess.run(
                    [sys.executable, '-m', 'nova.desktop', '--data-dir', folder],
                    env={**os.environ, 'PYTHONPATH': str(source)}, cwd=data,
                    input=b'', capture_output=True, timeout=15,
                )
            self.assertNotEqual(child.returncode, 0)
            self.assertEqual(json.loads(child.stdout), {'v': 2, 'kind': 'startup_error', 'code': 'home_locked'})
            self.assertIn(b'NOVA home already locked', child.stderr)


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_and_legacy_packets_do_not_break_next_request_or_overwrite_business_id(self):
        from nova.bridge.runtime import BridgeRuntime
        from nova.desktop import serve

        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(home=Path(tmp))
            stdin = _PipeStdin([
                '{\n',
                '[]\n',
                json.dumps({'protocol': 'nova-desktop-1', 'id': 'legacy-1', 'request': {'op': 'list'}}) + '\n',
                json.dumps({'v': 2, 'kind': 'req', 'id': 'outer-1', 'op': 'sessions.approve',
                            'args': {'session': 's1', 'id': 'approval-42', 'allow': True}}) + '\n',
                json.dumps({'v': 2, 'kind': 'req', 'id': 'outer-2', 'op': 'sessions.list', 'args': {}}) + '\n',
            ])
            output = io.StringIO()
            with patch('nova.desktop.sys.stdin', stdin), \
                 patch.object(BridgeRuntime, 'call', new_callable=AsyncMock) as call:
                call.return_value = {'ok': True}
                task = asyncio.create_task(serve(args, True, output))
                try:
                    async with asyncio.timeout(2):
                        while len([line for line in output.getvalue().splitlines() if line.strip()]) < 5:
                            await asyncio.sleep(.002)
                finally:
                    stdin.push({'v': 2, 'kind': 'shutdown'})
                    await asyncio.wait_for(task, 2)
            replies = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(replies), 5)
            self.assertTrue(all(r['v'] == 2 and r['kind'] == 'res' for r in replies))
            self.assertTrue(all(r['ok'] is False for r in replies[:3]))
            self.assertEqual(replies[2]['error']['code'], 'bridge/invalid_args')
            self.assertEqual([r['id'] for r in replies[3:]], ['outer-1', 'outer-2'])
            self.assertTrue(all(r['ok'] is True for r in replies[3:]))
            self.assertEqual(call.await_args_list[0].args[1]['id'], 'approval-42')
            self.assertEqual(call.await_count, 2)

    async def test_sidebar_memories_returns_structured_entries_and_health(self):
        from nova.memory import Memory
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            mem = Memory(Path(tmp) / 'memory', index_path=Path(tmp) / 'state' / 'memory_index.db')
            mem.apply_write({
                'action': 'create', 'id': 'pref-brief', 'kind': 'preference', 'scope': 'global',
                'title': 'Concise style', 'summary': 'Keep answers concise', 'tags': ['style'],
                'basis': 'user', 'body': 'Respond briefly unless deep detail is requested.',
            }, workspace=tmp)
            bridge = DesktopBridge(store, SimpleNamespace(data_dir=Path(tmp)), demo=True)
            try:
                data = bridge.sidebar_data('memories')
                self.assertEqual(len(data['entries']), 1)
                self.assertEqual(data['entries'][0]['id'], 'pref-brief')
                self.assertEqual(data['health']['active_count'], 1)
                self.assertIn('Concise style', data['text'])
            finally:
                await bridge.close()

    async def test_event_notifier_coalesces_commits_without_polling_history(self):
        from nova.desktop import event_notifications
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            history = [store.create_session(tmp) for _ in range(20)]
            session = history[-1]
            bridge = SimpleNamespace(controllers={})
            packets = []
            delivered = asyncio.Event()
            async def write(packet):
                packets.append(packet)
                delivered.set()
            unsubscribe, watch = event_notifications(store, bridge, write)
            task = asyncio.create_task(watch())
            try:
                queries = []
                store.db.set_trace_callback(queries.append)
                await asyncio.sleep(.3)
                self.assertEqual(queries, [])
                self.assertEqual(packets, [])
                with store.transaction():
                    store.enqueue(session, 'one')
                    store.enqueue(session, 'two')
                cursor = store.latest_event_seq(session)
                queries.clear()
                await asyncio.wait_for(delivered.wait(), 1)
                self.assertEqual(packets, [dict(type='event', session=session, cursor=cursor)])
                self.assertEqual(queries, [])
                # Live-only streaming must still refresh at the same durable cursor.
                packets.clear()
                delivered.clear()
                bridge.controllers[session] = SimpleNamespace(live_revision=1)
                await asyncio.wait_for(delivered.wait(), 1)
                self.assertEqual(len(packets), 1)
                self.assertEqual(packets[0]['cursor'], cursor)
                self.assertEqual(len(queries), 1)
                self.assertIn(session, queries[0])
                queries.clear()
                bridge.controllers.clear()
                await asyncio.sleep(.3)
                self.assertEqual(queries, [])
            finally:
                unsubscribe()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                store.db.set_trace_callback(None)

    async def test_slow_child_stop_does_not_block_answers_refresh_or_receipts(self):
        from nova.bridge.runtime import BridgeRuntime
        from nova.desktop import serve

        with tempfile.TemporaryDirectory() as tmp:
            cleanup = asyncio.Event()
            entered = asyncio.Event()
            order = []
            original = BridgeRuntime.call

            async def call(rt, op, raw_args, **kwargs):
                if op == 'sessions.subagent_stop':
                    entered.set()
                    await cleanup.wait()
                    order.append('stopped')
                    return {'accepted': True}
                if op == 'sessions.subagent_answer':
                    await asyncio.wait_for(entered.wait(), 1)
                    order.append('answered')
                    return {'accepted': True}
                return await original(rt, op, raw_args, **kwargs)

            stdin = _PipeStdin()
            for idx, (op, op_args) in enumerate([
                ('sessions.subagent_stop', {'session': 'parent', 'delegation_id': 'B'}),
                ('sessions.subagent_answer', {'session': 'parent', 'delegation_id': 'A', 'dedup_key': 'k1', 'text': 'hi'}),
                ('sessions.list', {}),
                ('bridge.receipt', {'idempotency_key': 'unused'}),
            ]):
                stdin.push({'v': 2, 'kind': 'req', 'id': str(idx), 'op': op, 'args': op_args})
            output = io.StringIO()
            with patch('nova.desktop.sys.stdin', stdin), \
                 patch.object(BridgeRuntime, 'call', call):
                task = asyncio.create_task(serve(SimpleNamespace(home=Path(tmp)), True, output))
                try:
                    async with asyncio.timeout(2):
                        while not any(json.loads(line).get('id') == '3'
                                      for line in output.getvalue().splitlines() if line.strip()):
                            await asyncio.sleep(.002)
                    replies = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
                    self.assertEqual([r['id'] for r in replies], ['1', '2', '3'])
                    self.assertFalse(replies[-1]['result']['found'])
                    self.assertEqual(order, ['answered'])
                finally:
                    cleanup.set()
                    async with asyncio.timeout(2):
                        while not any(json.loads(line).get('id') == '0'
                                      for line in output.getvalue().splitlines() if line.strip()):
                            await asyncio.sleep(.002)
                    stdin.push({'v': 2, 'kind': 'shutdown'})
                    await asyncio.wait_for(task, 2)
            replies = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
            self.assertEqual(replies[-1]['id'], '0')
            self.assertEqual(order, ['answered', 'stopped'])

    async def test_duplicate_stop_is_rejected_and_shutdown_cancels_inflight_cleanly(self):
        from nova.desktop import serve

        with tempfile.TemporaryDirectory() as tmp:
            cleanup = asyncio.Event()
            entered = asyncio.Event()
            calls = []

            async def fake_action(_bridge, _session, req):
                calls.append(req['delegation_id'])
                entered.set()
                await cleanup.wait()
                return {'accepted': True}

            stdin = _PipeStdin()
            stdin.push({'v': 2, 'kind': 'req', 'id': '0', 'op': 'sessions.subagent_stop',
                        'args': {'session': 'parent', 'delegation_id': 'B'}})
            output = io.StringIO()
            with patch('nova.desktop.sys.stdin', stdin), \
                 patch('nova.desktop_delegation.action', fake_action):
                task = asyncio.create_task(serve(SimpleNamespace(home=Path(tmp)), True, output))
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    stdin.push({'v': 2, 'kind': 'req', 'id': '1', 'op': 'sessions.list', 'args': {}})
                    stdin.push({'v': 2, 'kind': 'req', 'id': '2', 'op': 'sessions.subagent_stop',
                                'args': {'session': 'parent', 'delegation_id': 'B'}})
                    async with asyncio.timeout(2):
                        while not ({json.loads(line).get('id') for line in output.getvalue().splitlines() if line.strip()}
                                   >= {'1', '2'}):
                            await asyncio.sleep(.002)
                finally:
                    stdin.push({'v': 2, 'kind': 'shutdown'})
                    await asyncio.wait_for(task, 2)
            replies = {
                r['id']: r
                for r in (json.loads(line) for line in output.getvalue().splitlines() if line.strip())
                if r.get('kind') == 'res' and r.get('id') is not None
            }
            self.assertEqual(calls, ['B'])
            self.assertTrue(replies['1']['ok'])
            self.assertFalse(replies['2']['ok'])
            self.assertEqual(replies['2']['error']['code'], 'bridge/duplicate_inflight')
            self.assertFalse(replies['0']['ok'])
            self.assertEqual(replies['0']['error']['code'], 'bridge/cancelled')

    async def test_stop_failure_keeps_correlation_and_input_loop_alive(self):
        from nova.desktop import serve

        with tempfile.TemporaryDirectory() as tmp:
            async def fake_action(_bridge, _session, _req):
                raise ValueError('not this parent')

            stdin = _PipeStdin()
            stdin.push({'v': 2, 'kind': 'req', 'id': '0', 'op': 'sessions.subagent_stop',
                        'args': {'session': 'parent', 'delegation_id': 'wrong'}})
            stdin.push({'v': 2, 'kind': 'req', 'id': '1', 'op': 'sessions.list', 'args': {}})
            output = io.StringIO()
            with patch('nova.desktop.sys.stdin', stdin), \
                 patch('nova.desktop_delegation.action', fake_action):
                task = asyncio.create_task(serve(SimpleNamespace(home=Path(tmp)), True, output))
                try:
                    async with asyncio.timeout(2):
                        while not ({json.loads(line).get('id') for line in output.getvalue().splitlines() if line.strip()}
                                   >= {'0', '1'}):
                            await asyncio.sleep(.002)
                finally:
                    stdin.push({'v': 2, 'kind': 'shutdown'})
                    await asyncio.wait_for(task, 2)
            replies = {
                r['id']: r
                for r in (json.loads(line) for line in output.getvalue().splitlines() if line.strip())
                if r.get('kind') == 'res' and r.get('id') is not None
            }
            self.assertEqual(replies['0']['v'], 2)
            self.assertFalse(replies['0']['ok'])
            self.assertIn('not this parent', replies['0']['error']['message'])
            self.assertTrue(replies['1']['ok'])
            self.assertIn('sessions', replies['1']['result'])


class DesktopFixture:
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.bridge = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.addAsyncCleanup(self.bridge.close)

    async def request(self, op, **kwargs):
        return await self.bridge.handle(dict(op=op, session=self.session, **kwargs))

    async def wait_for(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(.001)

    def install(self, replies, **kwargs):
        ctrl = Controller(self.store, self.session, FakeModel(replies),
                          Registry([*file_tools(), *workspace_tools()]), **kwargs)
        self.bridge.controllers[self.session] = ctrl
        return ctrl


class DesktopTests(DesktopFixture, unittest.IsolatedAsyncioTestCase):
    async def test_replacement_cleanup_failure_does_not_construct_new_controller(self):
        ctrl = Controller(self.store, self.session, FakeModel([]), Registry())
        ctrl.model.aclose = AsyncMock(side_effect=OSError('old close failed'))
        self.bridge.host.register(ctrl)
        ctrl.halted = True
        self.bridge.demo = False
        with patch('nova.desktop.make_model') as construct, \
             patch('nova.desktop.make_controller', return_value=ctrl):
            with self.assertRaises(ExceptionGroup):
                await self.request('send', text='new request')
            construct.assert_not_called()
        ctrl.model.aclose.assert_awaited_once()

    async def test_controller_factory_failure_closes_new_model(self):
        model = SimpleNamespace(aclose=AsyncMock())
        self.bridge.demo = False
        with patch('nova.desktop.make_model', return_value=model), \
             patch('nova.desktop.make_controller', side_effect=ValueError('invalid config')):
            with self.assertRaisesRegex(ValueError, 'invalid config'):
                await self.request('send', text='new request')
        model.aclose.assert_awaited_once()
        self.assertNotIn(self.session, self.bridge.controllers)

    async def test_receipted_replacement_cleanup_runs_after_commit(self):
        old = Controller(self.store, self.session, FakeModel([]), Registry())
        old.halted = True
        self.bridge.host.register(old)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def close():
            self.assertFalse(self.store.db.in_transaction)
            entered.set()
            await finish.wait()

        old.model.aclose = AsyncMock(side_effect=close)
        body = dict(op='send', session=self.session, text='committed', submission_id='replace-once')
        pending = asyncio.create_task(self.bridge.handle(body))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            receipt = await self.request('receipt', submission_id='replace-once')
            self.assertTrue(receipt['found'])
            self.assertEqual(await self.bridge.handle(body), receipt['result'])
            self.assertIsNot(self.bridge.controllers[self.session], old)
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 1)
        finally:
            finish.set()
            await pending
        old.model.aclose.assert_awaited_once()

    async def test_receipted_cleanup_failure_keeps_committed_controller_and_receipt(self):
        old = Controller(self.store, self.session, FakeModel([]), Registry())
        old.halted = True
        old.model.aclose = AsyncMock(side_effect=OSError('old close failed'))
        self.bridge.host.register(old)
        body = dict(op='send', session=self.session, text='accepted', submission_id='close-failed')
        with self.assertRaises(ExceptionGroup):
            await self.bridge.handle(body)
        current = self.bridge.controllers[self.session]
        self.assertIsNot(current, old)
        self.assertFalse(self.store.db.in_transaction)
        receipt = await self.request('receipt', submission_id='close-failed')
        self.assertTrue(receipt['found'])
        self.assertEqual(await self.bridge.handle(body), receipt['result'])
        self.assertIs(self.bridge.controllers[self.session], current)
        old.model.aclose.assert_awaited_once()

    async def test_receipted_rollback_restores_old_controller_and_closes_only_new(self):
        old = Controller(self.store, self.session, FakeModel([]), Registry())
        old.halted = True
        old.model.aclose = AsyncMock()
        self.bridge.host.register(old)
        self.bridge.errors[self.session] = 'previous failure'
        new = Controller(self.store, self.session, FakeModel([]), Registry())

        async def close():
            self.assertFalse(self.store.db.in_transaction)
            self.assertIs(self.bridge.controllers[self.session], old)
            await asyncio.sleep(0)

        new.model.aclose = AsyncMock(side_effect=close)
        self.store.db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON desktop_receipts
            BEGIN SELECT RAISE(ABORT, 'receipt failure'); END""")
        self.bridge.demo = False
        with patch('nova.desktop.make_model', return_value=new.model), \
             patch('nova.desktop.make_controller', return_value=new):
            with self.assertRaisesRegex(Exception, 'receipt failure'):
                await self.request('send', text='rejected', submission_id='rollback-replace')
        old.model.aclose.assert_not_awaited()
        new.model.aclose.assert_awaited_once()
        self.assertEqual(self.bridge.errors[self.session], 'previous failure')
        self.assertFalse(self.bridge.tasks)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 0)
        self.assertFalse((await self.request('receipt', submission_id='rollback-replace'))['found'])

    async def test_receipted_factory_failure_closes_model_after_rollback(self):
        async def close():
            self.assertFalse(self.store.db.in_transaction)
            await asyncio.sleep(0)

        model = SimpleNamespace(aclose=AsyncMock(side_effect=close))
        self.bridge.demo = False
        with patch('nova.desktop.make_model', return_value=model), \
             patch('nova.desktop.make_controller', side_effect=ValueError('invalid config')):
            with self.assertRaisesRegex(ValueError, 'invalid config'):
                await self.request('send', text='rejected', submission_id='factory-failed')
        model.aclose.assert_awaited_once()
        self.assertNotIn(self.session, self.bridge.controllers)
        self.assertFalse((await self.request('receipt', submission_id='factory-failed'))['found'])

    async def test_approval_mode_switch_persists_and_rejects_busy_or_invalid(self):
        await self.request('select_approval_mode', mode='trusted')
        ctrl = Controller(self.store, self.session, FakeModel([]), Registry(), approval_mode='trusted')
        ctrl.model.aclose = AsyncMock()
        self.bridge.host.register(ctrl)
        with self.assertRaises(ValueError):
            await self.request('select_approval_mode', mode='ask')
        with self.assertRaises(ValueError):
            await self.request('select_approval_mode', mode='smart')
        self.assertIs(self.bridge.controllers[self.session], ctrl)
        ctrl.send('Pending work')
        ctrl.active = self.store.claim(self.session)
        with self.assertRaisesRegex(ValueError, '请先停止'):
            await self.request('select_approval_mode', mode='auto')
        self.assertEqual(self.store.approval_mode(self.session), 'trusted')
        self.assertIs(self.bridge.controllers[self.session], ctrl)
        ctrl.model.aclose.assert_not_awaited()
        self.store.finish(ctrl.active, 'cancelled', 'test complete')
        ctrl.active = None
        result = await self.request('select_approval_mode', mode='auto')
        self.assertEqual(result['approval_mode'], 'auto')
        self.assertNotIn(self.session, self.bridge.controllers)
        ctrl.model.aclose.assert_awaited_once()

    async def test_queued_tasks_pick_up_runtime_options_between_runs(self):
        self.bridge.demo = False
        self.bridge.args = SimpleNamespace(
            workspace=self.root, home=self.root / 'home', data_dir=self.root / 'data',
            config_dir=self.root / 'config', deny_path=[], max_tokens=2048,
            enable_file_writes=True, no_context_notes=True)
        entered = [asyncio.Event() for _ in range(2)]
        release = [asyncio.Event() for _ in range(2)]
        tools = []

        async def generate(request):
            index = len(tools)
            tools.append('file_write' in str(request.tools))
            if index < 2:
                entered[index].set()
                await release[index].wait()
            return ModelReply(text='done')

        models = []

        def model_factory(*args, **kwargs):
            model = SimpleNamespace(generate=generate, aclose=AsyncMock())
            models.append(model)
            return model

        with patch('nova.desktop.make_model', side_effect=model_factory):
            await self.request('send', text='first')
            task = self.bridge.tasks[self.session]
            for index, enabled in enumerate((False, True)):
                await asyncio.wait_for(entered[index].wait(), 5)
                await self.bridge.handle(dict(op='runtime.update_options', args={
                    'options': {'enable_file_writes': enabled}}))
                await self.request('send', text=f'next {index}', mode='queue')
                self.assertIs(self.bridge.tasks[self.session], task)
                models[-1].aclose.assert_not_awaited()
                release[index].set()
            await asyncio.wait_for(task, 5)
        self.assertNotIn(self.session, self.bridge.errors)
        self.assertEqual(tools, [True, False, True])
        self.assertFalse(self.store.queued_input_ids(self.session))
        self.assertEqual(len(models), 3)
        for old in models[:-1]:
            old.aclose.assert_awaited_once()
        models[-1].aclose.assert_not_awaited()

    async def test_stop_during_queue_refresh_leaves_next_task_unclaimed(self):
        await self.request('send', text='first')
        ctrl = self.bridge.controllers[self.session]
        closing, release = asyncio.Event(), asyncio.Event()

        async def close():
            closing.set()
            await release.wait()

        entered, finish = asyncio.Event(), asyncio.Event()
        generate = ctrl.model.generate

        async def hold_first(request):
            entered.set()
            await finish.wait()
            return await generate(request)

        ctrl.model.generate = hold_first
        ctrl.model.aclose = close
        await asyncio.wait_for(entered.wait(), 3)
        await self.request('send', text='second', mode='queue')
        await self.bridge.invalidate_idle_controllers()
        finish.set()
        try:
            await asyncio.wait_for(closing.wait(), 3)
            self.assertIsNot(self.bridge.controllers[self.session], ctrl)
            await self.request('stop')
        finally:
            release.set()
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertNotIn(self.session, self.bridge.errors)
        self.assertEqual(self.store.queued_task_count(self.session), 1)
        await self.request('resume_queue')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertEqual(self.store.queued_task_count(self.session), 0)

    async def test_failed_queue_refresh_closes_new_model_without_claiming_task(self):
        await self.request('send', text='first')
        await self.request('send', text='second', mode='queue')
        await self.bridge._discard_idle_controllers()
        self.bridge.demo = False
        model = SimpleNamespace(aclose=AsyncMock())
        with patch('nova.desktop.make_model', return_value=model), \
             patch('nova.desktop.make_controller', side_effect=ValueError('bad configuration')):
            await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        model.aclose.assert_awaited_once()
        self.assertIn('bad configuration', self.bridge.errors[self.session])
        self.assertEqual(self.store.queued_task_count(self.session), 2)

    async def test_queued_task_rebuilds_controller_when_automation_signature_changes(self):
        from nova.automation.service import RunPolicy

        self.bridge.demo = False
        self.bridge.args = SimpleNamespace(
            workspace=self.root, home=self.root / 'home', data_dir=self.root / 'data',
            config_dir=self.root / 'config', deny_path=[], max_tokens=2048,
            enable_file_writes=False, no_context_notes=True, max_steps=180,
            allow_questions=True)
        auto_state = {'active': True}

        class FakeAutomation:
            def run_signature(self, session):
                return RunPolicy(3, 30, 'readonly', True) if auto_state['active'] else None

            async def close(self):
                pass

        self.bridge.automation = FakeAutomation()
        entered, release = asyncio.Event(), asyncio.Event()
        observed = []
        models = []

        async def generate(request):
            ctrl = self.bridge.controllers[self.session]
            observed.append((
                ctrl.max_steps,
                ctrl.approval_mode,
                ctrl.allow_questions,
                ctrl._automation_signature,
            ))
            if len(observed) == 1:
                entered.set()
                await release.wait()
            return ModelReply(text='done')

        def model_factory(*args, **kwargs):
            model = SimpleNamespace(generate=generate, aclose=AsyncMock())
            models.append(model)
            return model

        gen_before = self.bridge._config_generation
        with patch('nova.desktop.make_model', side_effect=model_factory):
            await self.request('send', text='auto run')
            task = self.bridge.tasks[self.session]
            await asyncio.wait_for(entered.wait(), 5)
            # Automation finishes/clears while a normal user task is queued; _config_generation stays unchanged.
            auto_state['active'] = False
            await self.request('send', text='queued user run', mode='queue')
            self.assertIs(self.bridge.tasks[self.session], task)
            release.set()
            await asyncio.wait_for(task, 5)
        self.assertEqual(self.bridge._config_generation, gen_before)
        self.assertNotIn(self.session, self.bridge.errors)
        self.assertFalse(self.store.queued_input_ids(self.session))
        self.assertEqual(observed, [
            (3, 'deny', False, RunPolicy(3, 30, 'readonly', True)),
            (180, self.store.approval_mode(self.session), True, None),
        ])
        self.assertEqual(len(models), 2)
        models[0].aclose.assert_awaited_once()
        models[1].aclose.assert_not_awaited()

    async def test_mode_switch_rebuilds_runtime_prompt_and_execution_policy(self):
        from model_fixture import data, write_config
        from nova.core.plugins import PluginSpec
        from nova.core.types import ToolResult
        from nova.core.guardrail import TRUSTED_APPROVAL_GUIDANCE
        from nova.runtime import make_controller, make_model
        from nova.tools.registry import Tool

        self.bridge.demo = False
        self.bridge.args = SimpleNamespace(
            workspace=self.root, home=self.root / 'home', deny_path=[],
            config_dir=write_config(self.root / 'config', data()),
            max_steps=8, run_timeout=10, question_timeout=10,
            max_tokens=1024, no_usage=True)
        execute = AsyncMock(return_value=ToolResult({'ok': True}))
        plugin = PluginSpec('test.effect', tools=(
            Tool('external_effect', execute, requires_approval=True, may_have_effect=True),))
        models = []

        def model_factory(args, **kwargs):
            model = make_model(args)
            replies = ([ModelReply('warm')] if not models else [
                ModelReply(calls=(ToolCall('effect', 'external_effect', {}),)), ModelReply('done')])
            model.generate = FakeModel(replies).generate
            model.aclose = AsyncMock()
            models.append(model)
            return model

        def controller_factory(*args, **kwargs):
            kwargs['plugins'] = (*kwargs.get('plugins', ()), plugin)
            return make_controller(*args, **kwargs)

        with patch('nova.desktop.make_model', side_effect=model_factory), \
             patch('nova.desktop.make_controller', side_effect=controller_factory):
            await self.request('select_approval_mode', mode='auto')
            await self.request('send', text='warm')
            await asyncio.wait_for(self.bridge.tasks[self.session], 10)
            old = self.bridge.controllers[self.session]
            for mode in ('trusted', 'auto'):
                await self.request('select_approval_mode', mode=mode)
                models[-1].aclose.assert_awaited_once()
                await self.request('send', text='perform effect')
                await asyncio.wait_for(self.bridge.tasks[self.session], 10)
                ctrl = self.bridge.controllers[self.session]
                self.assertIsNot(ctrl, old)
                self.assertEqual(ctrl.approval_mode, mode)
                self.assertEqual(ctrl.approval_policy.mode, mode)
                prompt = ctrl.request_frame().prefix.prepend([])[0]['content']['text']
                self.assertEqual(TRUSTED_APPROVAL_GUIDANCE in prompt, mode == 'trusted')
                self.assertEqual(self.store.calls(ctrl.last_run)[0]['state'], 'succeeded')
                old = ctrl
        self.assertEqual(execute.await_count, 2)

    async def test_maintenance_warning_survives_reconnect_and_later_publication(self):
        self.assertIsNone(self.bridge.controls(self.session)['maintenance_warning'])
        cursor = self.bridge.snapshot(self.session)['cursor']
        self.store.context_failure(self.session, 'job', dict(category='rate_limit', stage='model', retryable=True))
        warning = self.bridge.sync(self.session, cursor)['maintenance_warning']
        self.assertEqual(warning['diagnostic']['category'], 'rate_limit')
        self.assertFalse(warning['published_since'])
        other = Store(self.root / 'state.db')
        try:
            bridge = DesktopBridge(other, SimpleNamespace(), demo=True)
            self.assertEqual(bridge.snapshot(self.session)['maintenance_warning'], warning)
            with other.transaction():
                other._event(self.session, None, 'context_published', {})
            recovered = bridge.snapshot(self.session)['maintenance_warning']
            self.assertTrue(recovered['published_since'])
            self.assertEqual(recovered['seq'], warning['seq'])
            isolated = other.create_session(self.root)
            self.assertIsNone(bridge.controls(isolated)['maintenance_warning'])
            await bridge.close()
        finally:
            other.close()

    async def test_submission_receipt_survives_reopen_and_rejects_conflict(self):
        body = dict(op='send', session=self.session, text='once', submission_id='submit-send')
        result = await self.bridge.handle(body)
        self.assertTrue(result['accepted'])
        self.assertEqual(result, await self.bridge.handle(body))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM inputs WHERE id='submit-send'").fetchone()[0], 1)
        with self.assertRaisesRegex(ValueError, 'different content'):
            await self.bridge.handle(dict(body, text='different'))
        await self.bridge.close()
        other = Store(self.root / 'state.db')
        self.addCleanup(other.close)
        bridge = DesktopBridge(other, SimpleNamespace(), demo=True)
        self.addAsyncCleanup(bridge.close)
        self.assertEqual(await bridge.handle(dict(op='receipt', submission_id='submit-send')),
                         dict(found=True, result=result))
        self.assertEqual(await bridge.handle(body), result)
        self.assertFalse(bridge.tasks)

    async def test_receipt_insert_failure_rolls_back_send_and_scheduled_work(self):
        self.store.db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON desktop_receipts
            BEGIN SELECT RAISE(ABORT, 'receipt failure'); END""")
        with self.assertRaisesRegex(Exception, 'receipt failure'):
            await self.request('send', text='not accepted', submission_id='rollback-send')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0], 0)
        self.assertFalse(self.bridge.tasks)
        self.assertFalse(self.bridge.controllers)
        await asyncio.sleep(0)
        self.assertFalse((await self.request('receipt', submission_id='rollback-send'))['found'])
        for name in ('controllers', 'tasks', 'errors'):
            self.assertIs(getattr(self.bridge, name), getattr(self.bridge.host, name))
        self.assertFalse(self.bridge.host.controllers)
        self.assertFalse(self.bridge.host.tasks)
        self.store.db.execute('DROP TRIGGER reject_receipt')
        body = dict(text='not accepted', submission_id='rollback-send')
        accepted = await self.request('send', **body)
        self.assertEqual(await self.request('send', **body), accepted)
        self.assertTrue(self.bridge.busy(self.session))
        await self.request('stop')
        await asyncio.gather(*self.bridge.host.tasks.values())
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 1)

    async def test_create_receipt_is_atomic_and_duplicate_does_not_create_session(self):
        self.bridge.args.home = self.root / 'state'
        body = dict(op='create', workspace=str(self.root), submission_id='create-once')
        first = await self.bridge.handle(body)
        self.assertEqual(await self.bridge.handle(body), first)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 2)

    async def test_receipt_failure_restores_existing_queue_controller(self):
        from nova.core.controller import Controller
        from nova.model.fake import FakeModel
        from nova.tools.registry import Registry
        ctrl = Controller(self.store, self.session, FakeModel([]), Registry())
        ctrl.paused = True
        ctrl._handoff = True
        ctrl.question = {'id': 'receipt-question', 'choices': ['yes']}
        ctrl.media = ['receipt-media']
        ctrl._changed.clear()
        self.bridge.controllers[self.session] = ctrl
        self.bridge.errors[self.session] = 'previous error'
        self.store.db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON desktop_receipts
            BEGIN SELECT RAISE(ABORT, 'receipt failure'); END""")
        with self.assertRaisesRegex(Exception, 'receipt failure'):
            await self.request('send', text='queue once', mode='queue', submission_id='queue-once')
        self.assertTrue(ctrl.paused)
        self.assertTrue(ctrl._handoff)
        self.assertEqual(ctrl.question, {'id': 'receipt-question', 'choices': ['yes']})
        self.assertEqual(ctrl.media, ['receipt-media'])
        self.assertFalse(ctrl._changed.is_set())
        self.assertFalse(ctrl.model.replies)
        self.assertEqual(self.bridge.errors[self.session], 'previous error')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 0)
        self.store.db.execute('DROP TRIGGER reject_receipt')
        first = await self.request('send', text='queue once', mode='queue', submission_id='queue-once')
        self.assertEqual(await self.request('send', text='queue once', mode='queue', submission_id='queue-once'), first)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 1)
        self.assertEqual(len(ctrl.model.replies), 1)

    async def test_snapshot_and_history_are_bounded_without_losing_messages(self):
        with self.store.transaction():
            for index in range(305):
                self.store._message(self.session, None, 'user', str(index))
        snap = await self.request('snapshot')
        self.assertEqual(len(snap['messages']), 120)
        self.assertEqual(snap['messages'][0]['content'], '185')
        messages = list(snap['messages'])
        page = snap
        while page['history']['has_more']:
            page = await self.request('history', before=page['history']['before'])
            self.assertLessEqual(len(page['messages']), 120)
            messages = page['messages'] + messages
        self.assertEqual([m['content'] for m in messages], [str(i) for i in range(305)])
        self.assertEqual(len({m['id'] for m in messages}), 305)
        self.assertTrue(all(m['created_at'] for m in messages))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM messages').fetchone()[0], 305)

    async def test_runtime_injections_do_not_split_desktop_conversation(self):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        cursor = self.bridge.snapshot(self.session)['cursor']
        # Content is not a trust marker: an actual user may submit the same shape.
        same_content = {'task_checkpoint': {'goal': 'user supplied'}}
        with self.store.transaction():
            self.store._message(self.session, run, 'user', same_content)
            self.store._message(self.session, run, 'assistant', 'before approval')
            for index in range(130):
                key = 'task_checkpoint' if index % 2 else 'hook_context'
                self.store._message(self.session, run, 'user', {key: index})
                self.store._event(self.session, run, 'runtime_injection', {'test': index})
            self.store._event(self.session, run, 'approval_requested', {'id': 'approval'})
            self.store._event(self.session, run, 'approval_decided', {'id': 'approval', 'decision': 'allow'})
            self.store._message(self.session, run, 'assistant', 'after approval')
        expected = ['work', same_content, 'before approval', 'after approval']
        snap = self.bridge.snapshot(self.session)
        self.assertEqual([m['content'] for m in snap['messages']], expected)
        self.assertEqual([m['role'] for m in snap['messages']], ['user', 'user', 'assistant', 'assistant'])
        # The SQL filter must precede LIMIT, or maintenance-only history pages
        # can prevent the client from loading the older real messages.
        page = self.bridge.history(self.session, limit=1)
        contents = [m['content'] for m in page['messages']]
        while page['history']['has_more']:
            page = self.bridge.history(self.session, before=page['history']['before'], limit=1)
            self.assertTrue(page['messages'])
            contents = [m['content'] for m in page['messages']] + contents
        self.assertEqual(contents, expected)
        delta_messages = []
        while True:
            page = self.bridge.sync(self.session, cursor, limit=1)
            self.assertFalse(page['reset'])
            delta_messages += page['messages']
            cursor = page['next_cursor']
            if not page['has_more']:
                break
        self.assertEqual([m['content'] for m in delta_messages], expected[1:])
        reloaded = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.assertEqual(reloaded.snapshot(self.session)['messages'], snap['messages'])
        # This is display filtering only: the model and audit retain deliveries.
        self.assertEqual(len(self.store.runtime_injections(run)), 130)
        self.assertEqual(len(self.store.messages(run)), 134)

    async def test_sync_pages_incrementally_and_checks_continuity(self):
        cursor = (await self.request('snapshot'))['cursor']
        with self.store.transaction():
            for index in range(300):
                self.store._message(self.session, None, 'user', str(index))
        ids, sizes = [], []
        while True:
            page = await self.request('sync', cursor=cursor)
            self.assertFalse(page['reset'])
            self.assertEqual(page['from_cursor'], cursor)
            self.assertLessEqual(page['next_cursor'] - cursor, 128)
            ids += [m['id'] for m in page['messages']]
            sizes.append(len(page['messages']))
            cursor = page['next_cursor']
            if not page['has_more']:
                break
        self.assertEqual(sizes, [128, 128, 44])
        self.assertEqual(len(set(ids)), 300)
        self.assertEqual((await self.request('sync', cursor=cursor))['messages'], [])
        self.assertTrue((await self.request('sync', cursor=cursor + 1))['reset'])
        self.store.db.execute('DELETE FROM events WHERE session_id=? AND seq=?', (self.session, ids[20]))
        self.assertTrue((await self.request('sync', cursor=ids[19]))['reset'])
        for op, args in [('sync', {'cursor': True}), ('sync', {'cursor': -1}),
                         ('history', {'before': -1}), ('history', {'limit': 0})]:
            with self.assertRaises(ValueError):
                await self.request(op, **args)

    async def test_sync_returns_controls_without_new_events(self):
        snap = await self.request('snapshot')
        self.bridge.errors[self.session] = 'transport interrupted'
        page = await self.request('sync', cursor=snap['cursor'])
        self.assertEqual(page['next_cursor'], snap['cursor'])
        self.assertEqual(page['error'], 'transport interrupted')
        self.assertEqual(page['messages'], [])

    async def test_sync_updates_calls_outside_latest_message_window(self):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply('working', (ToolCall('call', 'shell', {'command': 'echo ok'}),)), {})
        call = self.store.calls(run)[0]
        baseline = (await self.request('snapshot'))['cursor']
        with self.store.transaction():
            for index in range(130):
                self.store._message(self.session, run, 'user', str(index))
        snap = await self.request('snapshot')
        self.assertEqual(snap['calls'], [])
        self.store.dispatch(call['id'])
        page = await self.request('sync', cursor=snap['cursor'])
        self.assertEqual(page['calls'][0]['state'], 'dispatch_intent')
        self.assertEqual(page['calls'][0]['id'], call['id'])
        self.assertEqual(page['messages'], [])
        self.assertEqual(page['runs'][0]['id'], run)
        self.assertGreater(page['next_cursor'], baseline)
        old = await self.request('history', before=snap['history']['before'])
        self.assertEqual(old['calls'][0]['state'], 'dispatch_intent')

    async def test_event_cursor_snapshot_and_bounded_incremental_pages(self):
        await self.request('snapshot')
        with self.store.transaction():
            first = self.store._event(self.session, None, 'user_message', {'text': 'one'})
            self.store._event(self.session, None, 'internal_gap', {'ignored': True})
            third = self.store._event(self.session, None, 'run_completed', {'status': 'completed'})
        page = await self.request('events.after', cursor=first, limit=1)
        self.assertEqual([event['seq'] for event in page['events']], [first + 1])
        self.assertEqual(page['events'][0]['payload'], {'ignored': True})
        self.assertTrue(page['has_more'])
        page = await self.request('events.after', cursor=page['next_cursor'], limit=1)
        self.assertEqual([event['seq'] for event in page['events']], [third])
        self.assertEqual(page['events'][0]['payload'], {'status': 'completed'})
        self.assertEqual(page['next_cursor'], third)
        self.assertFalse(page['has_more'])
        empty = await self.request('events.after', cursor=third)
        self.assertEqual(empty, {'events': [], 'next_cursor': third, 'has_more': False})
        current = await self.request('snapshot')
        self.assertEqual(current['cursor'], third)

    async def test_event_cursor_rejects_invalid_values_and_caps_page_size(self):
        for cursor, limit in [(-1, 1), (True, 1), (0, 0), (0, True)]:
            with self.assertRaises(ValueError):
                await self.request('events.after', cursor=cursor, limit=limit)
        baseline = self.store.latest_event_seq(self.session)
        with self.store.transaction():
            for index in range(3):
                self.store._event(self.session, None, 'test', {'index': index})
        page = await self.request('events.after', cursor=baseline, limit=10000)
        self.assertEqual(len(page['events']), 3)
        self.assertFalse(page['has_more'])

    async def test_sidebar_memory_is_read_only_and_uses_bounded_snapshot(self):
        from nova.memory import Memory
        self.bridge.args.data_dir = self.root / 'data'
        root = self.bridge.args.data_dir / 'memory'
        result = await self.request('sidebar', section='memories')
        self.assertTrue(result['read_only'])
        self.assertFalse(root.exists())
        mem = Memory(root, index_path=self.bridge.args.data_dir / 'state' / 'memory_index.db')
        mem.apply_write({
            'action': 'create', 'id': 'fact-verified', 'kind': 'fact', 'scope': 'global',
            'title': 'Verified entry', 'summary': 'Short bounded summary', 'tags': ['test'],
            'basis': 'verified', 'body': 'Detailed private body stays out of summary list.',
        })
        before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
        result = await self.request('sidebar', section='memories')
        self.assertIn('Verified entry', result['text'])
        self.assertIn('Short bounded summary', result['text'])
        self.assertEqual(result['warning'], '')
        self.assertNotIn('Detailed private body', json.dumps(result))
        self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})
        (root / 'global_mem_insight.txt').write_text('legacy file', encoding='utf-8')
        result = await self.request('sidebar', section='memories')
        self.assertIn('global_mem_insight.txt', result['health']['legacy_files'])
        self.assertTrue(result['warning'])

    async def test_desktop_memory_crud_and_migration_ops(self):
        self.bridge.args.data_dir = self.root / 'data_crud'
        # Listing on uninitialized directory succeeds cleanly without creating files.
        empty = await self.request('memory_list')
        self.assertEqual(empty['entries'], [])
        self.assertFalse((self.bridge.args.data_dir / 'memory').exists())

        # Create entry.
        created = await self.request('memory_save', action='create', id='pref-ui',
            kind='preference', scope='global', basis='user',
            title='UI concise replies', summary='Prefer concise responses',
            tags=['ui', 'style'], body='Keep answers short.')
        self.assertEqual(created['entry']['id'], 'pref-ui')
        sha1 = created['entry']['sha256']

        # List & get.
        listed = await self.request('memory_list', query='concise')
        self.assertEqual([e['id'] for e in listed['entries']], ['pref-ui'])
        fetched = await self.request('memory_get', id='pref-ui')
        self.assertEqual(fetched['entry']['body'], 'Keep answers short.')

        # Update with optimistic sha256.
        updated = await self.request('memory_save', action='update', id='pref-ui',
            expected_sha256=sha1, title='UI concise replies', summary='Prefer crisp answers',
            tags=['ui'], body='Keep answers crisp and actionable.')
        sha2 = updated['entry']['sha256']
        self.assertNotEqual(sha1, sha2)

        # Stale sha rejected.
        with self.assertRaises(ValueError):
            await self.request('memory_save', action='update', id='pref-ui',
                expected_sha256=sha1, body='stale')

        # Secret rejected.
        with self.assertRaises(ValueError):
            await self.request('memory_save', action='create', id='fact-bad',
                kind='fact', scope='global', basis='verified',
                title='Bad', summary='Bad', tags=[], body='token: ghp_12345678901234567890123456')

        # Archive, restore, delete, history, undo, similar, and tidy ops.
        archived = await self.request('memory_archive', id='pref-ui', expected_sha256=sha2, reason='temp archive')
        self.assertEqual(archived['health']['active_count'], 0)
        self.assertEqual(archived['health']['archived_count'], 1)
        self.assertEqual((await self.request('memory_list'))['entries'], [])
        self.assertEqual([e['id'] for e in (await self.request('memory_list', include_archived=True))['entries']], ['pref-ui'])

        # Restore back to active and toggle pinned + aliases + validity.
        arch_sha = (await self.request('memory_get', id='pref-ui'))['entry']['sha256']
        restored = await self.request('memory_restore', id='pref-ui', expected_sha256=arch_sha)
        self.assertEqual(restored['entry']['archived'], False)
        pinned = await self.request('memory_save', action='update', id='pref-ui',
            expected_sha256=restored['entry']['sha256'], pinned=True,
            aliases=['简短', 'concise'], basis_note='user setting',
            validity_check='check style', valid_until='2020-01-01')
        self.assertTrue(pinned['entry']['pinned'])
        self.assertEqual(pinned['entry']['applicability'], 'expired')

        # Similar check matches via aliases/title.
        sim = await self.request('memory_similar', title='简短 回复')
        self.assertEqual([s['id'] for s in sim['similar']], ['pref-ui'])

        # Permanent delete requires confirmed=True and can be undone via memory_history / memory_undo.
        with self.assertRaises(ValueError):
            await self.request('memory_delete', id='pref-ui', expected_sha256=pinned['entry']['sha256'])
        deleted = await self.request('memory_delete', id='pref-ui',
            expected_sha256=pinned['entry']['sha256'], confirmed=True)
        self.assertEqual(deleted['health']['active_count'], 0)
        hist = await self.request('memory_history', limit=10)
        self.assertEqual(hist['history'][0]['action'], 'delete')
        self.assertTrue(hist['history'][0]['can_undo'])
        undone = await self.request('memory_undo', op_id=hist['history'][0]['op_id'])
        self.assertEqual(undone['health']['active_count'], 1)

        # Archive cleanly again before migration test.
        cur = (await self.request('memory_get', id='pref-ui'))['entry']
        await self.request('memory_archive', id='pref-ui', expected_sha256=cur['sha256'])

        # Interactive desktop memory_tidy submits tidy prompt on an idle session.
        tidy_res = await self.request('memory_tidy')
        self.assertTrue(tidy_res['accepted'])

        # Migration preview & apply.
        mem_dir = self.bridge.args.data_dir / 'memory'
        (mem_dir / 'global_mem.txt').write_text('[AGREEMENTS]\n- Always verify.', encoding='utf-8')
        preview = await self.request('memory_migrate', apply=False)
        self.assertFalse(preview['migration']['applied'])
        self.assertEqual(len(preview['migration']['planned']), 1)
        applied = await self.request('memory_migrate', apply=True)
        self.assertTrue(applied['migration']['applied'])
        self.assertEqual(applied['health']['legacy_files'], [])
        self.assertEqual(applied['health']['active_count'], 1)

    async def test_session_usage_snapshot_sync_and_scope(self):
        def add(session, usages):
            self.store.enqueue(session, 'usage test')
            run = self.store.claim(session)
            for usage in usages:
                step = self.store.start_step(run, {})
                self.store.db.execute('UPDATE steps SET usage_json=? WHERE id=?', (json.dumps(usage), step))
            return run

        empty = (await self.request('snapshot'))['usage']
        self.assertEqual((empty['steps'], empty['total_tokens']), (0, 0))
        other = self.store.create_session(self.root)
        other_run = add(other, [{'prompt_tokens': 9999, 'completion_tokens': 1}])
        self.store.finish(other_run, 'completed')
        run = add(self.session, [
            {'prompt_tokens': 100, 'completion_tokens': 20,
             'prompt_tokens_details': {'cached_tokens': 80}},
            {'prompt_tokens': 900, 'completion_tokens': 30, 'total_tokens': 930,
             'prompt_tokens_details': {'cached_tokens': 90}},
            None, {'prompt_tokens': -1, 'completion_tokens': True, 'total_tokens': '99'},
            {'prompt_tokens': 50},
        ])
        snap = await self.request('snapshot', limit=1)
        usage = snap['usage']
        self.assertEqual((usage['steps'], usage['reported_steps']), (5, 3))
        self.assertEqual((usage['prompt_tokens'], usage['completion_tokens'], usage['total_tokens']),
                         (1050, 50, 1050))
        self.assertEqual((usage['input_reported_steps'], usage['output_reported_steps'],
                          usage['total_reported_steps']), (3, 2, 2))
        self.assertEqual((usage['cached_tokens'], usage['cache_input_tokens'], usage['cache_reported_steps']),
                         (170, 1000, 2))
        # Usage changes must also cross a no-event sync (not just initial snapshot).
        step = self.store.start_step(run, {})
        cursor = self.store.latest_event_seq(self.session)
        self.store.db.execute('UPDATE steps SET usage_json=? WHERE id=?',
                              (json.dumps({'prompt_tokens': 0, 'completion_tokens': 0}), step))
        synced = await self.request('sync', cursor=cursor)
        self.assertEqual(synced['next_cursor'], cursor)
        self.assertEqual(synced['usage']['steps'], 6)
        self.assertEqual(synced['usage']['total_reported_steps'], 3)
        self.assertFalse(self.bridge.controllers)

    async def test_sidebar_usage_counts_reported_tokens_only(self):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        for usage in [None, {}, {'prompt_tokens': 12, 'completion_tokens': 3, 'total_tokens': 15},
                      {'prompt_tokens': -1, 'completion_tokens': True, 'total_tokens': '99'},
                      {'prompt_tokens': 8, 'completion_tokens': 2}]:
            step = self.store.start_step(run, {})
            self.store.db.execute('UPDATE steps SET usage_json=? WHERE id=?',
                                  (json.dumps(usage), step))
        result = await self.request('sidebar', section='usage')
        self.assertEqual({key: result[key] for key in ('steps', 'reported_steps', 'prompt_tokens', 'completion_tokens', 'total_tokens')},
                         {'steps': 5, 'reported_steps': 2,
                          'prompt_tokens': 20, 'completion_tokens': 5, 'total_tokens': 15})
        self.assertEqual(len(result['history']), 1)
        history = result['history'][0]
        self.assertEqual((history['session'], history['steps'], history['reported_steps']),
                         (self.session, 5, 2))
        self.assertEqual((history['prompt_tokens'], history['completion_tokens'], history['total_tokens']),
                         (20, 5, 15))
        self.assertTrue(history['date'])
        self.assertEqual(history['workspace'], str(self.root.resolve()))
        self.assertFalse(self.bridge.controllers)

    async def test_usage_cache_samples_keep_step_event_time_and_unknown_coverage(self):
        self.store.enqueue(self.session, 'cache test')
        run = self.store.claim(self.session)
        for usage in ({'prompt_tokens': 100, 'completion_tokens': 10,
                       'prompt_tokens_details': {'cached_tokens': 80}},
                      {'prompt_tokens': 50, 'completion_tokens': 5}):
            step = self.store.start_step(run, {})
            self.store.db.execute("UPDATE steps SET usage_json=? WHERE id=?", (json.dumps(usage), step))
            self.store.db.execute("UPDATE events SET created_at='2026-10-31T02:10:00Z' WHERE kind='request_started' AND json_extract(payload_json, '$.step_id')=?", (step,))
        self.store.db.commit()
        result = await self.request('sidebar', section='usage')
        self.assertEqual(result['prompt_tokens'], 150)
        self.assertEqual(result['cached_tokens'], 80)
        self.assertEqual(result['cache_input_tokens'], 100)
        self.assertEqual(result['cache_reported_steps'], 1)
        self.assertEqual(result['history'][0]['cached_tokens'], 80)
        self.assertEqual(len(result['samples']), 2)
        self.assertTrue(all(s['date'] == '2026-10-31T02:10:00Z' for s in result['samples']))

    async def test_usage_history_empty_and_unreported_runs(self):
        self.assertEqual((await self.request('sidebar', section='usage'))['history'], [])
        for name, date in [('empty', '2026-01-01T00:00:00+00:00'),
                           ('unreported', '2026-02-01T00:00:00+00:00')]:
            self.store.db.execute(
                'INSERT INTO runs VALUES (?,?,NULL,?,NULL,?,?)',
                (name, self.session, 'completed' if name == 'empty' else 'running', '{}', date))
        self.store.start_step('unreported', {})
        result = await self.request('sidebar', section='usage')
        self.assertEqual([item['run'] for item in result['history']], ['unreported', 'empty'])
        self.assertEqual([item['steps'] for item in result['history']], [1, 0])
        self.assertEqual([item['reported_steps'] for item in result['history']], [0, 0])
        self.assertEqual(result['steps'], 1)
        self.assertFalse(self.bridge.controllers)

    async def test_sidebar_capabilities_use_existing_controller_without_starting_one(self):
        self.bridge.args.config_dir = self.root / 'config'
        before = {p.relative_to(self.bridge.args.config_dir): p.read_bytes()
                  for p in self.bridge.args.config_dir.rglob('*') if p.is_file()}
        with patch('nova.desktop.make_model', side_effect=AssertionError('must not start model')):
            result = await self.request('sidebar', section='capabilities')
        self.assertTrue(any(p['id'] == 'general' for p in result['personas']))
        self.assertFalse(result['tools_loaded'])
        self.assertEqual(result['tools'], [])
        self.assertEqual(before, {p.relative_to(self.bridge.args.config_dir): p.read_bytes()
                                  for p in self.bridge.args.config_dir.rglob('*') if p.is_file()})
        ctrl = self.install([])
        result = await self.request('sidebar', section='capabilities')
        self.assertEqual(result['tools'], list(ctrl.tools.schemas()))
        self.assertTrue(result['tools_loaded'])
        self.assertEqual(result['session'], self.session)
        self.assertFalse(self.bridge.tasks)

    async def test_usage_history_returns_all_runs_above_500(self):
        for index in range(501):
            self.store.db.execute(
                'INSERT INTO runs VALUES (?,?,NULL,?,NULL,?,?)',
                (f'run-{index:03}', self.session, 'completed', '{}',
                 f'2026-01-{index % 28 + 1:02}T00:00:00+00:00'))
        result = await self.request('sidebar', section='usage')
        self.assertEqual(len(result['history']), 501)
        self.assertEqual({item['run'] for item in result['history']},
                         {f'run-{index:03}' for index in range(501)})
        self.assertEqual(result['samples'], [])

    async def test_sidebar_rejects_unsupported_pages(self):
        for section in ('cron', 'discover', None):
            with self.assertRaisesRegex(ValueError, 'Unsupported'):
                await self.request('sidebar', section=section)

    async def test_local_image_references_source_without_copying_or_granting_directory(self):
        import shutil
        from nova.attachments import AttachmentError
        from PIL import Image
        with tempfile.TemporaryDirectory() as external:
            source = Path(external) / '原图.png'
            second = Path(external) / 'other.png'
            Image.new('RGB', (4, 3), 'red').save(source)
            shutil.copyfile(source, second)
            preview = await self.request('source_preview', path=str(source))
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0], 0)
            ref = await self.request('attach', path=str(source), sha256=preview['sha256'])
            duplicate = await self.request('attach', path=str(source), sha256=preview['sha256'])
            other = await self.request('attach', path=str(second))
            self.assertEqual(ref['id'], duplicate['id'])
            self.assertNotEqual(ref['id'], other['id'])
            record = self.store.attachment(self.session, ref['id'])
            self.assertEqual(record['source_path'], str(source))
            self.assertFalse((self.root / 'attachments').exists())
            self.assertFalse(self.store.access_paths(self.session))
            self.assertEqual((await self.request('attachment_preview', attachment=ref['id']))['url'], preview['url'])
            alien = self.store.create_session(self.root)
            with self.assertRaisesRegex(AttachmentError, 'unknown_attachment'):
                await self.bridge.handle(dict(op='attachment_preview', session=alien, attachment=ref['id']))
            await self.request('send', text='', attachments=[ref['id']])
            await asyncio.wait_for(self.bridge.tasks[self.session], 3)
            self.assertFalse((self.root / 'attachments').exists())
            Image.new('RGB', (4, 3), 'blue').save(source)
            with self.assertRaisesRegex(AttachmentError, 'attachment_hash_changed'):
                await self.request('attach', path=str(source), sha256=preview['sha256'])
            with self.assertRaisesRegex(AttachmentError, 'attachment_(hash|size)_changed'):
                await self.request('attachment_preview', attachment=ref['id'])
            source.unlink()
            with self.assertRaisesRegex(AttachmentError, 'attachment_missing'):
                await self.request('attachment_preview', attachment=ref['id'])
            # Identical clipboard bytes must still have their own owned file.
            import base64
            owned = await self.request('attach', name='clipboard.png', data=base64.b64encode(second.read_bytes()).decode())
            self.assertNotEqual(owned['id'], other['id'])
            self.assertIsNone(self.store.attachment(self.session, owned['id']).get('source_path'))
            self.assertEqual(len(list((self.root / 'attachments').iterdir())), 1)

    async def test_image_import_preview_and_image_only_send(self):
        import base64
        from PIL import Image
        buffer = io.BytesIO()
        Image.new('RGB', (4, 3), 'red').save(buffer, format='PNG')
        encoded = base64.b64encode(buffer.getvalue()).decode('ascii')
        attachment = await self.request('attach', name='red.png', data=encoded)
        duplicate = await self.request('attach', name='red.png', data=encoded)
        self.assertEqual(duplicate['id'], attachment['id'])
        preview = await self.request('attachment_preview', attachment=attachment['id'])
        self.assertEqual(preview['url'], 'data:image/png;base64,' + encoded)
        result = await self.request('send', text='', attachments=[attachment['id']])
        self.assertTrue(result['accepted'])
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        messages = (await self.request('snapshot'))['messages']
        user = next(row for row in messages if row['role'] == 'user')
        self.assertEqual(user['content']['attachments'][0]['artifact_id'], attachment['id'])
        self.assertNotIn(encoded, json.dumps(messages))
        other = self.store.create_session(self.root)
        with self.assertRaises(ValueError):
            await self.bridge.handle(dict(op='attachment_preview', session=other, attachment=attachment['id']))
        with self.assertRaises(ValueError):
            await self.bridge.handle(dict(op='send', session=other, text='x', attachments=[attachment['id']]))

    async def test_image_send_accepts_both_input_policies_in_all_modes(self):
        ctrl = self.install([ModelReply(text='seen')])
        self.bridge.demo = False
        for vision in (False, True):
            ctrl.model.spec = SimpleNamespace(vision=vision)
            for mode in ('send', 'queue', 'steer'):
                with self.subTest(vision=vision, mode=mode):
                    with patch.object(self.bridge, 'busy', return_value=mode != 'send'), \
                         patch.object(ctrl, 'send', return_value=SimpleNamespace(input_id='accepted')) as send, \
                         patch.object(self.bridge.host, 'start'):
                        result = await self.request('send', text='look', attachments=['att-test'], mode=mode)
                        self.assertTrue(result['accepted'])
                        send.assert_called_once()

    async def test_invalid_image_payload_and_attachment_lists(self):
        for encoded in ['not base64!', 'bm90IGFuIGltYWdl']:
            with self.assertRaises(ValueError):
                await self.request('attach', name='bad.png', data=encoded)
        for attachments in ['x', [123], ['x'] * 9]:
            with self.assertRaisesRegex(ValueError, 'invalid_attachments'):
                await self.request('send', text='hello', attachments=attachments)

    async def test_sidebar_status_survives_completion_and_bridge_reload(self):
        self.assertEqual((await self.request('list'))['sessions'][0]['status'], 'idle')
        await self.request('send', text='offline completion')
        self.assertEqual((await self.request('list'))['sessions'][0]['status'], 'running')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertEqual((await self.request('list'))['sessions'][0]['status'], 'completed')
        fresh = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.assertEqual((await fresh.handle({'op': 'list'}))['sessions'][0]['status'], 'completed')
        self.bridge.errors[self.session] = 'test failure'
        self.assertEqual((await self.request('list'))['sessions'][0]['status'], 'failed')

    async def test_sidebar_lists_all_sessions_with_activity_and_preview(self):
        self.store.enqueue(self.session, '  first task for search  ')
        for _ in range(101):
            self.store.create_session(self.store.session_info(self.session)['workspace'])
        page1 = await self.request('list')
        self.assertEqual(len(page1['sessions']), 50)
        self.assertTrue(page1['has_more'])
        self.assertIsInstance(page1['next_cursor'], str)
        collected = list(page1['sessions'])
        cursor = page1['next_cursor']
        while cursor:
            page = await self.request('list', cursor=cursor)
            collected.extend(page['sessions'])
            cursor = page['next_cursor'] if page['has_more'] else None
        self.assertEqual(len(collected), 102)
        self.assertEqual(len({row['id'] for row in collected}), 102)
        info = next(row for row in collected if row['id'] == self.session)
        self.assertEqual(info['task_preview'], 'first task for search')
        self.assertGreaterEqual(info['updated_at'], info['created_at'])
        self.assertNotIn('main_model_json', info)
        pinned_current = await self.request('list', include_session=self.session)
        self.assertIn(self.session, {row['id'] for row in pinned_current['sessions']})

    async def test_delete_hides_session_and_preserves_history_and_files(self):
        kept = self.root / 'keep.txt'
        kept.write_text('keep', encoding='utf-8')
        self.store.enqueue(self.session, 'preserved request')
        before = self.store.db.execute('SELECT count(*) FROM events WHERE session_id=?',
                                       (self.session,)).fetchone()[0]
        other = self.store.create_session(self.root)
        self.assertEqual(await self.request('delete'), {'deleted': True, 'permanent': False})
        self.assertEqual([s['id'] for s in (await self.request('list'))['sessions']], [other])
        self.assertNotIn(self.session, [s['id'] for s in self.store.session_summaries(workspace=self.root)])
        self.assertIsNotNone(self.store.session_info(self.session)['deleted_at'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM events WHERE session_id=?',
                                             (self.session,)).fetchone()[0], before)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs WHERE session_id=?',
                                             (self.session,)).fetchone()[0], 1)
        self.assertEqual(kept.read_text(encoding='utf-8'), 'keep')
        deleted = self.store.session_info(self.session)['deleted_at']
        self.assertEqual(await self.request('delete'), {'deleted': True, 'permanent': False})
        self.assertEqual(self.store.session_info(self.session)['deleted_at'], deleted)
        with Store(self.root / 'state.db') as reopened:
            self.assertEqual([s['id'] for s in reopened.desktop_sessions()], [other])
        with self.assertRaises(ValueError):
            await self.bridge.handle(dict(op='delete', session='missing'))

    async def test_delete_rejects_busy_host_without_active_database_run(self):
        with patch.object(self.bridge, 'busy', return_value=True):
            with self.assertRaisesRegex(ValueError, '请先停止'):
                await self.request('delete')
        self.assertIsNone(self.store.session_info(self.session)['deleted_at'])

    async def test_delete_rejects_active_and_waiting_runs(self):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        for status in ('running', 'waiting_user', 'waiting_approval', 'stopping'):
            with self.subTest(status=status):
                self.store.db.execute('UPDATE runs SET status=? WHERE id=?', (status, run))
                with self.assertRaisesRegex(ValueError, '请先停止'):
                    await self.request('delete')
                self.assertIsNone(self.store.session_info(self.session)['deleted_at'])
        self.store.finish(run, 'cancelled')
        self.assertEqual(await self.request('delete'), {'deleted': True, 'permanent': False})

    async def test_rename_persists_and_does_not_change_workspace(self):
        workspace = self.store.session_info(self.session)['workspace']
        result = await self.request('rename', title='  新会话名称  ')
        self.assertEqual(result['session']['title'], '新会话名称')
        self.assertEqual(result['session']['workspace'], workspace)
        listed = await self.request('list')
        self.assertEqual(listed['sessions'][0]['title'], '新会话名称')
        with Store(self.store.path) as reopened:
            self.assertEqual(reopened.session_info(self.session)['title'], '新会话名称')
        for title in ('', '   ', 'x' * 121, 'bad\nname', None, 123):
            with self.subTest(title=title), self.assertRaises(ValueError):
                await self.request('rename', title=title)
        self.assertEqual(self.store.session_info(self.session)['title'], '新会话名称')
        with self.assertRaises(ValueError):
            await self.bridge.handle(dict(op='rename', session='missing', title='ok'))



    async def test_demo_reuses_controller_and_persists_two_turns(self):
        for text in ('hello', 'again'):
            await self.request('send', text=text)
            await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        snapshot = await self.request('snapshot')
        self.assertFalse(snapshot['busy'])
        self.assertIsNone(snapshot['error'])
        self.assertEqual(len(snapshot['runs']), 2)
        self.assertEqual([m['role'] for m in snapshot['messages']],
                         ['user', 'assistant', 'user', 'assistant'])
        self.assertIn('again', json.dumps(snapshot['messages'][-1]['content']))
        self.assertTrue((await self.request('list'))['demo'])
        for message in snapshot['messages']:
            event = self.store.db.execute(
                'SELECT created_at FROM events WHERE session_id=? AND seq=?',
                (self.session, message['id'])).fetchone()
            self.assertTrue(message['created_at'])
            self.assertEqual(message['created_at'], event['created_at'])
        self.assertEqual(snapshot['messages'], self.bridge.snapshot(self.session)['messages'])


    async def test_tool_timeline_anchors_survive_reload(self):
        (self.root / 'sample.txt').write_text('timeline sample', encoding='utf-8')
        ctrl = self.install([
            ModelReply('first tools', calls=(
                ToolCall('a', 'file_read', {'path': 'sample.txt'}),
                ToolCall('b', 'file_read', {'path': 'missing-b'}))),
            ModelReply('second tools', calls=(ToolCall('c', 'file_read', {'path': 'missing-c'}),)),
            ModelReply('finished')])
        await self.request('send', text='inspect files')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        snapshot = self.bridge.snapshot(self.session)
        replies = [m for m in snapshot['messages'] if m['role'] == 'assistant']
        self.assertEqual([c['message_seq'] for c in snapshot['calls']],
                         [replies[0]['id'], replies[0]['id'], replies[1]['id']])
        self.assertEqual([c['ordinal'] for c in snapshot['calls'][:2]], [0, 1])
        self.assertEqual([c['state'] for c in snapshot['calls']], ['succeeded', 'failed', 'failed'])
        self.assertTrue(all(c['run_id'] == ctrl.last_run for c in snapshot['calls']))
        reloaded = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.assertEqual(reloaded.snapshot(self.session)['calls'], snapshot['calls'])

    async def test_question_choice_uses_option_id(self):
        ctrl = self.install([
            ModelReply(calls=(ToolCall('q', 'ask_user',
                       {'question': 'Which?', 'candidates': ['A', 'B']}),)),
            ModelReply('done')])
        await self.request('send', text='choose')
        await self.wait_for(lambda: ctrl.question is not None)
        self.assertEqual((await self.request('list'))['sessions'][0]['status'], 'waiting_user')
        question = (await self.request('snapshot'))['question']
        await self.request('answer', id=question['id'],
                           option_id=question['options'][1]['id'])
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertEqual(self.store.calls(ctrl.last_run)[0]['state'], 'succeeded')
        answers = [i for i in self.store.inputs(self.session) if i['kind'] == 'answer']
        self.assertEqual(json.loads(answers[-1]['payload_json'])['text'], 'B')

    async def test_free_text_question(self):
        ctrl = self.install([
            ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Name?'}),)),
            ModelReply('done')])
        await self.request('send', text='choose')
        await self.wait_for(lambda: ctrl.question is not None)
        await self.request('answer', id=ctrl.question['id'], text='custom')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertEqual(self.store.calls(ctrl.last_run)[0]['state'], 'succeeded')

    async def test_approval_allow_and_deny(self):
        for decision, filename in [('once', 'allowed.txt'), ('deny', 'denied.txt')]:
            ctrl = self.install([
                ModelReply(calls=(ToolCall(filename, 'file_write',
                           {'path': filename, 'content': 'ok'}),)),
                ModelReply('done')], approval_mode='ask')
            await self.request('send', text='write')
            await self.wait_for(lambda: ctrl.approval is not None)
            self.assertEqual((await self.request('list'))['sessions'][0]['status'], 'waiting_approval')
            self.assertFalse((self.root / filename).exists())
            await self.request('approve', id=ctrl.approval['id'], decision=decision)
            await asyncio.wait_for(self.bridge.tasks[self.session], 3)
            self.assertEqual((self.root / filename).exists(), decision == 'once')

    async def test_busy_rejects_send_and_stop_cancels_wait(self):
        ctrl = self.install([ModelReply(calls=(ToolCall('q', 'ask_user',
                             {'question': 'Wait?'}),))])
        await self.request('send', text='work')
        await self.wait_for(lambda: ctrl.question is not None)
        with self.assertRaisesRegex(ValueError, '正在运行'):
            await self.request('send', text='duplicate')
        await self.request('stop')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertFalse(self.bridge.busy(self.session))
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'cancelled')

    async def test_resume_queue_reports_other_active_session_without_consuming_input(self):
        ctrl = self.install([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Wait?'}),))])
        await self.request('send', text='work')
        await self.wait_for(lambda: ctrl.question is not None)
        other = self.store.create_session(self.root)
        await self.bridge.handle({'op': 'send', 'session': other, 'text': 'next'})
        await asyncio.wait_for(self.bridge.tasks[other], 3)
        queued = self.store.queued_input_ids(other)
        self.assertEqual(len(queued), 1)
        resume = {'op': 'resume_queue', 'session': other}
        with self.assertRaisesRegex(ValueError, '另一会话'):
            await self.bridge.handle(resume)
        self.assertEqual(self.store.queued_input_ids(other), queued)
        self.assertFalse(self.bridge.busy(other))
        await self.request('stop')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        await self.bridge.handle(resume)
        await asyncio.wait_for(self.bridge.tasks[other], 3)
        self.assertFalse(self.store.queued_input_ids(other))
        self.assertEqual([r['status'] for r in self.bridge.snapshot(other)['runs']], ['completed'])

    async def test_explicit_queue_stop_and_continue(self):
        ctrl = self.install([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Wait?'}),))])
        await self.request('send', text='work')
        await self.wait_for(lambda: ctrl.question is not None)
        task = self.bridge.tasks[self.session]
        await self.request('send', text='later', mode='queue')
        self.assertIs(task, self.bridge.tasks[self.session])
        self.assertEqual(self.bridge.snapshot(self.session)['queued_count'], 1)
        await self.request('stop')
        await asyncio.wait_for(task, 3)
        self.assertEqual(self.bridge.snapshot(self.session)['queued_count'], 1)
        ctrl.model.replies.extend([ModelReply('resumed'), ModelReply('queued done')])
        await self.request('continue')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        # Stopping holds old queued tasks; resuming the original is not permission to run them.
        self.assertEqual(self.bridge.snapshot(self.session)['queued_count'], 1)
        await self.request('resume_queue')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertEqual(self.bridge.snapshot(self.session)['queued_count'], 0)
        self.assertEqual(self.bridge.snapshot(self.session)['runs'][-1]['status'], 'completed')

    async def test_steer_reuses_active_controller_and_rejects_idle(self):
        with self.assertRaisesRegex(ValueError, '纠偏'):
            await self.request('send', text='idle', mode='steer')
        ctrl = self.install([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Wait?'}),))])
        await self.request('send', text='work')
        await self.wait_for(lambda: ctrl.question is not None)
        task = self.bridge.tasks[self.session]
        await self.request('send', text='new direction', mode='steer')
        self.assertIs(task, self.bridge.tasks[self.session])
        rows = self.store.db.execute("SELECT kind, payload_json FROM inputs WHERE kind='steer'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn('new direction', rows[0]['payload_json'])
        await self.request('stop')
        await asyncio.wait_for(task, 3)

    async def test_errors_are_visible_in_snapshot(self):
        self.install([RuntimeError('model offline')])
        await self.request('send', text='work')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)
        self.assertIn('model offline', (await self.request('snapshot'))['error'])
        with self.assertRaises(ValueError):
            await self.request('send', text='   ')
        with self.assertRaises(ValueError):
            await self.request('unknown')


class ModelSelectionTests(DesktopFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.config = self.root / 'config'
        self.config.mkdir()
        (self.config / 'channels.toml').write_text('[channels.local]\nbase_url = "https://example.invalid/v1"\napi_key = "TEST-NOT-A-SECRET"\n', encoding='utf-8')
        (self.config / 'models.toml').write_text('[models.fast]\nchannel = "local"\nmodel_id = "fast-model"\nprotocol = "oai_chat"\ncontext_window = 16000\n[models.deep]\nchannel = "local"\nmodel_id = "deep-model"\nprotocol = "oai_responses"\ncontext_window = 64000\n[models.deep.reasoning]\noptions = ["medium", "high", "max"]\ndefault = "high"\n[models.deep.reasoning.values]\nmax = "xhigh"\n', encoding='utf-8')
        (self.config / 'settings.toml').write_text('[selection]\nmain = "fast"\n', encoding='utf-8')
        self.bridge.args = SimpleNamespace(config_dir=self.config)

    async def test_catalog_is_metadata_only_and_preserves_effort_names(self):
        result = await self.request('models')
        self.assertEqual(result['default_profile'], 'fast')
        deep = next(m for m in result['models'] if m['id'] == 'deep')
        self.assertEqual(deep['efforts'], ['medium', 'high', 'max'])
        self.assertEqual(deep['default_effort'], 'high')
        payload = json.dumps(result)
        for secret in ('example.invalid', 'NOVA_TEST_UNUSED_KEY', 'credential_file', 'api_key'):
            self.assertNotIn(secret, payload)

    async def test_selection_freezes_runtime_and_reloads_without_credentials(self):
        from nova.runtime import make_model
        from nova.model.resolve import ResolvedModel
        await self.request('select_model', profile='deep', effort='max')
        saved = json.loads(self.store.session_info(self.session)['main_model_json'])
        self.assertEqual(ResolvedModel(**saved['spec']).reasoning_effort, 'max')
        self.assertEqual(saved['spec']['model_id'], 'deep-model')
        # Config edits must not silently rebind a saved conversation.
        path = self.config / 'models.toml'
        path.write_text(path.read_text().replace('deep-model', 'changed-model'), encoding='utf-8')
        model = make_model(self.bridge.args, store=self.store, session=self.session)
        self.assertEqual(model.spec.model_id, 'deep-model')
        self.assertEqual(model.spec.reasoning_effort, 'max')
        self.assertIsNone(model.client)
        snapshot = await self.request('snapshot')
        self.assertEqual(snapshot['model_selection'], {'profile': 'deep', 'effort': 'max'})
        self.assertNotIn('main_model_json', snapshot['session'])
        listing = await self.request('list')
        self.assertNotIn('main_model_json', listing['sessions'][0])
        for private in ('example.invalid', 'TEST-NOT-A-SECRET', 'api_key'):
            self.assertNotIn(private, json.dumps(listing))
        await model.aclose()

    async def test_invalid_selection_and_queued_work_leave_binding_unchanged(self):
        await self.request('select_model', profile='deep')
        before = self.store.session_info(self.session)['main_model_json']
        for profile, effort in [('unknown', None), ('fast', 'unknown'), ('deep', 'xhigh')]:
            with self.assertRaises(ValueError):
                await self.request('select_model', profile=profile, effort=effort)
            self.assertEqual(self.store.session_info(self.session)['main_model_json'], before)
        self.store.enqueue(self.session, 'queued')
        with self.assertRaisesRegex(ValueError, '当前任务'):
            await self.request('select_model', profile='fast')
        self.assertEqual(self.store.session_info(self.session)['main_model_json'], before)

    async def test_busy_rejects_selection(self):
        ctrl = self.install([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Wait?'}),))])
        await self.request('send', text='work')
        await self.wait_for(lambda: ctrl.question is not None)
        with self.assertRaisesRegex(ValueError, '停止当前任务'):
            await self.request('select_model', profile='deep', effort='max')
        await self.request('stop')
        await asyncio.wait_for(self.bridge.tasks[self.session], 3)

    async def test_resolve_review_clears_needs_review_status(self):
        self.store.enqueue(self.session, 'trigger review')
        run = self.store.claim(self.session)
        self.store.finish(run, 'needs_review', 'uncertain_effect')
        snap_before = await self.request('snapshot')
        self.assertEqual(snap_before['recovery']['unresolved_reviews'], [run])
        self.assertFalse(snap_before['recovery']['latest_run']['review_resolved'])
        with self.assertRaises(ValueError):
            await self.request('resolve_review', run=run, note='   ')
        res = await self.request('resolve_review', run=run, note='Verified no duplicate side effect')
        self.assertEqual(res['resolved'], run)
        self.assertEqual(res['snapshot']['recovery']['unresolved_reviews'], [])
        self.assertTrue(res['snapshot']['recovery']['latest_run']['review_resolved'])
        listing = await self.request('list')
        row = next(s for s in listing['sessions'] if s['id'] == self.session)
        self.assertNotEqual(row['status'], 'needs_review')

    async def test_controls_report_model_fallback_and_estimated_cost(self):
        (self.config / 'models.toml').write_text(
            '[models.fast]\nchannel = "local"\nmodel_id = "fast-model"\nprotocol = "oai_chat"\ncontext_window = 16000\n'
            '[models.fast.pricing]\ninput_per_1m = 1.0\noutput_per_1m = 2.0\ncurrency = "USD"\n'
            '[models.deep]\nchannel = "local"\nmodel_id = "deep-model"\nprotocol = "oai_responses"\ncontext_window = 64000\n',
            encoding='utf-8',
        )
        ctrl = self.install([ModelReply(text='done')])
        ctrl.model.snapshot = lambda: {
            'profile_id': 'deep',
            'model_id': 'deep-model',
            'fallback': {'profiles': ['fast', 'deep'], 'active': 'deep', 'cooldown': 300},
        }
        self.store.enqueue(self.session, 'cost and fallback check')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.db.execute(
            'UPDATE steps SET usage_json=? WHERE id=?',
            (json.dumps({'prompt_tokens': 500_000, 'completion_tokens': 250_000}), step),
        )
        self.store.finish(run, 'completed')

        snap = await self.request('snapshot')
        self.assertEqual(snap['model_fallback'], {
            'profiles': ['fast', 'deep'],
            'active': 'deep',
            'cooldown': 300,
            'is_fallback': True,
        })
        self.assertEqual(snap['usage']['cost_currency'], 'USD')
        self.assertAlmostEqual(snap['usage']['estimated_cost'], 1.0, places=6)
