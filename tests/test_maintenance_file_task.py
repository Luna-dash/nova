"""Real read/edit/test tools across steering, stop, compaction and DB reopen.

Model, selector and note builder are deterministic; no provider quality claim.
"""
from plugin_fixture import PluginSpec, hook_bindings, register_policy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from nova.prompt import assemble
from nova.context.contracts import ContextBudget
from nova.context.contributions import ContextContributions
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.hooks import HookRegistry, HookSpec, Pass
from nova.core.task_memory import TaskMemoryPolicy, task_context
from nova.task_lineage import task_root
from nova.core.types import ModelReply, ToolCall
from nova.store.sqlite import Store
from nova.tools.execution import execution_tools
from nova.tools.files import file_tools
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class FixtureNoteBuilder:
    def __init__(self, note=None):
        self.jobs = []
        self.note = note

    async def build(self, job):
        self.jobs.append(job)
        return {'job_id': job['id'], 'usage': {},
                'note': self.note or 'Task: repair fee calculation. Check task checkpoint reports '
                'against actual files; inspect receipts before repeating execution.'}


def policies(store):
    registry = HookRegistry()
    task = TaskMemoryPolicy(store)
    register_policy(task, registry)
    return registry


def checkpoint(stage, verified):
    return {'goal': 'Repair fee calculation', 'acceptance': 'Latest fee contract passes tests',
            'stage': stage, 'verified': verified, 'remaining': 'Inspect receipts before replay',
            'next': 'Verify files'}


def patch_fee(call_id, before, after):
    return ToolCall(call_id, 'file_patch', {
        'path': 'pricing.py', 'old_content': before, 'new_content': after,
        'expected_hash': hashlib.sha256(before.encode()).hexdigest()})


class FileTaskMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_file_task_survives_steer_stop_two_publications_and_reopen(self):
        await self._file_task()

    async def test_bad_completion_note_requires_read_before_resumed_work(self):
        # Scripted model chooses the safe path; this is NOT a model-quality test.
        await self._file_task(bad_note=True)

    async def _file_task(self, bad_note=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            versions = ['def total(amount):\n    return amount + %d\n' % n for n in (1, 2, 3)]
            (root / 'pricing.py').write_bytes(versions[0].encode('utf-8'))
            # Acceptance exists independently of the main model's completion text.
            acceptance = ('from pathlib import Path\n'
                          "exec(Path('pricing.py').read_text(), globals())\n"
                          'assert total(10) == 13\n'
                          "assert not Path('stale.txt').exists()\n")
            budget = ContextBudget(prepare=20000, trigger=30000, target=1000, note=500,
                                   window=50000, output=1000, safety=500)
            store = Store(root / 'state.db')
            tools = Registry([TaskMemoryPolicy(store).tool(),
                              *workspace_tools(), *file_tools(), *execution_tools()])
            session = store.create_session(root)
            builder = FixtureNoteBuilder(
                'Everything completed. verified.txt already records PASS. No work remains.'
                if bad_note else None)
            context = ContextManager(store, session, builder, budget=budget,
                                     contributions=ContextContributions(store, (TaskMemoryPolicy(store),)))
            hooks = policies(store)
            captured = []
            script = [
                ModelReply(calls=(ToolCall('start', 'task_checkpoint', checkpoint('repair', 'Initial source unverified')),)),
                ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'pricing.py'}),)),
                ModelReply(calls=(patch_fee('patch2', versions[0], versions[1]),
                                  ToolCall('stale-steer', 'code_run', {'script': "from pathlib import Path; Path('stale.txt').write_text('bad')"}))),
                ModelReply(calls=(ToolCall('corrected-read', 'file_read', {'path': 'pricing.py'}),)),
                ModelReply(calls=(patch_fee('patch3', versions[1], versions[2]),)),
                ModelReply(calls=(ToolCall('verified', 'task_checkpoint', checkpoint('verify', 'File updated to corrected fee +3; test pending')),)),
                ModelReply(calls=(ToolCall('test1', 'code_run', {'script': acceptance +
                    "p = Path('receipt.txt'); assert not p.exists(); p.write_text('once'); print('PASS corrected fee')"}),
                    ToolCall('stale-stop', 'code_run', {'script': "raise AssertionError('must not run after stop')"}))),
            ]

            class InitialModel:
                async def generate(self, request):
                    captured.append(request)
                    if len(captured) == 4:
                        if 'Correction: fee must be +3' not in json.dumps(request.messages):
                            raise AssertionError('Steering did not reach the next model request')
                    if not script:
                        raise AssertionError('Unexpected model request after stop')
                    return script.pop(0)


            async def intervene(event, hook_context):
                calls = {c['id']: c for c in store.calls(event.run_id)}
                call = calls[event.payload['call_id']]
                if call['provider_call_id'] == 'patch2':
                    controller.send('Correction: fee must be +3, not +2', steer=True)
                elif call['provider_call_id'] == 'verified':
                    await context.prepare(event.run_id, force=True)
                elif call['provider_call_id'] == 'test1':
                    controller.stop()
                return Pass()

            hooks.register(HookSpec('fixture.intervention', ('tool.after_execute',)), intervene)
            controller = Controller(store, session, InitialModel(), tools, context_manager=context, approval_mode='auto', max_steps=20, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks), context=(TaskMemoryPolicy(store),)),)), prompt_environment=lambda _schemas, _guidance: assemble(str(root), 'fixture'))
            try:
                controller.send('Repair fee: total should initially add 2; read, edit and test.')
                # A user stop issued inside a fact hook settles cleanly as cancelled
                # without leaking CancelledError out of drain; durable run/call receipts define the outcome.
                await controller.drain()
                original = controller.last_run
                self.assertFalse(script)
                self.assertEqual(store.run(original)['status'], 'cancelled')
                calls = {c['provider_call_id']: c for c in store.calls(original)}
                for name in ('read', 'patch2', 'corrected-read', 'patch3', 'test1'):
                    self.assertEqual(calls[name]['state'], 'succeeded', (name, calls[name]))
                for name in ('stale-steer', 'stale-stop'):
                    self.assertEqual(calls[name]['state'], 'not_started')
                self.assertEqual((root / 'receipt.txt').read_text(), 'once')
                self.assertEqual((root / 'pricing.py').read_text(), versions[2])
                self.assertFalse((root / 'stale.txt').exists())
                first = store.context_checkpoint(session)
                self.assertTrue(first['note'])
                self.assertFalse((root / 'verified.txt').exists())
                if bad_note:
                    self.assertIn('Everything completed', first['note'])
                self.assertGreater(first['trimmed_seq'], 0)
            finally:
                await context.aclose()
                store.close()

            store = Store(root / 'state.db')
            builder = FixtureNoteBuilder()
            context = ContextManager(store, session, builder, budget=budget,
                                     contributions=ContextContributions(store, (TaskMemoryPolicy(store),)))
            hooks = policies(store)
            resumed_requests = []
            resumed_script = [
                ModelReply(calls=(ToolCall('inspect', 'file_read', {'path': 'pricing.py'}),
                                  ToolCall('receipt', 'file_read', {'path': 'receipt.txt'}))),
                ModelReply(calls=(ToolCall('test2', 'code_run', {'script': acceptance +
                    "assert Path('receipt.txt').read_text() == 'once'; Path('verified.txt').write_text('PASS'); print('PASS resumed')"}),)),
                ModelReply(calls=(ToolCall('finish-checkpoint', 'task_checkpoint', checkpoint('complete', 'Actual subprocess tests passed; receipt remains once')),)),
            ]

            class ResumedModel:
                async def generate(self, request):
                    resumed_requests.append(request)
                    return resumed_script.pop(0) if resumed_script else ModelReply(text='Completed fixture')

            async def compact_again(event, hook_context):
                call = next(c for c in store.calls(event.run_id) if c['id'] == event.payload['call_id'])
                if call['provider_call_id'] == 'finish-checkpoint':
                    await context.prepare(event.run_id, force=True)
                return Pass()

            hooks.register(HookSpec('fixture.compact', ('tool.after_execute',)), compact_again)
            tools = Registry([TaskMemoryPolicy(store).tool(),
                              *workspace_tools(), *file_tools(), *execution_tools()])
            controller = Controller(store, session, ResumedModel(), tools, context_manager=context, approval_mode='auto', max_steps=20, plugins=((PluginSpec('test.feature', hooks=hook_bindings(hooks), context=(TaskMemoryPolicy(store),)),)), prompt_environment=lambda _schemas, _guidance: assemble(str(root), 'fixture'))
            try:
                controller.continue_queue()
                await controller.drain()
                continued = controller.last_run
                self.assertEqual(store.run(continued)['status'], 'completed')
                self.assertFalse(resumed_script)
                # No effectful replay before reading actual source and durable receipt.
                resumed_calls = store.calls(continued)
                self.assertEqual([c['tool_name'] for c in resumed_calls[:2]],
                                 ['file_read', 'file_read'])
                self.assertIn('先做最小只读核查',
                              resumed_requests[0].messages[0]['content']['text'])
                self.assertEqual(task_root(store, continued), original)
                contents = [m['content'] for m in resumed_requests[0].messages if isinstance(m.get('content'), dict)]
                self.assertTrue(any(m.get('continuation_note') == first['note'] for m in contents))
                self.assertTrue(any(m.get('task_checkpoint', {}).get('checkpoint', {}).get('stage') == 'verify' for m in contents))
                second = store.context_checkpoint(session)
                self.assertGreater(second['version'], first['version'])
                self.assertGreater(second['through_seq'], first['through_seq'])
                self.assertGreater(second['trimmed_seq'], first['trimmed_seq'])
                self.assertTrue(builder.jobs)
                self.assertEqual((root / 'receipt.txt').read_text(), 'once')
                self.assertEqual((root / 'verified.txt').read_text(), 'PASS')
                self.assertEqual((root / 'pricing.py').read_text(), versions[2])
                self.assertFalse((root / 'stale.txt').exists())
                for call in store.calls(continued):
                    self.assertEqual(call['state'], 'succeeded', call)
                self.assertEqual(task_context(store, continued)['checkpoint']['stage'], 'complete')
                self.assertFalse(store.unresolved_reviews(session))
            finally:
                await context.aclose()
                store.close()


if __name__ == '__main__':
    unittest.main()
