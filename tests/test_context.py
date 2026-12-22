import tempfile
import unittest
from pathlib import Path

from nova.core.types import ModelReply
from nova.store.sqlite import Store


class ContextStoreTests(unittest.TestCase):
    def test_failed_history_retains_user_input_but_not_assistant_plan(self):
        for status in ('failed', 'cancelled', 'interrupted'):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'state.db'
                with Store(path) as store:
                    session = store.create_session(directory)
                    store.enqueue(session, 'Implement original goal')
                    old = store.claim(session)
                    step = store.start_step(old, {})
                    store.commit_reply(step, ModelReply(text='Obsolete assistant plan'), {})
                    store.finish(old, status)
                with Store(path) as store:
                    store.enqueue(session, 'Continue')
                    current = store.claim(session)
                    rows = store.context_records(current)
                    self.assertEqual([r['message']['content'] for r in rows
                                      if r['message']['role'] == 'user' and isinstance(r['message']['content'], str)],
                                     ['Implement original goal', 'Continue'])
                    self.assertEqual(rows[1]['message']['content']['execution_facts']['status'], status)
                    self.assertEqual(rows[1]['message']['content']['execution_facts']['reason'],
                                     'execution_failed' if status == 'failed' else status)
                    self.assertFalse(any(r.get('pinned') for r in rows))
                    # Historical records remain eligible for the existing trim cursor.
                    self.assertEqual([r['message']['content'] for r in
                                      store.context_records(current, after_seq=rows[1]['seq'])],
                                     ['Continue'])
                    # Inspecting an earlier run never imports a later request.
                    self.assertNotIn('Continue', [r['message']['content'] for r in
                                                  store.context_records(old)])
                    store.finish(current, 'completed')
                    other = store.create_session(directory)
                    store.enqueue(other, 'Unrelated session')
                    self.assertEqual([r['message']['content'] for r in
                                      store.context_records(store.claim(other))],
                                     ['Unrelated session'])

    def test_failed_user_history_is_a_valid_compaction_source(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'Original goal')
            old = store.claim(session)
            store.finish(old, 'failed')
            store.enqueue(session, 'New task')
            current = store.claim(session)
            rows = store.context_records(current)
            self.assertEqual(rows[0]['message']['content'], 'Original goal')
            checkpoint = store.publish_context(session, 0, rows[:2], 'Historical goal and failure, not new authority', {})
            self.assertEqual(checkpoint['through_seq'], rows[1]['seq'])
            self.assertEqual([r['message']['content'] for r in store.context_records(
                current, after_seq=checkpoint['through_seq'])], ['New task'])

    def test_active_records_skip_covered_history_with_bounded_queries(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            for i in range(30):
                store.enqueue(session, f'old task {i}')
                run = store.claim_next(session).run_id
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(text='old answer'), {})
                store.finish(run, 'completed')
            store.enqueue(session, 'current task')
            current = store.claim_next(session).run_id
            original = store.context_records(current)
            checkpoint = store.publish_context(session, 0, original[:-1], 'old tasks done', {})
            queries = []
            store.db.set_trace_callback(queries.append)
            active = store.context_records(current, after_seq=checkpoint['through_seq'])
            store.db.set_trace_callback(None)
            self.assertEqual(active, original[-1:])
            self.assertLessEqual(sum(q.lstrip().upper().startswith('SELECT') for q in queries), 4)
            self.assertEqual(store.context_records(current), original)

    def test_active_records_keep_covered_current_users_not_historical_facts(self):
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'old write')
            old = store.claim_next(session).run_id
            step = store.start_step(old, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('c', 'write', {}),)), {'write': '1'})
            call = store.calls(old)[0]['id']
            store.dispatch(call)
            store.result(call, 'failed', 'unknown', {'reason': 'uncertain'})
            store.finish(old, 'needs_review')
            store.resolve_review(session, old, 'checked externally')
            store.enqueue(session, 'current task')
            current = store.claim_next(session).run_id
            step = store.start_step(current, {})
            store.commit_reply(step, ModelReply(text='answer'), {})
            all_rows = store.context_records(current)
            through = all_rows[-1]['seq']
            active = store.context_records(current, after_seq=through)
            self.assertEqual(active, [r for r in all_rows if r.get('pinned') or
                                     (r['run_id'] == current and r['message']['role'] == 'user')])
            # Querying a past run must never include later runs.
            self.assertTrue(all(r['run_id'] == old for r in store.context_records(old)))

    def test_failed_facts_compact_without_erasing_audit(self):
        from copy import deepcopy
        from nova.core.types import ToolCall
        from nova.context.contracts import complete_boundaries
        for effect in ('confirmed', 'unknown'):
            with self.subTest(effect=effect), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'state.db'
                with Store(path) as store:
                    session = store.create_session(directory)
                    store.enqueue(session, 'old write')
                    old = store.claim_next(session).run_id
                    step = store.start_step(old, {})
                    store.commit_reply(step, ModelReply(calls=(ToolCall('c', 'write', {}),)), {'write': '1'})
                    call = store.calls(old)[0]['id']
                    store.dispatch(call)
                    store.result(call, 'failed', effect, {'text': 'original evidence'})
                    store.finish(old, 'needs_review' if effect == 'unknown' else 'failed')
                    if effect == 'unknown':
                        store.resolve_review(session, old, 'externally checked; not confirmation')
                    store.enqueue(session, 'Change direction; do not repeat the write')
                    current = store.claim_next(session).run_id
                    rows = store.context_records(current)
                    sources = rows[:-1]
                    self.assertEqual(len(sources), 2)
                    fact = sources[-1]
                    self.assertEqual(fact['id'], 'facts:' + old)
                    self.assertGreater(fact['seq'], sources[0]['seq'])
                    self.assertFalse(fact.get('pinned'))
                    self.assertIn(len(sources), complete_boundaries(sources, replies_only=True))
                    audit = store.context_page(session, call)
                    changed = deepcopy(sources)
                    changed[-1]['message']['content']['execution_facts']['status'] = 'completed'
                    with self.assertRaises(ValueError):
                        store.publish_context(session, 0, changed, 'invalid', {})
                    with self.assertRaises(ValueError):
                        store.publish_context(session, 0, sources[-1:], 'missing user', {})
                    cp = store.publish_context(session, 0, sources, 'Historical write: ' + effect, {}, trimmed_seq=0)
                    cp = store.trim_context(session, cp['version'], fact['seq'], {})
                    self.assertEqual(store.context_records(current, after_seq=cp['trimmed_seq']), rows[-1:])
                    self.assertEqual(store.context_page(session, call), audit)
                    self.assertEqual(store.calls(old)[0]['effect'], effect)
                with Store(path) as reopened:
                    self.assertEqual(reopened.context_records(current, after_seq=cp['trimmed_seq']), rows[-1:])
                    self.assertEqual(reopened.context_page(session, call), audit)

    def test_recovered_confirmed_facts_remain_compactable(self):
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'old write')
            old = store.claim_next(session).run_id
            step = store.start_step(old, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('c', 'write', {}),)), {'write': '1'})
            call = store.calls(old)[0]['id']
            store.dispatch(call)
            store.result(call, 'succeeded', 'confirmed', {'text': 'written'})
            self.assertEqual(store.recover(), [old])
            store.enqueue(session, 'new direction')
            current = store.claim_next(session).run_id
            rows = store.context_records(current)
            self.assertEqual([r['id'] for r in rows if r['id'].startswith('facts:')], ['facts:' + old])
            fact = rows[-2]
            self.assertEqual(fact['message']['content']['execution_facts']['calls'][0]['effect'], 'confirmed')
            cp = store.publish_context(session, 0, rows[:-1], 'Historical write succeeded.', {},
                                       trimmed_seq=fact['seq'])
            self.assertEqual(store.context_records(current, after_seq=cp['trimmed_seq']), rows[-1:])
            self.assertIn('written', str(store.context_page(session, call)))

    def test_checkpoint_is_a_projection_and_original_is_pageable(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'old task')
            run = store.claim_next(session).run_id
            step = store.start_step(run, {'id': 'request'})
            store.commit_reply(step, ModelReply(text='old answer'), {})
            store.finish(run, 'completed')
            store.enqueue(session, 'new task')
            current = store.claim_next(session).run_id
            rows = store.context_records(current)
            self.assertEqual([r['message']['role'] for r in rows], ['user', 'assistant', 'user'])
            checkpoint = store.publish_context(session, 0, rows[:2], 'old task completed', {})
            self.assertEqual(checkpoint['version'], 1)
            self.assertEqual(len(store.context_records(current)), 3)
            self.assertEqual(store.context_checkpoint(session)['through_seq'], rows[1]['seq'])
            page = store.context_page(session, rows[1]['id'], offset=0, limit=12)
            self.assertTrue(page['has_more'])
            self.assertEqual(len(page['text']), 12)
            other = store.create_session(directory)
            with self.assertRaises(ValueError):
                store.context_page(other, rows[1]['id'])
            with self.assertRaises(ValueError):
                store.publish_context(session, 0, rows[:2], 'stale', {})
            store.close()
            with Store(Path(directory) / 'state.db') as reopened:
                self.assertEqual(reopened.context_checkpoint(session)['note'], 'old task completed')

    def test_page_provider_reference_is_scoped_and_unambiguous(self):
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'task')
            run = store.claim_next(session).run_id

            def add_call():
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(ToolCall('call_provider_ref', 'read', {}),)),
                                   {'read': '1'})
                call = store.calls(run)[-1]['id']
                store.dispatch(call)
                store.result(call, 'succeeded', 'none', {'text': 'scoped evidence'})
                return call

            call = add_call()
            page = store.context_page(session, 'call_provider_ref')
            self.assertEqual(page['record_id'], call)
            self.assertIn('scoped evidence', page['text'])
            other_root = Path(directory) / 'other'
            other_root.mkdir()
            other = store.create_session(other_root)
            with self.assertRaisesRegex(ValueError, 'Unknown session record'):
                store.context_page(other, 'call_provider_ref')
            add_call()
            with self.assertRaisesRegex(ValueError, 'Ambiguous.*record'):
                store.context_page(session, 'call_provider_ref')
            self.assertEqual(store.context_page(session, call), page)

    def test_legacy_checkpoint_and_trim_validation(self):
        import json
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'task')
            run = store.claim_next(session).run_id
            step = store.start_step(run, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('c', 'read', {}),)), {'read': '1'})
            call = store.calls(run)[0]['id']
            store.dispatch(call)
            store.result(call, 'succeeded', 'none', {'text': 'ok'})
            rows = store.context_records(run)
            cp = store.publish_context(session, 0, rows, 'note', {}, trimmed_seq=0)
            with self.assertRaises(ValueError):
                store.trim_context(session, cp['version'], rows[1]['seq'], {})
            with self.assertRaises(ValueError):
                store.trim_context(session, cp['version'], cp['through_seq'] + 1, {})
            with self.assertRaises(ValueError):
                store.trim_context(session, 0, cp['through_seq'], {})
            self.assertEqual(store.context_checkpoint(session), cp)
            new = store.trim_context(session, cp['version'], cp['through_seq'], {})
            self.assertEqual(new['note'], 'note')
            self.assertEqual(new['trimmed_seq'], new['through_seq'])
            with self.assertRaises(ValueError):
                store.trim_context(session, new['version'], 0, {})
            refs = {'format': 'context-v1', 'through_seq': new['through_seq'], 'metadata': {}}
            store.db.execute('UPDATE working_memory SET source_refs_json=? WHERE session_id=?',
                             (json.dumps(refs), session))
            legacy = store.context_checkpoint(session)
            self.assertEqual(legacy['trimmed_seq'], legacy['through_seq'])
            self.assertEqual(store.context_records(run), rows)

    def test_v26_context_indexes_created_on_fresh_and_upgraded_store(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        from nova.store.migrations import MIGRATIONS, SCHEMA_VERSION

        self.assertGreaterEqual(SCHEMA_VERSION, 26)
        with tempfile.TemporaryDirectory() as directory:
            fresh_path = Path(directory) / 'fresh.db'
            with Store(fresh_path) as store:
                indexes = {
                    row[0] for row in store.db.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertIn('inputs_applied_answers', indexes)
                self.assertIn('runs_terminal_facts', indexes)

            v25_path = Path(directory) / 'v25.db'
            with patch.object(migrations, 'SCHEMA_VERSION', 25), patch.object(
                    migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 25)):
                with Store(v25_path) as store:
                    self.assertEqual(store.db.execute('PRAGMA user_version').fetchone()[0], 25)
                    indexes = {
                        row[0] for row in store.db.execute(
                            "SELECT name FROM sqlite_master WHERE type='index'"
                        ).fetchall()
                    }
                    self.assertNotIn('inputs_applied_answers', indexes)
                    self.assertNotIn('runs_terminal_facts', indexes)

            with Store(v25_path) as upgraded:
                self.assertEqual(upgraded.db.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                indexes = {
                    row[0] for row in upgraded.db.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertIn('inputs_applied_answers', indexes)
                self.assertIn('runs_terminal_facts', indexes)

    def test_context_records_answer_dense_failed_run_maintenance_and_publish_edges(self):
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            other = store.create_session(directory)
            store.enqueue(other, 'foreign task')
            other_run = store.claim_next(other).run_id
            store.persist_runtime_injections(
                other_run,
                snapshots=[{'message': {'role': 'user', 'content': {'foreign_hook': True}},
                            'source': {'foreign': True}}],
            )
            store.finish(other_run, 'completed')

            # 1) Answer-dense completed runs: raw answer user messages are excluded from context_records.
            for idx in range(3):
                store.enqueue(session, f'task {idx}')
                run = store.claim_next(session).run_id
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(
                    ToolCall(f'ask_{idx}', 'ask_user', {'question': 'q?'}),)), {'ask_user': '1'})
                cid = store.calls(run)[0]['id']
                store.dispatch(cid, may_have_effect=False)
                store.accept(session, run, 'answer', {'question_id': cid, 'text': f'ANS_COMPLETED_{idx}'})
                store.apply_inputs(run, 'answer')
                store.result(cid, 'succeeded', 'none', {'answer': f'ANS_COMPLETED_{idx}'})
                step2 = store.start_step(run, {})
                store.commit_reply(step2, ModelReply(text=f'reply {idx}'), {})
                store.finish(run, 'completed')

            # 2) Failed run with applied answer: user intent & answer-message semantics match prior contract.
            store.enqueue(session, 'failed task')
            failed_run = store.claim_next(session).run_id
            fstep = store.start_step(failed_run, {})
            store.commit_reply(fstep, ModelReply(calls=(
                ToolCall('ask_fail', 'ask_user', {'question': 'q fail?'}),)), {'ask_user': '1'})
            fcid = store.calls(failed_run)[0]['id']
            store.dispatch(fcid, may_have_effect=False)
            store.accept(session, failed_run, 'answer', {'question_id': fcid, 'text': 'ANS_FAILED_RUN'})
            store.apply_inputs(failed_run, 'answer')
            store.result(fcid, 'succeeded', 'none', {'answer': 'ANS_FAILED_RUN'})
            store.finish(failed_run, 'failed', 'tool_failed')

            # 3) Current run: pre-after_seq user + maintenance + applied answer, plus post-after_seq maintenance.
            store.enqueue(session, 'current task')
            current = store.claim_next(session).run_id
            store.persist_runtime_injections(
                current,
                snapshots=[{'message': {'role': 'user', 'content': {'snap': 'before_cut'}},
                            'source': {'snap': 'before_cut'}}],
            )
            cstep = store.start_step(current, {})
            store.commit_reply(cstep, ModelReply(calls=(
                ToolCall('ask_cur', 'ask_user', {'question': 'q cur?'}),)), {'ask_user': '1'})
            ccid = store.calls(current)[0]['id']
            store.dispatch(ccid, may_have_effect=False)
            store.accept(session, current, 'answer', {'question_id': ccid, 'text': 'ANS_CURRENT_RUN'})
            store.apply_inputs(current, 'answer')
            store.result(ccid, 'succeeded', 'none', {'answer': 'ANS_CURRENT_RUN'})
            cut_seq = store.db.execute(
                'SELECT MAX(seq) FROM messages WHERE session_id=?', (session,)).fetchone()[0]
            store.persist_runtime_injections(
                current,
                snapshots=[{'message': {'role': 'user', 'content': {'snap': 'after_cut'}},
                            'source': {'snap': 'after_cut'}}],
            )
            cstep2 = store.start_step(current, {})
            store.commit_reply(cstep2, ModelReply(text='current reply'), {})

            full_no_id = store.context_records(current, _include_terminal_facts=True, _input_identity=False)
            full_with_id = store.context_records(current, _include_terminal_facts=True, _input_identity=True)
            self.assertEqual(len(full_no_id), len(full_with_id))
            for r in full_no_id:
                self.assertNotIn('_nova_input_id', r['message'])
            self.assertEqual(sum('_nova_input_id' in r['message'] for r in full_with_id), 6)
            full_text = str(full_no_id)
            for idx in range(3):
                self.assertEqual(full_text.count(f'ANS_COMPLETED_{idx}'), 1)
            self.assertNotIn('foreign_hook', full_text)
            self.assertNotIn('foreign task', full_text)
            self.assertIn('ANS_FAILED_RUN', full_text)
            self.assertEqual(full_text.count('ANS_CURRENT_RUN'), 1)

            # Maintenance flags are preserved both before and after cut_seq.
            maint_full = [r['message']['content']['snap'] for r in full_no_id if r.get('maintenance')]
            self.assertEqual(maint_full, ['before_cut', 'after_cut'])

            after_rows = store.context_records(
                current, after_seq=cut_seq, _include_terminal_facts=True, _input_identity=True)
            after_text = str(after_rows)
            self.assertIn('current task', after_text)
            self.assertNotIn('ANS_CURRENT_RUN', after_text)
            self.assertEqual([r['message']['content']['snap'] for r in after_rows if r.get('maintenance')],
                             ['before_cut', 'after_cut'])
            self.assertEqual([r['id'] for r in after_rows],
                             [r['id'] for r in full_with_id if r['seq'] > cut_seq or (
                                 r['run_id'] == current and r['message']['role'] == 'user'
                                 and not r['id'].startswith('facts:'))])

            # Sequential publish_context uses after_seq=old['through_seq'] and rejects cross-session records.
            first_batch = [r for r in full_no_id if r['seq'] <= full_no_id[4]['seq']]
            cp1 = store.publish_context(session, 0, first_batch, 'note 1', {})
            second_batch = [r for r in full_no_id if cp1['through_seq'] < r['seq'] <= cut_seq]
            cp2 = store.publish_context(session, cp1['version'], second_batch, 'note 2', {})
            self.assertEqual(cp2['through_seq'], cut_seq)
            foreign_rows = store.context_records(other_run)
            with self.assertRaisesRegex(ValueError, 'Invalid source boundary'):
                store.publish_context(session, cp2['version'], foreign_rows, 'bad note', {})

    def test_context_records_query_plan_and_bounded_tail_vm(self):
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            for idx in range(200):
                store.enqueue(session, f'task {idx}')
                run = store.claim_next(session).run_id
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(
                    ToolCall(f'c_{idx}', 'ask_user', {'question': 'q?'}),)), {'ask_user': '1'})
                cid = store.calls(run)[0]['id']
                store.dispatch(cid, may_have_effect=False)
                store.accept(session, run, 'answer', {'question_id': cid, 'text': f'ans {idx}'})
                store.apply_inputs(run, 'answer')
                store.result(cid, 'succeeded', 'none', {'answer': f'ans {idx}'})
                step2 = store.start_step(run, {})
                store.commit_reply(step2, ModelReply(text=f'done {idx}'), {})
                store.finish(run, 'completed')
            store.enqueue(session, 'failed')
            failed = store.claim_next(session).run_id
            store.finish(failed, 'failed', 'err')
            store.enqueue(session, 'live')
            live = store.claim_next(session).run_id
            max_seq = store.db.execute(
                'SELECT MAX(seq) FROM messages WHERE session_id=?', (session,)).fetchone()[0]
            tail_after = max_seq - 1

            captured = []
            ticks = [0]

            def on_trace(sql):
                if ('WITH active_messages' in sql or 'recovered_for_review' in sql
                        or 'session_runtime_injections' in sql or 'e.kind=\'runtime_injection\'' in sql):
                    captured.append(sql)

            def on_progress():
                ticks[0] += 1
                return 0

            store.db.set_trace_callback(on_trace)
            store.db.set_progress_handler(on_progress, 50)
            try:
                rows = store.context_records(
                    live, after_seq=tail_after, _include_terminal_facts=True, _input_identity=True)
                store.session_runtime_injections(live, trimmed_seq=tail_after)
            finally:
                store.db.set_progress_handler(None, 0)
                store.db.set_trace_callback(None)

            self.assertEqual([r['message']['content'] for r in rows], ['live'])
            self.assertLess(ticks[0] * 50, 5000)

            main_sql = next(q for q in captured if 'WITH active_messages' in q)
            facts_sql = next(q for q in captured if 'recovered_for_review' in q)
            main_plan = '\n'.join(r[3] for r in store.db.execute('EXPLAIN QUERY PLAN ' + main_sql))
            facts_plan = '\n'.join(r[3] for r in store.db.execute('EXPLAIN QUERY PLAN ' + facts_sql))
            self.assertNotIn('CORRELATED', main_plan)
            self.assertIn('inputs_applied_answers', main_plan)
            self.assertIn('inputs_by_run_state', main_plan)
            self.assertIn('runs_terminal_facts', facts_plan)
