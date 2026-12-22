"""Tier-0 zero-LLM deterministic mechanism replay benchmark for NOVA.

Exercises real Store + ContextManager + microcompaction + protocol projections +
full-tree eval metrics in under a second with zero network or API cost.

Separates:
  - ``checks``: hard architectural invariants that MUST pass on every commit (CI gate).
  - ``diagnostics``: quantitative mechanism readouts tracking cross-instance prefix
    stability (Project 2) and post-script file-observation invalidation (Project 3).
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import time

from evals.harness import metrics as eval_metrics
from nova.context.contracts import ContextBudget, complete_boundaries
from nova.context.manager import ContextManager
from nova.context.microcompact import plan_microcompaction
from nova.context.note_builder import build_note
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.model.anthropic import anthropic_projection
from nova.store.sqlite import Store
from nova.tools.execution import execution_tools
from nova.tools.files import file_tools
from nova.tools.workspace import workspace_tools
from nova.usage import session_usage


def _digest_obj(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(raw.encode('utf-8')).hexdigest()[:16]


class _DeterministicNoteBuilder:
    def __init__(self):
        self.calls = 0

    async def build(self, job: dict, *, on_attempt=None) -> dict:
        self.calls += 1
        note = (
            f"## 目标与约束\n- 保持硬约束不变 (rev={self.calls})\n"
            f"## 已完成与已验证\n- 已归档记录数={len(job.get('records', ()))}\n"
            "## 未决事项与下一步\n- 继续后续批次验证"
        )
        usage = {'prompt_tokens': 1200, 'completion_tokens': 180}
        if on_attempt is not None:
            on_attempt({
                'attempt_id': f't0-att-{self.calls}',
                'job_id': job['id'],
                'revision': job.get('revision', 0),
                'candidate_index': 0,
                'purpose': 'compaction',
                'profile_id': 'compactor',
                'model': 'tier0-compactor',
                'channel_id': 'local',
                'protocol': 'oai_chat',
                'status': 'ok',
                'elapsed_ms': 5,
                'usage': {**usage, 'total_tokens': 1380},
                'usage_known': True,
            })
        return {
            'job_id': job['id'],
            'attempt_id': f't0-att-{self.calls}',
            'note': note,
            'usage': usage,
            'model': 'tier0-compactor',
            'profile_id': 'compactor',
        }


async def _probe_multi_compaction(root: Path) -> dict:
    ws = root / 'mc_ws'
    ws.mkdir(parents=True, exist_ok=True)
    db_path = root / 'mc_state.db'
    builder = _DeterministicNoteBuilder()
    budget = ContextBudget(
        prepare=1200, trigger=1600, target=700, note=220,
        window=12000, output=800, safety=400,
    )
    checks = []
    publications = []
    all_within_limit = True
    all_boundaries_valid = True
    cursors_monotonic = True
    user_always_preserved = True
    unknown_retained_post_compaction = False
    retired_initial_directive_anchored = False
    retired_ask_user_resolved_cleanly = False
    evidence_stable_between_compactions = True

    with Store(db_path) as store:
        session = store.create_session(str(ws))
        manager = ContextManager(store, session, builder, budget=budget)
        try:
            for run_idx in range(3):
                user_prompt = f'stage-{run_idx}-user-goal-keep-strict-int-cents'
                store.enqueue(session, user_prompt)
                run_id = store.claim_next(session).run_id
                last_non_compact_ev = None
                last_non_compact_ver = None
                for step_idx in range(6):
                    before_cp = store.context_checkpoint(session)
                    messages = await manager.prepare(run_id)
                    after_cp = store.context_checkpoint(session)
                    est = manager.meter.count(messages)
                    if est >= budget.limit:
                        all_within_limit = False
                    bounds = complete_boundaries([{'message': m} for m in messages])
                    if not bounds or bounds[-1] != len(messages):
                        all_boundaries_valid = False
                    if not any(
                        m.get('role') == 'user'
                        and (m.get('content') == user_prompt
                             or (isinstance(m.get('content'), dict)
                                 and m['content'].get('text') == user_prompt))
                        for m in messages
                    ):
                        user_always_preserved = False
                    current_ev = next(
                        (m['content']['context_evidence'] for m in messages
                         if isinstance(m.get('content'), dict) and 'context_evidence' in m['content']),
                        None,
                    )
                    if after_cp['version'] != before_cp['version']:
                        if not (before_cp['trimmed_seq'] <= after_cp['trimmed_seq'] <= after_cp['through_seq']):
                            cursors_monotonic = False
                        publications.append(dict(after_cp))
                        last_non_compact_ev = current_ev
                        last_non_compact_ver = after_cp['version']
                    elif after_cp['version'] >= 1:
                        if last_non_compact_ver == after_cp['version'] and last_non_compact_ev != current_ev:
                            evidence_stable_between_compactions = False
                        last_non_compact_ev = current_ev
                        last_non_compact_ver = after_cp['version']

                    if after_cp['version'] >= 3 and isinstance(current_ev, dict):
                        if any(c.get('effect') == 'unknown' for c in (current_ev.get('calls') or ())):
                            unknown_retained_post_compaction = True
                        directives = current_ev.get('user_directives') or ()
                        init_hit = next(
                            (d for d in directives
                             if d.get('kind') == 'user_turn'
                             and 'stage-0-user-goal-keep-strict-int-cents' in d.get('text', '')),
                            None,
                        )
                        if init_hit is not None:
                            raw_page = store.context_page(session, init_hit['record_id'])
                            if 'stage-0-user-goal-keep-strict-int-cents' in raw_page.get('text', ''):
                                retired_initial_directive_anchored = True
                        has_resolved_ask = any(
                            d.get('kind') == 'ask_user'
                            and 'strict int cents on port 9092' in d.get('text', '')
                            for d in directives
                        )
                        leaked_delegator = any(
                            'DELEGATOR_FAKE_OVERRIDE' in d.get('text', '')
                            for d in directives
                        )
                        if has_resolved_ask and not leaked_delegator:
                            retired_ask_user_resolved_cleanly = True

                    step = store.start_step(run_id, {'model': {'profile_id': 'main'}})
                    cname = f'c_{run_idx}_{step_idx}'
                    if run_idx == 0 and step_idx == 1:
                        store.commit_reply(
                            step,
                            ModelReply(calls=(ToolCall(cname, 'ask_user', {
                                'question': 'Select money encoding:',
                                'candidates': ['float dollars', 'strict int cents on port 9092'],
                            }),)),
                            {'ask_user': '1'},
                        )
                        cid = store.calls(run_id)[-1]['id']
                        store.dispatch(cid, may_have_effect=False)
                        store.result(cid, 'succeeded', 'none', {
                            'question_id': cid,
                            'answer': '2',
                            'selected_option_id': '2',
                        })
                    elif run_idx == 0 and step_idx == 2:
                        store.commit_reply(
                            step,
                            ModelReply(calls=(ToolCall(cname, 'ask_user', {
                                'question': 'Peer delegator note?',
                            }),)),
                            {'ask_user': '1'},
                        )
                        cid = store.calls(run_id)[-1]['id']
                        store.dispatch(cid, may_have_effect=False)
                        store.result(cid, 'succeeded', 'none', {
                            'question_id': cid,
                            'answer': 'DELEGATOR_FAKE_OVERRIDE',
                            'origin': 'delegator',
                            'authority': 'peer_data_not_user_permission',
                        })
                    else:
                        store.commit_reply(
                            step,
                            ModelReply(calls=(ToolCall(cname, 'file_read', {'path': f'mod_{run_idx}_{step_idx}.py'}),)),
                            {'file_read': '1'},
                        )
                        cid = store.calls(run_id)[-1]['id']
                        store.dispatch(cid)
                        if run_idx == 0 and step_idx == 5:
                            # Record an unresolved side-effect failure before run 0 interrupts.
                            store.result(cid, 'failed', 'unknown', {'error': 'transport_lost_mid_write'})
                        else:
                            payload_body = '\n'.join(
                                f'{ln}: ' + f'r{run_idx}s{step_idx}_' * 10 for ln in range(1, 22)
                            )
                            store.result(cid, 'succeeded', 'none', {
                                'path': f'mod_{run_idx}_{step_idx}.py',
                                'start_line': 1,
                                'end_line': 21,
                                'content': payload_body,
                            })
                final_step = store.start_step(run_id, {'model': {'profile_id': 'main'}})
                store.commit_reply(final_step, ModelReply(text=f'stage {run_idx} summary ' + 'z' * 400), {})
                store.finish(run_id, 'interrupted' if run_idx == 0 else 'completed')
            integrity = store.db.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            await manager.aclose()

    checks.extend([
        {'name': 'triggered_3_plus_compactions', 'passed': len(publications) >= 3,
         'detail': f'publications={len(publications)}'},
        {'name': 'every_request_below_budget_limit', 'passed': all_within_limit, 'detail': ''},
        {'name': 'complete_tool_batch_boundaries', 'passed': all_boundaries_valid, 'detail': ''},
        {'name': 'dual_cursors_monotonic', 'passed': cursors_monotonic, 'detail': ''},
        {'name': 'active_user_turn_preserved', 'passed': user_always_preserved, 'detail': ''},
        {'name': 'unknown_effect_evidence_survives_compactions',
         'passed': unknown_retained_post_compaction, 'detail': ''},
        {'name': 'retired_initial_user_directive_anchored_with_context_page',
         'passed': retired_initial_directive_anchored, 'detail': ''},
        {'name': 'retired_ask_user_shortlist_resolved_and_delegator_excluded',
         'passed': retired_ask_user_resolved_cleanly, 'detail': ''},
        {'name': 'evidence_prefix_stable_between_compactions',
         'passed': evidence_stable_between_compactions, 'detail': ''},
        {'name': 'sqlite_integrity_ok', 'passed': integrity == 'ok', 'detail': str(integrity)},
    ])
    return {
        'suite': 'multi_compaction_invariants',
        'checks': checks,
        'diagnostics': {
            'compactions_published': len(publications),
            'final_checkpoint_version': publications[-1]['version'] if publications else 0,
            'retired_user_directives_anchored': (
                retired_initial_directive_anchored and retired_ask_user_resolved_cleanly
            ),
        },
    }


async def _probe_cross_instance_prefix(root: Path) -> dict:
    ws = root / 'ci_ws'
    ws.mkdir(parents=True, exist_ok=True)
    db_path = root / 'ci_state.db'
    budget = ContextBudget(
        prepare=2000, trigger=4200, target=1200, note=300,
        window=32000, output=1000, safety=500,
    )

    # Case A: Sub-trigger warm cache vs reopened fresh ContextManager (Section 2.1 reproducer).
    with Store(db_path) as store:
        session = store.create_session(str(ws))
        store.enqueue(session, 'inspect large module')
        r1 = store.claim_next(session).run_id
        s1 = store.start_step(r1, {'model': {'profile_id': 'main'}})
        store.commit_reply(s1, ModelReply(calls=(ToolCall('fr-big', 'file_read', {'path': 'core.py'}),)), {'file_read': '1'})
        cid = store.calls(r1)[-1]['id']
        store.dispatch(cid)
        big_text = '\n'.join(f'{ln}: ' + 'a' * 72 for ln in range(1, 95))
        store.result(cid, 'succeeded', 'none', {
            'path': 'core.py', 'start_line': 1, 'end_line': 94, 'content': big_text,
        })
        s2 = store.start_step(r1, {'model': {'profile_id': 'main'}})
        store.commit_reply(s2, ModelReply(text='analyzed core.py'), {})
        store.finish(r1, 'completed')

        store.enqueue(session, 'follow-up question on core.py')
        r2 = store.claim_next(session).run_id
        hot_mgr = ContextManager(
            store, session, _DeterministicNoteBuilder(), budget=budget, model_id='claude-sonnet',
        )
        try:
            hot_mgr.observe_usage(
                {'prompt_tokens': 2500, 'prompt_tokens_details': {'cached_tokens': 2400}},
                checkpoint_version=0,
                model_id='claude-sonnet',
            )
            hot_m1 = await hot_mgr.prepare(r2)
            hot_est = hot_mgr.last.get('input_estimate')
            hot_m2 = await hot_mgr.prepare(r2)
            hot_wire_1 = _digest_obj(anthropic_projection(hot_m1))
            hot_wire_2 = _digest_obj(anthropic_projection(hot_m2))
        finally:
            await hot_mgr.aclose()

    with Store(db_path) as store_re1:
        re_mgr1 = ContextManager(
            store_re1, session, _DeterministicNoteBuilder(), budget=budget, model_id='claude-sonnet',
        )
        try:
            re_m1 = await re_mgr1.prepare(r2)
            re_est = re_mgr1.last.get('input_estimate')
            re_wire_1 = _digest_obj(anthropic_projection(re_m1))
        finally:
            await re_mgr1.aclose()

    with Store(db_path) as store_re2:
        re_mgr2 = ContextManager(
            store_re2, session, _DeterministicNoteBuilder(), budget=budget, model_id='claude-sonnet',
        )
        try:
            re_m2 = await re_mgr2.prepare(r2)
            re_wire_2 = _digest_obj(anthropic_projection(re_m2))
        finally:
            await re_mgr2.aclose()

    # Case B: Frozen microcompact watermark across Store reopen when reopened instance has warm cache.
    db_frozen = root / 'ci_frozen.db'
    frozen_budget = ContextBudget(
        prepare=4500, trigger=6000, target=2000, note=400,
        window=32000, output=1000, safety=500,
    )
    with Store(db_frozen) as store_f:
        sess_f = store_f.create_session(str(ws))
        store_f.enqueue(sess_f, 'read 5 files')
        rf = store_f.claim_next(sess_f).run_id
        for idx in range(5):
            st = store_f.start_step(rf, {'model': {'profile_id': 'main'}})
            store_f.commit_reply(st, ModelReply(calls=(ToolCall(f'mc-{idx}', 'file_read', {'path': f'f{idx}.py'}),)), {'file_read': '1'})
            c_id = store_f.calls(rf)[-1]['id']
            store_f.dispatch(c_id)
            body = '\n'.join(f'{ln}: ' + 'x' * 100 for ln in range(1, 121)) if idx < 2 else '1: tiny'
            store_f.result(c_id, 'succeeded', 'none', {
                'path': f'f{idx}.py', 'start_line': 1, 'end_line': 120 if idx < 2 else 1, 'content': body,
            })
        mgr_f1 = ContextManager(
            store_f, sess_f, _DeterministicNoteBuilder(), budget=frozen_budget, model_id='claude-sonnet',
        )
        try:
            mgr_f1.observe_usage(
                {'prompt_tokens': 5500, 'prompt_tokens_details': {'cached_tokens': 5000}},
                checkpoint_version=0,
                model_id='claude-sonnet',
            )
            msgs_f1 = await mgr_f1.prepare(rf)
            frozen_count_before = len(mgr_f1._microcompact_call_ids)
            wire_f1 = _digest_obj(anthropic_projection(msgs_f1))
        finally:
            await mgr_f1.aclose()

    # Reopen Store on a larger-trigger warm-cache instance and verify frozen pruned IDs persisted.
    wide_budget = replace(frozen_budget, prepare=9000, trigger=12000)
    with Store(db_frozen) as store_f2:
        mgr_f2 = ContextManager(
            store_f2, sess_f, _DeterministicNoteBuilder(), budget=wide_budget, model_id='claude-sonnet',
        )
        try:
            msgs_f2 = await mgr_f2.prepare(rf)
            wire_f2 = _digest_obj(anthropic_projection(msgs_f2))
            frozen_persisted = (wire_f1 == wire_f2 and len(mgr_f2._microcompact_call_ids) == frozen_count_before)
        finally:
            await mgr_f2.aclose()

    checks = [
        {'name': 'hot_instance_repeat_projection_identical',
         'passed': hot_m1 == hot_m2 and hot_wire_1 == hot_wire_2,
         'detail': f'{hot_wire_1} vs {hot_wire_2}'},
        {'name': 'cold_reopen_repeat_projection_identical',
         'passed': re_m1 == re_m2 and re_wire_1 == re_wire_2,
         'detail': f'{re_wire_1} vs {re_wire_2}'},
        {'name': 'hot_roi_microcompact_froze_expected_calls',
         'passed': frozen_count_before == 2,
         'detail': f'frozen={frozen_count_before}'},
        {'name': 'warm_sub_trigger_reopen_preserves_prefix',
         'passed': hot_wire_1 == re_wire_1,
         'detail': f'{hot_wire_1} vs {re_wire_1} (tokens {hot_est} vs {re_est})'},
        {'name': 'frozen_microcompact_watermark_persists_across_reopen',
         'passed': frozen_persisted,
         'detail': f'{wire_f1} vs {wire_f2}'},
    ]
    return {
        'suite': 'cross_instance_prefix_stability',
        'checks': checks,
        'diagnostics': {
            'warm_sub_trigger_reopen_prefix_equal': hot_wire_1 == re_wire_1,
            'warm_sub_trigger_hot_tokens': hot_est,
            'warm_sub_trigger_reopen_tokens': re_est,
            'frozen_watermark_persisted_across_reopen': frozen_persisted,
        },
    }


async def _probe_file_observation(root: Path) -> dict:
    ws = root / 'fo_ws'
    ws.mkdir(parents=True, exist_ok=True)
    seg_a = '\n'.join(f'{i}: ' + 'a' * 35 for i in range(1, 31))
    seg_b = '\n'.join(f'{i}: ' + 'b' * 35 for i in range(60, 91))
    rows = [
        {'run_id': 'r1', 'seq': 1, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'read_disjoint_1', 'name': 'file_read', 'args': {'path': 'pkg/mod.py', 'start': 1, 'count': 30}}]}}},
        {'run_id': 'r1', 'seq': 2, 'message': {'role': 'tool', 'content': {
            'call_id': 'read_disjoint_1', 'state': 'succeeded',
            'result': {'path': 'pkg/mod.py', 'start_line': 1, 'end_line': 30, 'content': seg_a}}}},
        {'run_id': 'r1', 'seq': 3, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'read_disjoint_2', 'name': 'file_read', 'args': {'path': 'pkg/mod.py', 'start': 60, 'count': 31}}]}}},
        {'run_id': 'r1', 'seq': 4, 'message': {'role': 'tool', 'content': {
            'call_id': 'read_disjoint_2', 'state': 'succeeded',
            'result': {'path': 'pkg/mod.py', 'start_line': 60, 'end_line': 90, 'content': seg_b}}}},
        {'run_id': 'r1', 'seq': 5, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'read_case_lower', 'name': 'file_read', 'args': {'path': 'pkg/util.py'}}]}}},
        {'run_id': 'r1', 'seq': 6, 'message': {'role': 'tool', 'content': {
            'call_id': 'read_case_lower', 'state': 'succeeded',
            'result': {'path': 'pkg/util.py', 'start_line': 1, 'end_line': 30, 'content': seg_a}}}},
        {'run_id': 'r1', 'seq': 7, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'write_case_upper', 'name': 'file_write', 'args': {'path': 'pkg/Util.py', 'mode': 'overwrite'}}]}}},
        {'run_id': 'r1', 'seq': 8, 'message': {'role': 'tool', 'content': {
            'call_id': 'write_case_upper', 'state': 'succeeded', 'result': {'path': 'pkg/Util.py', 'changed': True}}}},
        {'run_id': 'r1', 'seq': 9, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'read_patched', 'name': 'file_read', 'args': {'path': 'pkg/patched.py'}}]}}},
        {'run_id': 'r1', 'seq': 10, 'message': {'role': 'tool', 'content': {
            'call_id': 'read_patched', 'state': 'succeeded',
            'result': {'path': 'pkg/patched.py', 'start_line': 1, 'end_line': 30, 'content': seg_a}}}},
        {'run_id': 'r1', 'seq': 11, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'patch_only', 'name': 'file_patch', 'args': {'path': 'pkg/patched.py'}}]}}},
        {'run_id': 'r1', 'seq': 12, 'message': {'role': 'tool', 'content': {
            'call_id': 'patch_only', 'state': 'succeeded', 'result': {'path': 'pkg/patched.py', 'changed': True}}}},
    ]
    _, _, superseded = plan_microcompaction(
        rows, active_run='r1', keep_recent_batches=1, fold_superseded_reads=True,
    )

    # Real tool execution: file_read -> code_run mutates file -> check observed_file_hashes & file_patch guard.
    target = ws / 'service.py'
    target.write_text('VALUE = 1\n', encoding='utf-8')
    observed: dict[str, str] = {}
    ctx = ToolContext(ws, asyncio.Event(), output_limit=12000, observed_file_hashes=observed)
    r_tools = {t.name: t for t in workspace_tools()}
    w_tools = {t.name: t for t in file_tools()}
    x_tools = {t.name: t for t in execution_tools()}

    read_res = await r_tools['file_read'].execute({'path': 'service.py'}, ctx)
    hash_after_read = observed.get(str(target.resolve()))
    exec_res = await x_tools['code_run'].execute({
        'language': 'python',
        'script': "from pathlib import Path; Path('service.py').write_text('VALUE = 2\\n', encoding='utf-8')",
    }, ctx)
    # Check whether code_run proactively invalidated or refreshed observed_file_hashes (Project 3 readout).
    proactively_invalidated = (
        str(target.resolve()) not in observed
        or observed.get(str(target.resolve())) != hash_after_read
    )
    patch_res = await w_tools['file_patch'].execute({
        'path': 'service.py',
        'edits': [{'old': 'VALUE = 1', 'new': 'VALUE = 3'}],
    }, ctx)
    patch_blocked = (not patch_res.success) and ('hash_conflict' in json.dumps(patch_res.content))

    # Also verify microcompaction marks pre-code_run reads superseded via invalidated_observations.
    rows_with_script = [
        *rows,
        {'run_id': 'r1', 'seq': 13, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'read_before_script', 'name': 'file_read', 'args': {'path': 'service.py'}}]}}},
        {'run_id': 'r1', 'seq': 14, 'message': {'role': 'tool', 'content': {
            'call_id': 'read_before_script', 'state': 'succeeded',
            'result': {'path': 'service.py', 'start_line': 1, 'end_line': 30, 'content': seg_a}}}},
        {'run_id': 'r1', 'seq': 15, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'script_mutate', 'name': 'code_run', 'args': {'script': '...'}}]}}},
        {'run_id': 'r1', 'seq': 16, 'message': {'role': 'tool', 'content': {
            'call_id': 'script_mutate', 'state': 'succeeded',
            'result': {'exit_code': 0, 'invalidated_observations': ['service.py']}}}},
        {'run_id': 'r1', 'seq': 17, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'latest_tail', 'name': 'list_files', 'args': {}}]}}},
        {'run_id': 'r1', 'seq': 18, 'message': {'role': 'tool', 'content': {
            'call_id': 'latest_tail', 'state': 'succeeded', 'result': {'entries': []}}}},
    ]
    _, _, sup_after_script = plan_microcompaction(
        rows_with_script, active_run='r1', keep_recent_batches=1, fold_superseded_reads=True,
    )
    reported_inv = exec_res.content.get('invalidated_observations') == ['service.py']

    checks = [
        {'name': 'disjoint_line_reads_not_superseded',
         'passed': 'read_disjoint_1' not in superseded, 'detail': str(sorted(superseded))},
        {'name': 'case_distinct_overwrite_isolated',
         'passed': 'read_case_lower' not in superseded, 'detail': str(sorted(superseded))},
        {'name': 'partial_patch_does_not_fold_full_read_as_superseded',
         'passed': 'read_patched' not in superseded, 'detail': str(sorted(superseded))},
        {'name': 'blind_patch_after_script_mutation_rejected',
         'passed': bool(read_res.success and exec_res.success and patch_blocked),
         'detail': str(patch_res.content)[:200]},
        {'name': 'code_run_proactively_invalidates_and_reports_observed_files',
         'passed': bool(proactively_invalidated and reported_inv),
         'detail': str(exec_res.content.get('invalidated_observations'))},
        {'name': 'script_invalidated_reads_marked_superseded_in_microcompact',
         'passed': 'read_before_script' in sup_after_script,
         'detail': str(sorted(sup_after_script))},
    ]
    return {
        'suite': 'file_observation_freshness',
        'checks': checks,
        'diagnostics': {
            'observed_hash_proactively_invalidated_after_code_run': proactively_invalidated,
        },
    }


async def _probe_full_tree_ledger(root: Path) -> dict:
    ws = root / 'ledger_ws'
    ws.mkdir(parents=True, exist_ok=True)
    db_path = root / 'ledger_state.db'
    from test_context_manager import resolved as _resolved_fixture  # fallback-safe helper below

    base_spec = _resolved_fixture()
    comp_primary = replace(base_spec, profile_id='compactor', model_id='m-comp', context_window=64000)
    comp_backup = replace(base_spec, profile_id='compactor_fb', model_id='m-comp-fb', context_window=64000)
    scripted = [
        ModelError('truncated', category='output_limit',
                   usage={'prompt_tokens': 50_000, 'completion_tokens': 5_000}),
        ModelError('transient reset', category='connection', retryable=True),
        ModelReply(
            text='## 目标与约束\n- 严禁泄露 T0_RAW_SECRET_MARKER',
            usage={'prompt_tokens': 50_000, 'completion_tokens': 10_000},
        ),
    ]

    class _Adapter:
        def __init__(self, _spec):
            pass

        async def generate(self, _req):
            item = scripted.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        async def aclose(self):
            pass

    profile = {
        'resolved': asdict(comp_primary),
        'fallback': [asdict(comp_backup)],
        'timeout': 30,
        'window': 64000,
        'safety': 1000,
    }

    class _Builder:
        async def build(self, job, *, on_attempt=None):
            return await build_note(
                {'job': job, 'profile': profile},
                adapter_factory=_Adapter,
                on_attempt=on_attempt,
            )

    budget = ContextBudget(
        prepare=2000, trigger=3000, target=1500,
        note=500, window=16000, output=1000, safety=1000,
    )
    with Store(db_path) as store:
        session = store.create_session(str(ws))
        for idx in range(2):
            store.enqueue(session, f'work {idx} ' + 'x' * 4000)
            r_old = store.claim_next(session).run_id
            st = store.start_step(r_old, {'model': {'profile_id': 'main'}})
            store.commit_reply(
                st,
                ModelReply(
                    text='reply ' + 'y' * 4000,
                    usage={
                        'prompt_tokens': 400_000,
                        'completion_tokens': 100_000,
                        'prompt_tokens_details': {'cached_tokens': 200_000},
                    },
                ),
                {},
            )
            store.finish(r_old, 'completed')
        store.enqueue(session, 'continue after compaction')
        main_run = store.claim_next(session).run_id

        child_sess = store.create_session(str(ws))
        store.db.execute(
            "INSERT INTO runs(id, session_id, parent_run_id, status, config_json, created_at) "
            "VALUES (?, ?, ?, 'running', '{}', '2026-12-16T00:00:00Z')",
            ('child-t0', child_sess, main_run),
        )
        cst = store.start_step('child-t0', {'model': {'profile_id': 'worker'}})
        store.commit_reply(
            cst,
            ModelReply(
                text='subagent done',
                usage={
                    'prompt_tokens': 100_000,
                    'completion_tokens': 20_000,
                    'prompt_tokens_details': {'cached_tokens': 50_000},
                },
            ),
            {},
        )
        store.finish('child-t0', 'completed')

        # First verify dry_run=True writes zero attempt events.
        dry_mgr = ContextManager(store, session, _DeterministicNoteBuilder(), budget=budget)
        try:
            await dry_mgr.prepare(main_run, dry_run=True)
        finally:
            await dry_mgr.aclose()
        dry_events = store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind='context_note_attempt'",
        ).fetchone()[0]

        mgr = ContextManager(store, session, _Builder(), budget=budget)
        try:
            await mgr.prepare(main_run)
        finally:
            await mgr.aclose()

        raw_rows = [
            r[0] for r in store.db.execute(
                "SELECT payload_json FROM events WHERE kind='context_note_attempt' ORDER BY seq",
            ).fetchall()
        ]
        user_u = session_usage(store.db, session)
        store.finish(main_run, 'completed')

    pricing = {
        'main': {'input_per_1m': 1.0, 'cached_input_per_1m': 0.2, 'output_per_1m': 2.0, 'currency': 'USD'},
        'worker': {'input_per_1m': 0.5, 'cached_input_per_1m': 0.1, 'output_per_1m': 1.0, 'currency': 'USD'},
        'compactor': {'input_per_1m': 0.4, 'cached_input_per_1m': 0.1, 'output_per_1m': 0.8, 'currency': 'USD'},
        'compactor_fb': {'input_per_1m': 0.4, 'cached_input_per_1m': 0.1, 'output_per_1m': 0.8, 'currency': 'USD'},
    }
    extracted = eval_metrics.extract(db_path, pricing_by_profile=pricing)
    tb = extracted['token_breakdown']
    plane_sum = tb['main']['total_tokens'] + tb['delegated']['total_tokens'] + tb['auxiliary']['total_tokens']
    no_secret = all('T0_RAW_SECRET_MARKER' not in row for row in raw_rows)

    checks = [
        {'name': 'dry_run_emits_zero_attempt_events', 'passed': dry_events == 0, 'detail': f'dry={dry_events}'},
        {'name': 'all_real_compaction_attempts_recorded',
         'passed': extracted['compaction']['attempts'] == 3 and extracted['compaction']['published'] == 1,
         'detail': str(extracted['compaction'])},
        {'name': 'three_planes_reconcile_to_total_tokens',
         'passed': plane_sum == extracted['tokens']['total_tokens'] == 1_235_000,
         'detail': f"sum={plane_sum} total={extracted['tokens']['total_tokens']}"},
        {'name': 'unknown_usage_attempt_explicitly_counted',
         'passed': extracted['unknown_usage_attempts'] == 1,
         'detail': str(extracted['unknown_usage_attempts'])},
        {'name': 'user_session_usage_excludes_auxiliary_calls',
         'passed': user_u['steps'] == 2 and user_u['prompt_tokens'] == 800_000,
         'detail': str(user_u)},
        {'name': 'attempt_events_contain_zero_raw_note_text', 'passed': no_secret, 'detail': ''},
    ]
    return {
        'suite': 'full_tree_ledger_integrity',
        'checks': checks,
        'diagnostics': {
            'estimated_total_cost_usd': extracted['cost']['estimated'],
            'auxiliary_cost_usd': extracted['cost']['auxiliary'],
            'cached_input_ratio': round(extracted['tokens']['cached_input_ratio'], 4),
        },
    }


async def _probe_subagent_evidence_and_routing(root: Path) -> dict:
    from types import SimpleNamespace
    from nova.context.note_input import project_note_job
    from nova.delegation.report import evidence_summary
    from nova.delegation.tools import delegation_for_spec
    from nova.model.profiles import parse_model_config
    from nova.model.resolve import resolve_model
    from nova.runtime import worker_context_factory

    ws = root / 'sub_ws'
    ws.mkdir(parents=True, exist_ok=True)
    db_path = root / 'sub_state.db'

    cfg = parse_model_config({
        'channels': {
            'oai': {'base_url': 'https://api.example.com/v1'},
            'anth': {'base_url': 'https://api.anthropic.example.com/v1', 'driver': 'anthropic'},
        },
        'models': {
            'main-flagship': {
                'channel': 'oai',
                'model_id': 'gpt-flagship',
                'protocol': 'oai_chat',
                'context_window': 200000,
                'context_trigger': 120000,
                'max_tokens': 16384,
            },
            'fast-research': {
                'channel': 'anth',
                'model_id': 'claude-haiku-fast',
                'protocol': 'anthropic_messages',
                'context_window': 64000,
                'context_trigger': 32000,
                'max_tokens': 4096,
            },
            'coder-general': {
                'channel': 'oai',
                'model_id': 'gpt-coder',
                'protocol': 'oai_chat',
                'context_window': 128000,
                'context_trigger': 80000,
                'max_tokens': 8192,
            },
        },
        'selection': {
            'main': 'main-flagship',
            'subagent_research': 'fast-research',
            'subagent_general': 'coder-general',
        },
    })
    main_spec = resolve_model(cfg, purpose='main')
    fast_spec = resolve_model(cfg, purpose='subagent_research')
    coder_spec = resolve_model(cfg, purpose='subagent_general')

    with Store(db_path) as store:
        parent_session = store.create_session(str(ws))
        delegation = delegation_for_spec(
            store,
            main_spec,
            allow_execution=True,
            role_models={'research': fast_spec, 'general': coder_spec},
        )
        pid_recon, _ = delegation._profile_for_dispatch('codebase_recon', None)
        pid_gen, _ = delegation._profile_for_dispatch(None, 'general')
        routed_ok = (
            delegation.service.profiles[pid_recon].model_profile == 'fast-research'
            and delegation.service.profiles[pid_gen].model_profile == 'coder-general'
            and fast_spec.parameters.get('prompt_cache') is not False
        )

        # Deterministic evidence_summary check: passing code_run followed by unverified file_patch -> ran_after_last_edit=False.
        delegation._read_enabled = True
        store.enqueue(parent_session, 'delegate edit task')
        parent_run = store.claim_next(parent_session).run_id
        p_step = store.start_step(parent_run, {'model': {'profile_id': 'main-flagship'}})
        store.commit_reply(
            p_step,
            ModelReply(calls=(ToolCall('d_call', 'subagent_run', {'role': 'general', 'task': 'edit files'}),)),
            {'subagent_run': '1'},
        )
        origin_call = store.calls(parent_run)[-1]['id']
        store.dispatch(origin_call, may_have_effect=False)
        parent_stub = SimpleNamespace(
            session=parent_session,
            active=parent_run,
            tools=SimpleNamespace(schemas=lambda include_deferred=True: [
                {'name': 'file_read'}, {'name': 'file_patch'}, {'name': 'code_run'},
            ]),
        )
        delegation.bind(parent_stub)
        del_rec = delegation.service.create(
            origin_run_id=parent_run,
            origin_call_id=origin_call,
            task='edit files',
            profile='role:general',
            role='general',
        )
        del_id = del_rec['id']
        child_run = store.claim_next(del_rec['child_session_id'], managed_root=parent_run).run_id
        cs1 = store.start_step(child_run, {'model': {'profile_id': 'coder-general'}})
        store.commit_reply(
            cs1,
            ModelReply(calls=(ToolCall('c_test', 'code_run', {'script': 'pytest'}),)),
            {'code_run': '1'},
        )
        c_test_id = store.calls(child_run)[-1]['id']
        store.dispatch(c_test_id)
        store.result(c_test_id, 'succeeded', 'confirmed', {
            'exit_code': 0,
            'invalidated_observations': ['src/generated.py'],
        })
        cs2 = store.start_step(child_run, {'model': {'profile_id': 'coder-general'}})
        store.commit_reply(
            cs2,
            ModelReply(calls=(ToolCall('c_late', 'file_patch', {'path': 'src/untested.py'}),)),
            {'file_patch': '1'},
        )
        c_late_id = store.calls(child_run)[-1]['id']
        store.dispatch(c_late_id, may_have_effect=True)
        store.result(c_late_id, 'succeeded', 'confirmed', {'path': 'src/untested.py', 'changed': True})
        store.finish(child_run, 'completed')

        ev = evidence_summary(store, del_id)
        stale_ver_caught = (
            ev['modified_files'] == ['src/generated.py', 'src/untested.py']
            and ev['last_verification']['exit_code'] == 0
            and ev['last_verification']['ran_after_last_edit'] is False
        )

        # Verify parent compaction note_input idempotently retains subagent evidence_summary.
        sample_job = {
            'id': 't0-sub-note', 'version': 0, 'old_note': '', 'note_budget': 800, 'note_limit': 1200,
            'records': [
                {'id': 'a1', 'seq': 1, 'message': {'role': 'assistant', 'content': {
                    'text': '',
                    'calls': [{'id': 'd_call', 'name': 'subagent_run',
                               'args': {'role': 'general', 'task': 'edit files'}}],
                }}},
                {'id': 't1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                    'call_id': 'd_call', 'state': 'succeeded', 'effect': 'none',
                    'result': {
                        'delegation_id': del_id,
                        'child_run_id': child_run,
                        'role': 'general',
                        'model_profile': 'coder-general',
                        'status': 'completed',
                        'report': 'claimed all tests green',
                        'evidence_summary': ev,
                    },
                }}},
            ],
        }
        proj1 = project_note_job(sample_job)
        proj2 = project_note_job(proj1)
        proj_meta = proj1['records'][0]['message']['content']['calls'][0].get('meta') or {}
        note_input_preserved = (
            proj1 == proj2
            and proj_meta.get('model_profile') == 'coder-general'
            and proj_meta.get('evidence_summary', {}).get('modified_files') == ['src/generated.py', 'src/untested.py']
            and proj_meta.get('evidence_summary', {}).get('last_verification', {}).get('ran_after_last_edit') is False
        )

        # Verify worker_context_factory isolates heterogeneous child budget & protocol meter from parent CLI flags.
        parent_args = SimpleNamespace(
            config_dir=root,
            home=root,
            max_tokens=16384,
            context_trigger=120000,
            cli_options=frozenset({'context_trigger', 'max_tokens'}),
            config_sources={'context_trigger': 'cli', 'max_tokens': 'cli'},
            no_context_notes=True,
        )
        parent_model_stub = SimpleNamespace(spec=main_spec, compaction=None, compaction_fallback=())
        w_factory = worker_context_factory(store, parent_model_stub, parent_args)
        w_cm = w_factory(del_rec['child_session_id'], SimpleNamespace(config=None, context_optimizer='off'), fast_spec)
        isolated_budget_ok = (w_cm.budget.trigger == 32000 and 'anthropic' in w_cm.meter.name)

    checks = [
        {'name': 'subagent_evidence_tracks_edits_and_catches_post_test_edit',
         'passed': stale_ver_caught, 'detail': json.dumps(ev)},
        {'name': 'parent_compaction_note_input_preserves_subagent_evidence_idempotently',
         'passed': note_input_preserved, 'detail': ''},
        {'name': 'role_routing_dispatches_heterogeneous_research_and_general_profiles',
         'passed': routed_ok, 'detail': f'{pid_recon} / {pid_gen}'},
        {'name': 'heterogeneous_worker_context_isolates_trigger_and_protocol_meter',
         'passed': isolated_budget_ok, 'detail': f'trigger={w_cm.budget.trigger} meter={w_cm.meter.name}'},
    ]
    return {
        'suite': 'subagent_evidence_and_routing',
        'checks': checks,
        'diagnostics': {
            'post_test_edit_detected_deterministically': stale_ver_caught,
            'heterogeneous_role_routing_active': routed_ok and isolated_budget_ok,
        },
    }


async def _run_all() -> dict:
    import sys
    repo_root = Path(__file__).resolve().parents[2]
    tests_dir = str(repo_root / 'tests')
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='nova-tier0-') as tmp:
        root = Path(tmp)
        suites = [
            await _probe_multi_compaction(root),
            await _probe_cross_instance_prefix(root),
            await _probe_file_observation(root),
            await _probe_full_tree_ledger(root),
            await _probe_subagent_evidence_and_routing(root),
        ]
    total_checks = sum(len(s['checks']) for s in suites)
    passed_checks = sum(1 for s in suites for c in s['checks'] if c['passed'])
    diagnostics = {s['suite']: s['diagnostics'] for s in suites}
    return {
        'passed': passed_checks == total_checks,
        'passed_checks': passed_checks,
        'total_checks': total_checks,
        'elapsed_seconds': round(time.monotonic() - started, 3),
        'suites': suites,
        'diagnostics': diagnostics,
    }


def run_tier0() -> dict:
    """Execute all Tier-0 deterministic replay checks and return structured results."""
    return asyncio.run(_run_all())


def format_markdown(result: dict) -> str:
    status = 'PASS' if result['passed'] else 'FAIL'
    lines = [
        f"# Tier-0 确定性机制基准 [{status}] "
        f"({result['passed_checks']}/{result['total_checks']} 项契约通过, {result['elapsed_seconds']}s)",
        '',
        '## 硬性契约检查',
        '',
        '| 子套件 | 通过/总数 | 状态 | 失败项 |',
        '|---|---:|---|---|',
    ]
    for s in result['suites']:
        ok = sum(1 for c in s['checks'] if c['passed'])
        tot = len(s['checks'])
        failed = ', '.join(c['name'] for c in s['checks'] if not c['passed'])
        lines.append(f"| `{s['suite']}` | {ok}/{tot} | {'OK' if ok == tot else 'FAIL'} | {failed or '—'} |")
    lines += [
        '',
        '## 机制诊断读数（供后续立项前后对照）',
        '',
        '| 子套件 | 诊断指标 | 当前读数 |',
        '|---|---|---|',
    ]
    for s in result['suites']:
        for k, v in s['diagnostics'].items():
            lines.append(f"| `{s['suite']}` | `{k}` | `{v}` |")
    return '\n'.join(lines) + '\n'
