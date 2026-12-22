"""Regression coverage for current-state review findings."""
import tempfile
import unittest
from pathlib import Path

from nova.core.types import ModelReply, ToolCall
from nova.store.sqlite import Store


class ReviewBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / 'state.db'
        self.store = Store(self.path)
        self.session = self.store.create_session(self.root)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def dispatched(self):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'write'),)), {'write': '1'})
        call = self.store.calls(run)[0]['id']
        self.store.dispatch(call)
        return run, call

    def test_unknown_result_survives_crash_before_finish(self):
        run, call = self.dispatched()
        self.store.result(call, 'failed', 'unknown', {'reason': 'uncertain'})
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.recover(), [run])
        self.assertEqual(self.store.run(run)['status'], 'needs_review')
        self.assertEqual(self.store.unresolved_reviews(self.session), [run])
        self.store.enqueue(self.session, 'next')
        self.assertIsNotNone(self.store.claim(self.session))
        before = self.store.calls(run)
        self.store.resolve_review(self.session, run, 'Checked external state')
        self.assertEqual(self.store.calls(run), before)
        self.assertEqual(self.store.unresolved_reviews(self.session), [])

    def test_unknown_effect_remains_visible_without_blocking_new_tasks(self):
        run, call = self.dispatched()
        self.store.result(call, 'failed', 'unknown', {})
        self.store.finish(run, 'failed')
        self.store.enqueue(self.session, 'next')
        self.assertEqual(self.store.unresolved_reviews(self.session), [run])
        self.assertIsNotNone(self.store.claim(self.session))

    def test_review_cannot_be_resolved_while_run_is_active(self):
        run, call = self.dispatched()
        self.store.result(call, 'failed', 'unknown', {})
        with self.assertRaises(ValueError):
            self.store.resolve_review(self.session, run, 'Too early')
        self.assertEqual(self.store.unresolved_reviews(self.session), [run])

    def test_answers_are_audited_but_not_replayed_as_user_messages(self):
        from nova.model.oai_chat import messages_for_chat
        self.store.enqueue(self.session, 'ask')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(
            ToolCall('q', 'ask_user', {'question': 'which?'}),
            ToolCall('other', 'echo', {}))), {'ask_user': '1', 'echo': '1'})
        call, other = self.store.calls(run)
        self.store.dispatch(call['id'], may_have_effect=False)
        self.store.accept(self.session, run, 'answer', {'question_id': call['id'], 'text': 'yes'})
        self.store.apply_inputs(run, 'answer')
        self.store.result(call['id'], 'succeeded', 'none', {'answer': 'yes'})
        self.store.result(other['id'], 'not_started', 'none', {'reason': 'superseded'})
        self.store.accept(self.session, run, 'steer', {'text': 'now continue'})
        self.store.apply_inputs(run, 'steer')
        self.assertIn('yes', [m['content'] for m in self.store.messages(run)])
        projected = messages_for_chat(self.store.context(run))
        self.assertEqual([m['role'] for m in projected], ['user', 'assistant', 'tool', 'tool', 'user'])
        self.assertEqual(projected[-1]['content'], 'now continue')
        self.store.finish(run, 'completed')
        self.store.enqueue(self.session, 'next')
        next_run = self.store.claim(self.session)
        self.assertEqual([m['role'] for m in messages_for_chat(self.store.context(next_run))],
                         ['user', 'assistant', 'tool', 'tool', 'user', 'user'])

    def test_reviews_warn_overlapping_workspaces_but_not_siblings(self):
        run, call = self.dispatched()
        self.store.result(call, 'failed', 'unknown', {})
        self.store.finish(run, 'needs_review')
        child = self.root / 'child'
        sibling = self.root.parent / (self.root.name + '-sibling')
        child.mkdir()
        sibling.mkdir()
        self.addCleanup(sibling.rmdir)
        same = self.store.create_session(self.root / '.')
        nested = self.store.create_session(child)
        parent = self.store.create_session(self.root.parent)
        unrelated = self.store.create_session(sibling)
        for session in (same, nested, parent):
            self.store.enqueue(session, 'continue')
            self.assertEqual(self.store.unresolved_reviews(session), [run])
            claimed = self.store.claim(session)
            self.assertIsNotNone(claimed)
            self.store.finish(claimed, 'completed')
        self.store.enqueue(unrelated, 'independent')
        independent = self.store.claim(unrelated)
        self.assertIsNotNone(independent)
        self.store.finish(independent, 'completed')
        with self.assertRaises(ValueError):
            self.store.resolve_review(same, run, 'Wrong session')
        self.store.resolve_review(self.session, run, 'Inspected original effect')
        self.assertEqual(self.store.unresolved_reviews(nested), [])
        self.assertEqual(self.store.unresolved_reviews(same), [])

    def test_cancelled_history_keeps_applied_steer_without_answer_duplicates(self):
        self.store.enqueue(self.session, 'Original goal')
        run = self.store.claim(self.session)
        self.store.accept(self.session, run, 'answer', {'question_id': 'fixture', 'text': 'Answer only'})
        self.store.apply_inputs(run, 'answer')
        self.store.accept(self.session, run, 'steer', {'text': 'Use corrected target'})
        self.store.apply_inputs(run, 'steer')
        self.store.accept(self.session, run, 'steer', {'text': 'Unapplied correction'})
        self.store.finish(run, 'cancelled')
        receipt = self.store.enqueue(self.session, 'Unclaimed task')
        following = self.store.enqueue(self.session, 'Different task')
        current = self.store.claim_next(self.session, following.input_id).run_id
        rows = self.store.context_records(current)
        self.assertEqual([r['message']['content'] for r in rows if r['message']['role'] == 'user' and isinstance(r['message']['content'], str)],
                         ['Original goal', 'Answer only', 'Use corrected target', 'Different task'])
        self.assertEqual(rows[-2]['message']['content']['execution_facts']['status'], 'cancelled')
        self.assertIn('Answer only', [m['content'] for m in self.store.messages(run)])
        self.assertEqual(next(i for i in self.store.inputs(self.session)
                              if i['id'] == receipt.input_id)['state'], 'queued')

    def test_failed_turn_replays_effect_facts_not_raw_dialogue(self):
        from nova.model.oai_chat import messages_for_chat
        run, call = self.dispatched()
        self.store.result(call, 'succeeded', 'confirmed', {'written': 'file.txt'})
        self.store.finish(run, 'failed', 'later_model_failure')
        self.store.enqueue(self.session, 'continue')
        following = self.store.claim(self.session)
        context = self.store.context(following)
        self.assertEqual(len(context), 3)
        self.assertEqual([context[0]['content'], context[2]['content']], ['work', 'continue'])
        facts = context[1]['content']['execution_facts']
        self.assertEqual(facts['run_id'], run)
        self.assertEqual(facts['status'], 'failed')
        self.assertEqual(facts['calls'][0]['effect'], 'confirmed')
        self.assertEqual(facts['calls'][0]['name'], 'write')
        self.assertEqual(facts['calls'][0]['result'], {'written': 'file.txt'})
        self.assertNotIn('tool_calls', context[1]['content'])
        self.assertEqual([m['role'] for m in messages_for_chat(context)], ['user', 'user', 'user'])
        self.store.finish(following, 'completed')
        self.store.enqueue(self.session, 'third')
        third = self.store.claim(self.session)
        self.assertEqual(self.store.context(third)[1], context[1])

    def test_resolved_unknown_effect_keeps_review_note_in_fact_summary(self):
        run, call = self.dispatched()
        self.store.result(call, 'failed', 'unknown', {'reason': 'timeout'})
        self.store.finish(run, 'needs_review')
        self.store.resolve_review(self.session, run, 'Checked: partial write remains')
        self.store.enqueue(self.session, 'continue')
        next_run = self.store.claim(self.session)
        facts = self.store.context(next_run)[1]['content']['execution_facts']
        self.assertEqual(facts['calls'][0]['effect'], 'unknown')
        self.assertEqual(facts['review_note'], 'Checked: partial write remains')

    def test_unknown_result_blocks_dispatch_of_remaining_batch(self):
        self.store.enqueue(self.session, 'batch')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'write'), ToolCall('b', 'write'))),
                                {'write': '1'})
        first, second = self.store.calls(run)
        self.store.dispatch(first['id'])
        self.store.result(first['id'], 'failed', 'unknown', {})
        with self.assertRaises(ValueError):
            self.store.dispatch(second['id'])
        self.assertEqual(self.store.calls(run)[1]['state'], 'planned')

    def test_execution_facts_prioritize_effects_and_count_omissions(self):
        self.store.enqueue(self.session, 'mixed batch')
        run = self.store.claim(self.session)
        for step_index, size in enumerate((32, 32, 2)):
            step = self.store.start_step(run, {})
            self.store.commit_reply(step, ModelReply(calls=tuple(
                ToolCall(f'{step_index}-{i}', 'write') for i in range(size))), {'write': '1'})
            for call in self.store.calls(run):
                if call['state'] != 'planned':
                    continue
                self.store.dispatch(call['id'])
                effect = ('unknown' if call['provider_call_id'] == '2-1' else
                          'confirmed' if call['provider_call_id'] == '2-0' else 'none')
                self.store.result(call['id'], 'failed' if effect == 'unknown' else 'succeeded',
                                  effect, {'effect': effect})
        self.store.finish(run, 'needs_review', 'uncertain')
        self.store.resolve_review(self.session, run, 'Checked externally; do not replay')
        self.store.enqueue(self.session, 'continue')
        following = self.store.claim(self.session)
        facts = self.store.context(following)[1]['content']['execution_facts']
        self.assertEqual([c['effect'] for c in facts['calls'][:2]], ['unknown', 'confirmed'])
        self.assertEqual(facts['effect_counts'], {'none': 64, 'confirmed': 1, 'unknown': 1})
        self.assertEqual(facts['omitted_effect_counts'], {'none': 2, 'confirmed': 0, 'unknown': 0})
        self.assertEqual(facts['omitted_call_count'], 2)
        self.assertIn('audit', facts['guidance'])

    def test_execution_facts_are_bounded_and_explicitly_truncated(self):
        self.store.enqueue(self.session, 'large batch')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=tuple(
            ToolCall(str(i), 'write', {'data': 'x' * 3000}) for i in range(65))), {'write': '1'})
        for call in self.store.calls(run):
            self.store.dispatch(call['id'])
            self.store.result(call['id'], 'succeeded', 'confirmed', {'data': 'y' * 3000})
        self.store.finish(run, 'failed', 'model_failure')
        self.store.enqueue(self.session, 'continue')
        following = self.store.claim(self.session)
        facts = self.store.context(following)[1]['content']['execution_facts']
        self.assertEqual(len(facts['calls']), 64)
        self.assertEqual(facts['omitted_call_count'], 1)
        for call in facts['calls']:
            for field in ('args', 'result'):
                self.assertTrue(call[field]['truncated'])
                self.assertEqual(len(call[field]['preview']), 2000)
