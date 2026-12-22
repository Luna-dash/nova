"""Product bridge regressions: real Store/Controller, synthetic models only."""
from plugin_fixture import PluginSpec, hook_bindings
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from model_fixture import write_config
from nova.core.controller import Controller
from nova.core.hooks import HookRegistry
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.delegation.service import ReadonlyProfile
from nova.delegation.tools import DelegationTools, configured_delegation
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool
from nova.tools.workspace import workspace_tools


class ProductBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(self.directory.name)
        self.bridge = None
        self.task = None
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.worker = SimpleNamespace(generate=AsyncMock(side_effect=self.worker_reply), aclose=AsyncMock())

    async def asyncTearDown(self):
        self.release.set()
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.bridge:
            await self.bridge.finish_run()
        self.store.close()
        self.directory.cleanup()

    async def worker_reply(self, request):
        self.started.set()
        await self.release.wait()
        return ModelReply('worker report')

    def setup_parent(self, script, **limits):
        self.bridge = DelegationTools(self.store, ReadonlyProfile('readonly', 'fixture'),
                                      lambda: self.worker, **limits)
        hooks = HookRegistry()
        parent = Controller(self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=script)), Registry([*workspace_tools(),
                                      Tool('barrier', self.barrier, may_have_effect=False)]), timeout=5, plugins=(*((self.bridge,)), PluginSpec('test.feature', hooks=hook_bindings(hooks))))
        self.parent = parent
        parent.send('research')
        self.task = asyncio.create_task(parent.drain())
        return parent

    async def barrier(self, args, ctx):
        await self.started.wait()
        return {}

    async def test_guidance_and_schema_expose_only_two_capabilities(self):
        self.setup_parent(lambda request: ModelReply('done'))
        await self.task
        tools = self.bridge.tools()
        self.assertEqual([t.name for t in tools], ['subagent_run', 'subagent_send', 'subagent_wait', 'subagent_stop'])
        tool = tools[0]
        guidance = ' '.join(tool.guidance)
        properties = tool.schema['properties']
        self.assertEqual(properties['mode']['enum'], ['readonly', 'writable'])
        self.assertEqual(properties['role']['enum'], ['research', 'general'])
        self.assertIn('background', properties)
        self.assertNotIn('write_paths', properties)
        self.assertNotIn('host_execute', tool.description + guidance)
        self.assertNotIn('mode=file_write', guidance)
        for text in ('role=research', 'role=general', 'directory_context', 'background=false'):
            self.assertIn(text, guidance)
        self.assertNotIn('work_attempt_id', properties)
        for text in ('work_attempt_id', 'baseline只传真实Git提交哈希或引用本身'):
            self.assertNotIn(text, tool.description + guidance)

    async def test_work_context_controls_both_schema_and_native_guidance(self):
        for context, available in ((None, False), (SimpleNamespace(allows_binding=False), False),
                                   (SimpleNamespace(allows_binding=True), True)):
            with self.subTest(available=available, context=context):
                bridge = DelegationTools(self.store, ReadonlyProfile('readonly', 'fixture'),
                                         lambda: self.worker, work_context=context)
                tool = bridge.tools()[0]
                text = tool.description + ' '.join(tool.guidance)
                self.assertEqual('work_attempt_id' in tool.schema['properties'], available)
                for term in ('work_attempt_id', 'baseline只传真实Git提交哈希或引用本身'):
                    self.assertEqual(term in text, available)

    async def test_completed_workers_release_capacity_beyond_old_creation_limit(self):
        self.worker.generate = AsyncMock(return_value=ModelReply('completed'))
        launched = 0
        final_capacity = {}

        async def script(request):
            nonlocal launched
            if self.bridge.capacity()['active']:
                return ModelReply(calls=(ToolCall(f'wait-{launched}', 'subagent_wait', {}),))
            if launched == 34:
                final_capacity.update(self.bridge.capacity())
                return ModelReply('all 34 tasks collected')
            launched += 1
            return ModelReply(calls=(ToolCall(f'launch-{launched}', 'subagent_run',
                                             {'task': f'branch {launched}'}),))

        self.setup_parent(script, max_pending=1)
        # Isolate admission from the independent context-size ceiling.
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        self.parent.context_manager = ContextManager(
            self.store, self.session, budget=ContextBudget(
                window=2000000, prepare=1500000, trigger=1600000, target=1000000))
        self.parent.timeout = 90
        await asyncio.wait_for(self.task, 95)
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'completed')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM delegations').fetchone()[0], 34)
        self.assertIsNone(final_capacity['remaining_creations'])
        self.assertEqual(final_capacity['available_slots'], 1)

    async def test_progress_wakes_parent_while_original_worker_continues(self):
        from dataclasses import replace
        worker_requests, observed = [], []
        release = asyncio.Event()

        async def worker(request):
            worker_requests.append(request)
            if len(worker_requests) == 1:
                return ModelReply(calls=(ToolCall('read', 'list_files', {'path': '.'}),))
            if len(worker_requests) == 2:
                return ModelReply(calls=(ToolCall('progress', 'subagent_progress',
                                  {'text': 'EVIDENCE-READY: directory inspected; next verify.'}),))
            await release.wait()
            return ModelReply('completed: evidence verified')

        self.worker.generate = AsyncMock(side_effect=worker)
        phase = 0

        async def script(request):
            nonlocal phase
            phase += 1
            if phase == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run',
                                                 {'task': 'inspect', 'background': True}),))
            if 'EVIDENCE-READY' in str(request.messages):
                if not observed:
                    self.assertEqual(self.bridge.capacity()['active'], 1)
                    observed.append(True)
                    release.set()
            if self.bridge.capacity()['active']:
                return ModelReply(calls=(ToolCall(f'wait-{phase}', 'subagent_wait', {}),))
            return ModelReply('parent completed')

        self.setup_parent(script)
        profile = replace(self.bridge.profile, max_steps=1)
        self.bridge.profile = profile
        self.bridge.service.profiles[profile.id] = profile
        await asyncio.wait_for(self.task, 5)
        self.assertEqual(observed, [True])
        ident = self.store.db.execute('SELECT id FROM delegations').fetchone()[0]
        record = self.store.delegation(ident)
        self.assertEqual(len(self.store.runs(record['child_session_id'])), 1)
        self.assertEqual(self.store.runs(record['child_session_id'])[0]['status'], 'completed')
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'completed')

    async def test_off_blocks_direct_launch_and_send(self):
        bridge = DelegationTools(self.store, ReadonlyProfile('readonly', 'fixture'),
                                 lambda: self.worker, mode='off')
        for method, args in [(bridge.launch, {}), (bridge.send, {})]:
            with self.assertRaisesRegex(ValueError, 'disabled'):
                await method(args, SimpleNamespace())

    async def test_full_capacity_retry_reuses_worker_without_model_allocation(self):
        async def script(request):
            if self.parent.model.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run',
                    {'task': 'Inspect evidence', 'background': True}),))
            ident = next(iter(self.bridge.host.tasks))
            link = self.store.delegation(ident)
            ctx = SimpleNamespace(run_id=self.parent.active, call_id=link['origin_call_id'])
            with patch.object(self.bridge, 'model_factory', side_effect=AssertionError('duplicate model')):
                result = await self.bridge.launch({'task': 'Inspect evidence', 'background': True}, ctx)
            self.assertEqual(ident, result['delegation_id'])
            self.assertIsNone(result['capacity']['remaining_creations'])
            self.assertEqual(int(self.bridge.host.tasks[ident].done()),
                             result['capacity']['available_slots'])
            with self.assertRaises(ValueError):
                await self.bridge.launch({'task': 'Different'}, ctx)
            self.release.set()
            await asyncio.gather(*self.bridge.host.tasks.values())
            return ModelReply('done')
        self.setup_parent(script, max_pending=1, mode='auto')
        await asyncio.wait_for(self.task, 3)
        self.assertEqual('completed', self.store.run(self.store.latest_run_id(self.session))['status'])

    async def test_start_failure_is_durable_inspectable_and_idempotent(self):
        from nova.delegation.host import DelegationHost
        from nova.delegation.report import report_page

        async def script(request):
            if self.parent.model.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run', {'task': 'Inspect evidence'}),))
            ident = next(iter(self.bridge.host.tasks))
            link = self.store.delegation(ident)
            ctx = SimpleNamespace(run_id=self.parent.active, call_id=link['origin_call_id'])
            with patch.object(self.bridge, 'model_factory', side_effect=AssertionError('duplicate model')):
                result = await self.bridge.launch({'task': 'Inspect evidence'}, ctx)
            self.assertEqual(result['status'], 'failed')
            self.assertTrue(result['execution_done'])
            self.assertTrue(result['project_settled'])
            self.assertNotIn('settled', result)
            self.assertIsNotNone(link['closed_seq'])
            row = self.store.db.execute('SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (ident,)).fetchone()
            self.assertEqual(self.store.input(link['child_session_id'], row['input_id'])['state'], 'rejected')
            page = report_page(self.store, ident)
            self.assertEqual(page['status'], 'failed')
            self.assertIn('controller construction failed', page['reason'])
            joined = await self.bridge.host.wait(ident)
            self.assertEqual(joined[0]['status'], 'failed')
            self.assertEqual(self.store.delegation_attempts(ident), [])
            self.assertEqual(self.worker.generate.await_count, 0)
            self.worker.aclose.assert_awaited_once()
            return ModelReply('done')

        errors = []
        async def checked_script(request):
            try:
                return await script(request)
            except Exception:
                import traceback
                errors.append(traceback.format_exc())
                raise
        with patch.object(DelegationHost, 'start_child', side_effect=ValueError('controller construction failed')):
            self.setup_parent(checked_script, max_pending=1)
            await asyncio.wait_for(self.task, 3)
        self.assertEqual(errors, [])
        self.assertEqual(self.store.runs(self.session)[0]['status'], 'completed')

    async def test_host_facts_once_and_rebuilt_after_trim(self):
        requests = []
        async def script(request):
            requests.append(request)
            if len(requests) < 3:
                if len(requests) == 2:
                    records = self.store.context_records(self.parent.active)
                    self.store.publish_context(self.session, 0, records,
                                               'Historical inspection completed.', {})
                return ModelReply(calls=(ToolCall('read' + str(len(requests)), 'list_files', {}),))
            return ModelReply('done')
        self.setup_parent(script, mode='auto')
        await asyncio.wait_for(self.task, 3)
        run = self.store.latest_run_id(self.session)
        decisions = [__import__('json').loads(r[0]) for r in self.store.db.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND kind='hook_decision'", (run,))]
        facts = [d for d in decisions if d['policy'] == 'delegation.facts']
        self.assertEqual(['Inject', 'Pass', 'Inject'], [d['decision'] for d in facts])

    async def test_model_answers_two_workers_without_user_authority(self):
        resumed = []
        async def worker(request):
            # Each worker asks once, then receives its correlated answer.
            tool_answers = [m for m in request.messages if m.get('role') == 'tool']
            if not tool_answers:
                return ModelReply(calls=(ToolCall('ask', 'ask_user', {
                    'question': 'Which relative path?', 'candidates': ['src', 'tests']}),))
            resumed.append(request)
            return ModelReply('completed after answer')
        self.worker.generate.side_effect = worker
        async def parent(request):
            if self.parent.model.generate.await_count == 1:
                return ModelReply(calls=tuple(ToolCall('launch' + str(i), 'subagent_run', {
                    'task': 'Inspect path ' + str(i)}) for i in range(2)))
            await self.started.wait()
            return ModelReply('done')
        # Do not share the worker's readiness signal with the parent gate.
        self.setup_parent(parent)
        async with asyncio.timeout(3):
            while not self.bridge.host or len(self.bridge.host.controllers) < 2 or not all(
                    self.bridge.host.questions(i) for i in self.bridge.host.controllers):
                await asyncio.sleep(.001)
        host = self.bridge.host
        idents = list(host.controllers)
        ctx = SimpleNamespace(run_id=self.parent.active, call_id='send')
        questions = {i: host.questions(i)[0] for i in idents}
        for ident in idents:
            sent = await self.bridge.send({'delegation_id': ident, 'text': 'Use src'}, ctx)
            self.assertTrue(sent['questions'])
            self.assertIn('do not answer', sent['hint'])
            self.assertFalse(host.controllers[ident].question.get('answered', False))
        # Even if question mail has already been read, wait must not deadlock.
        self.parent.acknowledge_changes()
        waiting = await asyncio.wait_for(self.bridge.wait({}, ctx), .5)
        self.assertEqual(waiting['reason'], 'awaiting_answer')
        self.assertEqual(len(waiting['workers']), 2)
        with self.assertRaises(ValueError):
            await self.bridge.answer({'delegation_id': idents[0],
                                      'envelope_id': questions[idents[1]]['envelope_id'], 'text': 'src'}, ctx)
        for n, ident in enumerate(idents):
            q = questions[ident]
            args = {'delegation_id': ident, 'envelope_id': q['envelope_id']}
            args.update({'text': 'src'} if n == 0 else {'option_id': q['options'][0]['id']})
            ctx.call_id = 'answer' + str(n)
            first = await self.bridge.answer(args, ctx)
            self.assertEqual(first, await self.bridge.answer(args, ctx))
            if n == 0:
                self.assertTrue(host.questions(idents[1]))
        await asyncio.wait_for(host.wait(), 3)
        self.assertEqual(len(resumed), 2)
        for ident in idents:
            child = host.controllers[ident]
            run = self.store.latest_run_id(child.session)
            applied = [row for row in self.store.applied_run_inputs(child.session, run)
                       if row['kind'] == 'answer']
            self.assertEqual(len(applied), 1)
            payload = json.loads(applied[0]['payload_json'])
            self.assertEqual(payload['origin'], 'delegator')
            self.assertEqual(payload['text'], 'src')
            with self.assertRaises(ValueError):
                await self.bridge.answer({'delegation_id': ident,
                                          'envelope_id': questions[ident]['envelope_id'], 'text': 'late'}, ctx)
        for request in resumed:
            results = [m for m in request.messages if m.get('role') == 'tool']
            self.assertIn('delegator', json.dumps(results))
            self.assertIn('peer_data_not_user_permission', json.dumps(results))
        self.started.set()
        await asyncio.wait_for(self.task, 3)

    async def test_model_answer_rejects_stopped_worker(self):
        host, ident, question = await self.open_question()
        ctx = SimpleNamespace(run_id=self.parent.active, call_id='answer')
        host.cancel_child(ident)
        with self.assertRaises(ValueError):
            await self.bridge.answer({'delegation_id': ident, 'envelope_id': question['envelope_id'],
                                      'text': 'src'}, ctx)
        self.started.set()
        await asyncio.wait_for(self.task, 3)
        child = host.controllers[ident]
        run = self.store.latest_run_id(child.session)
        self.assertFalse(any(row['kind'] == 'answer' for row in self.store.applied_run_inputs(child.session, run)))

    async def test_host_mediated_question_answer_and_closed_rejection(self):
        self.worker.generate.side_effect = [
            ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which target?'}),)),
            ModelReply('answered report')]
        self.setup_parent(self.launch_and_wait)
        async with asyncio.timeout(3):
            while not self.bridge.host or not any(self.bridge.host.questions(i) for i in self.bridge.host.controllers):
                await asyncio.sleep(0.001)
        host = self.bridge.host
        ident = next(iter(host.controllers))
        q = host.questions(ident)[0]
        with self.assertRaises(ValueError):
            host.answer(ident, 'wrong', 'target A', 'bad')
        first = host.answer(ident, q['envelope_id'], 'target A', 'receipt')
        self.assertEqual(first, host.answer(ident, q['envelope_id'], 'target A', 'receipt'))
        with self.assertRaises(ValueError):
            host.answer(ident, q['envelope_id'], 'target B', 'receipt')
        self.assertEqual([], host.questions(ident))
        self.started.set()
        self.release.set()
        await asyncio.wait_for(self.task, 3)
        self.assertIsNone(self.bridge.host)
        with self.assertRaises(ValueError):
            host.answer(ident, q['envelope_id'], 'late', 'late')
        self.assertEqual(2, self.worker.generate.await_count)
        rows = self.store.db.execute("SELECT * FROM mailbox_envelopes WHERE kind='answer'").fetchall()
        self.assertEqual(1, len(rows))
        self.assertEqual(q['envelope_id'], rows[0]['correlation_id'])
        answer_input = self.store.input(rows[0]['target_session_id'], rows[0]['input_id'])
        self.assertEqual('applied', answer_input['state'])
        child_session = rows[0]['target_session_id']
        duplicates = self.store.db.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id=? AND role='user' AND content_json LIKE '%target A%'",
            (child_session,)).fetchone()[0]
        self.assertEqual(1, duplicates)


    async def open_question(self):
        self.worker.generate.side_effect = [
            ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which target?'}),)),
            ModelReply('answered report')]
        self.setup_parent(self.launch_and_wait)
        async with asyncio.timeout(3):
            while not self.bridge.host or not any(self.bridge.host.questions(i) for i in self.bridge.host.controllers):
                await asyncio.sleep(0.001)
        host = self.bridge.host
        ident = next(iter(host.controllers))
        return host, ident, host.questions(ident)[0]

    async def assert_answer_retry_completes(self, host, ident, question):
        child = host.controllers[ident]
        self.assertFalse(child.question.get('answered', False))
        self.assertEqual(question['id'], host.questions(ident)[0]['id'])
        self.assertEqual(0, self.store.db.execute(
            "SELECT COUNT(*) FROM inputs WHERE session_id=? AND kind='answer'", (child.session,)).fetchone()[0])
        first = host.answer(ident, question['envelope_id'], 'target A', 'retry')
        self.assertEqual(first, host.answer(ident, question['envelope_id'], 'target A', 'retry'))
        self.started.set()
        await asyncio.wait_for(self.task, 3)
        self.assertEqual(2, self.worker.generate.await_count)
        self.assertEqual(1, self.store.db.execute(
            "SELECT COUNT(*) FROM inputs WHERE session_id=? AND kind='answer'", (child.session,)).fetchone()[0])
        self.assertEqual(1, self.store.db.execute(
            "SELECT COUNT(*) FROM mailbox_envelopes WHERE correlation_id=? AND kind='answer'",
            (question['envelope_id'],)).fetchone()[0])
        self.assertEqual(1, self.store.db.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id=? AND role='user' AND content_json LIKE '%target A%'",
            (child.session,)).fetchone()[0])

    async def test_answer_forwarding_event_failure_can_retry(self):
        host, ident, question = await self.open_question()
        original = self.store._event

        def fail(session, run, kind, payload):
            if kind == 'mailbox_answer_forwarded':
                raise OSError('forward event failed')
            return original(session, run, kind, payload)

        with patch.object(self.store, '_event', side_effect=fail):
            with self.assertRaises(OSError):
                host.answer(ident, question['envelope_id'], 'target A', 'retry')
        await self.assert_answer_retry_completes(host, ident, question)

    async def test_answer_applied_update_failure_can_retry(self):
        import sqlite3
        host, ident, question = await self.open_question()
        self.store.db.execute("""CREATE TEMP TRIGGER fail_answer_applied BEFORE UPDATE OF applied_seq ON inputs
            WHEN NEW.id IN (SELECT input_id FROM mailbox_envelopes WHERE kind='answer')
            BEGIN SELECT RAISE(ABORT, 'applied update failed'); END""")
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'applied update failed'):
                host.answer(ident, question['envelope_id'], 'target A', 'retry')
        finally:
            self.store.db.execute('DROP TRIGGER fail_answer_applied')
        await self.assert_answer_retry_completes(host, ident, question)

    async def test_answer_outer_rollback_can_retry(self):
        host, ident, question = await self.open_question()
        with self.assertRaisesRegex(OSError, 'outer failed'):
            with self.store.transaction():
                host.answer(ident, question['envelope_id'], 'target A', 'retry')
                raise OSError('outer failed')
        await self.assert_answer_retry_completes(host, ident, question)

    async def test_answer_commit_failure_can_retry(self):
        import sqlite3
        host, ident, question = await self.open_question()

        def deny_commit(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == 'COMMIT':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.store.db.set_authorizer(deny_commit)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                host.answer(ident, question['envelope_id'], 'target A', 'retry')
        finally:
            self.store.db.set_authorizer(None)
        await self.assert_answer_retry_completes(host, ident, question)

    async def test_cli_question_display_and_targeted_answer(self):
        from nova.chat import Conversation
        host, ident, question = await self.open_question()
        output = []
        chat = Conversation(self.store, self.parent, output.append)
        await chat.poll()
        await chat.poll()
        self.assertEqual(1, sum(line.startswith('[subagent question]') for line in output))
        with self.assertRaises(ValueError):
            chat.submit('/subanswer missing')
        self.assertTrue(chat.submit(f"/subanswer {ident} {question['envelope_id']} README"))
        await asyncio.wait_for(host.wait(ident), 2)
        self.assertEqual([], host.questions(ident))
        self.assertTrue(any('answer accepted' in line for line in output))
        self.started.set()
        await asyncio.wait_for(self.task, 3)

    async def test_question_stop_expires_envelope_and_rejects_answer(self):
        host, ident, question = await self.open_question()
        host.cancel_child(ident)
        await asyncio.wait_for(host.wait(ident), 2)
        self.assertEqual([], host.questions(ident))
        with self.assertRaises(ValueError):
            host.answer(ident, question['envelope_id'], 'late', 'late')
        row = self.store.db.execute('SELECT expires_at FROM mailbox_envelopes WHERE input_id=?',
                                    (question['envelope_id'],)).fetchone()
        self.assertEqual(0, row['expires_at'])
        self.assertEqual(1, self.worker.generate.await_count)
        self.started.set()
        await asyncio.wait_for(self.task, 3)

    def run_call(self):
        return ModelReply(calls=(ToolCall('launch', 'subagent_run',
                                               {'task': 'inspect', 'background': True}),))

    async def launch_and_wait(self, request):
        n = self.parent.model.generate.await_count
        if n == 1:
            return self.run_call()
        if n == 2:
            return ModelReply(calls=(ToolCall('barrier', 'barrier', {}),))
        if n == 3:
            return ModelReply(calls=(ToolCall('wait', 'subagent_wait', {}),))
        return ModelReply('parent done')

    async def test_launch_wait_report_and_cleanup(self):
        self.setup_parent(self.launch_and_wait)
        await asyncio.wait_for(self.started.wait(), 2)
        self.release.set()
        await asyncio.wait_for(self.task, 3)
        record = self.store.db.execute('SELECT id FROM delegations').fetchone()
        self.assertIsNotNone(record)
        self.assertIsNotNone(self.store.delegation(record['id'])['closed_seq'])
        self.assertIsNone(self.bridge.host)
        self.assertIsNone(self.parent.model_slots)
        self.worker.aclose.assert_awaited_once()
        messages = self.store.messages(self.parent.last_run)
        self.assertIn('worker report', json.dumps(messages))

    async def test_discover_closed_worker_and_read_from_later_parent_run(self):
        self.setup_parent(self.launch_and_wait)
        await asyncio.wait_for(self.started.wait(), 2)
        self.release.set()
        await asyncio.wait_for(self.task, 3)
        origin_run = self.parent.last_run
        page = self.store.context_find(self.session, run_id=origin_run,
                                       tool_name='subagent_run', query='inspect', limit=1)
        record = page['records'][0]
        self.assertEqual(record['state'], 'closed')
        self.assertEqual(record['read']['tool'], 'subagent_wait')
        self.assertEqual(record['read']['view'], 'output')
        self.assertLessEqual(len(record['summary']), 240)
        ident = record['read']['delegation_id']
        self.assertEqual(record['record_id'], ident)
        next_page = self.store.context_find(self.session, run_id=origin_run,
                                            tool_name='subagent_run', query='inspect',
                                            limit=1, cursor=page['next_cursor'])
        self.assertNotEqual(next_page['records'][0]['record_id'], ident)

        # A fresh bridge reads persisted results; no worker or active host is needed.
        with Store(self.root / 'state.db') as reopened:
            reader = DelegationTools(reopened, ReadonlyProfile('readonly', 'fixture'),
                                     lambda: self.worker)
            reopened.enqueue(self.session, 'read the earlier result')
            later = reopened.claim_next(self.session).run_id
            self.assertNotEqual(later, origin_run)
            ctx = ToolContext(self.root, asyncio.Event(), run_id=later)
            report = await reader.report({'delegation_id': ident, 'limit': 6}, ctx)
            self.assertEqual(report['text'], 'worker')
            self.assertEqual(report['next_offset'], 6)
            rest = await reader.report({'delegation_id': ident, 'offset': 6}, ctx)
            self.assertEqual(report['text'] + rest['text'], 'worker report')
            evidence = await reader.report({'delegation_id': ident, 'view': 'evidence'}, ctx)
            self.assertEqual(json.loads(evidence['text']), [])
            self.assertIsNone(reader.host)

            # Historical readability does not grant control of the old worker.
            with self.assertRaises(ValueError):
                await reader.stop({'delegation_id': ident}, ctx)
            reopened.finish(later, 'completed')
            foreign = reopened.create_session(self.root)
            reopened.enqueue(foreign, 'unrelated')
            claim = reopened.claim_next(foreign)
            self.assertEqual(claim.status, 'claimed')
            foreign_run = claim.run_id
            self.assertEqual(reopened.context_find(foreign, query='inspect')['records'], [])
            foreign_ctx = ToolContext(self.root, asyncio.Event(), run_id=foreign_run)
            with self.assertRaisesRegex(ValueError, 'another parent session'):
                await reader.report({'delegation_id': ident}, foreign_ctx)
            reopened.finish(foreign_run, 'completed')

    async def test_send_and_stop_owned_worker(self):
        async def script(request):
            n = self.parent.model.generate.await_count
            if n == 1:
                return self.run_call()
            if n == 2:
                return ModelReply(calls=(ToolCall('barrier', 'barrier', {}),))
            ident = next(iter(self.bridge.host.tasks))
            if n == 3:
                return ModelReply(calls=(ToolCall('send', 'subagent_send',
                                                       {'delegation_id': ident, 'text': 'new fact'}),))
            if n == 4:
                return ModelReply(calls=(ToolCall('stop', 'subagent_stop', {'delegation_id': ident}),))
            return ModelReply('done')
        self.setup_parent(script)
        await asyncio.wait_for(self.task, 3)
        row = self.store.db.execute("SELECT * FROM mailbox_envelopes WHERE kind='message'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(self.store.run(self.parent.last_run)['status'], 'completed')
        self.worker.aclose.assert_awaited_once()

    async def test_parent_stop_settles_workers(self):
        self.setup_parent(self.launch_and_wait)
        await asyncio.wait_for(self.started.wait(), 2)
        self.parent.stop()
        await asyncio.wait_for(self.task, 3)
        self.assertIsNone(self.bridge.host)
        self.worker.aclose.assert_awaited_once()
        active = self.store.db.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0]
        self.assertEqual(active, 0)

    async def test_before_finish_keeps_parent_alive_until_wait(self):
        async def script(request):
            n = self.parent.model.generate.await_count
            if n == 1:
                return self.run_call()
            if n == 2:
                return ModelReply(calls=(ToolCall('barrier', 'barrier', {}),))
            if n == 3:
                return ModelReply('premature finish')
            self.assertIn('subagent_wait', json.dumps(request.messages))
            self.release.set()
            return ModelReply(calls=(ToolCall('wait', 'subagent_wait', {}),)) if n == 4 else ModelReply('done')
        self.setup_parent(script)
        await asyncio.wait_for(self.task, 3)
        self.assertGreaterEqual(self.parent.model.generate.await_count, 5)
        self.assertEqual(self.store.run(self.parent.last_run)['status'], 'completed')

    async def test_user_input_interrupts_wait_without_stopping_worker(self):
        async def script(request):
            n = self.parent.model.generate.await_count
            if n == 1:
                return self.run_call()
            if n == 2:
                return ModelReply(calls=(ToolCall('wait-first', 'subagent_wait', {}),))
            if n == 3:
                self.assertFalse(next(iter(self.bridge.host.tasks.values())).done())
                self.release.set()
                return ModelReply(calls=(ToolCall('wait-again', 'subagent_wait', {}),))
            return ModelReply('done')
        from nova.delegation.host import DelegationHost
        waiting = asyncio.Event()
        original_wait = DelegationHost.wait

        async def observed_wait(host, *idents):
            waiting.set()
            return await original_wait(host, *idents)

        with patch.object(DelegationHost, 'wait', observed_wait):
            self.setup_parent(script)
            await asyncio.wait_for(waiting.wait(), 2)
            self.parent.send('Please focus on architecture', steer=True)
            await asyncio.wait_for(self.task, 3)
        messages = self.store.messages(self.parent.last_run)
        wait_result = next(item['content']['result'] for item in messages
                           if item['role'] == 'tool' and item['content']['call_id'] == 'wait-first')
        self.assertTrue(wait_result['interrupted'])
        self.assertTrue(any(item['role'] == 'user' and item['content'] == 'Please focus on architecture'
                            for item in messages))
        self.assertEqual(self.store.run(self.parent.last_run)['status'], 'completed')

    async def test_scope_and_close_guards(self):
        self.setup_parent(self.launch_and_wait)
        await asyncio.wait_for(self.started.wait(), 2)
        ident = next(iter(self.bridge.host.tasks))
        with self.assertRaises(ValueError):
            self.bridge._scope(SimpleNamespace(run_id='foreign-run'))
        with self.assertRaises(ValueError):
            self.bridge._owned(SimpleNamespace(run_id=self.parent.active), 'foreign-link')
        with self.assertRaises(ValueError):
            self.store.close_delegation(ident)
        policy = self.store.delegation(ident)['effective_policy']
        self.assertEqual(set(policy['tools']), {'list_files', 'file_read', 'search_text'})
        self.assertFalse(policy['write'])
        self.assertFalse(policy['delegate'])
        self.release.set()
        await asyncio.wait_for(self.task, 3)
        seq = self.store.delegation(ident)['closed_seq']
        self.store.close_delegation(ident)
        self.assertEqual(self.store.delegation(ident)['closed_seq'], seq)
        with self.assertRaises(ValueError):
            self.store.send_delegation_message(ident, source_run_id=self.parent.last_run,
                                               kind='message', text='late', dedup_key='late')

    async def test_failed_report_still_releases_worker_and_parent_state(self):
        self.release.set()
        original = self.store.send_delegation_message

        def fail_report(ident, **kwargs):
            if kwargs['kind'] == 'result':
                raise ValueError('report storage failed')
            return original(ident, **kwargs)

        with patch.object(self.store, 'send_delegation_message', side_effect=fail_report):
            self.setup_parent(self.launch_and_wait)
            with self.assertRaises(ExceptionGroup) as caught:
                await asyncio.wait_for(self.task, 2)
        self.assertIn('report storage failed', str(caught.exception.exceptions[0]))
        self.worker.aclose.assert_awaited_once()
        self.assertIsNone(self.bridge.host)
        self.assertIsNone(self.parent.model_slots)
        self.assertIsNone(self.parent.active)
        self.assertFalse(self.parent._draining)
        ident = self.store.db.execute('SELECT id FROM delegations').fetchone()['id']
        self.assertIsNone(self.store.delegation(ident)['closed_seq'])

    async def test_pending_mail_wait_recovers_finalization_without_model_rerun(self):
        waiting = asyncio.Event()
        resume = asyncio.Event()

        async def script(request):
            if self.parent.model.generate.await_count == 1:
                return self.run_call()
            waiting.set()
            await resume.wait()
            return ModelReply('parent done')

        self.setup_parent(script)
        await asyncio.wait_for(waiting.wait(), 2)
        ident = next(iter(self.bridge.host.tasks))
        host = self.bridge.host
        ctx = SimpleNamespace(run_id=self.parent.active)
        with patch.object(host.settlement, 'settle', side_effect=ValueError('settlement unavailable')):
            self.release.set()
            await asyncio.wait_for(host.wait(ident), 2)
            state = await self.bridge.inspect({'delegation_id': ident}, ctx)
            self.assertIn('settlement unavailable', state['workers'][0]['finalization']['errors']['settled'])
            self.assertTrue(state['workers'][0]['execution_done'])
            self.assertFalse(state['workers'][0]['project_settled'])
            self.assertNotIn('settled', state['workers'][0])
            self.assertTrue(state['workers'][0]['finalization']['delivered'])
            self.assertTrue(self.store.pending_mailbox(ctx.run_id))
        recovered = await self.bridge.wait({'delegation_id': ident}, ctx)
        self.assertTrue(recovered['interrupted'])
        self.assertTrue(recovered['workers'][0]['project_settled'])
        self.assertNotIn('settled', recovered['workers'][0])
        self.assertEqual(recovered['workers'][0]['finalization']['errors'], {})
        self.assertEqual(self.worker.generate.await_count, 1)
        resume.set()
        await asyncio.wait_for(self.task, 3)
        self.assertIsNotNone(self.store.delegation(ident)['closed_seq'])

    async def test_cli_modes_and_off_does_not_resolve_model(self):
        self.assertIsNone(configured_delegation(SimpleNamespace(
            subagent_mode='off', subagent_model='missing', config_dir='missing'), self.store))
        with self.assertRaisesRegex(ValueError, 'requires --subagent-model'):
            configured_delegation(SimpleNamespace(subagent_mode='auto'), self.store)
        with self.assertRaisesRegex(ValueError, 'Invalid subagent mode'):
            configured_delegation(SimpleNamespace(subagent_mode='explicit'), self.store)
        config = write_config(self.root / 'mode-config')
        bridge = configured_delegation(SimpleNamespace(
            config_dir=config, subagent_model='main', subagent_mode='auto'), self.store)
        self.assertEqual(bridge.mode, 'auto')
        policy = bridge.tools()[0].guidance
        self.assertIn('可自主委派也可按用户明确要求直接启动', policy[0])
        self.assertIn('优先委派', policy[0])
        self.assertIn('role=research', policy[1])
        self.assertIn('role=general', policy[1])
        self.assertNotIn('mode=file_write', policy[1])
        self.assertNotIn('mode=host_execute', policy[1])
        self.assertIn('不含命令执行', policy[1])
        with self.assertRaisesRegex(ValueError, 'Invalid subagent mode'):
            configured_delegation(SimpleNamespace(subagent_mode='invalid'), self.store)

    async def test_shared_deadline_stops_running_and_queued_workers(self):
        observed = {}

        async def script(request):
            n = self.parent.model.generate.await_count
            if n == 1:
                return ModelReply(calls=(
                    ToolCall('spawn1', 'subagent_run',
                             {'task': 'independent evidence 1', 'background': True}),
                    ToolCall('spawn2', 'subagent_run',
                             {'task': 'independent evidence 2', 'background': True}),
                ))
            if n == 2:
                deadline = self.bridge.deadline
                await self.bridge.inspect({}, SimpleNamespace(run_id=self.parent.active))
                self.assertEqual(self.bridge.deadline, deadline)
                return ModelReply(calls=(ToolCall('join', 'subagent_wait', {}),))
            await self.bridge.host.wait()
            ctx = SimpleNamespace(run_id=self.parent.active, call_id='late')
            self.assertTrue(self.bridge.capacity()['budget_exhausted'])
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                await self.bridge.launch({'task': 'late'}, ctx)
            ident = next(iter(self.bridge.host.tasks))
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                await self.bridge.send({'delegation_id': ident, 'text': 'late'}, ctx)
            observed['reports'] = [await self.bridge.report({'delegation_id': i}, ctx)
                                   for i in self.bridge.host.tasks]
            return ModelReply('parent can still integrate')

        self.setup_parent(script, run_timeout=1.0, max_workers=1)
        await asyncio.wait_for(self.task, 15)
        self.assertIn('reports', observed, dict(self.store.run(self.store.latest_run_id(self.session))))
        self.assertEqual(len(observed['reports']), 2)
        for report in observed['reports']:
            self.assertEqual(report['reason'], 'delegation_budget_exhausted')
            self.assertEqual(report['completion'], 'partial')
        run = self.store.latest_run_id(self.session)
        self.assertEqual(self.store.run(run)['status'], 'completed')
        events = self.store.db.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND kind='delegation_budget_exhausted'",
            (run,)).fetchall()
        self.assertEqual(len(events), 1)
        self.assertEqual(len(json.loads(events[0][0])['affected']), 2)
        self.assertIsNone(self.bridge.deadline)
        self.assertIsNone(self.bridge._budget_timer)
        self.assertFalse(self.bridge.budget_exhausted)
        self.assertFalse(self.bridge.host)

    async def test_inspection_does_not_start_budget(self):
        async def script(request):
            ctx = SimpleNamespace(run_id=self.parent.active)
            await self.bridge.inspect({}, ctx)
            self.assertIsNone(self.bridge.deadline)
            self.assertIsNone(self.bridge._budget_timer)
            return ModelReply('no delegation necessary')
        self.setup_parent(script)
        await asyncio.wait_for(self.task, 2)

    async def test_budget_audit_failure_is_reported_after_workers_and_resources_settle(self):
        release_parent = asyncio.Event()

        async def expire_after_worker_started(bridge):
            await self.started.wait()
            bridge._exhaust_budget()

        async def script(request):
            if self.parent.model.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('spawn', 'subagent_run',
                                                {'task': 'Inspect evidence'}),))
            await release_parent.wait()
            return ModelReply('stopped')

        with patch.object(DelegationTools, '_expire_budget', expire_after_worker_started), \
                patch.object(self.store, 'delegation_budget_exhausted',
                          side_effect=ValueError('budget audit failed')):
            self.setup_parent(script, run_timeout=0.05)
            while self.bridge._budget_timer is None:
                await asyncio.sleep(0)
            timer = self.bridge._budget_timer
            self.assertTrue(await asyncio.wait_for(self.started.wait(), 1))
            with self.assertRaisesRegex(ValueError, 'budget audit failed'):
                await timer
            # Cancellation is enforced even if the audit transaction fails.
            await self.bridge.host.wait()
            with self.assertRaises(ExceptionGroup) as caught:
                await self.bridge.finish_run()
            self.assertIn('budget audit failed', str(caught.exception.exceptions))
            self.assertIsNone(self.bridge.host)
            self.assertIsNone(self.bridge._budget_timer)
            release_parent.set()
            self.parent.stop()
            await asyncio.wait_for(self.task, 2)

    async def test_invalid_shared_time_budget_is_rejected(self):
        for value in (True, 0, -1, float('inf'), float('nan'), '300'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                DelegationTools(self.store, ReadonlyProfile('readonly', 'test'),
                                lambda: self.worker, run_timeout=value)

    async def test_configuration_is_explicit_and_snapshot_is_frozen(self):
        self.assertIsNone(configured_delegation(SimpleNamespace(), self.store))
        config = write_config(self.root / 'config')
        bridge = configured_delegation(SimpleNamespace(config_dir=config, subagent_model='main'), self.store)
        with patch('nova.model.adapters.make_adapter') as make_adapter:
            # Later edits must not silently change the worker's selected model.
            (config / 'models.toml').write_text('invalid toml [', encoding='utf-8')
            bridge.model_factory()
            self.assertEqual(make_adapter.call_args.args[0].model_id, 'main-model')
            self.assertEqual(bridge.model_spec.model_id, 'main-model')
            self.assertEqual(bridge.model_spec, make_adapter.call_args.args[0])
