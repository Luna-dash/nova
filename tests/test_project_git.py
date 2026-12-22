"""Real Git worktrees, integrated tests and stale validation evidence."""
import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path

from nova.delegation.service import DelegationService, ReadonlyProfile, READ_TOOLS
from nova.project.git import snapshot
from nova.store.sqlite import Store


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True,
                          text=True, encoding='utf-8').stdout.strip()


class ProjectGitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'main'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        git(self.root, 'config', 'user.email', 'test@example.invalid')
        git(self.root, 'config', 'user.name', 'test')
        (self.root / 'base.txt').write_text('base', encoding='utf-8')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', 'base')
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.project = self.store.create_project(str(self.root), 'integrate', ['tests pass'], source='user', reason='goal')
        self.item = self.store.add_work_item(self.project['id'], 1, 'parallel work', ['tests pass'],
                                             source='user', reason='plan')
        self.store.bind_project(self.session, self.project['id'])
        run_id = self._run()
        self.attempt = self.store.claim_work_item(self.item['id'], self.item['version'], 1,
                                                   owner='main', session_id=self.session, run_id=run_id,
                                                   source='main', reason='claim')

    def _run(self):
        self.store.enqueue(self.session, 'work')
        return self.store.claim(self.session)

    def _success_call(self, script='print(1)', exit_code=0, wrong_revision=False):
        run_id = self.store.latest_run_id(self.session)
        step = self.store.start_step(run_id, {})
        from nova.core.types import ModelReply, ToolCall
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('x', 'code_run', {'script': script}),)), {})
        call = self.store.calls(run_id)[-1]['id']
        self.store.dispatch(call, may_have_effect=True)
        now = snapshot(self.root)
        after = {**now, 'head': '0' * 40} if wrong_revision else now
        self.store.result(call, 'succeeded', 'confirmed',
                          {'exit_code': exit_code, 'git_evidence': {'before': now, 'after': after}})
        return call

    def test_receipt_survives_display_clipping_and_rejects_invalid_present_receipt(self):
        import json
        from nova.project.git import record_validation
        call = self._success_call()
        now = snapshot(self.root)
        receipt = {'version': 1, 'exit_code': 0,
                   'git_evidence': {'before': now, 'after': now}}
        self.store.db.execute('UPDATE calls SET receipt_json=?,result_json=? WHERE id=?',
                              (json.dumps(receipt), json.dumps({'text': 'clipped'}), call))
        self.assertEqual(record_validation(self.store, self.session, self.project['id'], call)['call_id'], call)
        # Even valid legacy display evidence cannot rescue a present bad receipt.
        self.store.db.execute('UPDATE calls SET receipt_json=?,result_json=? WHERE id=?',
                              (json.dumps(dict(receipt, version=999)), json.dumps(receipt), call))
        with self.assertRaisesRegex(ValueError, 'Invalid execution receipt'):
            record_validation(self.store, self.session, self.project['id'], call)

    def test_result_and_receipt_rollback_together(self):
        from unittest.mock import patch
        from nova.core.types import ModelReply, ToolCall
        run = self.store.latest_run_id(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('rollback', 'code_run', {'script': 'print(1)'}),)), {})
        call = self.store.calls(run)[-1]['id']
        self.store.dispatch(call, may_have_effect=True)
        receipt = {'version': 1, 'exit_code': 0}
        event_count = self.store.db.execute('SELECT count(*) FROM events').fetchone()[0]
        with patch.object(self.store, '_message', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                self.store.result(call, 'succeeded', 'confirmed', {'text': 'clipped'}, receipt=receipt)
        row = self.store.db.execute('SELECT state,result_json,receipt_json FROM calls WHERE id=?', (call,)).fetchone()
        self.assertEqual(tuple(row), ('dispatch_intent', None, None))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM events').fetchone()[0], event_count)
        self.store.result(call, 'succeeded', 'confirmed', {'text': 'clipped'}, receipt=receipt)
        row = self.store.db.execute('SELECT receipt_json FROM calls WHERE id=?', (call,)).fetchone()
        import json
        self.assertEqual(json.loads(row[0]), receipt)

    def test_validation_rejects_unavailable_git_evidence(self):
        import json
        from nova.project.git import record_validation
        call = self._success_call()
        row = self.store.db.execute('SELECT result_json FROM calls WHERE id=?', (call,)).fetchone()
        result = json.loads(row[0])
        result['git_evidence']['after'] = {'code': 'git_inspection_unavailable'}
        self.store.db.execute('UPDATE calls SET result_json=? WHERE id=?', (json.dumps(result), call))
        with self.assertRaisesRegex(ValueError, 'current clean integration revision'):
            record_validation(self.store, self.session, self.project['id'], call)

    def test_real_execution_receipt_survives_large_output_and_reopen(self):
        from nova.core.types import ToolContext
        from nova.core.output_boundary import bound_result
        from nova.tools.execution import execution_tools
        from nova.project.git import record_validation
        import json

        async def execute():
            for limit in (0, 200, 12000):
                from nova.core.types import ModelReply, ToolCall
                run = self.store.latest_run_id(self.session)
                step = self.store.start_step(run, {})
                script = 'print(' + repr('中文 evidence "quoted" ') + ' * 10000)'
                self.store.commit_reply(step, ModelReply(calls=(
                    ToolCall('large-' + str(limit), 'code_run', {'script': script}),)), {})
                call = self.store.calls(run)[-1]['id']
                self.store.dispatch(call, may_have_effect=True)
                result = await execution_tools()[0].execute(
                    {'script': script}, ToolContext(self.root, asyncio.Event()))
                self.assertTrue(result.success)
                expected = result.receipt
                result = bound_result(result, limit, self.store, self.session, call)
                self.assertEqual(result.receipt, expected)
                self.assertNotIn('git_evidence', result.content)
                self.store.result(call, 'succeeded', result.effect, result.content,
                                  receipt=result.receipt)
                db = Path(self.tmp.name) / 'state.db'
                with_store = Store(db)
                try:
                    validation = record_validation(with_store, self.session, self.project['id'], call)
                    self.assertEqual(validation['snapshot'], snapshot(self.root))
                    row = with_store.db.execute('SELECT receipt_json FROM calls WHERE id=?', (call,)).fetchone()
                    self.assertEqual(json.loads(row[0]), expected)
                finally:
                    with_store.close()
        asyncio.run(execute())

    def worktree(self, baseline):
        path = Path(self.tmp.name) / ('copy-' + baseline[:7])
        git(self.root, 'worktree', 'add', '-q', '-b', 'task-' + baseline[:7], str(path), baseline)
        return path

    def test_real_worktree_validation_and_conflict(self):
        from nova.project.tools import ProjectTools
        baseline = snapshot(self.root)['head']
        copy = self.worktree(baseline)
        from nova.core.controller import Controller
        from nova.tools.registry import Registry, Tool
        tools = ProjectTools(self.store, session=self.session)
        tools.parent = Controller(self.store, self.session, None,
                                  Registry([Tool('code_run', None)]))
        current = self.store.work_item(self.item['id'])
        tools.parent = Controller(self.store, self.session, None, Registry())
        with self.assertRaisesRegex(ValueError, 'code_run permission'):
            asyncio.run(tools.worktree(
                {'item': current['id'], 'version': current['version'],
                 'project_version': self.store.project(self.project['id'])['version'],
                 'path': str(copy), 'baseline': baseline},
                type('C', (), {'workspace': self.root, 'run_id': None})()))
        tools.parent = Controller(self.store, self.session, None,
                                  Registry([Tool('code_run', None)]))
        record = asyncio.run(tools.worktree(
            {'item': current['id'], 'version': current['version'],
             'project_version': self.store.project(self.project['id'])['version'],
             'path': str(copy), 'baseline': baseline},
            type('C', (), {'workspace': self.root, 'run_id': None})()))
        self.assertEqual(record['repository'], snapshot(self.root)['repository'])
        (copy / 'feature.txt').write_text('one', encoding='utf-8')
        git(copy, 'add', '.')
        git(copy, 'commit', '-qm', 'feature')
        feature = git(copy, 'rev-parse', 'HEAD')
        # Integration must be explicitly built in the main worktree via managed code_run.
        good = self._success_call()
        from nova.project.evidence import inspect_project
        from nova.project.git import record_validation

        def validation_current():
            return inspect_project(self.store, self.project['id']).validation_current(
                self.store, self.store.project(self.project['id'])['version'])

        self.assertFalse(validation_current())
        record_validation(self.store, self.session, self.project['id'], good)
        self.assertTrue(validation_current())
        git(self.root, 'merge', '-q', '--no-ff', '-m', 'integrate', feature)
        self.assertFalse(validation_current())
        (self.root / 'dirty.txt').write_text('x', encoding='utf-8')
        self.assertFalse(validation_current())
        (self.root / 'dirty.txt').unlink()
        clean = self._success_call()
        record_validation(self.store, self.session, self.project['id'], clean)
        self.assertTrue(validation_current())
        # Two branches changing one line: independent success but real integration conflict.
        other = Path(self.tmp.name) / 'other'
        git(self.root, 'worktree', 'add', '-q', '-b', 'other', str(other), baseline)
        (self.root / 'base.txt').write_text('main edit', encoding='utf-8')
        git(self.root, 'commit', '-qam', 'main edit')
        (other / 'base.txt').write_text('other edit', encoding='utf-8')
        git(other, 'commit', '-qam', 'other edit')
        merged = subprocess.run(['git', '-C', str(self.root), 'merge', '--no-edit', 'other'],
                                capture_output=True, text=True, encoding='utf-8')
        self.assertNotEqual(merged.returncode, 0)
        self.assertFalse(validation_current() or snapshot(self.root)['clean'])


    def test_validation_accepts_visible_provider_id_but_rejects_ambiguous_or_foreign_id(self):
        from nova.project.git import record_validation
        good = self._success_call()
        receipt = record_validation(self.store, self.session, self.project['id'], 'x')
        self.assertEqual(receipt['call_id'], good)
        other = self.store.create_session(self.root)
        with self.assertRaisesRegex(ValueError, 'successful main-session'):
            record_validation(self.store, other, self.project['id'], 'x')
        self._success_call()  # Same provider ID in another step is ambiguous.
        with self.assertRaisesRegex(ValueError, 'successful main-session'):
            record_validation(self.store, self.session, self.project['id'], 'x')
        self.assertEqual(record_validation(self.store, self.session, self.project['id'], good)['call_id'], good)

    def test_validation_rejects_untested_or_changed_revision(self):
        from nova.project.git import record_validation
        with self.assertRaisesRegex(ValueError, 'successful main-session'):
            record_validation(self.store, self.session, self.project['id'], 'missing-call')
        changed = self._success_call(wrong_revision=True)
        with self.assertRaisesRegex(ValueError, 'did not test'):
            record_validation(self.store, self.session, self.project['id'], changed)
        (self.root / 'uncommitted.txt').write_text('x', encoding='utf-8')
        fresh = self._success_call()
        with self.assertRaisesRegex(ValueError, 'clean'):
            record_validation(self.store, self.session, self.project['id'], fresh)

    def _register_current_worktree(self, copy, baseline, **overrides):
        item = self.store.work_item(self.item['id'])
        args = dict(session=self.session, project=self.project['id'], item=item['id'],
                    version=item['version'], project_version=item['project_version'],
                    path=str(copy), baseline=baseline, workspace=self.root,
                    run_id=self.store.latest_run_id(self.session))
        args.update(overrides)
        return self.store.register_project_worktree(**args)

    def test_store_worktree_rejects_stale_versions_without_event(self):
        from nova.project.git import records
        baseline = snapshot(self.root)['head']
        copy = self.worktree(baseline)
        item = self.store.work_item(self.item['id'])
        for overrides in ({'version': item['version'] - 1}, {'project_version': 0}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self._register_current_worktree(copy, baseline, **overrides)
            self.assertEqual(records(self.store, 'project_worktree'), [])
        value = self._register_current_worktree(copy, baseline)
        self.assertEqual(value['attempt'], self.attempt['id'])
        self.assertEqual(value['project'], self.project['id'])
        self.assertEqual(value['item_version'], item['version'])
        self.assertEqual(len(records(self.store, 'project_worktree')), 1)
        with self.assertRaises(ValueError):
            self._register_current_worktree(copy, baseline)
        self.assertEqual(len(records(self.store, 'project_worktree')), 1)

    def test_store_worktree_event_failure_rolls_back_and_can_retry(self):
        from nova.project.git import records
        from unittest.mock import patch
        baseline = snapshot(self.root)['head']
        copy = self.worktree(baseline)
        original = self.store._event

        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('injected event failure')

        with patch.object(self.store, '_event', side_effect=fail_after_write):
            with self.assertRaisesRegex(RuntimeError, 'injected event failure'):
                self._register_current_worktree(copy, baseline)
        self.assertEqual(records(self.store, 'project_worktree'), [])
        self.assertFalse(self.store.db.in_transaction)
        self._register_current_worktree(copy, baseline)
        row = self.store.db.execute("SELECT session_id,run_id FROM events WHERE kind='project_worktree'").fetchone()
        self.assertEqual(tuple(row), (self.session, self.store.latest_run_id(self.session)))


if __name__ == '__main__':
    unittest.main()


class ProjectCopyDelegationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'main'
        self.root.mkdir()
        git(self.root, 'init', '-q')
        git(self.root, 'config', 'user.email', 'test@example.invalid')
        git(self.root, 'config', 'user.name', 'test')
        (self.root / 'base.txt').write_text('base', encoding='utf-8')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-qm', 'base')
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.project = self.store.create_project(str(self.root), 'copies', ['tests'],
                                                 source='user', reason='goal')
        self.item = self.store.add_work_item(self.project['id'], 1, 'isolated',
                                             ['tests'], source='user', reason='plan')
        self.store.bind_project(self.session, self.project['id'])
        self.store.enqueue(self.session, 'work')
        self.run = self.store.claim(self.session)
        self.attempt = self.store.claim_work_item(
            self.item['id'], self.store.work_item(self.item['id'])['version'],
            self.store.project(self.project['id'])['version'], owner='main',
            session_id=self.session, run_id=self.run, source='main', reason='claim')
        self.allowed = set(READ_TOOLS) | {'file_write', 'file_patch'}
        from nova.project.delegation import ProjectWorkContext
        self.service = DelegationService(
            self.store, [ReadonlyProfile('worker', 'fixture')],
            parent_tools=lambda _: self.allowed, budget_scope=lambda root: 'budget:' + root,
            work_context=ProjectWorkContext(self.store))

    def create(self, *, path, baseline, mode='file_write', write_paths=('feature.txt',)):
        from nova.core.types import ModelReply, ToolCall
        step = self.store.start_step(self.run, {})
        args = {'task': 'isolated', 'profile': 'worker', 'mode': mode,
                'work_attempt_id': self.attempt['id'], 'write_paths': list(write_paths) if write_paths is not None else None}
        self.store.commit_reply(step, ModelReply(calls=(ToolCall(
            'p', 'subagent_run', {**args, 'write_paths': list(write_paths) if write_paths is not None else None}),)), {})
        call = self.store.calls(self.run)[-1]['id']
        self.store.dispatch(call, may_have_effect=True)
        try:
            record = self.service.create(origin_run_id=self.run, origin_call_id=call, **args,
                                         task_card=None)
        except ValueError:
            self.store.result(call, 'failed', 'none', {'created': False})
            raise
        self.store.result(call, 'succeeded', 'confirmed', {'created': True})
        return record

    def test_registered_copy_binds_child_workspace_and_limited_write(self):
        from nova.core.types import ModelReply, ToolCall
        from nova.project.tools import ProjectTools
        from nova.delegation.access import valid_policy
        baseline = snapshot(self.root)['head']
        copy = Path(self.tmp.name) / 'copy'
        git(self.root, 'worktree', 'add', '-q', '-b', 'isolated', str(copy), baseline)
        from nova.core.controller import Controller
        from nova.tools.registry import Registry, Tool
        tools = ProjectTools(self.store, session=self.session)
        tools.parent = Controller(self.store, self.session, None,
                                  Registry([Tool('code_run', None)]))
        item = self.store.work_item(self.item['id'])
        asyncio.run(tools.worktree({'item': item['id'], 'version': item['version'],
            'project_version': item['project_version'], 'path': str(copy), 'baseline': baseline},
            type('C', (), {'workspace': self.root, 'run_id': self.run})()))
        record = self.create(path=copy, baseline=baseline)
        from nova.delegation.directories import current
        directories = current(self.store, record)
        self.assertEqual(directories['workspace'], str(copy.resolve()))
        self.assertEqual(directories['revision'], 1)
        self.assertTrue(valid_policy(record['effective_policy'], record['effective_policy']['tools']))
        self.assertEqual(record['effective_policy']['mode'], 'file_write')
        child = self.store.session_info(record['child_session_id'])
        self.assertEqual(Path(child['workspace']), copy.resolve())
        from nova.project.delegation import work_context_for
        other = self.store.create_project(str(self.root), 'other', ['tests'],
                                          source='user', reason='switch')
        for project_id in (None, other['id']):
            with self.subTest(historical_project_binding=project_id):
                self.store.db.execute('DELETE FROM session_projects WHERE session_id=?',
                                      (self.session,))
                if project_id is not None:
                    self.store.bind_project(self.session, project_id)
                context = work_context_for(self.store, self.session)
                self.assertEqual(context.workspace(record), str(copy.resolve()))
                with self.assertRaises(ValueError):
                    context.prepare(self.attempt['id'], 'file_write')
        self.store.bind_project(self.session, self.project['id'])
        child_session = record['child_session_id']
        self.store.db.execute('UPDATE sessions SET workspace=? WHERE id=?',
                              (str(self.root), child_session))
        with self.assertRaisesRegex(ValueError, 'directory context changed outside host binding'):
            self.store.claim_next(child_session, managed_root=self.run)
        self.store.db.execute('UPDATE sessions SET workspace=? WHERE id=?',
                              (str(copy.resolve()), child_session))

        async def drive(record):
            replies = iter([ModelReply(calls=(ToolCall('w', 'file_write',
                {'path': 'feature.txt', 'content': 'isolated'}),)), ModelReply('done')])
            class Model:
                async def generate(self, request):
                    return next(replies)
            controller = self.service.make_controller(record['id'], Model(), approval_mode='auto')
            controller.claim_next = lambda session, input_id=None: self.store.claim_next(
                session, input_id, managed_root=self.run)
            await asyncio.wait_for(controller.drain(), 10)
            return controller
        controller = asyncio.run(drive(record))
        self.assertEqual((copy / 'feature.txt').read_text(encoding='utf-8'), 'isolated')
        self.assertEqual((self.root / 'feature.txt').exists(), False)
        self.assertEqual(self.store.calls(controller.last_run)[0]['state'], 'succeeded')

    def test_copy_binding_requires_work_mode_and_clean_revision(self):
        baseline = snapshot(self.root)['head']
        copy = Path(self.tmp.name) / 'copy2'
        git(self.root, 'worktree', 'add', '-q', '-b', 'isolated2', str(copy), baseline)
        from nova.project.tools import ProjectTools
        from nova.core.controller import Controller
        from nova.tools.registry import Registry, Tool
        tools = ProjectTools(self.store, session=self.session)
        tools.parent = Controller(self.store, self.session, None,
                                  Registry([Tool('code_run', None)]))
        item = self.store.work_item(self.item['id'])
        asyncio.run(tools.worktree({'item': item['id'], 'version': item['version'],
            'project_version': item['project_version'], 'path': str(copy), 'baseline': baseline},
            type('C', (), {'workspace': self.root, 'run_id': self.run})()))
        with self.assertRaisesRegex(ValueError, 'Copy-bound'):
            self.create(path=copy, baseline=baseline, mode='readonly', write_paths=None)
        (copy / 'base.txt').write_text('changed', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'changed since registration'):
            self.create(path=copy, baseline=baseline)
