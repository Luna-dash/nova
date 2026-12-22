"""Offline scenario tests: actual controllers, delegated writes and versioned reviews.

The scripted models choose actions; file contents and ledger transitions are checked
independently by the scenario. This verifies mechanics, not model judgement quality.
"""
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.tools import DelegationTools
from nova.project.entry import bind_project, continuation_prompt
from nova.project.tools import ProjectTools, project_summary
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.delegation.service import ReadonlyProfile
from nova.tools.workspace import workspace_tools
from nova.tools.files import file_tools
from nova.tools.outcome import outcome_tool


def writable_profile():
    return ReadonlyProfile('writer', 'offline-scenario')


class QueueModel:
    def __init__(self):
        self.queue = asyncio.Queue()

    async def generate(self, request):
        return await self.queue.get()


class ProjectLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(str(self.root))
        self.project = self.store.create_project(str(self.root), 'Deliver a reviewed project', ['Outputs meet current criteria'],
                                                 source='user', reason='scenario')
        bind_project(self.store, self.session, self.project['id'])
        self.tasks = []
        self.serial = 0
        self.workers = []
        self.session_serial = 0
        self.start_parent(self.session)

    def start_parent(self, session):
        self.model = QueueModel()
        from nova.project.delegation import work_context_for
        self.bridge = DelegationTools(self.store, writable_profile(), self.workers.pop,
                                      mode='auto', work_context=work_context_for(self.store, session))
        self.project_tools = ProjectTools(self.store, session=session)
        self.controller = Controller(
            self.store, session, self.model, Registry([*workspace_tools(), *file_tools(), outcome_tool()]),
            plugins=[self.bridge, self.project_tools], approval_mode='auto')
        self.controller.send('Execute the current project tasks.')
        self.task = asyncio.create_task(self.controller.drain())
        self.tasks.append(self.task)
        self.session_serial += 1

    async def asyncTearDown(self):
        for task in self.tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.store.close()
        self.tmp.cleanup()

    async def until(self, predicate):
        async def poll():
            while not predicate():
                if self.task.done():
                    self.task.result()
                    self.fail('Parent finished before expected state')
                await asyncio.sleep(.005)
        await asyncio.wait_for(poll(), 5)

    async def tool(self, name, args):
        self.serial += 1
        call = f'call-{self.serial}'
        await self.model.queue.put(ModelReply(calls=[ToolCall(call, name, args)]))
        await self.until(lambda: self.store.db.execute(
            'SELECT 1 FROM calls WHERE provider_call_id=? AND state IN (\'succeeded\',\'failed\',\'denied\')',
            (call,)).fetchone())
        row = dict(self.store.db.execute('SELECT * FROM calls WHERE provider_call_id=?', (call,)).fetchone())
        self.assertEqual(row['state'], 'succeeded', row)
        return row

    async def plan(self, goal, criterion, dependencies=None):
        await self.tool('project_plan', {'project_version': self.project['version'],
                        'goal': goal, 'criteria': [criterion],
                        'dependencies': dependencies or [], 'reason': 'decompose delivery'})
        return next(i for i in self.store.work_items(self.project['id']) if i['goal'] == goal)

    async def dispatch(self, item, path, content):
        item = self.store.work_item(item['id'])
        await self.tool('project_claim', {'item': item['id'], 'version': item['version'],
                        'project_version': item['project_version'], 'owner': 'bounded worker',
                        'reason': 'implement current criterion'})
        attempt = self.store.work_attempts(item['id'])[-1]
        card = {'goal': item['goal'], 'criteria': '\n'.join(item['criteria'])}
        write_args = {'path': path, 'content': content}
        if (self.root / path).exists():
            write_args.update(mode='overwrite', expected_hash=hashlib.sha256((self.root / path).read_bytes()).hexdigest())
        worker = SimpleNamespace(generate=AsyncMock(side_effect=[
            ModelReply(calls=[ToolCall('write', 'file_write', write_args)]),
            ModelReply(text='Implementation complete; main agent must review.')]))
        self.workers.append(worker)
        await self.tool('subagent_run', {'task': card['goal'], 'mode': 'writable',
                        'work_attempt_id': attempt['id'], 'task_card': card})
        await self.until(lambda: self.store.work_attempt_execution_settled(
            self.store.work_attempt(attempt['id'])))
        self.assertEqual(self.store.work_item(item['id'])['state'], 'in_progress')
        await self.tool('project_settle', {'item': item['id'], 'attempt': attempt['id'], 'outcome': 'awaiting_review',
                                         'reason': 'Explicit optional review for this scenario'})
        bound = self.store.work_attempt(attempt['id'])
        self.assertIsNotNone(bound['delegation_id'])
        ident = bound['delegation_id']
        frozen = json.loads(self.store.delegation_snapshot(ident, 'task_card'))
        self.assertEqual(frozen['goal'], item['goal'])
        self.assertEqual(frozen['criteria'], item['criteria'])
        self.assertEqual(frozen['attempt'], attempt['id'])
        self.assertEqual(frozen['project'], self.project['id'])
        link = self.store.delegation(ident)
        input_id = self.store.db.execute(
            'SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (ident,)).fetchone()[0]
        child_input = self.store.input(link['child_session_id'], input_id)
        self.assertEqual(json.loads(child_input['payload_json'])['text'], item['goal'])
        request = worker.generate.call_args_list[0].args[0]
        self.assertIn(item['goal'], str(request))
        self.assertIn(attempt['id'], str(request))
        self.store.freeze_delegation_snapshot(ident, 'task_card', '{}')
        self.assertEqual(json.loads(self.store.delegation_snapshot(ident, 'task_card')), frozen)
        self.assertEqual((self.root / path).read_text(encoding='utf-8'), content)
        self.assertFalse(self.store.work_item_accepted(item['id']))
        return attempt

    async def review(self, item, path, *, passed, reason):
        item = self.store.work_item(item['id'])
        attempt = self.store.work_attempts(item['id'])[-1]
        await self.tool('project_artifact', {'item': item['id'], 'attempt': attempt['id'], 'path': path,
                        'reason': 'Read actual workspace output for independent review'})
        evidence = self.store.work_artifacts(attempt['id'])[-1]['id']
        await self.tool('project_review', {'item': item['id'], 'attempt': attempt['id'], 'version': item['version'],
                        'project_version': item['project_version'],
                        'decision': 'accept' if passed else 'rework',
                        'criteria': [{'criterion': item['criteria'][0], 'passed': passed,
                                      'evidence': [evidence], 'reason': reason}],
                        'reason': reason})
        self.assertEqual(self.store.work_item(item['id'])['state'], 'done' if passed else 'ready')

    async def scenario(self):
        path, bad, good = 'answer.py', 'def answer(): return 41\n', 'def answer(): return 42\n'
        criterion = 'answer() returns 42'
        def inspect():
            namespace = {}
            import types
            from unittest.mock import patch
            values = types.ModuleType('values')
            exec((self.root / 'values.py').read_text(encoding='utf-8'), values.__dict__)
            with patch.dict('sys.modules', {'values': values}):
                exec((self.root / path).read_text(encoding='utf-8'), namespace)
            return namespace['answer']() == 42
        item = await self.plan('Implement code', criterion)
        followup = await self.plan('Publish integration note', 'Integration note names delivered artifact', [item['id']])
        self.assertNotIn(followup['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])
        module = await self.plan('Implement value module', 'value() returns the required base value')
        await self.dispatch(module, 'values.py', 'def value(): return 40\n')
        await self.review(module, 'values.py', passed=True, reason='Checked base value is 40')
        bad = 'from values import value\ndef answer(): return value() + 1\n'
        good = 'from values import value\ndef answer(): return value() + 2\n'
        await self.dispatch(item, path, bad)
        self.assertFalse(inspect())
        await self.review(item, path, passed=False, reason='Independent check failed; correct the missing requirement')
        await self.dispatch(item, path, good)
        self.assertTrue(inspect())
        await self.review(item, path, passed=True, reason='Independent behavior/content check passed')
        self.assertTrue(self.store.work_item_accepted(item['id']))
        self.assertIn(followup['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])
        self.assertEqual(len(self.store.work_reviews(item['id'])), 2)

        # Scope adjustment invalidates old acceptance. Old runs/reviews stay historical.
        self.project = self.store.revise_project(self.project['id'], self.project['version'],
                            goal='Deliver with integration note', source='user', reason='clarify scope')
        self.assertFalse(self.store.work_item_accepted(item['id']))
        self.assertEqual(len(self.store.work_reviews(item['id'])), 2)
        await self.model.queue.put(ModelReply(text='Scope changed; stop for explicit continuation.'))
        await asyncio.wait_for(self.task, 5)
        second = self.store.create_session(str(self.root))
        bind_project(self.store, second, self.project['id'])
        prompt = continuation_prompt(self.store, second)
        self.assertIn('Never replay', prompt)
        self.start_parent(second)
        # New session reads the same ledger but must claim a fresh attempt.
        await self.tool('project_status', {})
        await self.dispatch(module, 'values.py', 'def value(): return 40\n')
        await self.review(module, 'values.py', passed=True, reason='Rechecked base under revised scope')
        await self.dispatch(item, path, good)
        await self.review(item, path, passed=inspect(), reason='Rechecked under revised scope')
        await self.dispatch(followup, 'integration.md', f'Integrated {path}\n')
        await self.review(followup, 'integration.md', passed=path in (self.root / 'integration.md').read_text(),
                          reason='Integration note points to the reviewed deliverable')
        state = project_summary(self.store, second)
        self.assertFalse(state['unfinished'])
        self.assertEqual(len(self.store.work_reviews(item['id'])), 3)
        await self.model.queue.put(ModelReply(text='Delivery accepted.'))
        await asyncio.wait_for(self.task, 5)

    async def test_coding_delivery_rework_scope_and_new_session(self):
        await self.scenario()
