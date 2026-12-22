"""Regression tests for unified context trigger budgets, tool-arg folding, full-compaction tail sizing, and output boundary upgrades."""
from pathlib import Path
import json
import tempfile
import time
from types import SimpleNamespace as NS
import unittest

from nova.context.contracts import ContextBudget, DEFAULT_CONTEXT_TRIGGER
from nova.context.manager import ContextManager
from nova.context.microcompact import (
    apply_microcompaction,
    plan_microcompaction,
)
from nova.core.limits import RunLimits, scale_tool_limits
from nova.core.output_boundary import ENVELOPE_CHARS, bound_result, encoded
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.model.fake import FakeModel
from nova.prompt import assemble
from nova.runtime import make_controller
from nova.store.sqlite import Store
from test_context_manager import Builder


class ContextBudgetRedesignTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.ws))

    def test_large_completed_tool_use_args_fold_view_only_and_recover_via_context_page(self):
        self.store.enqueue(self.session, 'write big file')
        run = self.store.claim_next(self.session).run_id
        big_body = 'HEADER_LINE\n' + ('body_line = 12345\n' * 300) + 'FOOTER_SENTINEL_END\n'
        step1 = self.store.start_step(run, {'id': 's1'})
        self.store.commit_reply(
            step1,
            ModelReply(calls=(ToolCall('fw-1', 'file_write', {'path': 'big.py', 'content': big_body}),)),
            {'file_write': '1'},
        )
        cid1 = self.store.calls(run)[-1]['id']
        self.store.dispatch(cid1, may_have_effect=True)
        self.store.result(cid1, 'succeeded', 'confirmed', {'path': 'big.py', 'bytes': len(big_body)})

        # Latest batch stays protected; also include an unpaired call to prove in-flight args are untouched.
        step2 = self.store.start_step(run, {'id': 's2'})
        self.store.commit_reply(
            step2,
            ModelReply(calls=(ToolCall('fw-2', 'file_write', {'path': 'latest.py', 'content': big_body}),)),
            {'file_write': '1'},
        )
        cid2 = self.store.calls(run)[-1]['id']
        self.store.dispatch(cid2, may_have_effect=True)
        self.store.result(cid2, 'succeeded', 'confirmed', {'path': 'latest.py', 'bytes': len(big_body)})

        rows = self.store.context_records(run)
        compacted, pruned_ids, _ = plan_microcompaction(
            rows, active_run=run, keep_recent_batches=1, fold_call_args=True)
        self.assertEqual(pruned_ids, frozenset({'fw-1'}))

        # Older file_write args folded with head+tail preview & context_page pointer.
        a1 = next(r for r in compacted if r['message']['role'] == 'assistant'
                  and r['message']['content']['calls'][0]['id'] == 'fw-1')
        folded_content = a1['message']['content']['calls'][0]['args']['content']
        self.assertTrue(folded_content.startswith('[microcompacted arg:'))
        self.assertIn('HEADER_LINE', folded_content)
        self.assertIn('FOOTER_SENTINEL_END', folded_content)
        self.assertIn(a1['id'], folded_content)
        self.assertLess(len(folded_content), 900)

        # Latest batch stays verbatim.
        a2 = next(r for r in compacted if r['message']['role'] == 'assistant'
                  and r['message']['content']['calls'][0]['id'] == 'fw-2')
        self.assertEqual(a2['message']['content']['calls'][0]['args']['content'], big_body)

        # SQLite original history is untouched and losslessly recoverable via context_page.
        page = self.store.context_page(self.session, a1['id'], offset=0, limit=16000)
        self.assertIn('HEADER_LINE', page['text'])
        self.assertIn('FOOTER_SENTINEL_END', page['text'])
        self.assertEqual(json.loads(page['text'])['calls'][0]['args']['content'], big_body)

        # Deterministic replay via apply_microcompaction matches plan_microcompaction byte-for-byte.
        replayed, count = apply_microcompaction(rows, pruned_ids)
        self.assertEqual(count, 1)
        self.assertEqual(replayed, compacted)

    async def test_tighter_warm_cache_roi_gate_goes_directly_to_full_compaction_on_moderate_savings(self):
        # Context is ~6600 tokens (trigger=6000); folding older read saves ~2200 tokens (~37% of trigger)
        # and leaves ~4400 tokens (~73% of trigger). Under tighter ROI gate (<=40% & >=50% saved),
        # warm cache skips standalone microcompaction and runs ONE full compaction directly.
        self.store.enqueue(self.session, 'moderate tool + prose session')
        run = self.store.claim_next(self.session).run_id
        s0 = self.store.start_step(run, {'id': 's0'})
        self.store.commit_reply(s0, ModelReply(calls=(ToolCall('r0', 'file_read', {'path': 'a.py'}),)), {'file_read': '1'})
        cid0 = self.store.calls(run)[-1]['id']
        self.store.dispatch(cid0)
        self.store.result(cid0, 'succeeded', 'none', {
            'path': 'a.py', 'start_line': 1, 'end_line': 80,
            'content': '\n'.join(f'{i}: ' + 'x' * 90 for i in range(1, 81)),
        })
        for i in range(4):
            st = self.store.start_step(run, {'id': f'p-{i}'})
            self.store.commit_reply(st, ModelReply(text=f'analysis {i}: ' + 'y' * 3600), {})

        builder = Builder('clean handoff note')
        budget = ContextBudget(prepare=4500, trigger=6000, target=2000, note=400,
                               window=32000, output=1000, safety=500)
        manager = ContextManager(self.store, self.session, builder, budget=budget)
        try:
            manager._last_activity_monotonic = time.monotonic()
            manager._cache_observed = True
            manager._last_cached_tokens = 5000
            await manager.prepare(run)
            self.assertEqual(len(builder.jobs), 1)
            self.assertIn(manager.last['publication'], ('within_target', 'above_target'))
        finally:
            await manager.aclose()

    async def test_full_compaction_uses_net_tail_budget_free_folds_older_tail_and_stays_prefix_stable(self):
        # Simulate production 80k trigger with ~9k fixed prompt+tools + multiple tool batches.
        self.store.enqueue(self.session, 'build feature end to end')
        run = self.store.claim_next(self.session).run_id

        # Seed 8 batches of ~35k chars (~11k tokens each) -> total > 80k trigger.
        for i in range(8):
            step = self.store.start_step(run, {'id': f'step-{i}'})
            if i == 5:
                # Batch 5: big file_write args (will survive in tail and be free-folded!)
                self.store.commit_reply(
                    step,
                    ModelReply(calls=(ToolCall(f'c-{i}', 'file_write', {
                        'path': f'mod_{i}.py',
                        'content': f'START_{i}\n' + ('code = 1\n' * 1200) + f'END_{i}\n',
                    }),)),
                    {'file_write': '1'},
                )
                cid = self.store.calls(run)[-1]['id']
                self.store.dispatch(cid, may_have_effect=True)
                self.store.result(cid, 'succeeded', 'confirmed', {'path': f'mod_{i}.py', 'bytes': 11000})
            else:
                self.store.commit_reply(
                    step,
                    ModelReply(calls=(ToolCall(f'c-{i}', 'file_read', {'path': f'f_{i}.py'}),)),
                    {'file_read': '1'},
                )
                cid = self.store.calls(run)[-1]['id']
                self.store.dispatch(cid)
                body = '\n'.join(f'{ln}: ' + ('a' * 120) for ln in range(1, 240))
                self.store.result(cid, 'succeeded', 'none', {
                    'path': f'f_{i}.py', 'start_line': 1, 'end_line': 239, 'content': body,
                })

        # Add a ~9k token fixed tool schema set to verify net fresh-tail budget is NOT starved.
        heavy_tools = [
            {'name': f'tool_{k}', 'description': 'd' * 1200, 'parameters': {'type': 'object'}}
            for k in range(24)
        ]
        prefix = assemble(str(self.ws), 'Windows', ())
        budget = ContextBudget.for_model(trigger=DEFAULT_CONTEXT_TRIGGER, window=128000)
        builder = Builder('## 目标与约束\n- 保留最新上下文\n## 下一步\n- 继续验证')
        manager = ContextManager(self.store, self.session, builder, budget=budget)
        try:
            manager._last_activity_monotonic = time.monotonic()
            manager._cache_observed = True
            manager._last_cached_tokens = 60000
            after_messages = await manager.prepare(run, heavy_tools, prefix=prefix)
            self.assertEqual(len(builder.jobs), 1)
            self.assertEqual(manager.last['publication'], 'within_target')
            # Total stays bounded <= 35% of trigger (28k) while keeping real fresh tail.
            self.assertLessEqual(manager.last['after_estimate'], int(budget.trigger * 0.35))

            # Latest batch (c-7) remains completely verbatim; older surviving batches in tail are folded.
            tool_results = {
                m['content']['call_id']: m['content']['result']
                for m in after_messages if m.get('role') == 'tool'
            }
            self.assertIn('c-7', tool_results)
            self.assertFalse(tool_results['c-7'].get('microcompacted', False))
            self.assertIn('c-6', tool_results)
            self.assertTrue(tool_results['c-6'].get('microcompacted', False))

            # Next request_messages() and next prepare() reproduce the EXACT same folded prefix (KV-cache stability!).
            replayed = prefix.compose(manager.request_messages(run))
            self.assertEqual(replayed, after_messages)

            step_next = self.store.start_step(run, {'id': 'step-next'})
            self.store.commit_reply(step_next, ModelReply(text='continuing smoothly'), {})
            next_messages = await manager.prepare(run, heavy_tools, prefix=prefix)
            self.assertEqual(next_messages[:len(after_messages)], after_messages)
        finally:
            await manager.aclose()

    def test_output_boundary_head_tail_preview_preserves_end_error_and_lossless_archive(self):
        raw = {
            'stdout': 'BOOT_START\n' + ('noise line\n' * 4000) + 'FATAL_ERROR: AssertionError at line 999',
            'exit_code': 1,
        }
        result = bound_result(ToolResult(raw, effect='confirmed'), 1200, self.store, self.session, 'call-ht')
        self.assertTrue(result.content['truncated'])
        self.assertEqual(result.content['preview_mode'], 'head_tail')
        self.assertIn('BOOT_START', result.content['preview'])
        self.assertIn('FATAL_ERROR: AssertionError at line 999', result.content['preview'])
        self.assertLessEqual(len(encoded(result.content)), 1200 + ENVELOPE_CHARS)
        saved = self.store.code_output(self.session, result.content['output_archive']['output_id'])
        self.assertEqual(json.loads(saved['streams']['stdout']), raw)

    def test_scale_tool_limits_scales_boundedly_and_respects_explicit_overrides(self):
        base = RunLimits()
        self.assertEqual(scale_tool_limits(base, 80000), base)
        self.assertEqual(scale_tool_limits(base, 48000), base)

        scaled_2x = scale_tool_limits(base, 160000)
        self.assertEqual(scaled_2x.tool_batch_chars, 24000)
        self.assertEqual(scaled_2x.file_read_chars, 24000)
        self.assertEqual(scaled_2x.code_run_chars, 16000)

        # Capped at 2.5x even for huge triggers.
        scaled_cap = scale_tool_limits(base, 400000)
        self.assertEqual(scaled_cap.tool_batch_chars, 30000)
        self.assertEqual(scaled_cap.file_read_chars, 30000)
        self.assertEqual(scaled_cap.code_run_chars, 20000)

        # Explicit override is never overwritten.
        overridden = scale_tool_limits(base, 160000, explicit_fields={'tool_batch_chars'})
        self.assertEqual(overridden.tool_batch_chars, 12000)
        self.assertEqual(overridden.file_read_chars, 24000)

        # End-to-end make_controller scales batch limits when model opts into 160k trigger.
        args = NS(
            home=self.root / 'home', config_dir=self.root / 'config', workspace=self.ws,
            deny_path=[], max_steps=8, run_timeout=15, question_timeout=10, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, approval_mode='auto',
            config_sources={'tool_batch_chars': 'default', 'file_read_chars': 'default', 'code_run_chars': 'default'},
            cli_options=frozenset(),
        )
        model = FakeModel([])
        model.spec = NS(
            context_window=256000, context_safety=2048, output_reserve=4096,
            vision=False, protocol='oai_chat', max_tokens=4096, context_trigger=160000,
        )
        ctrl = make_controller(self.store, self.session, model, args)
        self.assertEqual(ctrl.tool_batch_chars, 24000)
        self.assertEqual(ctrl._host_tool_char_limits['file_read'], 24000)
        self.assertEqual(ctrl._host_tool_char_limits['code_run'], 16000)

    def test_superseded_reads_require_line_range_containment_or_full_overwrite(self):
        chunk = lambda start, end: '\n'.join(f'{i}: ' + 'x' * 50 for i in range(start, end + 1))
        rows = [
            # Disjoint read A: example.py lines 1-30 (inside recent 3 batches)
            {'run_id': 'r1', 'seq': 1, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_def', 'name': 'file_read', 'args': {'path': 'example.py'}}]}}},
            {'id': 'msg_def', 'run_id': 'r1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_def', 'state': 'succeeded',
                'result': {'path': 'example.py', 'start_line': 1, 'end_line': 30, 'content': chunk(1, 30)}}}},
            # Partial overlap read B: example.py lines 20-60
            {'run_id': 'r1', 'seq': 3, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_mid', 'name': 'file_read', 'args': {'path': 'example.py'}}]}}},
            {'id': 'msg_mid', 'run_id': 'r1', 'seq': 4, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_mid', 'state': 'succeeded',
                'result': {'path': 'example.py', 'start_line': 20, 'end_line': 60, 'content': chunk(20, 60)}}}},
            # Disjoint read C: example.py lines 901-930
            {'run_id': 'r1', 'seq': 5, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_call', 'name': 'file_read', 'args': {'path': 'example.py'}},
            ]}}},
            {'id': 'msg_call', 'run_id': 'r1', 'seq': 6, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_call', 'state': 'succeeded',
                'result': {'path': 'example.py', 'start_line': 901, 'end_line': 930, 'content': chunk(901, 930)}}}},
        ]
        # Disjoint and partially overlapping reads MUST NOT mark c_def or c_mid superseded!
        compacted, pruned_ids, superseded_ids = plan_microcompaction(
            rows, active_run='r1', keep_recent_batches=3, fold_superseded_reads=True)
        self.assertEqual(pruned_ids, frozenset())
        self.assertEqual(superseded_ids, frozenset())
        self.assertEqual(compacted, rows)

        # Full superset re-read covering 1-100 (with no intervening edit): c_def & c_mid ARE superseded,
        # while disjoint c_call (901-930) remains verbatim.
        rows_with_superset = rows + [
            {'run_id': 'r1', 'seq': 7, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_full', 'name': 'file_read', 'args': {'path': 'example.py'}}]}}},
            {'id': 'msg_full', 'run_id': 'r1', 'seq': 8, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_full', 'state': 'succeeded',
                'result': {'path': 'example.py', 'start_line': 1, 'end_line': 100, 'content': chunk(1, 100)}}}},
        ]
        compacted2, pruned2, sup2 = plan_microcompaction(
            rows_with_superset, active_run='r1', keep_recent_batches=4, fold_superseded_reads=True)
        self.assertEqual(sup2, frozenset({'c_def', 'c_mid'}))
        self.assertEqual(pruned2, frozenset({'c_def', 'c_mid'}))
        by_call = {r['message']['content']['call_id']: r['message']['content']['result']
                   for r in compacted2 if r['message']['role'] == 'tool'}
        self.assertTrue(by_call['c_def']['microcompacted'])
        self.assertIn('for current file contents', by_call['c_def']['re_read_hint'])
        self.assertIn("context_page(record_id='msg_def')", by_call['c_def']['re_read_hint'])
        self.assertTrue(by_call['c_mid']['microcompacted'])
        self.assertFalse(by_call['c_call'].get('microcompacted', False))
        self.assertFalse(by_call['c_full'].get('microcompacted', False))

    def test_superseded_reads_guard_case_write_mode_and_line_shifts(self):
        chunk = lambda start, end: '\n'.join(f'{i}: ' + 'y' * 50 for i in range(start, end + 1))

        def read_pair(seq, cid, path, start=1, end=40):
            return [
                {'run_id': 'r1', 'seq': seq, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                    {'id': cid, 'name': 'file_read', 'args': {'path': path}}]}}},
                {'id': f'msg_{cid}', 'run_id': 'r1', 'seq': seq + 1, 'message': {'role': 'tool', 'content': {
                    'call_id': cid, 'state': 'succeeded',
                    'result': {'path': path, 'start_line': start, 'end_line': end, 'content': chunk(start, end)}}}},
            ]

        def edit_pair(seq, cid, tool_name, path, **extra_args):
            args = {'path': path, **extra_args}
            return [
                {'run_id': 'r1', 'seq': seq, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                    {'id': cid, 'name': tool_name, 'args': args}]}}},
                {'id': f'msg_{cid}', 'run_id': 'r1', 'seq': seq + 1, 'message': {'role': 'tool', 'content': {
                    'call_id': cid, 'state': 'succeeded', 'result': {'path': path, 'changed': True}}}},
            ]

        # 1. Case-sensitive separation: A.py vs a.py (both re-read and overwrite) MUST NOT supersede A.py.
        case_rows = (
            read_pair(1, 'c_upper', 'A.py')
            + read_pair(3, 'c_lower', 'a.py')
            + edit_pair(5, 'c_ow_lower', 'file_write', 'a.py', mode='overwrite')
        )
        _, pruned_case, sup_case = plan_microcompaction(
            case_rows, active_run='r1', keep_recent_batches=4, fold_superseded_reads=True)
        self.assertEqual(sup_case, frozenset({'c_lower'}))
        self.assertEqual(pruned_case, frozenset({'c_lower'}))

        # 2. file_write modes: append, prepend, create, and unspecified mode MUST NOT supersede;
        #    explicit mode='overwrite' DOES supersede with history/current re_read_hint distinction.
        for non_overwrite_args in (
            {'mode': 'append'},
            {'mode': 'prepend'},
            {'mode': 'create'},
            {},
        ):
            with self.subTest(write_args=non_overwrite_args):
                w_rows = (
                    read_pair(1, 'c_r1', 'doc.py')
                    + edit_pair(3, 'c_w1', 'file_write', 'doc.py', **non_overwrite_args)
                )
                _, pruned_w, sup_w = plan_microcompaction(
                    w_rows, active_run='r1', keep_recent_batches=3, fold_superseded_reads=True)
                self.assertEqual(sup_w, frozenset())
                self.assertEqual(pruned_w, frozenset())

        ow_rows = (
            read_pair(1, 'c_r1', 'doc.py')
            + edit_pair(3, 'c_w1', 'file_write', 'doc.py', mode='overwrite')
        )
        comp_ow, pruned_ow, sup_ow = plan_microcompaction(
            ow_rows, active_run='r1', keep_recent_batches=3, fold_superseded_reads=True)
        self.assertEqual(sup_ow, frozenset({'c_r1'}))
        self.assertEqual(pruned_ow, frozenset({'c_r1'}))
        hint = comp_ow[1]['message']['content']['result']['re_read_hint']
        self.assertIn('for current file contents', hint)
        self.assertIn("context_page(record_id='msg_c_r1')", hint)

        # 3. Line-shift barrier: a later read of lines 1-40 across prepend or file_patch MUST NOT
        #    supersede the pre-edit read of lines 1-40.
        for tool_name, extra in (('file_write', {'mode': 'prepend'}), ('file_patch', {})):
            with self.subTest(intervening=tool_name, extra=extra):
                shift_rows = (
                    read_pair(1, 'c_before', 'shift.py', 1, 40)
                    + edit_pair(3, 'c_edit', tool_name, 'shift.py', **extra)
                    + read_pair(5, 'c_after', 'shift.py', 1, 40)
                )
                _, pruned_s, sup_s = plan_microcompaction(
                    shift_rows, active_run='r1', keep_recent_batches=4, fold_superseded_reads=True)
                self.assertEqual(sup_s, frozenset())
                self.assertEqual(pruned_s, frozenset())

    async def test_full_compaction_keeps_small_recent_reads_verbatim_when_tail_fits(self):
        self.store.enqueue(self.session, 'inspect definition and caller')
        run = self.store.claim_next(self.session).run_id
        # Heavy older prose pushes total above trigger.
        for i in range(5):
            st = self.store.start_step(run, {'id': f'old-{i}'})
            self.store.commit_reply(st, ModelReply(text=f'old analysis {i}: ' + 'z' * 5000), {})
        # Two small/medium disjoint file reads (~1800 chars each) at the recent tail: both fit easily!
        small_def = '\n'.join(f'{ln}: def target_fn_{ln}(): pass' for ln in range(1, 65))
        small_call = '\n'.join(f'{ln}: target_fn_{ln - 900}()' for ln in range(901, 965))
        for cid_name, path, s_ln, e_ln, body in (
            ('r_def', 'app.py', 1, 64, small_def),
            ('r_call', 'app.py', 901, 964, small_call),
        ):
            st = self.store.start_step(run, {'id': f'step-{cid_name}'})
            self.store.commit_reply(
                st,
                ModelReply(calls=(ToolCall(cid_name, 'file_read', {'path': path}),)),
                {'file_read': '1'},
            )
            cid = self.store.calls(run)[-1]['id']
            self.store.dispatch(cid)
            self.store.result(cid, 'succeeded', 'none', {
                'path': path, 'start_line': s_ln, 'end_line': e_ln, 'content': body,
            })

        budget = ContextBudget(prepare=6000, trigger=8000, target=3000, note=400,
                               window=32000, output=1000, safety=500)
        manager = ContextManager(self.store, self.session, Builder('handoff'), budget=budget)
        try:
            manager._last_activity_monotonic = time.monotonic()
            manager._cache_observed = True
            manager._last_cached_tokens = 7000
            after_msgs = await manager.prepare(run)
            tool_results = {
                m['content']['call_id']: m['content']['result']
                for m in after_msgs if m.get('role') == 'tool'
            }
            # Both disjoint reads fit inside tail budget -> NEITHER is folded!
            self.assertIn('r_def', tool_results)
            self.assertIn('r_call', tool_results)
            self.assertFalse(tool_results['r_def'].get('microcompacted', False))
            self.assertFalse(tool_results['r_call'].get('microcompacted', False))
            self.assertEqual(manager._microcompact_call_ids, set())
        finally:
            await manager.aclose()


if __name__ == '__main__':
    unittest.main()
