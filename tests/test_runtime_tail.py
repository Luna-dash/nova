"""Runtime snapshots follow complete history, in dispatch, preview and metering."""
from plugin_fixture import PluginSpec, hook_bindings
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.context.contracts import CharacterMeter, ContextBudget, complete_boundaries
from nova.context.contributions import ContextContributions
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.hooks import HookRegistry, HookSpec, Inject
from nova.core.task_memory import TaskMemoryPolicy, task_messages
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.prompt import PromptPrefix
from nova.request_inspection import preview
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class RecordingMeter(CharacterMeter):
    def __init__(self):
        super().__init__()
        self.calls = []

    def count(self, messages, tools=()):
        self.calls.append(deepcopy(list(messages)))
        return super().count(messages, tools)


class RuntimeTailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.prefix = PromptPrefix(json.dumps([
            {'role': 'system', 'content': {'text': 'stable instructions'}}]))
        self.args = dict(goal='Feature', acceptance='Checks pass', stage='testing',
                         verified='Unit checks', remaining='Integration', next='Verify')

    async def test_dispatch_preview_and_retry_preserve_hook_delivery(self):
        for managed in (False, True):
            with self.subTest(managed=managed):
                session = self.store.create_session(self.tmp.name)
                hooks, requests, pending = HookRegistry(), [], []
                meter = RecordingMeter()
                manager = ContextManager(self.store, session, contributions=ContextContributions(
                    self.store, (TaskMemoryPolicy(self.store),)), meter=meter) if managed else None
                policy = TaskMemoryPolicy(self.store)

                async def handler(event, ctx):
                    await policy.execute(self.args, SimpleNamespace(run_id=event.run_id))
                    return Inject('once', 'derived reminder, not authority')

                hooks.register(HookSpec('tail', ('model.before_request',),
                                        capabilities=frozenset({'Inject'})), handler, granted={'Inject'})

                async def read(args, ctx):
                    return ToolResult('verified read')

                class Model:
                    async def generate(model, request):
                        messages = list(request.messages)
                        requests.append(deepcopy(messages))
                        items = self.store.pending_hook_items(c.active)
                        pending.append(bool(items))
                        self.assertEqual(preview(c)['request']['messages'], messages)
                        self.assertEqual(bool(self.store.pending_hook_items(c.active)), bool(items))
                        if manager:
                            estimate = manager.preview(c.active, request.tools,
                                                       prefix=c.request_prefix(c.active))
                            self.assertEqual(estimate['input_estimate'],
                                             meter.count(messages, request.tools))
                            self.assertIn(messages, meter.calls)
                        if len(requests) == 1:
                            c.send('latest correction wins', steer=True)
                            await asyncio.sleep(0)
                            return ModelReply('stale response must not consume hook')
                        if len(requests) == 2:
                            return ModelReply(calls=(ToolCall('read-1', 'read'),))
                        return ModelReply('done')

                c = Controller(self.store, session, Model(), Registry([
                    Tool('read', read, may_have_effect=False)]), context_manager=manager, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks), context=tuple((ContextContributions(
                        self.store, (policy,))).contributors)),)), prompt_environment=lambda _schemas, _guidance: self.prefix)
                c.send('work')
                try:
                    await c.drain()
                    self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
                    self.assertEqual(len(requests), 3)
                    self.assertEqual(pending, [True, True, False])
                    self.assertEqual(self.store.pending_hook_items(c.last_run), [])
                    for messages in requests:
                        self.assertEqual(messages[0], self.prefix.prepend([])[0])
                        checkpoint = next(i for i, m in enumerate(messages)
                                          if 'task_checkpoint' in m.get('content', {}))
                        self.assertEqual(sum('hook_context' in m.get('content', {}) for m in messages), 1)
                        self.assertEqual(messages[checkpoint], requests[0][checkpoint])
                        complete_boundaries([{'message': m} for m in messages[1:]])
                    for previous, current in zip(requests, requests[1:]):
                        self.assertEqual(current[:len(previous)], previous)
                    self.assertIn('latest correction wins', json.dumps(requests[1]))
                    final = requests[-1]
                    index = next(i for i, m in enumerate(final) if m['role'] == 'tool')
                    self.assertEqual(final[index - 1]['role'], 'assistant')
                    self.assertIn('task_checkpoint', final[index + 1]['content'])
                    self.assertEqual(sum('hook_context' in m.get('content', {}) for m in final), 1)
                finally:
                    if manager:
                        await manager.aclose()

    async def test_dynamic_updates_preserve_prefix_history_and_note_order(self):
        session = self.store.create_session(self.tmp.name)
        self.store.enqueue(session, 'latest user correction')
        run = self.store.claim(session)
        policy = TaskMemoryPolicy(self.store)
        await policy.execute(self.args, SimpleNamespace(run_id=run))
        manager = ContextManager(self.store, session, contributions=ContextContributions(
            self.store, (policy,)))
        rows = self.store.context_records(run)
        checkpoint = {**self.store.context_checkpoint(session), 'note': 'old verified facts'}
        prefix = PromptPrefix(self.prefix.messages_json, suffix_json=json.dumps([
            {'role': 'user', 'content': {'hook_context': ['first']}}]))
        first = prefix.compose(manager._view(rows, checkpoint, run))
        await policy.execute({**self.args, 'goal': 'Corrected goal'}, SimpleNamespace(run_id=run))
        prefix2 = PromptPrefix(self.prefix.messages_json, suffix_json=json.dumps([
            {'role': 'user', 'content': {'hook_context': ['second']}}]))
        second = prefix2.compose(manager._view(rows, checkpoint, run))
        self.assertEqual(first[:-2], second[:-2])
        self.assertIn('continuation_note', second[1]['content'])
        self.assertEqual(second[2]['content'], 'latest user correction')
        self.assertEqual(second[-2]['content']['task_checkpoint']['checkpoint']['goal'], 'Corrected goal')
        self.assertIn('Later user corrections take precedence',
                      second[-2]['content']['task_checkpoint']['warning'])
        # Fresh data is reconstructed on each call; mutating one view cannot leak.
        second[-1]['content']['hook_context'].append('mutated')
        self.assertEqual(prefix2.compose([])[-1]['content']['hook_context'], ['second'])
        await manager.aclose()

    async def test_selection_and_retirement_meter_tail_after_complete_batch(self):
        session = self.store.create_session(self.tmp.name)
        self.store.enqueue(session, 'work')
        run = self.store.claim(session)
        await TaskMemoryPolicy(self.store).execute(self.args, SimpleNamespace(run_id=run))
        step = self.store.start_step(run, {'id': 'request'})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('read-1', 'read'),)), {})
        call = self.store.calls(run)[0]['id']
        self.store.dispatch(call, may_have_effect=False)
        self.store.result(call, 'succeeded', 'none', 'result')
        rows = self.store.context_records(run)
        checkpoint = self.store.context_checkpoint(session)
        meter = RecordingMeter()

        class Policy:
            def select(policy, records, budget, request_meter):
                request_meter.count([r['message'] for r in records])
                return []

        manager = ContextManager(self.store, session, contributions=ContextContributions(
                    self.store, (TaskMemoryPolicy(self.store),)), meter=meter, policy=Policy())
        prefix = PromptPrefix(self.prefix.messages_json, suffix_json=json.dumps([
            {'role': 'user', 'content': {'hook_context': ['reminder']}}]))
        manager._selection(rows, checkpoint, run, (), prefix)
        selected = meter.calls[-1]
        self.assertEqual(selected[-3]['role'], 'tool')
        self.assertEqual(selected[-2:], task_messages(self.store, run) + json.loads(prefix.suffix_json))
        self.assertEqual(sum('task_checkpoint' in m.get('content', {}) for m in selected), 1)
        _, retired, estimate = manager._retirement(rows, checkpoint, run, (), prefix)
        self.assertEqual(retired, prefix.compose(manager.request_messages(run)))
        self.assertEqual(estimate, meter.count(retired))
        await manager.aclose()

    async def test_tail_budget_failure_never_consumes_hook(self):
        for managed in (False, True):
            with self.subTest(managed=managed):
                session = self.store.create_session(self.tmp.name)
                hooks, requests = HookRegistry(), []

                async def handler(event, ctx):
                    return Inject('large', 'x' * 1000)

                hooks.register(HookSpec('budget', ('model.before_request',),
                                        capabilities=frozenset({'Inject'})), handler, granted={'Inject'})

                class Model:
                    async def generate(model, request):
                        requests.append(request)
                        return ModelReply('done')

                manager = ContextManager(self.store, session, contributions=ContextContributions(
                    self.store, (TaskMemoryPolicy(self.store),)), budget=ContextBudget(note=1, target=2, prepare=3, trigger=4,
                                                                                   window=8, output=1, safety=1)) if managed else None
                c = Controller(self.store, session, Model(), Registry([]), context_manager=manager, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
                c.send('work')
                from unittest.mock import patch
                try:
                    with patch('nova.context.contracts.ContextBudget', return_value=SimpleNamespace(limit=1)):
                        await c.drain()
                    self.assertEqual(requests, [])
                    self.assertEqual(self.store.run(c.last_run)['status'],
                                     'interrupted')
                    self.assertTrue(self.store.pending_hook_items(c.last_run))
                finally:
                    if manager:
                        await manager.aclose()
