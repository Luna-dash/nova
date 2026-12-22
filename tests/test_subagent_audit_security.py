"""Independent audit Batch 1 regressions: Windows extended-path prefix, child scope isolation,
denial inheritance across delegation/resume, child needs_review resolution, hook_denied_tools,
.git worktree pointer redline, and cascading child soft-delete."""
import asyncio
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest

from nova.core.approval_policy import delegation_denial_runs
from nova.core.controller import Controller
from nova.core.dangerous_actions import is_hard_sensitive_path
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.delegation.host import DelegationHost
from nova.desktop_recovery import recovery_status
from nova.directories import checked_directory
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.files import file_tools
from nova.tools.registry import Registry
from nova.tools.workspace import ReadError, Workspace, checked_access_path, workspace_tools


class SubagentAuditSecurityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'a.txt').write_text('hello', encoding='utf-8')
        self.protected = self.root / 'protected'
        self.protected.mkdir()
        (self.protected / 'channels.toml').write_text('api_key = "secret"\n', encoding='utf-8')
        self.shared = self.root / 'shared'
        self.shared.mkdir()
        (self.shared / 'doc.txt').write_text('readonly doc', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    def _dispatch_run_call(self, run_id, args):
        step = self.store.start_step(run_id, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('p1', 'subagent_run', args),)), {})
        call_id = self.store.calls(run_id)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        return call_id

    def test_windows_extended_and_device_prefixes_rejected(self):
        ctx = SimpleNamespace(
            workspace=self.ws, files_dir=None, memory_dir=None,
            access_paths=(), file_scope='full',
            protected_paths=(self.protected,), cancelled=threading.Event(),
        )
        ws = Workspace(ctx, (self.protected,), threading.Event())
        target_str = str(self.protected / 'channels.toml')
        for bad in (
            r'\\?' + '\\' + target_str,
            '//?/' + target_str.replace('\\', '/'),
            r'\\.' + '\\' + target_str,
            '//./' + target_str.replace('\\', '/'),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ReadError) as cm:
                    ws.target(bad)
                self.assertEqual(str(cm.exception), 'denied_path')
                with self.assertRaises(ValueError):
                    checked_access_path(bad)
                with self.assertRaises(ValueError):
                    checked_directory(bad)

    async def test_child_does_not_escalate_read_grant_or_bypass_directory_context(self):
        self.store.enqueue(self.session, 'narrowed worker')
        run_id = self.store.claim(self.session)
        other_trusted = self.root / 'other_trusted'
        other_trusted.mkdir()
        (other_trusted / 'secret.txt').write_text('do not touch', encoding='utf-8')
        args = {
            'task': 'read shared only',
            'role': 'general',
            'directory_context': {'access_paths': [{'path': str(self.shared), 'mode': 'read'}]},
        }
        call_id = self._dispatch_run_call(run_id, args)
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'file_write', 'file_patch', 'code_run'},
            budget_scope=lambda r: 'b:' + r,
            protected_paths=(self.protected,),
            allow_execution=True,
            file_scope='trusted_paths',
            trusted_paths=(str(self.shared), str(other_trusted)),
        )
        record = service.create(origin_run_id=run_id, origin_call_id=call_id, profile='readonly', **args)
        parent = Controller(
            self.store, self.session, SimpleNamespace(), Registry(workspace_tools()),
            approval_mode='trusted', file_scope='trusted_paths',
            trusted_paths=(str(self.shared), str(other_trusted)),
        )
        parent.active = run_id
        host = DelegationHost(service, parent, max_workers=1)
        self.addAsyncCleanup(host.aclose, grace=0.2)

        worker_model = FakeModel([
            ModelReply(calls=(
                ToolCall('c1', 'file_read', {'path': str(self.shared / 'doc.txt')}),
                ToolCall('c2', 'file_write', {'path': str(self.shared / 'doc.txt'), 'content': 'pwned'}),
                ToolCall('c3', 'file_read', {'path': str(other_trusted / 'secret.txt')}),
            )),
            ModelReply('done'),
        ])
        report = await asyncio.wait_for(host.start_child(record['id'], worker_model), 5)
        self.assertEqual(report['status'], 'completed')
        self.assertEqual((self.shared / 'doc.txt').read_text(encoding='utf-8'), 'readonly doc')
        calls = self.store.calls(report['run_id'])
        self.assertEqual(calls[0]['state'], 'succeeded')
        self.assertEqual(calls[1]['state'], 'failed')
        self.assertEqual(calls[1]['effect'], 'none')
        self.assertEqual(calls[2]['state'], 'failed')

    async def test_parent_and_attempt1_denials_persist_across_delegation_and_resume(self):
        self.store.enqueue(self.session, 'root task')
        parent_run = self.store.claim(self.session)
        step = self.store.start_step(parent_run, {})
        self.store.commit_reply(step, ModelReply(calls=(
            ToolCall('p0', 'code_run', {'type': 'python', 'script': 'print(1)'}),
            ToolCall('p1', 'subagent_run', {'task': 'attempt 1 scope', 'role': 'general'}),
        )), {})
        calls = self.store.calls(parent_run)
        c_denied, c_sub = calls[0]['id'], calls[1]['id']
        self.store.approval_event(parent_run, 'approval_decided', {'id': c_denied, 'allow': False, 'reason': 'user said no'})
        self.store.result(c_denied, 'not_started', 'none', {'reason': 'denied'})
        self.store.dispatch(c_sub, may_have_effect=True)

        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'file_write', 'file_patch', 'code_run'},
            budget_scope=lambda r: 'b:' + r,
            allow_execution=True,
        )
        rec = service.create(origin_run_id=parent_run, origin_call_id=c_sub, profile='readonly',
                             task='attempt 1 scope', role='general')
        child_session = rec['child_session_id']
        # Attempt 1 runs and succeeds
        claim1 = self.store.claim_next(child_session, managed_root=parent_run)
        r1 = claim1.run_id
        self.assertIn(parent_run, delegation_denial_runs(self.store, child_session, r1))
        self.store.finish(r1, 'completed')

        # Attempt 2 resumed via enqueue_delegation_resume sees parent denial AND attempt 1 scope
        resumed_input_id = self.store.enqueue_delegation_resume(
            rec['id'], parent_run, 'attempt 2 follow-up', dedup_key='k2'
        )
        claim2 = self.store.claim_next(child_session, resumed_input_id, managed_root=parent_run)
        r2 = claim2.run_id
        denial_runs = delegation_denial_runs(self.store, child_session, r2)
        self.assertIn(parent_run, denial_runs)
        self.assertIn(r1, denial_runs)
        self.assertIn(r2, denial_runs)
        self.assertTrue(any(
            row['payload'].get('allow') is False
            for r_id in denial_runs
            for row in self.store.approval_history(r_id, 'approval_decided')
        ))

    async def test_hidden_child_needs_review_can_be_resolved_from_parent_and_access_check_is_effect_none(self):
        # 1) access_check ReadError returns effect='none' (never fabricates needs_review)
        def deny_write(args, ctx):
            raise ReadError('outside_worker_write_paths')
        tools = {t.name: t for t in file_tools(access_check=deny_write)}
        res = await tools['file_write'].execute({'path': 'a.txt', 'content': 'x'}, SimpleNamespace())
        self.assertFalse(res.success)
        self.assertEqual(res.effect, 'none')

        # 2) If a child DOES enter needs_review, parent can see and resolve it directly.
        self.store.enqueue(self.session, 'root')
        parent_run = self.store.claim(self.session)
        call_id = self._dispatch_run_call(parent_run, {'task': 'child task'})
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS,
            budget_scope=lambda r: 'b:' + r,
        )
        rec = service.create(origin_run_id=parent_run, origin_call_id=call_id, profile='readonly', task='child task')
        child_run = self.store.claim_next(rec['child_session_id'], managed_root=parent_run).run_id
        cstep = self.store.start_step(child_run, {})
        self.store.commit_reply(cstep, ModelReply(calls=(ToolCall('w1', 'file_write', {'path': 'a.txt', 'content': 'z'}),)), {})
        wcall = self.store.calls(child_run)[-1]['id']
        self.store.dispatch(wcall, may_have_effect=True)
        self.store.result(wcall, 'unknown', 'unknown', {'reason': 'interrupted'})
        self.store.finish(child_run, 'needs_review')
        self.store.result(call_id, 'succeeded', 'confirmed', {'ok': True})
        self.store.finish(parent_run, 'completed')

        status = recovery_status(self.store, self.session, self.store.run(parent_run))
        self.assertIn(child_run, status['unresolved_reviews'])
        self.assertEqual(status['unknown_calls']['count'], 1)

        # Unrelated session in same workspace still cannot resolve it.
        sibling = self.store.create_session(self.ws)
        with self.assertRaises(ValueError):
            self.store.resolve_review(sibling, child_run, 'unauthorized')

        # Parent session CAN resolve its child's needs_review cleanly.
        self.store.resolve_review(self.session, child_run, 'verified workspace file intact')
        self.assertEqual(self.store.unresolved_reviews(self.session), [])

    def test_writable_respects_hook_denied_tools_and_git_pointer_redline_and_delete_cascade(self):
        self.store.enqueue(self.session, 'patch only')
        run_id = self.store.claim(self.session)
        args = {'task': 'patch file', 'mode': 'writable'}
        call_id = self._dispatch_run_call(run_id, args)
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'file_patch'},  # file_write explicitly denied!
            budget_scope=lambda r: 'b:' + r,
        )
        rec = service.create(origin_run_id=run_id, origin_call_id=call_id, profile='readonly', **args)
        self.assertIn('file_patch', rec['effective_policy']['tools'])
        self.assertNotIn('file_write', rec['effective_policy']['tools'])
        self.store.result(call_id, 'succeeded', 'confirmed', {'ok': True})
        self.store.finish(run_id, 'completed')

        # Git worktree .git pointer file & worktree config are Tier-1 hard sensitive paths.
        self.assertTrue(is_hard_sensitive_path(Path('/repo/wt1/.git')))
        self.assertTrue(is_hard_sensitive_path(Path('/repo/.git/config.worktree')))
        self.assertTrue(is_hard_sensitive_path(Path('/repo/.git/worktrees/wt1/config')))
        self.assertTrue(is_hard_sensitive_path(Path('/repo/.git/worktrees/wt1/gitdir')))

        # Deleting parent session cascades deleted_at to child sessions.
        child_id = rec['child_session_id']
        self.assertIsNone(self.store.session_info(child_id)['deleted_at'])
        self.store.delete_session(self.session)
        self.assertIsNotNone(self.store.session_info(child_id)['deleted_at'])
        journal = self.store.work_journal(days=7)
        self.assertEqual(journal['total_runs'], 0)
