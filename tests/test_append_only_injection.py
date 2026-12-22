"""Maintenance messages are immutable history, not a moving request suffix."""
from plugin_fixture import PluginSpec, hook_bindings
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from unittest.mock import patch

from nova.context.contributions import ContextContributions
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.hooks import HookRegistry, HookSpec, Inject
from nova.core.task_memory import TaskMemoryPolicy
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.prompt import PromptPrefix
from nova.request_inspection import preview
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class AppendOnlyInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_requests_are_append_only_with_changing_checkpoint_and_hook(self):
        for managed in (False, True):
            with self.subTest(managed=managed), tempfile.TemporaryDirectory() as tmp:
                store = Store(Path(tmp) / 'state.db')
                session = store.create_session(tmp)
                requests = []
                hooks = HookRegistry()
                policy = TaskMemoryPolicy(store)
                args = dict(goal='goal', acceptance='tests', stage='work',
                            verified='', remaining='read', next='read')

                async def handler(event, ctx):
                    args['stage'] = str(len(requests))
                    await policy.execute(args, SimpleNamespace(run_id=event.run_id))
                    return Inject('once', 'one immutable reminder')

                hooks.register(HookSpec('append', ('model.before_request',),
                                        capabilities=frozenset({'Inject'})), handler, granted={'Inject'})

                async def read(args, ctx):
                    return ToolResult('read result')

                class Model:
                    async def generate(model, request):
                        current = deepcopy(list(request.messages))
                        self.assertEqual(preview(controller)['request']['messages'], current)
                        if requests:
                            self.assertEqual(current[:len(requests[-1])], requests[-1])
                        requests.append(current)
                        if len(requests) < 3:
                            return ModelReply(calls=(ToolCall(f'read-{len(requests)}', 'read'),))
                        return ModelReply('done')

                manager = ContextManager(store, session) if managed else None
                controller = Controller(store, session, Model(), Registry([
                    Tool('read', read, may_have_effect=False)]), context_manager=manager, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)), prompt_environment=lambda _schemas, _guidance: PromptPrefix())
                try:
                    controller.send('work')
                    await controller.drain()
                    self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                    self.assertEqual(len(requests), 3)
                    self.assertEqual(sum('hook_context' in m.get('content', {})
                                         for m in requests[-1]), 1)
                finally:
                    if manager:
                        await manager.aclose()
                    store.close()

    async def test_delivery_is_atomic_readonly_and_restart_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.db'
            store = Store(path)
            manager = None
            try:
                session = store.create_session(tmp)
                store.enqueue(session, 'work')
                run = store.claim(session)
                await TaskMemoryPolicy(store).execute(dict(
                    goal='goal', acceptance='tests', stage='work', verified='',
                    remaining='read', next='read'), SimpleNamespace(run_id=run))
                store.queue_hook_item(run, 'test', '1', 'once', 'reminder')
                items = store.pending_hook_items(run)
                watermark = store.review_source_seq(run)
                original = store.context(run)
                event = store._event

                def fail_delivery(session, run, kind, payload):
                    if kind == 'runtime_injection':
                        raise OSError('injected persistence failure')
                    return event(session, run, kind, payload)

                with patch.object(store, '_event', side_effect=fail_delivery):
                    with self.assertRaises(OSError):
                        ContextContributions(store, (TaskMemoryPolicy(store),)).persist(run, items)
                self.assertEqual(store.context(run), original)
                self.assertEqual(store.runtime_injections(run), [])
                ContextContributions(store, (TaskMemoryPolicy(store),)).persist(run, items)
                expected = store.context(run)
                self.assertEqual(len(expected), len(original) + 2)
                self.assertEqual(store.review_source_seq(run), watermark)
                self.assertEqual(len(store.review_records(run)), 1)
                self.assertEqual(store.pending_hook_items(run), items)
                store.close()
                store = Store(path)
                manager = ContextManager(store, session, contributions=ContextContributions(
                    store, (TaskMemoryPolicy(store),)))
                controller = Controller(store, session, object(), Registry([]), context_manager=manager, plugins=((PluginSpec('test.feature', context=(TaskMemoryPolicy(store),)),)), prompt_environment=lambda _schemas, _guidance: PromptPrefix())
                before = store.db.total_changes
                self.assertEqual(preview(controller)['request']['messages'], expected)
                self.assertEqual(preview(controller)['request']['messages'], expected)
                self.assertEqual(store.db.total_changes, before)
                ContextContributions(store, (TaskMemoryPolicy(store),)).persist(run, items)
                self.assertEqual(store.context(run), expected)
                self.assertEqual(store.new_hook_items(run, items), [])

                # A real checkpoint publication retires the original deliveries.
                rows = store.context_records(run)
                store.publish_context(session, 0, rows, 'continue work', {},
                                      trimmed_seq=rows[-1]['seq'])
                projected = manager.request_messages(run)
                self.assertEqual(sum('task_checkpoint' in m['content'] for m in projected), 1)
                ContextContributions(store, (TaskMemoryPolicy(store),)).persist(run, items)
                replay = manager.request_messages(run)
                self.assertEqual(sum('task_checkpoint' in m['content'] for m in replay), 1)
                self.assertEqual(sum('hook_context' in m['content'] for m in replay), 1)
                self.assertEqual(preview(controller)['request']['messages'], replay)
                self.assertEqual(len(store.runtime_injections(run)), 2)
                ContextContributions(store, (TaskMemoryPolicy(store),)).persist(run, items)
                self.assertEqual(manager.request_messages(run), replay)
            finally:
                if manager:
                    await manager.aclose()
                store.close()
