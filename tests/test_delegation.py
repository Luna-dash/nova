"""Host authorization and one-engine readonly worker regressions; no live model."""
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, ReadonlyProfile
from nova.store.sqlite import Store


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name) / 'workspace'
        self.workspace.mkdir()
        (self.workspace / 'source.txt').write_text('visible source', encoding='utf-8')
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.parent = self.store.create_session(self.workspace)
        self.store.enqueue(self.parent, 'research')
        self.run = self.store.claim(self.parent)
        self.allowed = set(READ_TOOLS) | {'code_run', 'file_write'}
        self.profile = ReadonlyProfile('research', 'host-model')
        self.service = DelegationService(
            self.store, [self.profile], parent_tools=lambda session: self.allowed,
            budget_scope=lambda root: 'budget:' + root)
        self.args = {'task': 'read source', 'profile': 'research'}
        self.call = self.make_call(self.run, self.args)

    def make_call(self, run, args, tool='subagent_run', dispatch=True):
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('provider', tool, args),)), {})
        call = self.store.calls(run)[-1]['id']
        if dispatch:
            self.store.dispatch(call, may_have_effect=True)
        return call

    def create(self, **overrides):
        return self.service.create(**(dict(origin_run_id=self.run, origin_call_id=self.call,
                                           **self.args) | overrides))

    def release_parent(self):
        self.store.result(self.call, 'succeeded', 'confirmed', {'created': True})
        self.store.finish(self.run, 'completed')

    async def execute(self, record, replies, before_reply=None):
        requests = []

        class Model:
            async def generate(inner, request):
                requests.append(request)
                if before_reply:
                    before_reply(len(requests))
                return replies[len(requests) - 1]

        controller = self.service.make_controller(record['id'], Model())
        self.release_parent()
        await controller.drain()
        return controller, requests, self.store.runs(record['child_session_id'])[0]['id']

    def test_readonly_worker_has_no_unavailable_capability_guidance(self):
        from nova.core.guardrail import TRUSTED_APPROVAL_GUIDANCE
        record = self.create()
        controller = self.service.make_controller(record['id'], object(), approval_mode='trusted')
        frame = controller.request_frame()
        system = frame.prefix.prepend([])[0]['content']['text']
        names = {tool['name'] for tool in frame.tools}
        self.assertNotIn(TRUSTED_APPROVAL_GUIDANCE, system)
        self.assertEqual(controller.approval_mode, 'deny')
        for name in ('memory_search', 'memory_get', 'memory_write', 'history_database', 'request_read_access'):
            self.assertNotIn(name, names)
            self.assertNotIn(name, system)

    def test_unconfigured_project_binding_is_rejected_without_child(self):
        before = self.store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
        with self.assertRaisesRegex(ValueError, 'context is not configured'):
            self.create(work_attempt_id='untrusted-attempt')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], before)

    def test_default_checkpoint_window_is_not_a_hard_budget(self):
        self.assertEqual(self.profile.max_steps, 50)
        self.assertEqual(self.profile.execution_timeout, 600.0)
        self.assertEqual(self.profile.hard_max_steps, 0)
        self.assertEqual(self.profile.hard_timeout, 0)
        record = self.create()
        self.assertEqual(record['profile_snapshot']['max_steps'], 50)
        self.assertEqual(record['profile_snapshot']['execution_timeout'], 600.0)

    def test_frozen_intersection_idempotency_and_no_external_grants(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        self.store.grant_paths(self.parent, {str(outside): 'read'})
        record = self.create()
        self.assertEqual(record['effective_policy']['tools'], sorted(READ_TOOLS))
        self.assertEqual(record['budget_scope_id'], 'budget:' + self.run)
        self.assertEqual(self.store.access_paths(record['child_session_id']), [])
        self.allowed.clear()
        self.assertEqual(self.create(), record)
        self.assertEqual(len(self.store.db.execute('SELECT * FROM delegations').fetchall()), 1)

    def test_invalid_call_or_profile_cannot_create(self):
        for override in ({'task': 'different'}, {'profile': 'missing'},
                         {'origin_run_id': 'missing'}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.create(**override)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM delegations').fetchone()[0], 0)

    def test_empty_grant_and_budget_failure_leave_no_child(self):
        before = self.store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
        self.allowed.clear()
        with self.assertRaises(ValueError):
            self.create()
        self.allowed.add('file_read')
        self.service.budget_scope = lambda root: ''
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], before)

    async def test_worker_reads_but_forged_write_question_and_delegate_cannot_execute(self):
        record = self.create()
        calls = [ToolCall('read', 'file_read', {'path': 'source.txt'}),
                 ToolCall('write', 'code_run', {'code': 'bad'}),
                 ToolCall('delegate', 'subagent_run', self.args)]
        replies = [ModelReply(calls=tuple(calls)),
                   ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'permission?'}),)),
                   ModelReply('Read-only report')]
        controller, requests, run = await self.execute(record, replies)
        self.assertEqual(set(s['name'] for s in requests[0].tools), READ_TOOLS | {'subagent_progress'})
        self.assertEqual(self.store.run(run)['status'], 'completed')
        results = [json.loads(c['result_json']) for c in self.store.calls(run)]
        self.assertIn('visible source', json.dumps(results[0]))
        self.assertEqual([r.get('reason') for r in results[1:]],
                         ['unknown_tool', 'unknown_tool', 'questions_not_allowed'])
        self.assertIsNone(controller.question)
        self.assertEqual(len(self.store.delegation_attempts(record['id'])), 1)

    async def test_revocation_between_model_and_tool_blocks_read(self):
        record = self.create()
        def revoke(n):
            if n == 1:
                self.allowed.remove('file_read')
                self.allowed.remove('code_run')  # Also revoke the alternate filesystem authority.
        _, _, run = await self.execute(record, [
            ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'source.txt'}),)),
            ModelReply('blocked')], revoke)
        result = json.loads(self.store.calls(run)[0]['result_json'])
        self.assertEqual(result['reason'], 'hook_denied')

    def test_changed_profile_and_child_path_grant_fail_closed(self):
        record = self.create()
        self.service.profiles['research'] = ReadonlyProfile('research', 'other-model')
        with self.assertRaises(ValueError):
            self.service.make_controller(record['id'], object())
        self.service.profiles['research'] = self.profile
        self.store.grant_paths(record['child_session_id'], {self.tmp.name: 'read'})
        with self.assertRaises(ValueError):
            self.service.make_controller(record['id'], object())

    async def test_protected_path_cannot_be_read(self):
        self.service.protected_paths = (self.workspace / 'source.txt',)
        record = self.create()
        _, _, run = await self.execute(record, [
            ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'source.txt'}),)),
            ModelReply('blocked')])
        call = self.store.calls(run)[0]
        self.assertNotEqual(call['state'], 'succeeded')
        self.assertNotIn('visible source', call['result_json'])

    async def test_external_grant_added_during_model_pauses_before_read(self):
        record = self.create()
        def expand(n):
            if n == 1:
                self.store.grant_paths(record['child_session_id'], {self.tmp.name: 'read'})
        _, _, run = await self.execute(record, [
            ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'source.txt'}),))], expand)
        self.assertEqual(self.store.run(run)['status'], 'needs_review')
        call = self.store.calls(run)[0]
        self.assertEqual(call['state'], 'not_started')
        self.assertNotIn('visible source', call['result_json'])

    async def test_capability_callback_failure_pauses_before_model(self):
        record = self.create()
        def unavailable(session):
            raise RuntimeError('policy unavailable')
        self.service.parent_tools = unavailable
        _, requests, run = await self.execute(record, [])
        self.assertEqual(requests, [])
        self.assertEqual(self.store.run(run)['status'], 'needs_review')

    async def test_frozen_grant_cannot_expand_after_parent_upgrade(self):
        self.allowed = {'list_files'}
        record = self.create()
        self.allowed.update(READ_TOOLS)
        _, requests, run = await self.execute(record, [
            ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'source.txt'}),)),
            ModelReply('blocked')])
        self.assertEqual([s['name'] for s in requests[0].tools], ['list_files', 'subagent_progress'])
        self.assertEqual(json.loads(self.store.calls(run)[0]['result_json'])['reason'],
                         'unknown_tool')

    def test_non_dispatched_call_and_recursion_rejected(self):
        other = self.make_call(self.run, self.args, dispatch=False)
        with self.assertRaises(ValueError):
            self.create(origin_call_id=other)
        self.store.result(other, 'not_started', 'none', {'reason': 'test_rejected'})
        record = self.create()
        self.release_parent()
        child_run = self.store.claim(record['child_session_id'])
        child_call = self.make_call(child_run, self.args)
        with self.assertRaises(ValueError):
            self.create(origin_run_id=child_run, origin_call_id=child_call)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM delegations').fetchone()[0], 1)

    async def test_explicit_step_limit_stops_worker(self):
        self.service.profiles['research'] = ReadonlyProfile('research', 'offline-model', hard_max_steps=1)
        record = self.create()
        _, requests, run = await self.execute(record, [ModelReply(
            calls=(ToolCall('read', 'file_read', {'path': 'source.txt'}),))])
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.store.calls(run)[0]['state'], 'succeeded')
        self.assertEqual(self.store.run(run)['status'], 'failed')

    async def test_explicit_timeout_cancels_inflight_model(self):
        import asyncio
        self.service.profiles['research'] = ReadonlyProfile(
            'research', 'offline-model', hard_timeout=.1)
        record = self.create()
        cancelled = asyncio.Event()
        class Model:
            async def generate(inner, request):
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
        controller = self.service.make_controller(record['id'], Model())
        self.release_parent()
        await asyncio.wait_for(controller.drain(), 5)
        self.assertTrue(cancelled.is_set())
        run = self.store.runs(record['child_session_id'])[0]['id']
        self.assertEqual(self.store.run(run)['status'], 'failed')
        self.assertEqual(self.store.calls(run), [])

    async def test_step_checkpoints_force_report_and_continue_same_run(self):
        self.service.profiles['research'] = ReadonlyProfile('research', 'fixture', max_steps=1)
        record = self.create()
        replies = [
            ModelReply(calls=(ToolCall('read1', 'file_read', {'path': 'source.txt'}),)),
            # A worker cannot research or finish while its report is due.
            ModelReply(calls=(ToolCall('denied', 'file_read', {'path': 'source.txt'}),)),
            ModelReply('premature completion'),
            ModelReply('another premature completion'),
            ModelReply(calls=(ToolCall('progress1', 'subagent_progress', {'text':
                'Read source.txt; evidence source.txt:1; remaining: verify result; next: read again.'}),)),
            ModelReply(calls=(ToolCall('read2', 'file_read', {'path': 'source.txt'}),)),
            ModelReply(calls=(ToolCall('progress2', 'subagent_progress', {'text':
                'Verified source.txt:1; all evidence collected; next: final report.'}),)),
            ModelReply('completed: verified source.txt:1'),
        ]
        _, requests, run = await self.execute(record, replies)
        self.assertEqual(len(requests), len(replies))
        self.assertEqual(self.store.run(run)['status'], 'completed')
        self.assertEqual(len(self.store.runs(record['child_session_id'])), 1)
        self.assertEqual(len(self.store.delegation_attempts(record['id'])), 1)
        calls = self.store.calls(run)
        self.assertEqual(calls[1]['state'], 'not_started')
        self.assertEqual(json.loads(calls[1]['result_json'])['reason'], 'hook_denied')
        self.assertEqual([c['state'] for c in calls if c['tool_name'] == 'subagent_progress'],
                         ['succeeded', 'succeeded'])
        self.assertIn('hook_context', str(requests[2].messages))
        messages = self.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE run_id=? AND kind='run.checkpoint'", (run,)).fetchone()[0]
        self.assertGreater(messages, 1)

    async def test_time_checkpoint_does_not_cancel_inflight_model(self):
        import asyncio
        self.service.profiles['research'] = ReadonlyProfile(
            'research', 'fixture', execution_timeout=.01)
        record = self.create()
        requests, cancelled = [], []

        class Model:
            async def generate(inner, request):
                requests.append(request)
                if len(requests) == 1:
                    try:
                        await asyncio.sleep(.04)
                    except asyncio.CancelledError:
                        cancelled.append(True)
                        raise
                    return ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'source.txt'}),))
                if len(requests) == 2:
                    return ModelReply(calls=(ToolCall('report', 'subagent_progress',
                                                      {'text': 'source.txt:1 read; next: conclude.'}),))
                return ModelReply('completed: source.txt:1')

        controller = self.service.make_controller(record['id'], Model())
        self.release_parent()
        await asyncio.wait_for(controller.drain(), 2)
        run = self.store.runs(record['child_session_id'])[0]['id']
        self.assertEqual(cancelled, [])
        self.assertEqual(self.store.run(run)['status'], 'completed')
        payload = self.store.db.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND kind='run.checkpoint'", (run,)).fetchone()
        self.assertIn('elapsed', json.loads(payload[0])['reasons'])
        self.assertEqual(len(self.store.runs(record['child_session_id'])), 1)

    def test_profile_limit_validation(self):
        for kwargs in ({'max_steps': True}, {'execution_timeout': float('nan')},
                       {'execution_timeout': 0}, {'tool_batch_chars': -1},
                       {'hard_max_steps': True}, {'hard_max_steps': -1},
                       {'hard_timeout': float('inf')}, {'hard_timeout': -1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                ReadonlyProfile('r', 'm', **kwargs)
