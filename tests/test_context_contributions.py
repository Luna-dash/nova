"""Context features are explicitly assembled, not imported by core/storage."""
from plugin_fixture import PluginSpec
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.task_memory import TaskMemoryPolicy
from nova.core.types import ModelReply
from nova.request_inspection import preview
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class ContextContributionTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_task_memory_has_no_live_projection_or_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'state.db')
            try:
                session = store.create_session(tmp)
                store.enqueue(session, 'work')
                run = store.claim(session)
                await TaskMemoryPolicy(store).execute(dict(goal='hidden', acceptance='tests',
                    stage='work', verified='', remaining='', next='finish'), SimpleNamespace(run_id=run))
                manager = ContextManager(store, session)
                try:
                    self.assertFalse(any('task_checkpoint' in m.get('content', {})
                                         for m in manager.request_messages(run)))
                    store.persist_runtime_injections(run)
                    self.assertEqual(store.runtime_injections(run), [])
                finally:
                    await manager.aclose()
            finally:
                store.close()

    async def test_custom_feature_persists_before_dispatch_and_matches_preview(self):
        from nova.context.contributions import ContextContributions
        for managed in (False, True):
            with self.subTest(managed=managed), tempfile.TemporaryDirectory() as tmp:
                store = Store(Path(tmp) / 'state.db')
                session = store.create_session(tmp)

                class Feature:
                    id = 'custom'
                    def snapshots(self, run, *, trimmed_seq=None):
                        if any(p.get('feature') == 'custom' for p in store.runtime_injections(run)):
                            return []
                        return [{'message': {'role': 'user', 'content': {'custom': 'snapshot'}},
                                 'source': {'feature': 'custom'}}]

                contributions = ContextContributions(store, (Feature(),))
                manager = ContextManager(store, session, contributions=contributions) if managed else None
                owner = self

                class Model:
                    async def generate(self, request):
                        owner.assertEqual(store.runtime_injections(controller.last_run), [{'feature': 'custom'}])
                        owner.assertEqual(preview(controller)['request']['messages'], list(request.messages))
                        owner.assertEqual(sum('custom' in m.get('content', {}) for m in request.messages), 1)
                        return ModelReply('done')

                controller = Controller(store, session, Model(), Registry([]), context_manager=manager, plugins=((PluginSpec('test.feature', context=tuple((contributions).contributors)),)))
                try:
                    controller.send('work')
                    await controller.drain()
                    self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                finally:
                    if manager:
                        await manager.aclose()
                    store.close()
