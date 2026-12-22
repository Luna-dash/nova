"""Desktop delegation uses real Store/Controller and synthetic model traffic."""
from plugin_fixture import PluginSpec, feature, hook_bindings
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from model_fixture import write_config
from nova.core.controller import Controller
from nova.core.hooks import HookRegistry
from nova.core.types import ModelReply, ToolCall
from nova.desktop import DesktopBridge
from nova.desktop_delegation import saved_spec, saved_mode
from nova.delegation.service import ReadonlyProfile
from nova.delegation.tools import DelegationTools
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class DesktopDelegationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(self.root)
        self.config = self.root / 'config'
        write_config(self.config)
        self.desktop = DesktopBridge(self.store, SimpleNamespace(config_dir=self.config), demo=True)
        self.release = asyncio.Event()
        self.started = asyncio.Event()

    async def asyncTearDown(self):
        self.release.set()
        await self.desktop.close()
        self.store.close()
        self.tmp.cleanup()

    async def request(self, op, **kwargs):
        return await self.desktop.handle(dict(op=op, session=self.session, **kwargs))

    async def check_active_visibility(self, count, *, block=False, prior_history=False):
        ordinal = 0

        def factory():
            nonlocal ordinal
            ordinal += 1
            number = ordinal
            calls = 0

            async def generate(request):
                nonlocal calls
                calls += 1
                if block:
                    self.started.set()
                    await self.release.wait()
                if number <= 2 and not block and calls == 1:
                    return ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which file?'}),))
                return ModelReply('report ' + str(number))

            return SimpleNamespace(generate=AsyncMock(side_effect=generate), aclose=AsyncMock())

        delegate = DelegationTools(self.store, ReadonlyProfile('readonly', 'fixture'), factory,
                                   max_requests=3 if block else 2)
        hooks = HookRegistry()
        launches = 0

        async def parent_reply(request):
            nonlocal launches
            if launches < count:
                launches += 1
                return ModelReply(calls=(ToolCall('launch-' + str(launches), 'subagent_run',
                                                {'task': 'inspect ' + str(launches), 'background': True}),))
            if any(not task.done() for task in delegate.host.tasks.values()):
                return ModelReply(calls=(ToolCall('wait-' + str(parent.model.generate.await_count),
                                                'subagent_wait', {}),))
            return ModelReply('finished')

        parent = Controller(self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_reply)), Registry(workspace_tools()), timeout=90, plugins=(*((delegate,)), PluginSpec('test.feature', hooks=hook_bindings(hooks))))
        self.desktop.host.register(parent)
        parent.send('inspect many files')
        self.desktop.host.start(self.session, capture_errors=True)

        def fail_visibility(reason):
            host = delegate.host
            states = {ident: task.done() for ident, task in host.tasks.items()} if host else {}
            parent_task = self.desktop.tasks.get(self.session)
            parent_done = parent_task.done() if parent_task is not None else None
            parent_exc = ('cancelled' if parent_task is not None and parent_task.cancelled()
                          else repr(parent_task.exception()) if parent_done else None)
            self.fail(f"{reason}: expected={count}, child_tasks_done={states}, "
                      f"parent_done={parent_done}, parent_exc={parent_exc}")

        if block:
            try:
                async with asyncio.timeout(90):
                    while not delegate.host or len(delegate.host.tasks) < count or not self.started.is_set():
                        parent_task = self.desktop.tasks.get(self.session)
                        if parent_task is not None and parent_task.done():
                            fail_visibility("Visibility failed fast")
                        await asyncio.sleep(.01)
            except TimeoutError:
                fail_visibility("Visibility timed out")
            rows = (await self.request('snapshot'))['subagents']['children']
            self.assertEqual(len(rows), count)
            self.assertTrue(all(row['active'] for row in rows))
            self.assertEqual({row['status'] for row in rows}, {'running', 'queued'})
            queued = next(row for row in rows if row['status'] == 'queued')
            self.assertTrue((await self.request('subagent_stop', delegation_id=queued['id']))['accepted'])
            stopped = next(row for row in (await self.request('snapshot'))['subagents']['children']
                           if row['id'] == queued['id'])
            self.assertEqual(stopped['status'], 'cancelled')
            self.assertFalse(stopped['active'])
            self.assertEqual([], self.store.delegation_attempts(queued['id']))
            self.release.set()
            await asyncio.wait_for(self.desktop.tasks[self.session], 90)
            rows = (await self.request('snapshot'))['subagents']['children']
            self.assertEqual(len(rows), 20)
            self.assertFalse(any(row['active'] for row in rows))
            return
        try:
            async with asyncio.timeout(90):
                while True:
                    host = delegate.host
                    if host and len(host.tasks) == count:
                        waiting = list(host.tasks)[:2]
                        if all(host.questions(ident) for ident in waiting) and all(
                                task.done() for ident, task in host.tasks.items() if ident not in waiting):
                            break
                    parent_task = self.desktop.tasks.get(self.session)
                    if parent_task is not None and parent_task.done():
                        fail_visibility("Visibility failed fast")
                    await asyncio.sleep(.01)
        except TimeoutError:
            fail_visibility("Visibility timed out")
        rows = (await self.request('snapshot'))['subagents']['children']
        self.assertEqual({row['id'] for row in rows if row['active']}, set(waiting))
        self.assertEqual(sum(not row['active'] for row in rows), 20 if prior_history else min(20, count - 2))
        self.assertEqual(len(rows), len({row['id'] for row in rows}))
        current_rows = [row for row in rows if row['parent_run'] == parent.active]
        self.assertEqual([row['task'] for row in current_rows],
                         ['inspect ' + str(i) for i in range(count, max(2, count - 20), -1)] +
                         ['inspect 2', 'inspect 1'])
        self.assertTrue(all(self.store.run(row['parent_run'])['session_id'] == self.session for row in rows))
        if prior_history:
            self.assertEqual(len({row['parent_run'] for row in rows}), 2)
        for ident in waiting:
            row = next(row for row in rows if row['id'] == ident)
            self.assertEqual(row['status'], 'waiting')
            receipt = await self.request('subagent_answer', delegation_id=ident,
                                         question_id=row['questions'][0]['envelope_id'],
                                         text='a.py', dedup_key='visibility-' + ident)
            self.assertTrue(receipt['accepted'])
        await asyncio.wait_for(self.desktop.tasks[self.session], 90)
        rows = (await self.request('snapshot'))['subagents']['children']
        self.assertEqual(len(rows), 20)
        self.assertFalse(any(row['active'] or row['questions'] for row in rows))
        self.assertTrue(all(row['report'] for row in rows))

    async def test_active_questions_survive_21_children(self):
        await self.check_active_visibility(21)

    async def test_all_32_running_and_queued_children_are_visible_and_cancellable(self):
        await self.check_active_visibility(32, block=True)

    async def test_active_children_with_history_across_parent_runs_and_sessions(self):
        await self.check_active_visibility(32)
        first_parent = self.desktop.controllers[self.session].active
        self.assertIsNone(first_parent)
        # Releasing the old host retains durable history but no old live actions.
        await self.request('select_subagent_model', profile=None)
        other = self.store.create_session(self.root)
        current = self.session
        self.session = other
        await self.check_active_visibility(21)
        self.session = current
        await self.check_active_visibility(21, prior_history=True)
        rows = (await self.request('snapshot'))['subagents']['children']
        self.assertEqual(len(rows), 20)
        self.assertEqual(len({row['parent_run'] for row in rows}), 1)
        self.assertTrue(all(self.store.run(row['parent_run'])['session_id'] == current for row in rows))

    async def test_selection_private_frozen_disabled_and_reopened(self):
        self.assertEqual((await self.request('snapshot'))['subagents'],
                         {'selection': None, 'mode': 'auto', 'follow_main': True,
                          'explicit_follow_main': False,
                          'default_model': None, 'global_default_model': None,
                          'children': []})
        from nova.model.profiles import load_model_config
        profile = next(iter(load_model_config(self.config).models))
        await self.request('select_subagent_model', profile=profile)
        frozen = saved_spec(self.store, self.session)
        self.assertEqual(frozen['profile_id'], profile)
        payload = json.dumps(await self.request('snapshot'))
        for private in ('base_url', 'credential', 'api_key', 'spec_json'):
            self.assertNotIn(private, payload)
        event = self.store.session_events(self.session)[-1]
        self.assertNotIn('base_url', str(event))
        with self.assertRaises(ValueError):
            await self.request('select_subagent_model', profile='absent')
        self.assertEqual(saved_spec(self.store, self.session), frozen)
        (self.config / 'models.toml').write_text('', encoding='utf-8')
        other = Store(self.root / 'state.db')
        try:
            self.assertEqual(saved_spec(other, self.session), frozen)
        finally:
            other.close()
        self.store.enqueue(self.session, 'queued')
        with self.assertRaises(ValueError):
            await self.request('select_subagent_model', profile=None)

    async def test_selection_releases_idle_controller_and_can_disable(self):
        model = SimpleNamespace(aclose=AsyncMock())
        parent = Controller(self.store, self.session, model, Registry())
        self.desktop.host.register(parent)
        await self.request('select_subagent_model', profile='main')
        model.aclose.assert_awaited_once()
        self.assertNotIn(self.session, self.desktop.controllers)
        await self.request('select_subagent_mode', mode='off')
        self.assertEqual(saved_spec(self.store, self.session)['profile_id'], 'main')
        self.assertEqual(saved_mode(self.store, self.session), 'off')
        # Passing profile=None clears explicit override back to follow_main.
        await self.request('select_subagent_model', profile=None)
        self.assertIsNone(saved_spec(self.store, self.session))
        self.assertTrue((await self.request('snapshot'))['subagents']['follow_main'])

    async def test_modes_preserve_model_reopen_and_validate(self):
        # Switching modes works out-of-the-box without picking a separate subagent model (follows main).
        await self.request('select_subagent_mode', mode='auto')
        self.assertEqual(saved_mode(self.store, self.session), 'auto')
        self.assertTrue((await self.request('snapshot'))['subagents']['follow_main'])
        await self.request('select_subagent_model', profile='main')
        self.assertEqual(saved_mode(self.store, self.session), 'auto')
        frozen = saved_spec(self.store, self.session)
        for mode in ('off', 'auto'):
            await self.request('select_subagent_mode', mode=mode)
            self.assertEqual((await self.request('snapshot'))['subagents']['mode'], mode)
            self.assertEqual(saved_spec(self.store, self.session), frozen)
        for bad_mode in ('unknown', 'explicit'):
            with self.assertRaises(ValueError):
                await self.request('select_subagent_mode', mode=bad_mode)
        other = Store(self.root / 'state.db')
        try:
            self.assertEqual(saved_mode(other, self.session), 'auto')
            self.assertEqual(saved_spec(other, self.session), frozen)
        finally:
            other.close()
        self.store.enqueue(self.session, 'queued')
        with self.assertRaises(ValueError):
            await self.request('select_subagent_mode', mode='off')
        self.assertEqual(saved_mode(self.store, self.session), 'auto')

    async def test_legacy_model_snapshot_normalizes_to_auto(self):
        await self.request('select_subagent_model', profile='main')
        frozen = saved_spec(self.store, self.session)
        self.store.db.execute('UPDATE session_delegation_settings SET spec_json=? WHERE session_id=?',
                              (json.dumps(frozen), self.session))
        self.assertEqual(saved_mode(self.store, self.session), 'auto')
        self.assertEqual(saved_spec(self.store, self.session), frozen)
        # Legacy explicit rows in existing state.db also normalize cleanly to auto on read.
        self.store.db.execute('UPDATE session_delegation_settings SET spec_json=? WHERE session_id=?',
                              (json.dumps({'mode': 'explicit', 'model': frozen}), self.session))
        self.assertEqual(saved_mode(self.store, self.session), 'auto')
        await self.request('select_subagent_mode', mode='off')
        self.assertEqual(saved_spec(self.store, self.session), frozen)
        await self.request('select_subagent_model', profile='main')
        self.assertEqual(saved_mode(self.store, self.session), 'off')

    async def test_selection_rejects_active_run_without_live_task(self):
        self.store.enqueue(self.session, 'active')
        run = self.store.claim(self.session)
        with self.assertRaises(ValueError):
            await self.request('select_subagent_model', profile='main')
        self.store.finish(run, 'cancelled', 'test complete')

    async def test_real_runtime_composition_uses_session_selection(self):
        from nova.app import build_parser
        from nova.config import parse_args
        parser, model_parsers = build_parser()
        args = parse_args(parser, model_parsers, [
            '--home', str(self.root / 'home'), '--config-dir', str(self.config),
            'run', '--prompt', 'test', '--subagent-model', 'missing-profile'])
        args.no_context_notes = True
        args.memory_review_enabled = False
        self.desktop.demo = False
        self.desktop.args = args
        await self.request('select_subagent_model', profile='main')
        from nova.model.context_optimizer import resolve_context_optimizer
        optimizer = resolve_context_optimizer('off')
        model = SimpleNamespace(generate=AsyncMock(return_value=ModelReply('done')),
                                aclose=AsyncMock(), context_optimizer=optimizer)
        with patch('nova.desktop.make_model', return_value=model):
            await self.request('send', text='research')
            await asyncio.wait_for(self.desktop.tasks[self.session], 5)
        ctrl = self.desktop.controllers[self.session]
        self.assertIsNotNone(feature(ctrl, 'subagents'))
        self.assertEqual(feature(ctrl, 'subagents').profile.model_profile, 'main')
        self.assertIn('subagent_run', [s['name'] for s in ctrl.tools.schemas(include_deferred=True)])
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'completed')
        await self.request('select_subagent_model', profile=None)
        disabled = SimpleNamespace(generate=AsyncMock(return_value=ModelReply('done')), aclose=AsyncMock())
        with patch('nova.desktop.make_model', return_value=disabled):
            await self.request('send', text='ordinary')
            await asyncio.wait_for(self.desktop.tasks[self.session], 5)
        ctrl = self.desktop.controllers[self.session]
        self.assertIsNone(feature(ctrl, 'subagents'))
        self.assertNotIn('subagent_run', [s['name'] for s in ctrl.tools.schemas(include_deferred=True)])

    async def start_worker(self, reply=None):
        async def worker_reply(request):
            self.started.set()
            await self.release.wait()
            return ModelReply('worker report')
        self.worker = SimpleNamespace(generate=AsyncMock(side_effect=reply or worker_reply), aclose=AsyncMock())
        delegate = DelegationTools(self.store, ReadonlyProfile('readonly', 'fixture'), lambda: self.worker)
        hooks = HookRegistry()
        async def parent_reply(request):
            if parent.model.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run', {'task': 'inspect'}),))
            if any(not task.done() for task in delegate.host.tasks.values()):
                n = parent.model.generate.await_count
                return ModelReply(calls=(ToolCall(f'wait-{n}', 'subagent_wait', {}),))
            return ModelReply('parent finished')
        parent = Controller(self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_reply)), Registry(workspace_tools()), timeout=90, plugins=(*((delegate,)), PluginSpec('test.feature', hooks=hook_bindings(hooks))))
        self.desktop.host.register(parent)
        parent.send('research')
        self.desktop.host.start(self.session, capture_errors=True)
        await asyncio.wait_for(self.started.wait(), 2)
        return (await self.request('snapshot'))['subagents']['children'][0]

    async def test_question_snapshot_targeted_answer_and_historical_report(self):
        calls = 0

        async def worker_reply(request):
            nonlocal calls
            calls += 1
            self.started.set()
            if calls == 1:
                return ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which file?'}),))
            return ModelReply('answer received')

        child = await self.start_worker(worker_reply)
        async with asyncio.timeout(3):
            while not child.get('questions'):
                await asyncio.sleep(0.001)
                child = (await self.request('snapshot'))['subagents']['children'][0]
        self.assertEqual('waiting', child['status'])
        q = child['questions'][0]
        with self.assertRaises(ValueError):
            await self.request('subagent_answer', delegation_id=child['id'],
                               question_id='wrong', text='README', dedup_key='bad')
        receipt = await self.request('subagent_answer', delegation_id=child['id'],
                                     question_id=q['envelope_id'], text='README', dedup_key='answer')
        self.assertTrue(receipt['accepted'])
        await asyncio.wait_for(self.desktop.tasks[self.session], 3)
        child = (await self.request('snapshot'))['subagents']['children'][0]
        self.assertFalse(child['active'])
        self.assertEqual([], child['questions'])
        self.assertIn('answer received', child['report'])
        self.assertEqual(2, calls)

    async def test_candidate_option_answer_forwards_selected_option(self):
        seen = []

        async def worker_reply(request):
            seen.append(request)
            self.started.set()
            if len(seen) == 1:
                return ModelReply(calls=(ToolCall('ask', 'ask_user', {
                    'question': 'Which target?', 'candidates': ['Alpha', 'Beta']}),))
            return ModelReply('answer received')

        child = await self.start_worker(worker_reply)
        async with asyncio.timeout(3):
            while not child.get('questions'):
                await asyncio.sleep(0.001)
                child = (await self.request('snapshot'))['subagents']['children'][0]
        question = child['questions'][0]
        self.assertEqual(['Alpha', 'Beta'], [option['label'] for option in question['options']])
        with self.assertRaisesRegex(ValueError, 'one option or provide text'):
            await self.request('subagent_answer', delegation_id=child['id'],
                               question_id=question['envelope_id'], text='Alpha',
                               option_id='1', dedup_key='both')
        with self.assertRaisesRegex(ValueError, 'Unknown option'):
            await self.request('subagent_answer', delegation_id=child['id'],
                               question_id=question['envelope_id'],
                               option_id='9', dedup_key='bad-option')
        receipt = await self.request('subagent_answer', delegation_id=child['id'],
                                     question_id=question['envelope_id'],
                                     option_id='2', dedup_key='option')
        self.assertTrue(receipt['accepted'])
        await asyncio.wait_for(self.desktop.tasks[self.session], 3)
        row = self.store.db.execute(
            "SELECT payload_json FROM inputs WHERE kind='answer' ORDER BY rowid DESC LIMIT 1").fetchone()
        payload = json.loads(row[0])
        self.assertEqual('Beta', payload['text'])
        self.assertEqual('2', payload['selected_option_id'])
        self.assertIn('selected_option_id', json.dumps(seen[-1].messages))
        retry = dict(delegation_id=child['id'], question_id=question['envelope_id'],
                     option_id='2', dedup_key='option')
        self.assertEqual(receipt, await self.request('subagent_answer', **retry))
        with self.assertRaises(ValueError):
            await self.request('subagent_answer', **dict(retry, option_id='1'))
        with self.assertRaises(ValueError):
            await self.request('subagent_answer', **dict(retry, option_id=None, text='Beta'))


    async def test_candidate_option_failure_releases_question_for_retry(self):
        async def worker_reply(request):
            self.started.set()
            if self.worker.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('ask', 'ask_user', {
                    'question': 'Which target?', 'candidates': ['Alpha', 'Beta']}),))
            return ModelReply('answer received')

        child = await self.start_worker(worker_reply)
        async with asyncio.timeout(3):
            while not child.get('questions'):
                await asyncio.sleep(0.001)
                child = (await self.request('snapshot'))['subagents']['children'][0]
        question = child['questions'][0]
        body = dict(delegation_id=child['id'], question_id=question['envelope_id'],
                    option_id='2', dedup_key='option-retry')
        event = self.store._event

        def fail_forward(session, run, kind, payload):
            if kind == 'mailbox_answer_forwarded':
                raise OSError('forwarding failed')
            return event(session, run, kind, payload)

        with patch.object(self.store, '_event', side_effect=fail_forward):
            with self.assertRaisesRegex(OSError, 'forwarding failed'):
                await self.request('subagent_answer', **body)
        snapshot = await self.request('snapshot')
        self.assertEqual(question['id'], snapshot['subagents']['children'][0]['questions'][0]['id'])
        self.assertTrue((await self.request('subagent_answer', **body))['accepted'])
        await asyncio.wait_for(self.desktop.tasks[self.session], 3)
        self.assertEqual('completed', (await self.request('snapshot'))['subagents']['children'][0]['status'])
        self.assertEqual(1, self.store.db.execute(
            "SELECT COUNT(*) FROM inputs WHERE kind='answer'").fetchone()[0])

    async def test_answer_failure_keeps_question_visible_and_same_key_retry_completes(self):
        async def worker_reply(request):
            self.started.set()
            if self.worker.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which file?'}),))
            return ModelReply('answer received')

        child = await self.start_worker(worker_reply)
        async with asyncio.timeout(3):
            while not child.get('questions'):
                await asyncio.sleep(0.001)
                child = (await self.request('snapshot'))['subagents']['children'][0]
        question = child['questions'][0]
        body = dict(delegation_id=child['id'], question_id=question['envelope_id'],
                    text='target A', dedup_key='desktop-retry')
        event = self.store._event

        def fail_forward(session, run, kind, payload):
            if kind == 'mailbox_answer_forwarded':
                raise OSError('forwarding failed')
            return event(session, run, kind, payload)

        with patch.object(self.store, '_event', side_effect=fail_forward):
            with self.assertRaisesRegex(OSError, 'forwarding failed'):
                await self.request('subagent_answer', **body)
        snapshot = await self.request('snapshot')
        self.assertEqual(question['id'], snapshot['subagents']['children'][0]['questions'][0]['id'])
        self.assertTrue((await self.request('subagent_answer', **body))['accepted'])
        await asyncio.wait_for(self.desktop.tasks[self.session], 3)
        self.assertEqual('completed', (await self.request('snapshot'))['subagents']['children'][0]['status'])
        self.assertEqual(1, self.store.db.execute(
            "SELECT count(*) FROM inputs WHERE kind='answer'").fetchone()[0])

    async def test_close_while_question_waits_reopen_rejects_stale_answer(self):
        async def ask(request):
            self.started.set()
            return ModelReply(calls=(ToolCall('ask', 'ask_user', {'question': 'Which file?'}),))

        child = await self.start_worker(ask)
        async with asyncio.timeout(3):
            while not child.get('questions'):
                await asyncio.sleep(0.001)
                child = (await self.request('snapshot'))['subagents']['children'][0]
        question = child['questions'][0]['envelope_id']
        await asyncio.wait_for(self.desktop.close(), 3)
        self.worker.aclose.assert_awaited_once()
        self.assertEqual(1, self.worker.generate.await_count)
        row = self.store.db.execute('SELECT expires_at FROM mailbox_envelopes WHERE input_id=?',
                                    (question,)).fetchone()
        self.assertEqual(0, row['expires_at'])
        reopened_store = Store(self.root / 'state.db')
        history = DesktopBridge(reopened_store, SimpleNamespace(), demo=True)
        try:
            child = history.snapshot(self.session)['subagents']['children'][0]
            self.assertFalse(child['active'])
            self.assertEqual([], child['questions'])
            with self.assertRaises(ValueError):
                await history.handle(dict(op='subagent_answer', session=self.session,
                                          delegation_id=child['id'], question_id=question,
                                          text='stale', dedup_key='stale'))
            self.assertEqual({}, history.tasks)
            self.assertEqual(1, self.worker.generate.await_count)
        finally:
            await history.close()
            reopened_store.close()

    async def start_question(self, worker_reply):
        child = await self.start_worker(worker_reply)
        async with asyncio.timeout(3):
            while not child.get('questions'):
                await asyncio.sleep(0.001)
                child = (await self.request('snapshot'))['subagents']['children'][0]
        return child, child['questions'][0]

    async def test_maximum_legal_question_survives_mailbox_and_answer(self):
        question_text = '\\' * 10000
        labels = [f'{n:02}' + '\x02' * 998 for n in range(12)]

        async def ask(_):
            self.started.set()
            if self.worker.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('large', 'ask_user', {
                    'question': question_text, 'candidates': labels}),))
            return ModelReply('done')

        child, question = await self.start_question(ask)
        self.assertEqual(question['text'], question_text)
        self.assertEqual([o['label'] for o in question['options']], labels)
        envelope = self.store.input(self.session, question['envelope_id'])
        payload = json.loads(envelope['payload_json'])['text']
        self.assertGreater(len(payload), 16000)
        self.assertEqual(json.loads(payload)['text'], question_text)
        result = await self.request('subagent_answer', delegation_id=child['id'],
                                    question_id=question['envelope_id'],
                                    option_id='12', dedup_key='large-answer')
        self.assertTrue(result['accepted'])
        await feature(self.desktop.controllers[self.session], 'subagents').host.wait(child['id'])
        row = self.store.delegation_attempts(child['id'])[-1]
        self.assertEqual(self.store.run(row['child_run_id'])['status'], 'completed')

    async def test_committed_answer_receipt_retries_after_question_advances(self):
        async def ask(_):
            self.started.set()
            n = self.worker.generate.await_count
            return ModelReply(calls=(ToolCall(str(n), 'ask_user', {
                'question': f'Question {n}', 'candidates': ['Alpha', 'Beta']}),))

        child, question = await self.start_question(ask)
        request = dict(delegation_id=child['id'], question_id=question['envelope_id'],
                       option_id='2', dedup_key='lost-receipt')
        first = await self.request('subagent_answer', **request)
        self.assertTrue(first['accepted'])
        async with asyncio.timeout(3):
            while True:
                questions = feature(self.desktop.controllers[self.session], 'subagents').host.questions(child['id'])
                if questions and questions[0]['envelope_id'] != question['envelope_id']:
                    break
                await asyncio.sleep(0.001)
        second = questions[0]
        self.assertEqual(await self.request('subagent_answer', **request), first)
        for change in [dict(option_id='1'), dict(text='Beta', option_id=None),
                       dict(question_id=second['envelope_id']), dict(dedup_key='fresh')]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                await self.request('subagent_answer', **(request | change))
        self.assertEqual(feature(self.desktop.controllers[self.session], 'subagents').host.questions(child['id'])[0]['envelope_id'],
                         second['envelope_id'])
        answers = self.store.db.execute(
            "SELECT * FROM mailbox_envelopes WHERE delegation_id=? AND kind='answer'",
            (child['id'],)).fetchall()
        self.assertEqual(len(answers), 1)
        await self.request('subagent_stop', delegation_id=child['id'])

    async def test_free_answer_limit_is_explicit_and_retry_safe(self):
        async def ask(_):
            self.started.set()
            if self.worker.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Details?'}),))
            return ModelReply('done')

        child, question = await self.start_question(ask)
        request = dict(delegation_id=child['id'], question_id=question['envelope_id'],
                       dedup_key='bounded-answer')
        with self.assertRaisesRegex(ValueError, '16000'):
            await self.request('subagent_answer', **request, text='x' * 16001)
        self.assertEqual(len(feature(self.desktop.controllers[self.session], 'subagents').host.questions(child['id'])), 1)
        first = await self.request('subagent_answer', **request, text='x' * 16000)
        self.assertTrue(first['accepted'])
        await feature(self.desktop.controllers[self.session], 'subagents').host.wait(child['id'])
        self.assertEqual(await self.request('subagent_answer', **request, text='x' * 16000), first)
        with self.assertRaises(ValueError):
            await self.request('subagent_answer', **request, text='changed')
        await self.desktop.close()
        self.store.close()
        self.store = Store(self.root / 'state.db')
        self.desktop = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        before = len(self.store.session_events(self.session))
        calls = self.worker.generate.await_count
        self.assertEqual(await self.request('subagent_answer', **request, text='x' * 16000), first)
        self.assertEqual(len(self.store.session_events(self.session)), before)
        self.assertEqual(self.worker.generate.await_count, calls)
        self.assertFalse(self.desktop.controllers)
        with self.assertRaises(ValueError):
            await self.request('subagent_answer', **dict(request, dedup_key='fresh'), text='x' * 16000)
        other = self.store.create_session(self.root)
        with self.assertRaises(ValueError):
            await self.desktop.handle(dict(op='subagent_answer', session=other, **request, text='x' * 16000))

    async def test_live_snapshot_message_dedup_ownership_and_stop(self):
        child = await self.start_worker()
        self.assertTrue(child['active'])
        self.assertEqual(child['task'], 'inspect')
        message = dict(delegation_id=child['id'], text='new fact', message_id='stable-key')
        first = await self.request('subagent_message', **message)
        self.assertTrue(first['accepted'])
        self.assertEqual(first, await self.request('subagent_message', **message))
        with self.assertRaises(ValueError):
            await self.request('subagent_message', **dict(message, text='conflict'))
        other = self.store.create_session(self.root)
        with self.assertRaises(ValueError):
            await self.desktop.handle(dict(op='subagent_stop', session=other, delegation_id=child['id']))
        self.assertEqual((await self.desktop.handle(dict(op='snapshot', session=other)))['subagents']['children'], [])
        await self.request('subagent_stop', delegation_id=child['id'])
        self.assertEqual(self.worker.aclose.await_count, 0)
        stopped = (await self.request('snapshot'))['subagents']['children'][0]
        self.assertFalse(stopped['active'])
        with self.assertRaises(ValueError):
            await self.request('subagent_message', **message)
        await self.desktop.close()
        self.worker.aclose.assert_awaited_once()
        history = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        try:
            self.assertFalse(history.snapshot(self.session)['subagents']['children'][0]['active'])
        finally:
            await history.close()
