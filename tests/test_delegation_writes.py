"""Real filesystem and controller regressions for bounded writable workers."""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.delegation.host import DelegationHost, approval_controller
from nova.tools.registry import Registry

from nova.core.types import ModelReply, ToolCall
from nova.delegation.report import report_page
from nova.delegation.service import DelegationService, ReadonlyProfile, READ_TOOLS
from nova.store.sqlite import Store


class WriteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.store.enqueue(self.session, 'implement')
        self.run = self.store.claim(self.session)
        self.allowed = set(READ_TOOLS) | {'file_write', 'file_patch'}
        self.service = DelegationService(self.store, [ReadonlyProfile('worker', 'fixture')],
                                        parent_tools=lambda _: self.allowed, budget_scope=lambda root: "budget:" + root)

    def create(self, paths=None, mode='file_write'):
        args = {'task': 'implement', 'profile': 'worker', 'mode': mode}
        if paths is not None:
            args['write_paths'] = paths
        step = self.store.start_step(self.run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('p', 'subagent_run', args),)), {})
        call = self.store.calls(self.run)[-1]['id']
        self.store.dispatch(call, may_have_effect=True)
        try:
            record = self.service.create(origin_run_id=self.run, origin_call_id=call, **args)
        except ValueError:
            self.store.result(call, 'failed', 'none', {'rejected': True})
            raise
        self.store.result(call, 'succeeded', 'confirmed', {'created': True})
        return record

    async def execute(self, record, calls, approval_mode='auto'):
        replies = iter([ModelReply(calls=tuple(calls)), ModelReply('done')])
        class Model:
            async def generate(self, request):
                return next(replies)
        controller = self.service.make_controller(record['id'], Model(), approval_mode=approval_mode)
        self.store.finish(self.run, 'completed')
        task = asyncio.create_task(controller.drain())
        return controller, task

    async def wait_for(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(.001)

    async def test_historical_settlement_survives_unbind_or_rebind(self):
        from nova.project.delegation import work_context_for
        from nova.delegation.tools import DelegationTools
        for rebound in (False, True):
            with self.subTest(rebound=rebound):
                project = self.store.create_project(self.root, 'Old project', ['Done'],
                    source='user', reason='Requested')
                self.store.bind_project(self.session, project['id'])
                item = self.store.add_work_item(project['id'], 1, 'Write', ['Done'],
                    source='main', reason='Plan')
                attempt = self.store.claim_work_item(item['id'], 1, 1, owner='worker',
                    session_id=self.session, run_id=self.run, source='main', reason='Delegate')
                record = self.create(['result.txt'])
                self.store.bind_work_delegation(attempt['id'], record['id'])
                if rebound:
                    other = self.store.create_project(self.root, 'New project', ['Done'],
                        source='user', reason='Switch')
                    self.store.bind_project(self.session, other['id'])
                else:
                    self.store.db.execute('DELETE FROM session_projects WHERE session_id=?', (self.session,))
                context = work_context_for(self.store, self.session)
                bridge = DelegationTools(self.store, ReadonlyProfile('worker', 'fixture'), lambda: None, work_context=context)
                if rebound:
                    with self.assertRaisesRegex(ValueError, 'bound project'):
                        context.prepare(attempt['id'], 'file_write')
                else:
                    self.assertNotIn('work_attempt_id', bridge.tools()[0].schema['properties'])
                    with self.assertRaisesRegex(ValueError, 'not configured'):
                        bridge.service.work_context.prepare(attempt['id'], 'file_write')
                parent = Controller(self.store, self.session, SimpleNamespace(), Registry([]))
                parent.active = self.run
                host = DelegationHost(bridge.service, parent, max_workers=1)
                self.addAsyncCleanup(host.aclose, grace=.2)
                model = SimpleNamespace(generate=AsyncMock(return_value=ModelReply('unused')),
                                        aclose=AsyncMock())
                task = host.start_child(record['id'], model)
                host.cancel_child(record['id'])
                await asyncio.gather(task, return_exceptions=True)
                self.assertEqual(self.store.work_attempt(attempt['id'])['state'], 'blocked')
                self.assertEqual(self.store.work_item(item['id'])['state'], 'blocked')

    async def test_cancel_before_worker_start_releases_project_assignment(self):
        project = self.store.create_project(self.root, 'Deliver', ['File exists'],
                                            source='user', reason='Requested')
        item = self.store.add_work_item(project['id'], 1, 'Write', ['File exists'],
                                        source='main', reason='Plan')
        attempt = self.store.claim_work_item(item['id'], 1, 1, owner='worker',
            session_id=self.session, run_id=self.run, source='main', reason='Delegate')
        record = self.create(['result.txt'])
        self.store.bind_work_delegation(attempt['id'], record['id'])
        parent = Controller(self.store, self.session, SimpleNamespace(), Registry([]))
        parent.active = self.run
        from nova.project.delegation import ProjectWorkContext
        self.service.work_context = ProjectWorkContext(self.store)
        host = DelegationHost(self.service, parent, max_workers=1)
        self.addAsyncCleanup(host.aclose, grace=.2)
        model = SimpleNamespace(generate=AsyncMock(return_value=ModelReply('unused')),
                                aclose=AsyncMock())
        task = host.start_child(record['id'], model)
        host.cancel_child(record['id'])
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.store.work_attempt(attempt['id'])['state'], 'blocked')
        self.assertEqual(self.store.work_item(item['id'])['state'], 'blocked')
        self.assertFalse(model.generate.called)

    async def test_host_execution_requires_host_parent_and_explicit_task_grants(self):
        self.allowed.add('code_run')
        with self.assertRaisesRegex(ValueError, 'explicit host'):
            self.create(mode='host_execute')
        self.service.allow_execution = True
        self.allowed.remove('code_run')
        with self.assertRaisesRegex(ValueError, 'parent code_run'):
            self.create(mode='host_execute')
        self.allowed.add('code_run')
        readonly = self.create(mode='readonly')
        self.assertNotIn('code_run', readonly['effective_policy']['tools'])
        with self.assertRaisesRegex(ValueError, 'write_paths'):
            self.create(['anything.txt'], mode='host_execute')
        record = self.create(mode='host_execute')
        self.assertTrue(record['effective_policy']['host_execute'])
        self.service.allow_execution = False
        with self.assertRaisesRegex(ValueError, 'disabled'):
            self.service.make_controller(record['id'], AsyncMock())

    async def test_host_execution_trusted_keeps_builtin_execution_identity(self):
        self.allowed.add('code_run')
        self.service.allow_execution = True
        record = self.create(mode='host_execute')
        self.assertTrue(record['effective_policy']['external_paths'])
        controller, task = await self.execute(record, [ToolCall('exec', 'code_run', {
            'script': "from pathlib import Path; Path('trusted.txt').write_text('reviewed')"})],
            approval_mode='trusted')
        await asyncio.wait_for(task, 5)
        self.assertEqual((self.root / 'trusted.txt').read_text(), 'reviewed')
        self.assertEqual(self.store.calls(controller.last_run)[0]['state'], 'succeeded')

    async def test_host_execution_auto_uses_real_code_run(self):
        self.allowed.add('code_run')
        self.service.allow_execution = True
        record = self.create(mode='host_execute')
        controller, task = await self.execute(record, [ToolCall('exec', 'code_run', {
            'script': "from pathlib import Path; Path('executed.txt').write_text('real'); print('verified')"})])
        await task
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
        self.assertEqual((self.root / 'executed.txt').read_text(), 'real')
        call = self.store.calls(controller.last_run)[0]
        self.assertEqual(call['state'], 'succeeded')
        self.assertIn('verified', call['result_json'])

    async def test_host_execution_approval_denial_and_late_approval_have_no_effect(self):
        self.allowed.add('code_run')
        self.service.allow_execution = True
        record = self.create(mode='host_execute')
        controller, task = await self.execute(record, [ToolCall('exec', 'code_run', {
            'script': "from pathlib import Path; Path('denied.txt').write_text('bad')"})], approval_mode='ask')
        await self.wait_for(lambda: controller.approval is not None or task.done())
        self.assertFalse(task.done())
        ident = controller.approval['id']
        self.assertFalse((self.root / 'denied.txt').exists())
        controller.decide_approval(ident, False)
        await task
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
        with self.assertRaises(ValueError):
            controller.decide_approval(ident, True)
        self.assertFalse((self.root / 'denied.txt').exists())

    async def test_parent_revocation_while_awaiting_execution_approval(self):
        await self.check_execution_revocation(False)

    async def test_host_revocation_while_awaiting_execution_approval(self):
        await self.check_execution_revocation(True)

    async def check_execution_revocation(self, revoke_host):
        self.allowed.add('code_run')
        self.service.allow_execution = True
        record = self.create(mode='host_execute')
        path = 'revoked-' + str(revoke_host) + '.txt'
        controller, task = await self.execute(record, [ToolCall('exec', 'code_run', {
            'script': f"from pathlib import Path; Path({path!r}).write_text('bad')"})],
            approval_mode='ask')
        await self.wait_for(lambda: controller.approval is not None or task.done())
        self.assertFalse(task.done())
        if revoke_host:
            self.service.allow_execution = False
        else:
            self.allowed.remove('code_run')
        controller.decide_approval(controller.approval['id'], True)
        await asyncio.wait_for(task, 5)
        self.assertFalse((self.root / path).exists())
        self.assertNotEqual(self.store.calls(controller.last_run)[0]['state'], 'succeeded')


    async def test_host_execution_cancel_kills_child_tree_but_preserves_prior_effect(self):
        self.allowed.add('code_run')
        self.service.allow_execution = True
        record = self.create(mode='host_execute')
        script = ("import subprocess, sys, time\nfrom pathlib import Path\n"
                  "subprocess.Popen([sys.executable, '-c', \"import time; from pathlib import Path; "
                  "time.sleep(2); Path('late.txt').write_text('leaked')\"])\n"
                  "Path('started.txt').write_text('prior effect')\ntime.sleep(30)\n")
        controller, task = await self.execute(record, [ToolCall('exec', 'code_run', {'script': script})])
        async def cleanup():
            if not task.done():
                controller.stop()
                await asyncio.wait_for(task, 5)
        self.addAsyncCleanup(cleanup)
        await self.wait_for(lambda: (self.root / 'started.txt').exists() or task.done())
        self.assertFalse(task.done())
        controller.stop()
        await asyncio.wait_for(task, 5)
        await asyncio.sleep(2.2)
        self.assertEqual((self.root / 'started.txt').read_text(), 'prior effect')
        self.assertFalse((self.root / 'late.txt').exists())
        self.assertEqual(self.store.run(controller.last_run)['status'], 'needs_review')

    async def test_create_patch_and_scope_are_real_file_effects(self):
        (self.root / 'existing.txt').write_bytes(b'old\r\n')
        record = self.create(['new.txt', 'existing.txt'])
        controller, task = await self.execute(record, [
            ToolCall('a', 'file_write', {'path': 'new.txt', 'content': 'created'}),
            ToolCall('b', 'file_patch', {'path': 'existing.txt', 'old_content': 'old',
                                       'new_content': 'new', 'expected_hash': hashlib.sha256(b'old\r\n').hexdigest()}),
            ToolCall('c', 'file_write', {'path': 'outside.txt', 'content': 'denied'}),
        ])
        await asyncio.wait_for(task, 3)
        self.assertEqual((self.root / 'new.txt').read_text(), 'created')
        self.assertEqual((self.root / 'existing.txt').read_bytes(), b'new\r\n')
        self.assertFalse((self.root / 'outside.txt').exists())
        calls = self.store.calls(controller.last_run)
        self.assertEqual([c['state'] for c in calls], ['succeeded', 'succeeded', 'failed'])
        self.assertIn('outside_worker_write_paths', calls[-1]['result_json'])

    async def test_stale_hash_and_duplicate_create_preserve_original(self):
        (self.root / 'existing.txt').write_text('original')
        record = self.create(['existing.txt'])
        controller, task = await self.execute(record, [
            ToolCall('a', 'file_write', {'path': 'existing.txt', 'content': 'wrong'}),
            ToolCall('b', 'file_write', {'path': 'existing.txt', 'content': 'wrong',
                                       'mode': 'overwrite', 'expected_hash': '0' * 64}),
        ])
        await asyncio.wait_for(task, 3)
        self.assertEqual((self.root / 'existing.txt').read_text(), 'original')
        self.assertEqual([c['state'] for c in self.store.calls(controller.last_run)], ['failed', 'failed'])

    async def test_ask_denial_and_stop_never_write(self):
        record = self.create(['pending.txt'])
        controller, task = await self.execute(record, [
            ToolCall('a', 'file_write', {'path': 'pending.txt', 'content': 'pending'})], 'ask')
        await self.wait_for(lambda: controller.approval is not None)
        self.assertFalse((self.root / 'pending.txt').exists())
        call = controller.approval['id']
        controller.stop()
        await asyncio.wait_for(task, 3)
        with self.assertRaises(ValueError):
            controller.decide_approval(call, True)
        self.assertFalse((self.root / 'pending.txt').exists())

    async def test_trusted_native_write_has_no_manual_wait(self):
        record = self.create(['safe.txt'])
        controller, task = await self.execute(record, [
            ToolCall('a', 'file_write', {'path': 'safe.txt', 'content': 'safe'})], 'trusted')
        await asyncio.wait_for(task, 3)
        self.assertEqual((self.root / 'safe.txt').read_text(), 'safe')

    def test_missing_or_invalid_grants_rejected(self):
        for paths in (None, [], ['../outside']):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                self.create(paths)

    async def test_host_evidence_pages_record_real_effects(self):
        record = self.create(['evidence.txt'])
        worker, task = await self.execute(record, [
            ToolCall('proof', 'file_write', {'path': 'evidence.txt', 'content': 'observed'})])
        await asyncio.wait_for(task, 3)
        chunks, offset = [], 0
        while True:
            page = report_page(self.store, record['id'], view='evidence', offset=offset, limit=97)
            chunks.append(page['text'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        from unittest.mock import patch
        with patch.object(self.store, 'calls', side_effect=AssertionError('cached page rescanned calls')):
            cached = report_page(self.store, record['id'], view='evidence', offset=7, limit=97)
        self.assertEqual(cached['text'], ''.join(chunks)[7:104])
        self.assertEqual(cached['total_chars'], len(''.join(chunks)))
        calls = json.loads(''.join(chunks))
        self.assertEqual(calls[0]['tool'], 'file_write')
        self.assertEqual(calls[0]['state'], 'succeeded')
        self.assertEqual((self.root / 'evidence.txt').read_text(), 'observed')
        self.assertIn('evidence.txt', json.dumps(calls[0]['result']))

    async def test_host_approval_releases_slot_routes_and_rejects_late_decision(self):
        first = self.create(['first.txt'])
        second = self.create(['second.txt'])
        parent = Controller(self.store, self.session, SimpleNamespace(), Registry([]), approval_mode='ask')
        parent.active = self.run
        host = DelegationHost(self.service, parent, max_workers=1, max_requests=1)
        from nova.core.plugins import PluginAssembly, PluginSpec
        parent.plugins = PluginAssembly(parent.tools, (PluginSpec('approval.host', approval_children=lambda: tuple(
            c for key, c in host.controllers.items() if not host.tasks[key].done())),)).install(parent)
        self.addAsyncCleanup(host.aclose, grace=.2)

        def model(path):
            replies = iter([ModelReply(calls=(ToolCall('write', 'file_write',
                            {'path': path, 'content': path}),)), ModelReply('done')])
            return SimpleNamespace(generate=AsyncMock(side_effect=lambda request: next(replies)),
                                   aclose=AsyncMock())

        one = host.start_child(first['id'], model('first.txt'))
        await self.wait_for(lambda: one.done() or host.controllers[first['id']].approval is not None)
        if one.done():
            self.fail(repr(one.exception()) + repr(one.result()))
        two = host.start_child(second['id'], model('second.txt'))
        await self.wait_for(lambda: host.controllers[second['id']].approval is not None)
        c1, c2 = (host.controllers[r['id']] for r in (first, second))
        id1, id2 = c1.approval['id'], c2.approval['id']
        self.assertNotEqual(id1, id2)
        self.assertFalse((self.root / 'first.txt').exists())
        self.assertFalse((self.root / 'second.txt').exists())
        self.assertIs(approval_controller(parent, id2), c2)
        from nova.chat import Conversation
        conversation = Conversation(self.store, parent, lambda _: None)
        self.assertTrue(conversation.submit('/approve ' + id2))
        await asyncio.wait_for(asyncio.shield(two), 3)
        self.assertEqual((self.root / 'second.txt').read_text(), 'second.txt')
        self.assertIsNotNone(c1.approval)
        from nova.desktop import DesktopBridge
        desktop = DesktopBridge(self.store, SimpleNamespace())
        desktop.host.register(parent)
        desktop.tasks[self.session] = one
        with self.assertRaises(ValueError):
            await desktop.handle({'op': 'approve', 'session': self.session,
                                  'id': id2, 'decision': 'once'})
        result = await desktop.handle({'op': 'approve', 'session': self.session,
                                       'id': id1, 'decision': 'deny'})
        self.assertTrue(result['accepted'])
        await asyncio.wait_for(asyncio.shield(one), 3)
        with self.assertRaises(ValueError):
            approval_controller(parent, id1)
        with self.assertRaises(ValueError):
            approval_controller(parent, id2)
        self.assertFalse((self.root / 'first.txt').exists())
        parent.plugins = PluginAssembly(parent.tools, ()).install(parent)
        desktop.tasks.clear()
