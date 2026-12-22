"""Offline contracts only: never spawn or authenticate a real AGY executable."""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from nova.workbench.native import DesktopNativeAgent
from nova.workbench.repository import Repository
from nova.workbench.service import Workbench


class FakeNative:
    def __init__(self):
        self.sent = []
        self.stopped = []
        self.active = set()

    async def create(self, workspace):
        return 'native-' + str(len(self.sent))

    async def send(self, session, text):
        self.sent.append((session, text))
        self.active.add(session)

    async def stop(self, session):
        self.stopped.append(session)
        self.active.discard(session)

    def busy(self, session):
        return session in self.active

    def snapshot(self, session):
        return {'messages': [{'role': 'assistant', 'content': [
            {'type': 'text', 'text': 'helper result'},
            {'type': 'tool_use', 'input': {'secret': 'must-not-forward'}}]}], 'runs': []}


class FakeAcp:
    instances = []
    capabilities = {'loadSession': True, 'sessionCapabilities': {'resume': {}}}
    completes_cancel = True
    new_session_id = 'provider-session'

    def __init__(self, notification, request, exited):
        self.notification, self.client_request, self.exited = notification, request, exited
        self.calls = []
        self.done = asyncio.Event()
        self.cancel_received = asyncio.Event()
        self.closed = False
        self.__class__.instances.append(self)

    async def start(self, command, cwd):
        self.command, self.cwd = command, cwd

    async def request(self, method, params, timeout=30, *, queued=None):
        self.calls.append((method, params))
        if queued is not None:
            queued.set()
        if method == 'initialize':
            return {'protocolVersion': 1, 'authMethods': [], 'agentCapabilities': self.capabilities}
        if method == 'session/new':
            return {'sessionId': self.new_session_id}
        if method == 'session/prompt':
            await self.done.wait()
            return {'stopReason': 'end_turn'}
        return {}

    async def notify(self, method, params):
        self.calls.append((method, params))
        if method == 'session/cancel':
            self.cancel_received.set()
            if self.completes_cancel:
                self.done.set()

    async def close(self):
        self.closed = True


class WorkbenchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.native = FakeNative()
        self.wb = Workbench(Path(self.tmp.name) / 'wb.sqlite', self.native, FakeAcp)
        self.addAsyncCleanup(self.wb.close)
        self.room = self.wb.create('leader + helper', self.tmp.name, True)

    async def connect(self):
        # Executable is only validated as a path; FakeAcp never executes it.
        await self.wb.connect(self.room, sys.executable, 'oauth-personal')
        return FakeAcp.instances[-1]

    async def propose(self, request_id='req-1'):
        return await self.wb.tool(self.room, 'nova_delegate', {'request_id': request_id, 'prompt': 'Inspect only'})

    async def test_lazy_connect_explicit_auth_and_resume(self):
        self.assertFalse(self.wb.live)
        self.assertEqual(self.wb.state(self.room)['status'], 'disconnected')
        client = await self.connect()
        self.assertEqual(self.wb.state(self.room)['status'], 'ready')
        self.assertEqual([x[0] for x in client.calls], ['initialize', 'authenticate', 'session/new'])
        params = client.calls[-1][1]
        self.assertEqual(params['mcpServers'][0]['name'], 'nova-assistant')
        self.assertNotIn('NOVA_WB_TOKEN', json.dumps(self.wb.state(self.room)))
        await self.wb.disconnect(self.room)
        client = await self.connect()
        self.assertEqual(client.calls[-1][0], 'session/resume')
        self.assertEqual(client.calls[-1][1]['sessionId'], 'provider-session')

    async def test_resume_does_not_fall_back_to_load(self):
        await self.connect()
        await self.wb.disconnect(self.room)
        with patch.object(FakeAcp, 'capabilities', {'loadSession': True}):
            with self.assertRaisesRegex(ValueError, 'session/resume'):
                await self.connect()
        client = FakeAcp.instances[-1]
        self.assertEqual([m for m, _ in client.calls], ['initialize', 'authenticate'])
        self.assertTrue(client.closed)
        self.assertEqual(self.wb.state(self.room)['room']['provider_session'], 'provider-session')

    async def fresh(self, handoff=''):
        with patch.object(FakeAcp, 'new_session_id', 'replacement'):
            return await self.wb.connect(self.room, sys.executable, 'oauth-personal',
                                         fresh=True, handoff=handoff)

    async def test_fresh_rebinds_same_room_and_resume_uses_new_id(self):
        await self.connect()
        await self.wb.send(self.room, 'Original request')
        await self.wb.disconnect(self.room)
        before = self.wb.state(self.room)
        with patch.object(FakeAcp, 'capabilities', {}):
            after = await self.fresh()
        self.assertEqual([m for m, _ in FakeAcp.instances[-1].calls],
                         ['initialize', 'authenticate', 'session/new'])
        self.assertEqual(after['room'], {**before['room'], 'provider_session': 'replacement'})
        self.assertEqual(after['events'][:len(before['events'])], before['events'])
        self.assertEqual(after['events'][-2]['kind'], 'provider_session_replaced')
        self.assertEqual(after['events'][-2]['payload']['previous_provider_session'], 'provider-session')
        self.assertFalse(after['handoff_pending'])
        await self.wb.disconnect(self.room)
        resumed = await self.connect()
        self.assertEqual(resumed.calls[-1][0], 'session/resume')
        self.assertEqual(resumed.calls[-1][1]['sessionId'], 'replacement')

    async def test_failed_fresh_preserves_binding_history_and_pending_handoff(self):
        await self.connect()
        await self.wb.disconnect(self.room)
        await self.fresh('Keep this handoff')
        await self.wb.disconnect(self.room)
        before = self.wb.state(self.room)
        for invalid_id in (None, ' ', 'replacement'):
            with self.subTest(invalid_id=invalid_id):
                with patch.object(FakeAcp, 'new_session_id', invalid_id):
                    with self.assertRaisesRegex(ValueError, 'new session ID'):
                        await self.wb.connect(self.room, sys.executable, 'oauth-personal',
                                              fresh=True, handoff='Do not save this')
                self.assertTrue(FakeAcp.instances[-1].closed)
                self.assertEqual(self.wb.state(self.room), before)
        self.assertEqual(self.wb.repo.db.execute('SELECT text FROM handoffs').fetchone()['text'],
                         'Keep this handoff')

    async def test_handoff_survives_restart_and_is_attached_only_once(self):
        await self.connect()
        await self.wb.disconnect(self.room)
        await self.fresh('  User-selected notes  ')
        self.assertEqual(FakeAcp.instances[-1].calls[-1][0], 'session/new')
        await self.wb.close()
        self.wb = Workbench(Path(self.tmp.name) / 'wb.sqlite', self.native, FakeAcp)
        self.addAsyncCleanup(self.wb.close)
        client = await self.connect()
        self.assertTrue(self.wb.state(self.room)['handoff_pending'])
        with self.assertRaises(ValueError):
            await self.wb.send(self.room, ' ')
        self.assertTrue(self.wb.state(self.room)['handoff_pending'])
        client.done.set()
        for request, attach in [('First request', True), ('Second request', False)]:
            await self.wb.send(self.room, request)
            await asyncio.wait_for(self.wb.live[self.room]['turn'], 1)
            prompt = client.calls[-1][1]['prompt'][0]['text']
            self.assertIn(request, prompt)
            self.assertEqual('User-selected notes' in prompt, attach)
            self.assertFalse(self.wb.state(self.room)['handoff_pending'])
        events = self.wb.state(self.room)['events']
        self.assertEqual([e['payload']['text'] for e in events if e['kind'] == 'handoff_attached'],
                         ['User-selected notes'])

    async def test_new_provider_cannot_query_old_task_but_can_reuse_request_id(self):
        await self.connect()
        await self.wb.send(self.room, 'Original leader')
        old = await self.propose()
        await self.wb.task_action(self.room, old['id'], 'approve')
        await self.wb.disconnect(self.room)
        original_task = self.wb.repo.task(self.room, old['id'])
        self.assertIsNotNone(original_task['session'])
        await self.fresh()
        with self.assertRaisesRegex(ValueError, 'Unknown assistant task'):
            await self.wb.tool(self.room, 'nova_task', {'task_id': old['id']})
        await self.wb.send(self.room, 'New leader')
        new = await self.propose()
        self.assertNotEqual(new['id'], old['id'])
        self.assertEqual(await self.propose(), new)
        self.assertEqual(self.wb.state(self.room)['tasks'], [original_task, new])

    async def test_stop_waits_for_prompt_and_preserves_order(self):
        client = await self.connect()
        client.completes_cancel = False
        await self.wb.send(self.room, 'Lead this')
        stop = asyncio.create_task(self.wb.stop(self.room))
        try:
            await asyncio.wait_for(client.cancel_received.wait(), 1)
            self.assertFalse(stop.done())
            self.assertEqual([m for m, _ in client.calls][-2:], ['session/prompt', 'session/cancel'])
            client.done.set()
            await asyncio.wait_for(stop, 1)
            self.assertFalse(client.closed)
            self.assertEqual(self.wb.state(self.room)['status'], 'ready')
        finally:
            client.done.set()
            await asyncio.gather(stop, return_exceptions=True)

    async def test_stop_closes_unresponsive_agent(self):
        client = await self.connect()
        client.completes_cancel = False
        self.wb.CANCEL_TIMEOUT = 0.05
        await self.wb.send(self.room, 'Lead this')
        await self.wb.stop(self.room)
        self.assertTrue(client.closed)
        self.assertEqual(self.wb.state(self.room)['status'], 'failed')
        with self.assertRaises(ValueError):
            await self.wb.send(self.room, 'Must reconnect first')

    async def test_delegate_requires_approval_and_returns_text_only(self):
        await self.connect()
        await self.wb.send(self.room, 'Lead this')
        task = await self.propose()
        self.assertEqual(task['status'], 'pending')
        self.assertFalse(self.native.sent)
        self.assertEqual((await self.propose())['id'], task['id'])
        with self.assertRaises(ValueError):
            await self.propose('second')
        await self.wb.task_action(self.room, task['id'], 'approve')
        self.assertEqual(len(self.native.sent), 1)
        result = await self.wb.tool(self.room, 'nova_task', {'task_id': task['id']})
        self.assertIn('helper result', result['output'])
        self.assertNotIn('must-not-forward', result['output'])
        await self.wb.stop(self.room)
        self.assertEqual(self.wb.repo.task(self.room, task['id'])['status'], 'cancelled')
        self.assertEqual(len(self.native.stopped), 1)

    async def test_delegated_turn_only_even_if_session_continues_before_poll(self):
        await self.connect()
        await self.wb.send(self.room, 'Lead this')
        bridge = Mock(bridge_runtime=None)
        bridge.handle = AsyncMock(side_effect=[{'session': {'id': 'native'}}, {'input_id': 'receipt'}])
        bridge.busy.return_value = True  # A different turn is already running.
        bridge.store.input.return_value = {'run_id': 'helper'}
        bridge.store.run_briefs.return_value = [{'id': 'helper', 'status': 'completed'}]
        bridge.snapshot.return_value = {'messages': [
            {'run': 'helper', 'role': 'assistant', 'content': 'x' * 25000},
            {'run': 'helper', 'role': 'assistant', 'content': {
                'text': 'SUCCESS_OK', 'calls': ['private'], 'metadata': {'text': 'private'}}},
            {'run': 'helper', 'role': 'assistant', 'content': {'type': 'tool_use', 'text': 'private'}},
            {'run': 'helper', 'role': 'tool', 'content': 'private'},
            {'run': 'other', 'role': 'assistant', 'content': {'text': 'private'}},
        ]}
        self.wb.native = DesktopNativeAgent(bridge)
        ident = (await self.propose())['id']
        await self.wb.task_action(self.room, ident, 'approve')
        await self.wb.task_action(self.room, ident, 'cancel')
        result = await self.wb.tool(self.room, 'nova_task', {'task_id': ident})
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['output'], ('x' * 25000 + '\nSUCCESS_OK')[-24000:])
        self.assertNotIn('input_id', result)
        self.assertEqual(bridge.handle.await_count, 2)
        bridge.store.input.assert_called_with('native', 'receipt')
        bridge.store.run_briefs.assert_called_with('native', ['helper'])

    async def test_native_terminal_status_never_inferred_from_idle(self):
        await self.connect()
        await self.wb.send(self.room, 'Lead this')
        for status in ('completed', 'cancelled', 'interrupted', 'failed', 'running', None):
            with self.subTest(status=status):
                ident = (await self.propose('req-' + str(status)))['id']
                await self.wb.task_action(self.room, ident, 'approve')
                self.native.active.clear()
                runs = [{'status': status}] if status else []
                with patch.object(self.native, 'snapshot', return_value={'runs': runs}):
                    await self.wb.monitors[ident]
                expected = 'failed' if status in (None, 'running') else status
                self.assertEqual(self.wb.repo.task(self.room, ident)['status'], expected)

    async def test_timeout_serializes_competing_stop(self):
        await self.connect()
        await self.wb.send(self.room, 'Lead this')
        ident = (await self.propose())['id']
        self.wb.TASK_TIMEOUT = 0.01
        stopping = asyncio.Event()
        release = asyncio.Event()

        async def slow_stop(session):
            stopping.set()
            await release.wait()

        with patch.object(self.native, 'stop', side_effect=slow_stop) as stop:
            await self.wb.task_action(self.room, ident, 'approve')
            await asyncio.wait_for(stopping.wait(), 2)
            cancel = asyncio.create_task(self.wb.task_action(self.room, ident, 'cancel'))
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(cancel, 2)
            stop.assert_awaited_once()
        self.assertEqual(self.wb.repo.task(self.room, ident)['status'], 'timed_out')

    async def test_permission_is_room_and_option_scoped(self):
        client = await self.connect()
        permission = asyncio.create_task(client.client_request('session/request_permission', {
            'sessionId': 'provider-session', 'toolCall': {'title': 'Write a file'},
            'options': [{'optionId': 'yes', 'name': 'Allow once', 'kind': 'allow_once'}]}))
        await asyncio.sleep(0)
        ident = self.wb.state(self.room)['permissions'][0]['id']
        with self.assertRaises(ValueError):
            self.wb.approve(self.room, ident, 'unadvertised')
        self.wb.approve(self.room, ident, 'yes')
        self.assertEqual(await permission, {'outcome': {'outcome': 'selected', 'optionId': 'yes'}})
        with self.assertRaises(ValueError):
            await client.client_request('session/request_permission', {'sessionId': 'foreign'})

    async def test_task_scope_and_disabled_assistant(self):
        await self.connect()
        with self.assertRaises(ValueError):
            await self.propose()
        await self.wb.send(self.room, 'Lead')
        task = await self.propose()
        other = self.wb.create('other', self.tmp.name, False)
        with self.assertRaises(ValueError):
            self.wb.repo.task(other, task['id'])
        self.wb.notification(self.room, 'session/update', {'sessionId': 'foreign', 'update': {'secret': True}})
        self.assertNotIn('secret', json.dumps(self.wb.state(self.room)))
        await self.wb.disconnect(self.room)
        self.assertEqual(self.wb.repo.task(self.room, task['id'])['status'], 'cancelled')

    async def test_stdio_mcp_round_trip(self):
        client = await self.connect()
        server = client.calls[-1][1]['mcpServers'][0]
        env = dict(os.environ, **{item['name']: item['value'] for item in server['env']})
        env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'src')
        proc = await asyncio.create_subprocess_exec(
            server['command'], *server['args'], cwd=self.tmp.name, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )

        async def rpc(method, params):
            packet = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}
            proc.stdin.write((json.dumps(packet) + '\n').encode())
            await proc.stdin.drain()
            reply = await asyncio.wait_for(proc.stdout.readline(), 10)
            return json.loads(reply)

        async def tool(name, arguments):
            reply = await rpc('tools/call', {'name': name, 'arguments': arguments})
            return json.loads(reply['result']['content'][0]['text'])

        try:
            await self.wb.send(self.room, 'Lead')
            task = await tool('nova_delegate', {'request_id': 'stdio-1', 'prompt': 'Inspect only'})
            self.assertEqual(task['status'], 'pending')
            self.assertFalse(self.native.sent)
            await self.wb.task_action(self.room, task['id'], 'approve')
            result = await tool('nova_task', {'task_id': task['id']})
            self.assertEqual(result['output'], 'helper result')
            await self.wb.disconnect(self.room)
            self.assertIn('error', await rpc('tools/call', {
                'name': 'nova_task', 'arguments': {'task_id': task['id']},
            }))
        finally:
            if proc.returncode is None:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()


class WorkbenchMigrationTests(unittest.TestCase):
    def test_legacy_tasks_remain_with_original_provider_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'legacy.sqlite'
            db = sqlite3.connect(path)
            try:
                db.executescript("""
                    CREATE TABLE rooms (
                        id TEXT PRIMARY KEY, title TEXT NOT NULL, workspace TEXT NOT NULL,
                        provider_session TEXT, native_session TEXT, assistant INTEGER NOT NULL DEFAULT 0,
                        created REAL NOT NULL);
                    INSERT INTO rooms VALUES ('room', 'Title', 'workspace', 'old-provider', 'native-room', 1, 0);
                    CREATE TABLE tasks (
                        id TEXT PRIMARY KEY, room TEXT NOT NULL, dedup TEXT NOT NULL,
                        prompt TEXT NOT NULL, session TEXT, status TEXT NOT NULL, UNIQUE(room,dedup));
                    INSERT INTO tasks VALUES ('old-task', 'room', 'request', 'Original', 'native-task', 'running');
                """)
            finally:
                db.close()
            repo = Repository(path)
            try:
                old = repo.task_by_request('room', 'old-provider', 'request')
                self.assertEqual((old['id'], old['session'], old['status']),
                                 ('old-task', 'native-task', 'interrupted'))
                self.assertEqual(repo.room('room')['native_session'], 'native-room')
                repo.bind_provider_session('room', 'new-provider', 'old-provider', fresh=True, handoff='')
                repo.add_task('new-task', 'room', 'new-provider', 'request', 'New')
                self.assertEqual(repo.task('room', 'old-task'), old)
                self.assertEqual(repo.task_by_request('room', 'new-provider', 'request')['id'], 'new-task')
            finally:
                repo.close()


class WorkbenchFeatureGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_workbench_disabled_by_default_and_closes_when_toggled_off(self):
        from types import SimpleNamespace
        from nova.desktop import DesktopBridge
        from nova.store.sqlite import Store

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / 'state.db')
            bridge = DesktopBridge(store, SimpleNamespace(home=root), demo=True)
            try:
                listed = await bridge.handle({'op': 'list'})
                self.assertFalse(listed['features']['workbench'])
                with self.assertRaisesRegex(ValueError, 'workbench_disabled'):
                    await bridge.handle({'op': 'workbench_state'})
                self.assertFalse((root / 'workbench.sqlite').exists())
                await bridge.handle({'op': 'save_runtime_options', 'options': {'enable_workbench': True}})
                self.assertTrue((await bridge.handle({'op': 'list'}))['features']['workbench'])
                state = await bridge.handle({'op': 'workbench_state'})
                self.assertEqual(state['rooms'], [])
                self.assertIsNotNone(bridge.workbench)
                await bridge.handle({'op': 'save_runtime_options', 'options': {'enable_workbench': False}})
                self.assertIsNone(bridge.workbench)
                with self.assertRaisesRegex(ValueError, 'workbench_disabled'):
                    await bridge.handle({'op': 'workbench_state'})
            finally:
                await bridge.close()
                store.close()
