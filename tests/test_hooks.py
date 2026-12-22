"""Lifecycle protocol and real Controller integration, without a network model."""
from plugin_fixture import PluginSpec, hook_bindings, register_policy
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.hooks import (Continue, HookRegistry, HookRunner, HookSpec, Pass, Pause)
from nova.core.hook_policies import ToolAccessPolicy
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class HookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.tmp.name)

    def runner(self, registry):
        self.store.enqueue(self.session, 'test')
        run = self.store.claim(self.session)
        return run, HookRunner(self.store, self.session, registry, asyncio.Event())

    async def test_grants_order_snapshot_and_state_isolation(self):
        registry = HookRegistry()
        async def handler(event, ctx):
            ctx.set_state({'seen': ctx.get_state().get('seen', 0) + 1})
            return Pass()
        with self.assertRaises(ValueError):
            registry.register(HookSpec('ungranted', ('run.before_finish',),
                                      capabilities=frozenset({'Continue'})), handler)
        registry.register(HookSpec('z', ('run.started',)), handler)
        registry.register(HookSpec('a', ('run.started',)), handler)
        with self.assertRaises(ValueError):
            registry.register(HookSpec('a', ('run.started',)), handler)
        run, runner = self.runner(registry)
        registry.register(HookSpec('later', ('run.started',)), handler)
        decisions = await runner.dispatch('run.started', run, 'start')
        self.assertEqual([s.id for s, _ in decisions], ['a', 'z'])
        self.assertEqual(self.store.hook_state(run, 'a', '1'), {'seen': 1})
        self.assertEqual(self.store.hook_state(run, 'a', '2'), {})
        self.assertEqual(self.store.hook_state(run, 'later', '1'), {})
        other = self.store.create_session(self.tmp.name)
        with self.assertRaises(ValueError):
            await HookRunner(self.store, other, registry, asyncio.Event()).dispatch('run.started', run, 'x')

    async def test_timeout_failure_mode_illegal_decision_and_closed_context(self):
        registry, captured = HookRegistry(), []
        async def slow(event, ctx):
            captured.append(ctx)
            await asyncio.sleep(1)
            return Pass()
        registry.register(HookSpec('slow', ('run.before_finish',), timeout=.01,
                                  failure_mode='pause', capabilities=frozenset({'Pause'})),
                          slow, granted={'Pause'})
        run, runner = self.runner(registry)
        decisions = await runner.dispatch('run.before_finish', run, 'finish')
        self.assertIsInstance(decisions[0][1], Pause)
        with self.assertRaises(asyncio.CancelledError):
            captured[0].set_state({'late': True})
        illegal = HookRegistry()
        async def bad(event, ctx):
            return Continue('bad', 'not allowed on a fact')
        illegal.register(HookSpec('bad', ('run.started',)), bad)
        self.assertEqual(await HookRunner(self.store, self.session, illegal, asyncio.Event()).dispatch(
            'run.started', run, 'x'), [])

    async def test_queue_identity_consumption_and_conflict(self):
        run, _ = self.runner(HookRegistry())
        self.assertTrue(self.store.queue_hook_item(run, 'p', '1', 'k', 'body'))
        self.assertFalse(self.store.queue_hook_item(run, 'p', '1', 'k', 'body'))
        with self.assertRaises(ValueError):
            self.store.queue_hook_item(run, 'p', '1', 'k', 'different')
        items = self.store.pending_hook_items(run)
        self.store.hook_request_items(run, 'request', items)
        self.assertEqual(len(self.store.pending_hook_items(run)), 1)
        self.store.hook_request_items(run, 'request', items, consumed=True)
        self.assertEqual(self.store.pending_hook_items(run), [])

    async def test_hook_progress_reaches_observer_without_entering_model_context(self):
        hooks, received, requests = HookRegistry(), [], []
        text = 'private maintenance progress'
        async def handler(event, ctx):
            ctx.progress(text)
            return Pass()
        hooks.register(HookSpec('progress_probe', ('model.before_request',)), handler)
        class Model:
            async def generate(model, request):
                requests.append(request)
                return ModelReply('done')
        c = Controller(self.store, self.session, Model(), Registry(), on_progress=received.append, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
        c.send('work')
        await c.drain()
        self.assertEqual(len(received), 1)
        event = received[0]
        self.assertEqual((event.run_id, event.call_id, event.tool_name, event.text),
                         (c.last_run, 'progress_probe', 'progress_probe', text))
        self.assertNotIn(text, str(requests))
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_hook_progress_observer_failure_remains_best_effort(self):
        hooks, executed = HookRegistry(), []
        async def handler(event, ctx):
            ctx.progress('working')
            executed.append(True)
            return Pass()
        hooks.register(HookSpec('progress_probe', ('model.before_request',)), handler)
        def broken_observer(event):
            raise RuntimeError('observer unavailable')
        class Model:
            async def generate(model, request):
                return ModelReply('done')
        c = Controller(self.store, self.session, Model(), Registry(), on_progress=broken_observer, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
        c.send('work')
        await c.drain()
        self.assertEqual(executed, [True])
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_tool_access_denies_without_dispatch(self):
        hooks, effects, requests = HookRegistry(), [], []
        register_policy(ToolAccessPolicy({'blocked'}), hooks)
        async def effect(args, ctx):
            effects.append(True)
            return ToolResult({})
        class Model:
            async def generate(model, request):
                requests.append(request)
                return (ModelReply(calls=(ToolCall('a', 'blocked'),)) if len(requests) == 1
                        else ModelReply('blocked'))
        c = Controller(self.store, self.session, Model(), Registry([Tool('blocked', effect)]), plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
        c.send('work')
        await c.drain()
        self.assertEqual(effects, [])
        call = self.store.calls(c.last_run)[0]
        self.assertEqual((call['state'], call['effect']), ('not_started', 'none'))
        self.assertIsNone(call['intent_seq'])
        self.assertEqual(json.loads(call['result_json'])['reason'], 'hook_denied')

    async def test_stop_interrupts_hook_and_finished_observer_runs(self):
        hooks, entered, observed = HookRegistry(), asyncio.Event(), []
        async def handler(event, ctx):
            if event.name == 'run.finished':
                observed.append(event.payload['status'])
                return Pass()
            entered.set()
            await asyncio.sleep(10)
            return Pass()
        hooks.register(HookSpec('slow', ('run.before_finish', 'run.finished'), timeout=15), handler)
        class Model:
            async def generate(model, request):
                return ModelReply('done')
        c = Controller(self.store, self.session, Model(), Registry([]), plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
        c.send('work')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(entered.wait(), 2)
        c.stop()
        await asyncio.wait_for(task, 2)
        self.assertEqual(self.store.run(c.last_run)['status'], 'cancelled')
        self.assertEqual(observed, ['cancelled'])

    async def test_steer_interrupts_old_hook_decision(self):
        hooks, entered, contexts, requests = HookRegistry(), asyncio.Event(), [], []
        async def handler(event, ctx):
            if not contexts:
                contexts.append(ctx)
                entered.set()
                await asyncio.sleep(10)
                return Continue('obsolete', 'must never be delivered')
            return Pass()
        hooks.register(HookSpec('steer', ('run.before_finish',), timeout=15,
                                capabilities=frozenset({'Continue'})), handler, granted={'Continue'})
        class Model:
            async def generate(model, request):
                requests.append(request)
                return ModelReply('done')
        c = Controller(self.store, self.session, Model(), Registry([]), plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
        c.send('work')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(entered.wait(), 2)
        c.send('new direction', steer=True)
        await asyncio.wait_for(task, 2)
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')
        self.assertEqual(len(requests), 2)
        self.assertIn('new direction', json.dumps(requests[-1].messages))
        self.assertEqual(self.store.pending_hook_items(c.last_run), [])
        with self.assertRaises(asyncio.CancelledError):
            contexts[0].set_state({'late': True})


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_activity_clears_on_success_error_timeout_and_cancel(self):
        for mode in ('success', 'error', 'timeout', 'cancel'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
                registry = HookRegistry()
                started = asyncio.Event()
                async def handler(event, ctx):
                    started.set()
                    if mode == 'error':
                        raise ValueError('test')
                    if mode in ('timeout', 'cancel'):
                        await asyncio.Event().wait()
                    return Pass()
                registry.register(HookSpec('test.activity', ('run.started',), timeout=.02,
                                           activity='维护任务记忆'), handler)
                session = store.create_session(tmp)
                c = Controller(store, session, object(), Registry([]))
                store.enqueue(session, 'test')
                run = store.claim(session)
                runner = HookRunner(store, session, registry, asyncio.Event(), activity_sink=c._hook_activity)
                task = asyncio.create_task(runner.dispatch('run.started', run, 'test'))
                await started.wait()
                if mode in ('timeout', 'cancel'):
                    self.assertEqual(c.live['phase'], 'maintenance')
                    self.assertEqual(c.live['label'], '维护任务记忆')
                if mode == 'cancel':
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                else:
                    await task
                self.assertIsNone(c.live)
