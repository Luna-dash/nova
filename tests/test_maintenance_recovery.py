"""Cross-process maintenance recovery: real controller/store, deterministic providers."""
from plugin_fixture import PluginSpec, hook_bindings, register_policy
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from nova.context.contracts import ContextBudget
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.hooks import HookRegistry
from nova.core.task_memory import TaskMemoryPolicy, task_context
from nova.task_lineage import task_root
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.memory import Memory
from nova.memory_features import memory_tools
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class NoteBuilder:
    async def build(self, job):
        return {'job_id': job['id'], 'note': 'Effect verified; finish integration next.', 'usage': {}}


def manager(store, session):
    return ContextManager(store, session, NoteBuilder(), budget=ContextBudget(
        prepare=30000, trigger=40000, target=3000, note=500,
        window=60000, output=1000, safety=1000))


async def interrupted_worker(root):
    store = Store(root / 'state.db')
    session = store.create_session(root)
    context = manager(store, session)
    task = TaskMemoryPolicy(store)
    mem = Memory(root / 'memory', index_path=root / 'memory_index.db')
    hooks = HookRegistry()
    register_policy(task, hooks)

    async def effect(args, ctx):
        with (root / 'effects.txt').open('a', encoding='utf-8') as stream:
            stream.write('effect-once\n')
        return ToolResult({'verified': 'effect-once', 'detail': 'old-material-' * 1200},
                          effect='confirmed')

    class Model:
        def __init__(self):
            self.step = 0

        async def generate(self, request):
            self.step += 1
            if self.step == 1:
                return ModelReply(calls=(ToolCall('checkpoint', 'task_checkpoint', {
                    'goal': 'Integration feature', 'acceptance': 'No duplicate effects',
                    'stage': 'testing', 'verified': 'Ready to execute',
                    'remaining': 'Integration', 'next': 'Finish integration'}),))
            if self.step == 2:
                return ModelReply(calls=(ToolCall('effect', 'effect', {}),))
            if self.step == 3:
                return ModelReply(calls=(ToolCall('remember', 'memory_write', {
                    'action': 'create', 'id': 'fact-effect-rule', 'kind': 'fact', 'scope': 'global',
                    'title': 'Verify effects before retry',
                    'summary': 'Check side-effect receipts before retrying interrupted work',
                    'tags': ['recovery'], 'basis': 'verified',
                    'body': 'Verify effects.txt before repeating side-effecting integration steps.',
                }),))
            # A real compaction publication and retirement, before a hard process exit.
            await context.prepare(controller.active, controller.request_frame().tools, force=True)
            checkpoint = store.context_checkpoint(session)
            assert checkpoint['version'] == 1 and checkpoint['trimmed_seq'] > 0, checkpoint
            (root / 'identity.json').write_text(json.dumps({
                'session': session, 'run': controller.active,
                'note': checkpoint, 'task': task_context(store, controller.active)}), encoding='utf-8')
            os._exit(73)  # no Store.close(), Controller.stop(), or async cleanup

    controller = Controller(store, session, Model(), Registry([
        task.tool(), *memory_tools(mem, workspace=root), Tool('effect', effect)]),
        context_manager=context, approval_mode='auto',
        plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
    controller.send('Implement integration and verify without repeating effects')
    await controller.drain()
    raise AssertionError(f'worker stopped: {store.run(controller.last_run)}')


class MaintenanceRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_hard_exit_restore_continue_and_new_task_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = dict(os.environ, PYTHONPATH=os.pathsep.join([
                str(Path(__file__).resolve().parents[1] / 'src'), os.environ.get('PYTHONPATH', '')]))
            process = await asyncio.to_thread(subprocess.run,
                [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--crash-worker', str(root)],
                capture_output=True, text=True, encoding='utf-8', env=env, timeout=30)
            self.assertEqual(process.returncode, 73, process.stdout + process.stderr)
            identity = json.loads((root / 'identity.json').read_text(encoding='utf-8'))
            session, original = identity['session'], identity['run']
            store = Store(root / 'state.db')
            context = manager(store, session)
            try:
                self.assertEqual(store.run(original)['status'], 'running')
                store.recover()
                self.assertEqual(store.run(original)['status'], 'interrupted')
                self.assertEqual(store.context_checkpoint(session), identity['note'])
                self.assertEqual(task_context(store, original), identity['task'])
                mem = Memory(root / 'memory', index_path=root / 'memory_index.db')
                persisted = mem.get(['fact-effect-rule'], workspace=root)['entries'][0]
                self.assertTrue(persisted['found'])
                self.assertEqual(persisted['title'], 'Verify effects before retry')
                captured = []

                class ResumeModel:
                    async def generate(self, request):
                        captured.append(request)
                        return ModelReply('Integration verified; complete.')

                task = TaskMemoryPolicy(store)
                hooks = HookRegistry()
                register_policy(task, hooks)
                controller = Controller(store, session, ResumeModel(), Registry([
                    task.tool(), *memory_tools(mem, workspace=root)]), context_manager=context, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks)),)))
                self.assertEqual(captured, [])  # reopening never executes work
                controller.continue_queue()
                await controller.drain()
                continued = controller.last_run
                self.assertEqual(store.run(continued)['status'], 'completed')
                self.assertEqual(task_root(store, continued), original)
                self.assertEqual(task_context(store, continued), identity['task'])
                self.assertEqual(len(captured), 1)
                rendered = json.dumps(captured[0].messages)
                self.assertIn('Integration feature', rendered)
                self.assertIn('Effect verified; finish integration next.', rendered)
                # Compacted originals stay retired; bounded execution facts remain
                # deliberately visible so the model can avoid duplicate effects.
                self.assertNotIn('old-material-' * 1200, rendered)
                facts = next(message['content']['execution_facts']
                             for message in captured[0].messages
                             if isinstance(message.get('content'), dict)
                             and 'execution_facts' in message['content'])
                effect_call = next(call for call in facts['calls'] if call['name'] == 'effect')
                self.assertEqual(effect_call['effect'], 'confirmed')
                self.assertTrue(effect_call['result']['truncated'])
                self.assertLess(len(effect_call['result']['preview']), 4000)
                self.assertLess(context.meter.count(captured[0].messages, captured[0].tools), context.budget.limit)
                self.assertEqual((root / 'effects.txt').read_text(encoding='utf-8'), 'effect-once\n')
                controller.send('Unrelated new task')
                await controller.drain()
                self.assertIsNone(task_context(store, controller.last_run))
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                self.assertEqual(task_root(store, controller.last_run), controller.last_run)
                self.assertGreaterEqual(len(captured), 2)
                # Prior checkpoints remain immutable conversation history, but
                # the unrelated task must not inherit or deliver that task state.
                self.assertFalse(any('task' in item for item in
                                     store.runtime_injections(controller.last_run)))
                historical = [message for message in captured[0].messages
                              if isinstance(message.get('content'), dict)
                              and 'task_checkpoint' in message['content']]
                for request in captured[1:]:
                    self.assertEqual([message for message in request.messages
                                      if isinstance(message.get('content'), dict)
                                      and 'task_checkpoint' in message['content']], historical)
            finally:
                await context.aclose()
                store.close()


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--crash-worker':
        asyncio.run(interrupted_worker(Path(sys.argv[2])))
    else:
        unittest.main()
