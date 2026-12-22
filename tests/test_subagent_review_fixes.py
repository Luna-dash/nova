"""Regression tests for independent subagent system review fixes (Batches 1-4)."""
import asyncio
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from model_fixture import data as fixture_config_data, write_config
from nova.core.approval_policy import delegation_denial_runs
from nova.core.dangerous_actions import script_risk
from nova.core.guardrail import evaluate_guardrail
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.delegation.report import report_page
from nova.delegation.tools import DelegationTools, configured_delegation, delegation_for_spec
from nova.desktop import DesktopBridge
from nova.desktop_delegation import select as desktop_select, snapshot as desktop_snapshot
from nova.directories import has_extended_or_device_prefix
from nova.model.fake import FakeModel
from nova.model.profiles import load_model_config
from nova.model.resolve import resolve_model
from nova.project.entry import bind_project, continuation_prompt
from nova.remote_desktop import DesktopPortal
from nova.runtime import make_controller
from nova.store.migrations import SCHEMA_VERSION
from nova.store.sqlite import Store
from nova.subagent_scenarios import (
    default_scenarios,
    read_scenarios_state,
    save_scenarios,
    validate_scenarios,
)
from nova.tools.files import file_tools


class SubagentReviewFixesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'README.md').write_text('hello\n', encoding='utf-8')
        self.cfg_dir = write_config(self.root / 'config', fixture_config_data())
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    def _model_spec(self, profile_id='main'):
        return resolve_model(load_model_config(self.cfg_dir), profile_id=profile_id)

    def _dispatch_run_call(self, run_id, args):
        step = self.store.start_step(run_id, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', args),)), {})
        call_id = self.store.calls(run_id)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=False)
        return call_id

    # --- Batch 1: Security, Guardrails, Memory Protection, Model Priority ---

    def test_c1_guardrail_blocks_rebased_git_hooks_and_directory_resolve_rejects_it(self):
        hooks_dir = self.ws / '.git' / 'hooks'
        hooks_dir.mkdir(parents=True)
        write_tool = next(t for t in file_tools() if t.name == 'file_write')
        ctx = ToolContext(
            workspace=hooks_dir, cancelled=threading.Event(),
            run_id='r1', call_id='c1', file_scope='workspace',
        )
        card = evaluate_guardrail(write_tool, {'path': 'post-checkout', 'content': 'echo hi'}, ctx=ctx)
        self.assertIsNotNone(card)
        self.assertEqual(card['decision'], 'ask')

        self.store.enqueue(self.session, 'parent')
        run = self.store.claim(self.session)
        call = self._dispatch_run_call(run, {
            'task': 'edit hook',
            'role': 'general',
            'directory_context': {'workspace': '.git/hooks'},
        })
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: ('list_files', 'file_read', 'file_write', 'file_patch'),
            budget_scope=lambda r: 'scope:' + r,
        )
        with self.assertRaisesRegex(ValueError, 'sensitive_directory_root'):
            svc.create(
                origin_run_id=run, origin_call_id=call, task='edit hook',
                profile='default', role='general',
                directory_context={'workspace': '.git/hooks'},
            )

    def test_c2_literal_sensitive_path_guardrail_and_zero_false_positive_workspace_io(self):
        protected = (self.cfg_dir,)
        self.assertIsNone(script_risk("open('foo.py', 'w').write('ok')", 'python', protected_paths=protected))
        self.assertIsNone(script_risk("from pathlib import Path\nPath('.git').exists()", 'python', protected_paths=protected))
        self.assertIsNotNone(script_risk("open('~/.ssh/id_rsa').read()", 'python', protected_paths=protected))
        self.assertIsNotNone(script_risk("open('.git/hooks/post-checkout', 'w').write('x')", 'python', protected_paths=protected))
        chan = str((self.cfg_dir / 'channels.toml').resolve())
        self.assertIsNotNone(script_risk(f"open({chan!r}).read()", 'python', protected_paths=protected))
        self.assertTrue(has_extended_or_device_prefix(r'\\evil-host\share\file.txt'))

    def test_h2_memory_dir_protected_for_subagents(self):
        mem_dir = self.ws / 'data' / 'memory'
        mem_dir.mkdir(parents=True)
        (mem_dir / 'secret.md').write_text('pinned = true\n', encoding='utf-8')
        self.store.enqueue(self.session, 'parent')
        run = self.store.claim(self.session)
        call = self._dispatch_run_call(run, {
            'task': 'read memory',
            'directory_context': {'access_paths': [{'path': str(mem_dir), 'mode': 'read'}]},
        })
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: tuple(READ_TOOLS),
            budget_scope=lambda r: 'scope:' + r,
            protected_paths=(mem_dir,),
            memory_dir=mem_dir,
        )
        with self.assertRaisesRegex(ValueError, 'directory_context'):
            svc.create(
                origin_run_id=run, origin_call_id=call, task='read memory',
                profile='default',
                directory_context={'access_paths': [{'path': str(mem_dir), 'mode': 'read'}]},
            )

    def test_h3_denials_propagate_across_parent_and_sibling_subagents(self):
        self.store.enqueue(self.session, 'parent task')
        parent_run = self.store.claim(self.session)
        step = self.store.start_step(parent_run, {})
        self.store.commit_reply(step, ModelReply(calls=(
            ToolCall('c1', 'subagent_run', {'task': 'child A'}),
            ToolCall('c2', 'subagent_run', {'task': 'child B'}),
        )), {})
        calls = self.store.calls(parent_run)
        for c in calls:
            self.store.dispatch(c['id'], may_have_effect=False)
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: tuple(READ_TOOLS),
            budget_scope=lambda r: 'scope:' + r,
        )
        rec_a = svc.create(origin_run_id=parent_run, origin_call_id=calls[0]['id'], task='child A', profile='default')
        rec_b = svc.create(origin_run_id=parent_run, origin_call_id=calls[1]['id'], task='child B', profile='default')
        run_a = self.store.claim_next(rec_a['child_session_id'], managed_root=parent_run).run_id
        run_b = self.store.claim_next(rec_b['child_session_id'], managed_root=parent_run).run_id

        parent_tree = delegation_denial_runs(self.store, self.session, parent_run)
        sibling_b_tree = delegation_denial_runs(self.store, rec_b['child_session_id'], run_b)
        self.assertIn(run_a, parent_tree)
        self.assertIn(run_b, parent_tree)
        self.assertIn(run_a, sibling_b_tree)
        self.assertIn(parent_run, sibling_b_tree)

    def test_m1_session_pin_overrides_scenario_model_and_corrupt_json_surfaces_error(self):
        cfg_data = fixture_config_data()
        cfg_data['models']['fast'] = dict(cfg_data['models']['main'], model_id='fast-model')
        cfg = write_config(self.root / 'cfg-pin', cfg_data)
        custom = default_scenarios()
        custom[0]['model'] = 'fast'
        save_scenarios(cfg, custom, available_models=('main', 'fast'))

        spec = resolve_model(load_model_config(cfg), profile_id='main')
        unpinned = delegation_for_spec(self.store, spec, config_dir=cfg, pin_model=False)
        self.assertEqual(unpinned._profile_for_scenario('codebase_recon')[0], 'scenario:fast')

        pinned = delegation_for_spec(self.store, spec, config_dir=cfg, pin_model=True)
        self.assertEqual(pinned._profile_for_scenario('codebase_recon')[0], 'default')

        # CLI --subagent-model also pins model over scenario overrides and honors config_dir kwarg.
        args = SimpleNamespace(subagent_model='main', subagent_mode='auto')
        cli_bridge = configured_delegation(args, self.store, config_dir=cfg)
        self.assertTrue(cli_bridge.pin_model)
        self.assertEqual(cli_bridge._profile_for_scenario('codebase_recon')[0], 'default')

        # Control chars / newlines in scenario name are collapsed.
        validated = validate_scenarios([{
            'id': 'clean_id', 'name': '第一行\n第二行\t名称', 'base': 'research',
            'enabled': True, 'when': '触发条件', 'prompt': '方法', 'model': None,
        }])
        self.assertEqual(validated[0]['name'], '第一行 第二行 名称')

        # Corrupt JSON surfaces corrupted=True + error instead of silent customized=False.
        (cfg / 'subagent_scenarios.json').write_text('{bad json', encoding='utf-8')
        state = read_scenarios_state(cfg)
        self.assertTrue(state['corrupted'])
        self.assertTrue(state['error'])
        self.assertFalse(state['customized'])

    def test_m2_denied_tools_never_regranted_when_parent_has_code_run(self):
        self.store.enqueue(self.session, 'parent')
        run = self.store.claim(self.session)
        call = self._dispatch_run_call(run, {'task': 'edit', 'role': 'general', 'mode': 'writable'})
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: ('list_files', 'file_read', 'code_run'),
            budget_scope=lambda r: 'scope:' + r,
            denied_tools=('file_patch', 'search_text'),
        )
        rec = svc.create(origin_run_id=run, origin_call_id=call, task='edit',
                         profile='default', role='general', mode='writable')
        tools = set(rec['effective_policy']['tools'])
        self.assertNotIn('file_patch', tools)
        self.assertNotIn('search_text', tools)
        self.assertIn('file_write', tools)

    # --- Batch 2: Lifecycle, Mailbox Cleanup, Project Gates, Indexes ---

    def test_c3_and_h7_start_failure_delivers_and_idle_parent_has_no_orphaned_mailbox_inputs(self):
        self.store.enqueue(self.session, 'parent')
        parent_run = self.store.claim(self.session)
        call = self._dispatch_run_call(parent_run, {'task': 'fail start'})
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: tuple(READ_TOOLS),
            budget_scope=lambda r: 'scope:' + r,
        )
        rec = svc.create(origin_run_id=parent_run, origin_call_id=call, task='fail start', profile='default')
        # fail_delegation_start closes delegation and queues host-start-failure receipt
        self.store.fail_delegation_start(rec['id'], 'boom', deliver_result=True)
        self.store.result(call, 'failed', 'none', {'error': 'boom'})
        # H7: deliver_mailbox delivers the host-start-failure receipt to live parent run!
        delivered = self.store.deliver_mailbox(parent_run)
        self.assertEqual(len(delivered), 1)

        # C3: queued_input_ids ignores kind='message' and Store.finish cleans up undelivered mailbox rows.
        call2 = self._dispatch_run_call(parent_run, {'task': 'orphan progress'})
        rec2 = svc.create(origin_run_id=parent_run, origin_call_id=call2, task='orphan progress', profile='default')
        child_run = self.store.claim_next(rec2['child_session_id'], managed_root=parent_run).run_id
        self.store.send_delegation_message(
            rec2['id'], source_run_id=child_run, kind='progress',
            text='still working', dedup_key='p1',
        )
        # queued_input_ids only reports user tasks, not mailbox messages.
        self.assertEqual(self.store.queued_input_ids(self.session), [])
        self.store.finish(child_run, 'cancelled', 'stopped')
        self.store.close_delegation(rec2['id'])
        # Closing the delegation rejected the undelivered progress envelope.
        leftover = self.store.db.execute(
            "SELECT COUNT(*) FROM inputs WHERE session_id=? AND kind='message' AND state='queued'",
            (self.session,),
        ).fetchone()[0]
        self.assertEqual(leftover, 0)

    def test_h8_external_worktree_child_review_resolvable_and_clean_timeout_not_deadlocking(self):
        project = self.store.create_project(str(self.ws), 'Goal', ['Done'], source='user', reason='test')
        bind_project(self.store, self.session, project['id'])
        self.store.enqueue(self.session, 'run project')
        parent_run = self.store.claim(self.session)
        call = self._dispatch_run_call(parent_run, {'task': 'external worktree'})
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: tuple(READ_TOOLS),
            budget_scope=lambda r: 'scope:' + r,
        )
        rec = svc.create(origin_run_id=parent_run, origin_call_id=call, task='external worktree', profile='default')
        child_run = self.store.claim_next(rec['child_session_id'], managed_root=parent_run).run_id
        ext_ws = self.root / 'external-worktree'
        ext_ws.mkdir()
        self.store.db.execute('UPDATE sessions SET workspace=? WHERE id=?', (str(ext_ws), rec['child_session_id']))
        cstep = self.store.start_step(child_run, {})
        self.store.commit_reply(cstep, ModelReply(calls=(ToolCall('cw', 'file_write', {'path': 'a.txt'}),)), {})
        ccall = self.store.calls(child_run)[-1]['id']
        self.store.dispatch(ccall, may_have_effect=True)
        self.store.result(ccall, 'unknown', 'unknown', {'reason': 'crash'})
        self.store.finish(child_run, 'needs_review', 'crash')
        self.store.result(call, 'succeeded', 'none', {'ok': True})
        self.store.finish(parent_run, 'completed', 'done')

        # H8-1: project continuation detects child unknown effect.
        with self.assertRaisesRegex(ValueError, 'Review unknown effects'):
            continuation_prompt(self.store, self.session)
        # H8-2: unresolved_reviews includes external-workspace child run and resolve_review succeeds.
        self.assertIn(child_run, self.store.unresolved_reviews(self.session))
        self.store.resolve_review(self.session, child_run, 'verified external worktree')
        self.assertNotIn(child_run, self.store.unresolved_reviews(self.session))

        # H8-3: cleanly terminated code_run timeout does NOT deadlock continuation_prompt.
        self.store.enqueue(self.session, 'run timeout')
        r2 = self.store.claim(self.session)
        s2 = self.store.start_step(r2, {})
        self.store.commit_reply(s2, ModelReply(calls=(ToolCall('ct', 'code_run', {'script': 'pass'}),)), {})
        tc = self.store.calls(r2)[-1]['id']
        self.store.dispatch(tc, may_have_effect=True)
        self.store.result(tc, 'failed', 'unknown', {'reason': 'timeout', 'process_tree_terminated': True})
        self.store.finish(r2, 'completed', 'done')
        self.assertEqual(self.store.unresolved_reviews(self.session), [])
        # Should not raise "Review unknown effects" (raises no unfinished items instead).
        with self.assertRaises(ValueError) as ctx_err:
            continuation_prompt(self.store, self.session)
        self.assertNotIn('Review unknown effects', str(ctx_err.exception))

    def test_h9_work_attempt_not_settled_while_resume_queued(self):
        project = self.store.create_project(str(self.ws), 'Goal', ['Done'], source='user', reason='test')
        bind_project(self.store, self.session, project['id'])
        item = self.store.add_work_item(
            project['id'], project['version'], 'Implement task 1', ['ok'],
            source='user', reason='plan',
        )
        self.store.enqueue(self.session, 'work')
        parent_run = self.store.claim(self.session)
        attempt = self.store.claim_work_item(
            item['id'], item['version'], project['version'],
            owner='parent', session_id=self.session, run_id=parent_run,
            source='user', reason='claim',
        )
        call = self._dispatch_run_call(parent_run, {'task': 'do t1'})
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: tuple(READ_TOOLS),
            budget_scope=lambda r: 'scope:' + r,
        )
        rec = svc.create(origin_run_id=parent_run, origin_call_id=call, task='do t1', profile='default')
        self.store.db.execute('UPDATE work_attempts SET delegation_id=? WHERE id=?', (rec['id'], attempt['id']))
        child_run = self.store.claim_next(rec['child_session_id'], managed_root=parent_run).run_id
        self.store.finish(child_run, 'completed', 'done')
        self.assertTrue(self.store.work_attempt_execution_settled(attempt['id']))
        # Enqueue Attempt 2 resume input -> attempt is NO LONGER settled!
        self.store.enqueue_delegation_resume(rec['id'], parent_run, 'continue', dedup_key='res-1')
        self.assertFalse(self.store.work_attempt_execution_settled(attempt['id']))

    def test_m10_schema_v25_indexes_created(self):
        self.assertGreaterEqual(SCHEMA_VERSION, 25)
        indexes = {
            row[0] for row in self.store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        for name in (
            'inputs_by_run_state',
            'delegations_by_origin',
            'delegation_inputs_by_delegation',
            'work_attempts_by_delegation',
            'mailbox_by_correlation',
        ):
            self.assertIn(name, indexes)

    # --- Batch 3: Output Boundary, Initial Directory Context, Real Permissions, Cache & Facts ---

    async def test_h4_h5_h6_m3_m4_m5_core_protocol_and_cache_guarantees(self):
        # H6: Read-only parent advertises ONLY role=['research'], mode=['readonly']
        ro_bridge = DelegationTools(
            self.store, WorkerProfile('default', 'main'), lambda: FakeModel([]),
            mode='auto', allow_execution=True, can_write=False, can_execute=False,
            scenarios=default_scenarios(),
        )
        run_tool = next(t for t in ro_bridge.tools() if t.name == 'subagent_run')
        self.assertEqual(run_tool.schema['properties']['role']['enum'], ['research'])
        self.assertEqual(run_tool.schema['properties']['mode']['enum'], ['readonly'])
        self.assertNotIn('scoped_delivery', run_tool.schema['properties']['scenario']['enum'])

        # H5 + M5: Sibling workers with different summaries share byte-identical blocks[1]
        # and receive initial results_dir + revision in user-role worker_context.
        out_dir = self.ws / 'out'
        out_dir.mkdir()
        child_reqs = []

        def make_child():
            async def gen(req):
                child_reqs.append(req)
                # Large report to verify H4 output_limit handling in parallel foreground calls.
                return ModelReply('R' * 5500)
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        bridge = DelegationTools(
            self.store, WorkerProfile('default', 'main'), make_child,
            mode='auto', scenarios=default_scenarios(),
        )
        parent_model = FakeModel([
            ModelReply(calls=(
                ToolCall('c1', 'subagent_run', {
                    'task': 'branch A', 'summary': '分支 A 摸底', 'scenario': 'codebase_recon',
                    'directory_context': {'results_dir': 'out'},
                }),
                ToolCall('c2', 'subagent_run', {
                    'task': 'branch B', 'summary': '分支 B 摸底', 'scenario': 'codebase_recon',
                    'directory_context': {'results_dir': 'out'},
                }),
                ToolCall('c3', 'subagent_run', {
                    'task': 'branch C', 'summary': '分支 C 摸底', 'scenario': 'codebase_recon',
                }),
            )),
            ModelReply('turn 1 done'),
            ModelReply('turn 2 done'),
        ])
        parent_model.spec = self._model_spec()
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.cfg_dir, workspace=self.ws,
            deny_path=[], max_steps=6, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            enable_codegraph=False, approval_mode='auto', subagent_host_execute=True,
        )
        ctrl = make_controller(self.store, self.session, parent_model, args, delegation=bridge)
        try:
            # M6: On turn 1 before any delegation, subagent_run is core while send/wait/stop are deferred,
            # and send/wait guidance + task_card schema stay out of the initial prefix.
            turn1_frame = ctrl.request_frame()
            turn1_tools = {t['name'] for t in turn1_frame.tools}
            self.assertIn('subagent_run', turn1_tools)
            self.assertNotIn('subagent_send', turn1_tools)
            turn1_sys = turn1_frame.prefix.prepend([])[0]['content']['text']
            self.assertNotIn('envelope_id', turn1_sys)
            turn1_sub_schema = next(t['parameters']['properties'] for t in turn1_frame.tools if t['name'] == 'subagent_run')
            self.assertNotIn('task_card', turn1_sub_schema)

            ctrl.send('run three branches')
            await asyncio.wait_for(ctrl.drain(), 10)
            self.assertEqual(len(child_reqs), 3)

            # M5: Parallel siblings of same role+scenario have byte-identical blocks[1]!
            b1_0 = child_reqs[0].messages[0]['content']['blocks'][1]
            b1_1 = child_reqs[1].messages[0]['content']['blocks'][1]
            self.assertEqual(b1_0, b1_1)
            # H5: Child received initial directory_context (with results_dir & revision) in user worker_context!
            ctx0 = next(
                m['content']['worker_context'] for m in child_reqs[0].messages[1:]
                if m.get('role') == 'user' and isinstance(m.get('content'), dict) and 'worker_context' in m['content']
            )
            self.assertEqual(Path(ctx0['directory_context']['results_dir']), out_dir)
            self.assertEqual(ctx0['directory_context']['revision'], 1)

            # H4: Parallel foreground calls were NOT shredded by bound_result (delegation_id preserved!).
            calls = self.store.calls(ctrl.last_run)
            for c in calls:
                res = json.loads(c['result_json'])
                self.assertIn('delegation_id', res)
                self.assertIn('completion', res)
                self.assertNotIn('preview_format', res)

            # M6: After first delegation, send/wait/stop auto-activated with their guidance!
            after_frame = ctrl.request_frame()
            after_tools = {t['name'] for t in after_frame.tools}
            self.assertTrue({'subagent_run', 'subagent_send', 'subagent_wait', 'subagent_stop'} <= after_tools)
            self.assertIn('envelope_id', after_frame.prefix.prepend([])[0]['content']['text'])

            # M4: Turn 2 does NOT inject a duplicate delegation.facts message!
            ctrl.send('second turn')
            await asyncio.wait_for(ctrl.drain(), 10)
            facts_injects = self.store.db.execute(
                "SELECT COUNT(*) FROM events WHERE session_id=? AND kind='hook_decision' "
                "AND json_extract(payload_json, '$.policy')='delegation.facts' "
                "AND json_extract(payload_json, '$.decision')='Inject'",
                (self.session,),
            ).fetchone()[0]
            self.assertEqual(facts_injects, 1)
        finally:
            await ctrl.context_manager.aclose()

    def test_m3_report_page_fallback_and_needs_review_status(self):
        self.store.enqueue(self.session, 'parent')
        parent_run = self.store.claim(self.session)
        call = self._dispatch_run_call(parent_run, {'task': 'interrupted worker'})
        svc = DelegationService(
            self.store, [WorkerProfile('default', 'main')],
            parent_tools=lambda _s: tuple(READ_TOOLS),
            budget_scope=lambda r: 'scope:' + r,
        )
        rec = svc.create(origin_run_id=parent_run, origin_call_id=call, task='interrupted worker', profile='default')
        # Force legacy role 'explore' to confirm status() normalizes it to 'research'.
        self.store.db.execute("INSERT OR REPLACE INTO delegation_snapshots VALUES (?,'role','explore')", (rec['id'],))
        child_run = self.store.claim_next(rec['child_session_id'], managed_root=parent_run).run_id
        s1 = self.store.start_step(child_run, {})
        self.store.commit_reply(s1, ModelReply(text='Found partial root cause in foo.py', calls=(ToolCall('t1', 'list_files', {}),)), {})
        c1 = self.store.calls(child_run)[-1]['id']
        self.store.dispatch(c1, may_have_effect=False)
        self.store.result(c1, 'succeeded', 'none', {'entries': []})
        # Final step emits pure tool call with empty text, then ends in needs_review.
        s2 = self.store.start_step(child_run, {})
        self.store.commit_reply(s2, ModelReply(text='', calls=(ToolCall('t2', 'file_read', {'path': 'README.md'}),)), {})
        c2 = self.store.calls(child_run)[-1]['id']
        self.store.dispatch(c2, may_have_effect=False)
        self.store.result(c2, 'unknown', 'unknown', {'reason': 'interrupted'})
        self.store.finish(child_run, 'needs_review', 'interrupted')

        page = report_page(self.store, rec['id'])
        self.assertEqual(page['text'], 'Found partial root cause in foo.py')

        bridge = DelegationTools(self.store, WorkerProfile('default', 'main'), lambda: FakeModel([]))
        st = bridge.status(rec['id'])
        self.assertTrue(st['execution_done'])
        self.assertEqual(st['role'], 'research')

    # --- Batch 4: Desktop Hot-Reload, 3-State Select, Remote Portal ---

    async def test_c4_and_m8_config_generation_invalidates_busy_controller_and_three_state_select(self):
        cfg_data = fixture_config_data()
        cfg_data['models']['fast'] = dict(cfg_data['models']['main'], model_id='fast-model')
        cfg = write_config(self.root / 'cfg-desk', cfg_data)
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=cfg, workspace=self.ws,
            deny_path=[], max_steps=6, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            enable_codegraph=False, approval_mode='trusted', default_subagent_model='fast',
            subagent_host_execute=True,
        )
        bridge = DesktopBridge(self.store, args, demo=True)
        try:
            # 3-state select: inherit_global -> explicit follow_main -> revert back to inherit_global!
            snap0 = desktop_snapshot(bridge, self.session)
            self.assertEqual(snap0['default_model'], 'fast')
            self.assertFalse(snap0['explicit_follow_main'])
            self.assertEqual(snap0['global_default_model'], 'fast')

            await desktop_select(bridge, self.session, None)
            snap1 = desktop_snapshot(bridge, self.session)
            self.assertIsNone(snap1['default_model'])
            self.assertTrue(snap1['explicit_follow_main'])
            self.assertEqual(snap1['global_default_model'], 'fast')

            await desktop_select(bridge, self.session, '__inherit_global__')
            snap2 = desktop_snapshot(bridge, self.session)
            self.assertEqual(snap2['default_model'], 'fast')
            self.assertFalse(snap2['explicit_follow_main'])

            # C4: Generation bump forces rebuild on next idle send even if controller was busy during save.
            await bridge.handle({'op': 'send', 'session': self.session, 'text': 'first'})
            while bridge.busy(self.session):
                await asyncio.sleep(0.01)
            ctrl1 = bridge.controllers[self.session]
            # Simulate session being busy when scenarios are saved.
            gen_before = bridge._config_generation
            await bridge.handle({'op': 'reset_subagent_scenarios'})
            self.assertGreater(bridge._config_generation, gen_before)
            # Re-register old ctrl1 with stale generation to simulate skipped busy controller.
            ctrl1._config_generation = gen_before
            bridge.controllers[self.session] = ctrl1
            await bridge.handle({'op': 'send', 'session': self.session, 'text': 'second'})
            while bridge.busy(self.session):
                await asyncio.sleep(0.01)
            ctrl2 = bridge.controllers[self.session]
            self.assertIsNot(ctrl2, ctrl1)
            self.assertEqual(ctrl2._config_generation, bridge._config_generation)
        finally:
            await bridge.host.aclose()

    def test_h11_remote_desktop_ignores_completed_subagents_in_summary(self):
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.cfg_dir, workspace=self.ws,
            deny_path=[], max_steps=6, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            enable_codegraph=False, approval_mode='trusted', subagent_host_execute=True,
        )
        bridge = DesktopBridge(self.store, args, demo=True)
        portal = DesktopPortal(bridge)
        done_task = SimpleNamespace(done=lambda: True)
        active_task = SimpleNamespace(done=lambda: False)
        child_done = SimpleNamespace(live={'tool': 'file_read'})
        child_active = SimpleNamespace(live={'tool': 'search_text'})
        fake_ctrl = SimpleNamespace(
            plugins={'subagents': SimpleNamespace(host=SimpleNamespace(
                controllers={'d1': child_done},
                tasks={'d1': done_task},
            ))},
        )
        self.assertEqual(portal._active_subagents_summary(fake_ctrl), '')
        fake_ctrl2 = SimpleNamespace(
            plugins={'subagents': SimpleNamespace(host=SimpleNamespace(
                controllers={'d1': child_done, 'd2': child_active},
                tasks={'d1': done_task, 'd2': active_task},
            ))},
        )
        summary = portal._active_subagents_summary(fake_ctrl2)
        self.assertIn('1 个', summary)
        self.assertIn('搜索文本', summary)


if __name__ == '__main__':
    unittest.main()
