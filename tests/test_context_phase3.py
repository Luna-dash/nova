"""Phase 3 tests: 2-block Anthropic cache split, append-only SessionStateContributor, compact workspace tools, and cache-aware expanded microcompact."""
import json
from pathlib import Path
import tempfile
import time
import unittest

from nova.context.contracts import ContextBudget
from nova.context.manager import ContextManager
from nova.context.microcompact import (
    apply_microcompaction,
    microcompact_prior_runs,
    plan_microcompaction,
)
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.anthropic import AnthropicMeter, _apply_prompt_cache, anthropic_projection
from nova.model.fake import FakeModel
from nova.prompt import add_guidance, assemble
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class Phase3CacheAndCompactTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.ws))

    def test_anthropic_two_block_system_split_and_four_cache_breakpoints(self):
        prefix = assemble(str(self.ws), 'Windows', (('file_read', ('read sparingly',)),))
        prefix = add_guidance(prefix, (('extra.tool', ('extra guidance',)),))
        msgs = prefix.prepend([{'role': 'user', 'content': {'text': 'hi'}}])
        tools = [{'name': 'file_read', 'description': 'Read', 'parameters': {'type': 'object'}}]
        body = anthropic_projection(msgs, tools)
        self.assertEqual(len(body['system']), 2)
        self.assertIn('不回显凭证', body['system'][0]['text'])
        self.assertNotIn('extra guidance', body['system'][0]['text'])
        self.assertIn('extra guidance', body['system'][1]['text'])
        _apply_prompt_cache(body)
        # Both static system[0] and session system[1] receive ephemeral cache_control, plus tools[-1] and last user.
        self.assertEqual(body['system'][0]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(body['system'][1]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(body['tools'][-1]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(body['messages'][-1]['content'][-1]['cache_control'], {'type': 'ephemeral'})

    async def test_session_state_contributor_preserves_prefix_when_access_paths_change_mid_session(self):
        extra_dir = self.root / 'outside'
        extra_dir.mkdir()
        model = FakeModel([
            ModelReply(text='turn 1 done'),
            ModelReply(text='turn 2 done'),
        ])
        ctrl = Controller(
            self.store, self.session, model, Registry(workspace_tools()),
            prompt_environment=lambda schemas, guidance: assemble(str(self.ws), 'Windows', guidance),
        )
        ctrl.send('first')
        await ctrl.drain()
        first_prefix = model.requests[0].messages[:2]

        # Grant a new read path mid-session (simulating approved request_read_access).
        self.store.grant_paths(self.session, {str(extra_dir): 'read'})
        ctrl.send('second')
        await ctrl.drain()
        second_prefix = model.requests[1].messages[:2]

        # System[0] and User[0] remain byte-for-byte identical (zero prefix cache busting!).
        self.assertEqual(first_prefix, second_prefix)
        # New access_path arrives chronologically as an append-only delta.
        delta_msgs = [
            m['content']['session_state_delta']
            for m in model.requests[1].messages
            if isinstance(m.get('content'), dict) and 'session_state_delta' in m['content']
        ]
        self.assertEqual(len(delta_msgs), 1)
        self.assertEqual(delta_msgs[0]['access_paths'][0]['path'], str(extra_dir))

    async def test_compact_file_read_and_search_text_shrink_output_significantly(self):
        target = self.ws / 'sample.py'
        target.write_text('\n'.join(f'def func_{i}(x): return x + {i}' for i in range(1, 151)) + '\n', encoding='utf-8')
        tools = {t.name: t for t in workspace_tools()}
        from nova.core.types import ToolContext
        import threading
        ctx = ToolContext(self.ws, threading.Event(), output_limit=24000)

        read_res = await tools['file_read'].execute({'path': 'sample.py', 'start': 10, 'count': 100}, ctx)
        self.assertTrue(read_res.success)
        payload = read_res.content
        self.assertEqual(payload['start_line'], 10)
        self.assertEqual(payload['end_line'], 109)
        self.assertIn('10: def func_10(x): return x + 10', payload['content'])
        self.assertNotIn('lines', payload)
        # Compact string encoding saves >= 25% vs legacy [{number, text}] JSON objects.
        legacy_lines = [{'number': i, 'text': f'def func_{i}(x): return x + {i}'} for i in range(10, 110)]
        self.assertLess(
            len(json.dumps(payload['content'], ensure_ascii=False)),
            int(len(json.dumps(legacy_lines, ensure_ascii=False)) * 0.75),
        )

        search_res = await tools['search_text'].execute({'query': 'func_1', 'limit': 50}, ctx)
        self.assertTrue(search_res.success)
        self.assertGreater(search_res.content['match_count'], 10)
        self.assertTrue(all(isinstance(m, str) and m.startswith('sample.py:') for m in search_res.content['matches']))

    def test_expanded_microcompact_covers_compact_file_read_output_read_archived_code_run_search_and_context_page(self):
        big = 'X' * 3200
        rows = [
            {'run_id': 'r1', 'seq': 1, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_file', 'name': 'file_read'},
                {'id': 'c_out', 'name': 'output_read'},
                {'id': 'c_code_arch', 'name': 'code_run'},
                {'id': 'c_code_noarch', 'name': 'code_run'},
                {'id': 'c_search', 'name': 'search_text'},
                {'id': 'c_page', 'name': 'context_page'},
            ]}}},
            {'run_id': 'r1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_file', 'state': 'succeeded',
                'result': {'path': 'a.py', 'start_line': 1, 'end_line': 80,
                           'content': '\n'.join(f'{i}: ' + 'a' * 50 for i in range(1, 81))},
            }}},
            {'run_id': 'r1', 'seq': 3, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_out', 'state': 'succeeded',
                'result': {'output_id': 'out_1', 'stream': 'stdout', 'offset': 0, 'text': big, 'saved_chars': 3200},
            }}},
            {'run_id': 'r1', 'seq': 4, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_code_arch', 'state': 'succeeded',
                'result': {'exit_code': 0, 'stdout': big, 'output_archive': {'output_id': 'out_2'}},
            }}},
            {'run_id': 'r1', 'seq': 5, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_code_noarch', 'state': 'succeeded',
                'result': {'exit_code': 0, 'stdout': big},  # No output_archive -> MUST NOT prune!
            }}},
            {'run_id': 'r1', 'seq': 6, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_search', 'state': 'succeeded',
                'result': {'matches': [f'f.py:{i}:1: ' + 'z' * 80 for i in range(50)], 'match_count': 50},
            }}},
            {'run_id': 'r1', 'seq': 7, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_page', 'state': 'succeeded',
                'result': {'record_id': 'm1', 'offset': 0, 'text': big, 'total_chars': 3200},
            }}},
        ]
        compacted, pruned = microcompact_prior_runs(rows, active_run='r2')
        self.assertEqual(pruned, 5)
        by_call = {r['message']['content']['call_id']: r['message']['content']['result']
                   for r in compacted if r['message']['role'] == 'tool'}
        self.assertTrue(by_call['c_file']['microcompacted'])
        self.assertEqual(by_call['c_file']['line_range'], [1, 80])
        self.assertTrue(by_call['c_out']['microcompacted'])
        self.assertIn('output_read', by_call['c_out']['re_read_hint'])
        self.assertTrue(by_call['c_code_arch']['microcompacted'])
        self.assertNotIn('stdout', by_call['c_code_arch'])
        self.assertIn('out_2', by_call['c_code_arch']['re_read_hint'])
        # Unarchived code_run is NEVER pruned (irreversible!).
        self.assertFalse(by_call['c_code_noarch'].get('microcompacted', False))
        self.assertEqual(by_call['c_code_noarch']['stdout'], big)
        self.assertTrue(by_call['c_search']['microcompacted'])
        self.assertEqual(by_call['c_search']['match_count'], 50)
        self.assertTrue(by_call['c_page']['microcompacted'])

    async def test_cache_aware_microcompact_defers_when_warm_and_fires_when_cold_or_urgent(self):
        # Seed a prior run with a heavy reversible file_read.
        self.store.enqueue(self.session, 'read file')
        r1 = self.store.claim_next(self.session).run_id
        s1 = self.store.start_step(r1, {'id': 'req1'})
        self.store.commit_reply(s1, ModelReply(calls=(ToolCall('c1', 'file_read', {'path': 'big.py'}),)), {'file_read': '1'})
        call = self.store.calls(r1)[0]
        self.store.dispatch(call['id'])
        big_content = '\n'.join(f'{i}: ' + 'x' * 80 for i in range(1, 120))
        self.store.result(call['id'], 'succeeded', 'none', {
            'path': 'big.py', 'start_line': 1, 'end_line': 119, 'content': big_content,
        })
        s2 = self.store.start_step(r1, {'id': 'req2'})
        self.store.commit_reply(s2, ModelReply(text='read done'), {})
        self.store.finish(r1, 'completed')

        self.store.enqueue(self.session, 'follow up')
        r2 = self.store.claim_next(self.session).run_id

        # Budget where current size (~2800 tok) is above prepare (2000) but below 0.90*trigger (5400).
        budget = ContextBudget(prepare=2000, trigger=6000, target=1500, note=400,
                               window=32000, output=1000, safety=500)
        manager = ContextManager(self.store, self.session, budget=budget, meter=AnthropicMeter())
        try:
            # 1) Warm cache (activity 5s ago, cached_tokens > 0): MUST NOT microcompact at prepare!
            manager._last_activity_monotonic = time.monotonic() - 5.0
            manager._cache_observed = True
            manager._last_cached_tokens = 2000
            await manager.prepare(r2, dry_run=True)
            self.assertEqual(manager.last['publication'], 'unchanged')

            # 2) Cold cache (activity 300s ago > 270s TTL): microcompacts immediately!
            manager._last_activity_monotonic = time.monotonic() - 300.0
            await manager.prepare(r2, dry_run=True)
            self.assertEqual(manager.last['publication'], 'microcompacted')

            # 3) Single transient cache miss on warm relay MUST NOT bust cache!
            manager._last_activity_monotonic = time.monotonic() - 5.0
            manager.observe_usage({'prompt_tokens': 2500, 'prompt_tokens_details': {'cached_tokens': 0}})
            await manager.prepare(r2, dry_run=True)
            self.assertEqual(manager.last['publication'], 'unchanged')

            # 4) Second consecutive cache miss confirms cold cache -> opportunistic microcompact fires!
            manager.observe_usage({'prompt_tokens': 2500, 'prompt_tokens_details': {'cached_tokens': 0}})
            await manager.prepare(r2, dry_run=True)
            self.assertEqual(manager.last['publication'], 'microcompacted')

            # 5) Model switch (fallback) also marks cache cold immediately!
            manager.observe_usage({'prompt_tokens': 2500, 'prompt_tokens_details': {'cached_tokens': 2000}},
                                  model_id='primary-model')
            await manager.prepare(r2, dry_run=True)
            self.assertEqual(manager.last['publication'], 'unchanged')
            manager.observe_usage({'prompt_tokens': 2500}, model_id='fallback-model')
            await manager.prepare(r2, dry_run=True)
            self.assertEqual(manager.last['publication'], 'microcompacted')
        finally:
            await manager.aclose()

    def test_active_run_microcompact_keeps_recent_batches_and_folds_superseded_reads(self):
        big = '\n'.join(f'{i}: ' + 'a' * 60 for i in range(1, 60))
        med = '\n'.join(f'{i}: ' + 'b' * 40 for i in range(1, 25))  # ~1000 chars (< 2500, > 600 superseded)
        rows = [
            # Batch 1 (old -> eligible): big file_read of app.py
            {'run_id': 'r1', 'seq': 1, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c1', 'name': 'file_read', 'args': {'path': 'app.py'}}]}}},
            {'run_id': 'r1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                'call_id': 'c1', 'state': 'succeeded',
                'result': {'path': 'app.py', 'start_line': 1, 'end_line': 59, 'content': big}}}},
            # Batch 2 (inside last 3 batches, BUT fully overwritten by file_write in batch 3!)
            {'run_id': 'r1', 'seq': 3, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c2', 'name': 'file_read', 'args': {'path': 'util.py'}}]}}},
            {'run_id': 'r1', 'seq': 4, 'message': {'role': 'tool', 'content': {
                'call_id': 'c2', 'state': 'succeeded',
                'result': {'path': 'util.py', 'start_line': 1, 'end_line': 24, 'content': med}}}},
            # Batch 3 (recent): full overwrite of util.py
            {'run_id': 'r1', 'seq': 5, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c3', 'name': 'file_write', 'args': {'path': './util.py', 'mode': 'overwrite'}}]}}},
            {'run_id': 'r1', 'seq': 6, 'message': {'role': 'tool', 'content': {
                'call_id': 'c3', 'state': 'succeeded', 'result': {'path': 'util.py', 'changed': True}}}},
            # Batch 4 (latest -> must stay verbatim!)
            {'run_id': 'r1', 'seq': 7, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c4', 'name': 'file_read', 'args': {'path': 'latest.py'}}]}}},
            {'run_id': 'r1', 'seq': 8, 'message': {'role': 'tool', 'content': {
                'call_id': 'c4', 'state': 'succeeded',
                'result': {'path': 'latest.py', 'start_line': 1, 'end_line': 59, 'content': big}}}},
        ]
        compacted, pruned_ids, superseded_ids = plan_microcompaction(
            rows, active_run='r1', keep_recent_batches=3, fold_superseded_reads=True)
        self.assertEqual(pruned_ids, frozenset({'c1', 'c2'}))
        self.assertEqual(superseded_ids, frozenset({'c2'}))
        by_call = {r['message']['content']['call_id']: r['message']['content']['result']
                   for r in compacted if r['message']['role'] == 'tool'}
        self.assertTrue(by_call['c1']['microcompacted'])
        self.assertTrue(by_call['c2']['microcompacted'])
        self.assertTrue(by_call['c2']['superseded'])
        self.assertFalse(by_call['c4'].get('microcompacted', False))

        # Frozen watermark replay stays byte-identical even after a new batch is appended!
        extended = rows + [
            {'run_id': 'r1', 'seq': 9, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c5', 'name': 'file_read', 'args': {'path': 'next.py'}}]}}},
            {'run_id': 'r1', 'seq': 10, 'message': {'role': 'tool', 'content': {
                'call_id': 'c5', 'state': 'succeeded',
                'result': {'path': 'next.py', 'start_line': 1, 'end_line': 59, 'content': big}}}},
        ]
        replayed, count = apply_microcompaction(extended, pruned_ids, superseded_ids=superseded_ids)
        self.assertEqual(count, 2)
        self.assertEqual(replayed[:len(rows)], compacted)

    async def test_roi_gate_skips_llm_on_huge_savings_and_compacts_directly_on_small_savings(self):
        from test_context_manager import Builder
        # Case 1 (High ROI): 5 large active-run file reads -> folding older 2 drops >=30% & <=55% trigger.
        self.store.enqueue(self.session, 'inspect big files')
        r1 = self.store.claim_next(self.session).run_id
        for i in range(5):
            step = self.store.start_step(r1, {'id': f'step-{i}'})
            self.store.commit_reply(step, ModelReply(calls=(ToolCall(f'fr-{i}', 'file_read', {'path': f'f{i}.py'}),)), {'file_read': '1'})
            cid = self.store.calls(r1)[-1]['id']
            self.store.dispatch(cid)
            # First two reads are huge (12k chars each), last 3 are tiny.
            body = '\n'.join(f'{ln}: ' + 'x' * 100 for ln in range(1, 121)) if i < 2 else '1: tiny'
            self.store.result(cid, 'succeeded', 'none', {
                'path': f'f{i}.py', 'start_line': 1, 'end_line': 120 if i < 2 else 1, 'content': body})
        builder = Builder('full note')
        budget = ContextBudget(prepare=4500, trigger=6000, target=2000, note=400,
                               window=32000, output=1000, safety=500)
        manager = ContextManager(self.store, self.session, builder, budget=budget)
        try:
            # Mark cache warm so cold-cache branch doesn't fire; ROI gate at trigger handles it!
            manager._last_activity_monotonic = time.monotonic()
            manager._cache_observed = True
            manager._last_cached_tokens = 5000
            msgs = await manager.prepare(r1)
            self.assertEqual(manager.last['publication'], 'microcompacted')
            self.assertEqual(len(builder.jobs), 0)  # Zero LLM compaction cost!
            self.assertLessEqual(manager.meter.count(msgs), int(budget.trigger * 0.55))
            # Frozen call IDs remain stable across subsequent steps.
            self.assertEqual(len(manager._microcompact_call_ids), 2)
        finally:
            await manager.aclose()

        # Case 2 (Low ROI): 1 small foldable read (~1000 tok) + huge prose (~6000 tok) ->
        # folding would only save ~15%, so ROI gate skips standalone microcompact and runs full compaction once!
        self.store.finish(r1, 'completed')
        session2 = self.store.create_session(str(self.ws))
        self.store.enqueue(session2, 'long discussion')
        r2 = self.store.claim_next(session2).run_id
        s0 = self.store.start_step(r2, {'id': 's0'})
        self.store.commit_reply(s0, ModelReply(calls=(ToolCall('fr-small', 'file_read', {'path': 'm.py'}),)), {'file_read': '1'})
        cid = self.store.calls(r2)[-1]['id']
        self.store.dispatch(cid)
        self.store.result(cid, 'succeeded', 'none', {
            'path': 'm.py', 'start_line': 1, 'end_line': 40,
            'content': '\n'.join(f'{ln}: ' + 'y' * 75 for ln in range(1, 41))})
        for i in range(4):
            st = self.store.start_step(r2, {'id': f'prose-{i}'})
            self.store.commit_reply(st, ModelReply(text=f'analysis {i}: ' + 'z' * 6500), {})
        builder2 = Builder('crisp handoff note')
        manager2 = ContextManager(self.store, session2, builder2, budget=budget)
        try:
            manager2._last_activity_monotonic = time.monotonic()
            manager2._cache_observed = True
            manager2._last_cached_tokens = 5000
            msgs2 = await manager2.prepare(r2)
            self.assertEqual(len(builder2.jobs), 1)  # Went directly to full compaction!
            self.assertIn(manager2.last['publication'], ('within_target', 'above_target'))
            self.assertEqual(self.store.context_checkpoint(session2)['version'], 1)
            self.assertEqual(manager2._microcompact_call_ids, set())
            self.assertLess(manager2.meter.count(msgs2), budget.trigger)
        finally:
            await manager2.aclose()

    async def test_cross_instance_three_tier_state_restoration_and_invalidation(self):
        from test_context_manager import Builder

        clock = [1_700_000_000.0]
        db_path = self.root / 'cross_instance.db'
        budget = ContextBudget(
            prepare=1800, trigger=4500, target=1200, note=300,
            window=32000, output=1000, safety=500,
        )

        with Store(db_path) as s1:
            sess = s1.create_session(str(self.ws))
            s1.enqueue(sess, 'read large file')
            r1 = s1.claim_next(sess).run_id
            st1 = s1.start_step(r1, {'id': 's1'})
            s1.commit_reply(st1, ModelReply(calls=(ToolCall('fr-1', 'file_read', {'path': 'big.py'}),)), {'file_read': '1'})
            cid1 = s1.calls(r1)[-1]['id']
            s1.dispatch(cid1)
            big_body = '\n'.join(f'{ln}: ' + 'a' * 72 for ln in range(1, 95))
            s1.result(cid1, 'succeeded', 'none', {
                'path': 'big.py', 'start_line': 1, 'end_line': 94, 'content': big_body,
            })
            st2 = s1.start_step(r1, {'id': 's2'})
            s1.commit_reply(st2, ModelReply(text='done r1'), {})
            s1.finish(r1, 'completed')

            s1.enqueue(sess, 'turn 2 follow-up')
            r2 = s1.claim_next(sess).run_id

            # dry_run=True and preview() must NOT persist runtime state or bump last_seq.
            seq_before = s1.latest_event_seq(sess)
            m_dry = ContextManager(
                s1, sess, Builder('n'), budget=budget,
                model_id='claude-sonnet', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                m_dry.preview(r2)
                await m_dry.prepare(r2, dry_run=True)
                self.assertEqual(s1.context_runtime_state(sess), {})
                self.assertEqual(s1.latest_event_seq(sess), seq_before)
            finally:
                await m_dry.aclose()

            # Observe warm provider usage + 1.5x calibration ratio on Instance 1.
            m1 = ContextManager(
                s1, sess, Builder('n'), budget=budget,
                model_id='claude-sonnet', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                m1.observe_usage(
                    {'prompt_tokens': 3000, 'prompt_tokens_details': {'cached_tokens': 2400}},
                    estimated_tokens=2000,
                    checkpoint_version=0,
                    model_id='claude-sonnet',
                )
                self.assertEqual(s1.latest_event_seq(sess), seq_before)  # Zero event seq perturbation
                hot_msgs = await m1.prepare(r2)
                self.assertEqual(m1.last['publication'], 'unchanged')
            finally:
                await m1.aclose()

        # 1) Reopen 5s later with SAME model & result_view: warm cache + calibration restored!
        clock[0] += 5.0
        with Store(db_path) as s2:
            m2 = ContextManager(
                s2, sess, Builder('n'), budget=budget,
                model_id='claude-sonnet', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                self.assertAlmostEqual(m2._meter_scale, 1.5, places=4)
                self.assertEqual(m2._usage_anchor, (0, 2000, 3000))
                self.assertFalse(m2._is_cache_cold())
                reopen_msgs = await m2.prepare(r2)
                self.assertEqual(m2.last['publication'], 'unchanged')
                self.assertEqual(reopen_msgs, hot_msgs)
            finally:
                await m2.aclose()

        # 2) Reopen with negative clock rollback (-30s): conservatively cold, freezes microcompact!
        clock[0] -= 35.0
        with Store(db_path) as s_skew:
            m_skew = ContextManager(
                s_skew, sess, Builder('n'), budget=budget,
                model_id='claude-sonnet', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                self.assertTrue(m_skew._is_cache_cold())
            finally:
                await m_skew.aclose()
        clock[0] += 35.0

        # 3) Reopen with DIFFERENT result_view ('table'): calibration resets to 1.0, cache stays warm for same model.
        with Store(db_path) as s_view:
            m_view = ContextManager(
                s_view, sess, Builder('n'), budget=budget,
                model_id='claude-sonnet', result_view='table', wall_clock=lambda: clock[0],
            )
            try:
                self.assertEqual(m_view._meter_scale, 1.0)
                self.assertEqual(m_view._usage_samples, 0)
                self.assertIsNone(m_view._usage_anchor)
            finally:
                await m_view.aclose()

        # 4) Reopen with DIFFERENT model_id ('gpt-5'): calibration resets to 1.0 AND cache marks cold!
        with Store(db_path) as s_mod:
            m_mod = ContextManager(
                s_mod, sess, Builder('n'), budget=budget,
                model_id='gpt-5', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                self.assertEqual(m_mod._meter_scale, 1.0)
                self.assertTrue(m_mod._model_switched)
                self.assertTrue(m_mod._is_cache_cold())
            finally:
                await m_mod.aclose()

        # 5) Advance wall clock past 240s TTL (300s): cache turns cold, opportunistic microcompact freezes cid1,
        #    and subsequent reopen (even after re-warming cache) preserves frozen cid1 without re-expanding!
        clock[0] += 300.0
        with Store(db_path) as s3:
            m3 = ContextManager(
                s3, sess, Builder('n'), budget=budget,
                model_id='claude-sonnet', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                self.assertTrue(m3._is_cache_cold())
                folded_msgs = await m3.prepare(r2)
                self.assertEqual(m3.last['publication'], 'microcompacted')
                self.assertEqual(m3._microcompact_call_ids, {'fr-1'})
                m3.observe_usage(
                    {'prompt_tokens': 400, 'prompt_tokens_details': {'cached_tokens': 350}},
                    checkpoint_version=0,
                    model_id='claude-sonnet',
                )
            finally:
                await m3.aclose()

        clock[0] += 2.0
        with Store(db_path) as s4:
            m4 = ContextManager(
                s4, sess, Builder('handoff after full compact'), budget=budget,
                model_id='claude-sonnet', result_view='compact', wall_clock=lambda: clock[0],
            )
            try:
                self.assertEqual(m4._microcompact_call_ids, {'fr-1'})
                self.assertFalse(m4._is_cache_cold())
                reopen_folded = await m4.prepare(r2)
                self.assertEqual(reopen_folded, folded_msgs)

                # Append a completed prose batch so full compaction has reducible history to retire r1 (fr-1),
                # bumping checkpoint_version 0 -> 1 and clearing retired frozen IDs + stale usage_anchor!
                st_r2 = s4.start_step(r2, {'id': 's-r2'})
                s4.commit_reply(st_r2, ModelReply(text='turn 2 detailed synthesis ' + 'b' * 4500), {})
                s4.finish(r2, 'completed')
                s4.enqueue(sess, 'turn 3 after full compaction')
                r3 = s4.claim_next(sess).run_id

                await m4.prepare(r3, force=True)
                self.assertEqual(s4.context_checkpoint(sess)['version'], 1)
                saved_after_pub = s4.context_runtime_state(sess)
                self.assertEqual(saved_after_pub['view']['checkpoint_version'], 1)
                self.assertNotIn('fr-1', saved_after_pub['view']['pruned_call_ids'])
                self.assertIsNone(saved_after_pub['calibration']['usage_anchor'])
            finally:
                await m4.aclose()


if __name__ == '__main__':
    unittest.main()
