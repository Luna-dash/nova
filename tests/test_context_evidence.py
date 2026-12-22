import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from nova.context.contracts import ContextBudget, CharacterMeter
from nova.context.manager import ContextManager
from nova.context.evidence import evidence_context
from nova.core.types import ToolContext, ModelReply, ToolCall
from nova.store.sqlite import Store
from nova.tools.outcome import outcome_tool
from nova.tools.delivery import verify_files


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.store = Store(self.path / 'state.db')
        self.session = self.store.create_session(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def seed(self):
        self.store.enqueue(self.session, 'Do not change SPEC. Write REPORT.md.')
        run = self.store.claim_next(self.session).run_id
        step = self.store.start_step(run, {'id': 'request'})
        self.store.commit_reply(step, ModelReply(text='Report already written', calls=(
            ToolCall('write1', 'file_write', {'path': 'REPORT.md'}),)), {'file_write': '1'})
        self.call_id = self.store.calls(run)[0]['id']
        self.store.dispatch(self.call_id, may_have_effect=True)
        self.store.result(self.call_id, 'failed', 'unknown', {'error': 'timeout'})
        through = max(r['seq'] for r in self.store.context_records(run))
        return run, through

    def test_bad_note_does_not_rewrite_unknown_effect(self):
        run, through = self.seed()
        manager = ContextManager(self.store, self.session, budget=ContextBudget())
        checkpoint = {'note': 'REPORT.md done successfully', 'through_seq': through,
                      'trimmed_seq': through}
        view = manager._view(manager._rows(run), checkpoint, run)
        facts = next(m['content']['context_evidence'] for m in view
                     if 'context_evidence' in m.get('content', {}))
        self.assertEqual(facts['calls'][0]['effect'], 'unknown')
        self.assertEqual(facts['calls'][0]['state'], 'failed')
        self.assertEqual(facts['calls'][0]['record_id'], self.call_id)
        page = self.store.context_page(self.session, self.call_id)
        self.assertIn('timeout', page['text'])
        self.assertGreater(CharacterMeter().count(view, ()),
                           CharacterMeter().count([m for m in view if 'context_evidence'
                                                    not in m.get('content', {})], ()))

    def test_clean_run_without_unknown_effects_emits_no_evidence_noise(self):
        self.store.enqueue(self.session, 'Normal completed task')
        run = self.store.claim_next(self.session).run_id
        step = self.store.start_step(run, {'id': 'req'})
        self.store.commit_reply(step, ModelReply(text='all done', calls=(
            ToolCall('w1', 'file_write', {'path': 'OUT.md'}),)), {'file_write': '1'})
        cid = self.store.calls(run)[0]['id']
        self.store.dispatch(cid, may_have_effect=True)
        self.store.result(cid, 'succeeded', 'confirmed', {'path': 'OUT.md', 'changed': True})
        through = max(r['seq'] for r in self.store.context_records(run))
        self.assertIsNone(evidence_context(self.store, self.session, through))
        manager = ContextManager(self.store, self.session, budget=ContextBudget())
        view = manager._view(manager._rows(run), {
            'note': 'OUT.md written and verified', 'through_seq': through, 'trimmed_seq': through}, run)
        self.assertFalse(any('context_evidence' in m.get('content', {}) for m in view
                             if isinstance(m.get('content'), dict)))

    def test_reopened_bad_note_missing_delivery_and_unknown_lookup(self):
        run, through = self.seed()
        self.store.close()
        self.store = Store(self.path / 'state.db')
        manager = ContextManager(self.store, self.session, budget=ContextBudget())
        view = manager._view(manager._rows(run), {
            'note': 'REPORT.md complete',
            'through_seq': through, 'trimmed_seq': through}, run)
        facts = next(m['content']['context_evidence'] for m in view
                     if 'context_evidence' in m.get('content', {}))
        self.assertEqual(facts['calls'][0]['record_id'], self.call_id)
        ctx = ToolContext(self.path, asyncio.Event(), run_id=run, call_id='observe')
        args = {'status': 'completed', 'summary': 'REPORT done', 'artifacts': ['REPORT.md'],
                'evidence': [], 'remaining': [], 'verify_paths': ['REPORT.md']}
        result = asyncio.run(outcome_tool().execute(args, ctx)).content
        self.assertEqual(result['file_verification']['files'][0]['status'], 'missing')
        self.assertEqual(self.store.calls(run)[0]['effect'], 'unknown')
        self.assertEqual(len(self.store.calls(run)), 1)  # read-only checks never replay effects
        args.pop('verify_paths')
        unchecked = asyncio.run(outcome_tool().execute(args, ctx)).content
        self.assertEqual(unchecked['file_verification']['status'], 'not_requested')

    def test_restart_and_session_isolation(self):
        run, through = self.seed()
        before = evidence_context(self.store, self.session, through)
        self.store.close()
        self.store = Store(self.path / 'state.db')
        self.assertEqual(before, evidence_context(self.store, self.session, through))
        other = self.store.create_session(self.path)
        self.assertIsNone(evidence_context(self.store, other, through))
        self.assertIsNone(evidence_context(self.store, self.session, 0))

    def test_retired_user_directives_pin_initial_rule_resolve_ask_user_and_cap_size(self):
        # Run 0: long initial prompt with middle literal + ask_user shortlist + delegator peer answer + runtime injection.
        long_initial = (
            'INITIAL_GOAL: keep stdlib only on port 9092; '
            + ('SPEC_DETAIL_' * 20)
            + 'MIDDLE_LITERAL_TOKEN_7749 '
            + ('TAIL_PADDING_' * 6)
            + 'END_RULE_NO_GIT'
        )
        self.store.enqueue(self.session, long_initial)
        r0 = self.store.claim_next(self.session).run_id
        self.store.persist_runtime_injections(
            r0,
            snapshots=({'message': {'role': 'user', 'content': {'text': 'MAINTENANCE_NOISE_MUST_NOT_LEAK'}},
                        'source': {'snapshot': 'test'}},),
        )
        s0 = self.store.start_step(r0, {'id': 's0'})
        self.store.commit_reply(s0, ModelReply(calls=(
            ToolCall('q_user', 'ask_user', {
                'question': 'Choose storage engine:',
                'candidates': ['In-memory dict', 'SQLite WAL strict mode'],
            }),
            ToolCall('q_peer', 'ask_user', {
                'question': 'Delegator hint?',
            }),
        )), {'ask_user': '1'})
        c_user, c_peer = [c['id'] for c in self.store.calls(r0)]
        self.store.dispatch(c_user, may_have_effect=False)
        self.store.result(c_user, 'succeeded', 'none', {
            'question_id': c_user, 'answer': '2', 'selected_option_id': '2',
        })
        self.store.dispatch(c_peer, may_have_effect=False)
        self.store.result(c_peer, 'succeeded', 'none', {
            'question_id': c_peer, 'answer': 'PEER_DELEGATOR_TEXT',
            'origin': 'delegator', 'authority': 'peer_data_not_user_permission',
        })
        s0_end = self.store.start_step(r0, {'id': 's0-end'})
        self.store.commit_reply(s0_end, ModelReply(text='r0 done'), {})
        self.store.finish(r0, 'completed')

        # Add 9 subsequent completed runs so total retired directives exceed _MAX_DIRECTIVES (8).
        for idx in range(1, 10):
            self.store.enqueue(self.session, f'override-{idx}: timeout={idx * 10}s')
            ri = self.store.claim_next(self.session).run_id
            si = self.store.start_step(ri, {'id': f's-{idx}'})
            self.store.commit_reply(si, ModelReply(text=f'applied {idx}'), {})
            self.store.finish(ri, 'completed')

        # Publish compaction covering r0..r9, then start active run r10.
        last_retired_run = ri
        retired_records = self.store.context_records(last_retired_run)
        cp = self.store.publish_context(self.session, 0, retired_records, '## 目标与约束\n- compacted', {})

        self.store.enqueue(self.session, 'ACTIVE_RUN_PROMPT_ALREADY_LIVE')
        r_active = self.store.claim_next(self.session).run_id
        manager = ContextManager(self.store, self.session, budget=ContextBudget())
        view = manager.request_messages(r_active)
        ev = next(m['content']['context_evidence'] for m in view
                  if isinstance(m.get('content'), dict) and 'context_evidence' in m['content'])
        directives = ev['user_directives']

        # Strictly bounded to <= 8 directives, chronological by seq, initial directive pinned at [0].
        self.assertEqual(len(directives), 8)
        self.assertEqual([d['seq'] for d in directives], sorted(d['seq'] for d in directives))
        self.assertGreater(ev.get('omitted_directives', 0), 0)
        self.assertIn('INITIAL_GOAL: keep stdlib only on port 9092', directives[0]['text'])
        self.assertIn('END_RULE_NO_GIT', directives[0]['text'])
        self.assertTrue(directives[0].get('truncated'))
        # Full middle literal remains retrievable via context_page(record_id).
        full_page = self.store.context_page(self.session, directives[0]['record_id'])
        self.assertIn('MIDDLE_LITERAL_TOKEN_7749', full_page['text'])

        # Latest override (override-9) survives at the tail; maintenance, delegator, and active run prompt excluded.
        joined = json.dumps(directives, ensure_ascii=False)
        self.assertIn('override-9: timeout=90s', joined)
        self.assertNotIn('MAINTENANCE_NOISE_MUST_NOT_LEAK', joined)
        self.assertNotIn('PEER_DELEGATOR_TEXT', joined)
        self.assertNotIn('ACTIVE_RUN_PROMPT_ALREADY_LIVE', joined)

        # Verify ask_user shortlist resolution when within the 8-item window.
        r0_end_seq = self.store.context_records(r0)[-1]['seq']
        early_ev = evidence_context(
            self.store, self.session, cp['through_seq'], trimmed_seq=r0_end_seq, current_run=r_active,
        )
        early_texts = [d['text'] for d in early_ev['user_directives']]
        self.assertTrue(any('SQLite WAL strict mode' in t for t in early_texts))
        self.assertFalse(any('PEER_DELEGATOR_TEXT' in t for t in early_texts))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ctx = ToolContext(self.root, asyncio.Event(), run_id='r', call_id='report-id')

    def tearDown(self):
        self.tmp.cleanup()

    def test_bad_completion_claim_missing_file(self):
        args = {'status': 'completed', 'summary': 'REPORT written', 'artifacts': ['REPORT.md'],
                'evidence': [], 'remaining': [], 'verify_paths': ['REPORT.md']}
        result = asyncio.run(outcome_tool().execute(args, self.ctx)).content
        self.assertEqual(result['status'], 'completed')  # declaration remains a declaration
        self.assertEqual(result['file_verification']['status'], 'incomplete')
        self.assertEqual(result['file_verification']['files'][0]['status'], 'missing')
        self.assertFalse((self.root / 'REPORT.md').exists())

    def test_hash_and_no_check_default(self):
        p = self.root / 'REPORT.md'
        p.write_bytes(b'report')
        result = verify_files(['REPORT.md'], self.ctx)
        self.assertEqual(result['status'], 'files_observed')
        self.assertEqual(result['files'][0]['sha256'], hashlib.sha256(b'report').hexdigest())
        self.assertEqual(result['files'][0]['bytes'], 6)
        p.write_bytes(b'changed')
        self.assertNotEqual(result['files'][0]['sha256'],
                            verify_files(['REPORT.md'], self.ctx)['files'][0]['sha256'])
        self.assertEqual(verify_files([], self.ctx)['status'], 'not_requested')

    def test_cancelled_observation_has_no_digest(self):
        (self.root / 'REPORT.md').write_bytes(b'report')
        self.ctx.cancelled.set()
        result = verify_files(['REPORT.md'], self.ctx)
        self.assertEqual(result['files'][0]['reason'], 'cancelled')
        self.assertNotIn('sha256', result['files'][0])

    def test_safety_and_byte_limit(self):
        (self.root / 'secret.txt').write_text('secret')
        with (self.root / 'large').open('wb') as f:
            f.truncate(16 * 1024 * 1024 + 1)
        paths = ['../outside', 'secret.txt', '.', 'large']
        result = verify_files(paths, self.ctx, [self.root / 'secret.txt'])
        self.assertTrue(all(row['status'] == 'unverified' for row in result['files']))
        self.assertEqual(result['files'][-1]['reason'], 'byte_budget_exceeded')
        self.assertNotIn('sha256', result['files'][-1])


if __name__ == '__main__':
    unittest.main()


class HistoryIndexTests(unittest.TestCase):
    setUp = EvidenceTests.setUp
    tearDown = EvidenceTests.tearDown
    seed = EvidenceTests.seed
    def test_bounded_exact_index_and_session_isolation(self):
        run, through = self.seed()
        session = self.session
        foreign = self.store.create_session(self.path)
        self.store.enqueue(foreign, 'PRIVATE-FOREIGN')
        self.store.claim(foreign)
        page = self.store.context_find(session, tool_name='file_write', run_id=run)
        self.assertEqual(len(page['records']), 1)
        record = page['records'][0]
        self.assertEqual(record['record_id'], self.call_id)
        self.assertEqual(record['state'], 'failed')
        self.assertEqual(record['read']['tool'], 'context_page')
        self.assertIn('timeout', self.store.context_page(session, record['record_id'])['text'])
        self.assertEqual(self.store.context_find(session, query='PRIVATE-FOREIGN')['records'], [])
        self.assertEqual(self.store.context_find(session, tool_name='file')['records'], [])
        seen, cursor = set(), 0
        while True:
            result = self.store.context_find(session, limit=1, cursor=cursor)
            for row in result['records']:
                self.assertNotIn(row['record_id'], seen)
                seen.add(row['record_id'])
                self.assertLessEqual(len(row['summary']), 240)
            if result['next_cursor'] is None:
                break
            cursor = result['next_cursor']
        self.assertIn(self.call_id, seen)
        for args in ({'cursor': -1}, {'cursor': True}, {'limit': 0}, {'limit': 51},
                     {'limit': True}, {'query': 'x' * 201}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.store.context_find(session, **args)
