"""Task checkpoints need a review-source watermark, not decoded message history."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.core.task_memory import ID, REVISION, TaskMemoryPolicy
from nova.store.sqlite import Store


class ReviewSourceSeqTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(self.tmp.name)
        self.store.enqueue(self.session, 'source')
        self.run = self.store.claim(self.session)

    def assert_matches_review(self, run):
        expected = max((row['seq'] for row in self.store.review_records(run)), default=0)
        self.assertEqual(self.store.review_source_seq(run), expected)
        return expected

    def test_watermark_matches_review_eligibility_and_run_scope(self):
        self.assertEqual(self.store.review_source_seq('no-messages'), 0)
        self.store.db.execute('DELETE FROM messages WHERE run_id=?', (self.run,))
        self.assertEqual(self.assert_matches_review(self.run), 0)
        # System-only / interrupted-only history also has no eligible source.
        with self.store.transaction():
            self.store._message(self.session, self.run, 'system', 'excluded')
            self.store._message(self.session, self.run, 'assistant', 'partial', interrupted=True)
        self.assertEqual(self.assert_matches_review(self.run), 0)
        for role in ('user', 'assistant', 'tool'):
            with self.subTest(role=role):
                with self.store.transaction():
                    self.store._event(self.session, self.run, 'gap', {})
                    self.store._message(self.session, self.run, role, {'text': role})
                expected = self.assert_matches_review(self.run)
                with self.store.transaction():
                    self.store._message(self.session, self.run, 'system', 'excluded')
                    self.store._message(self.session, self.run, role, 'partial', interrupted=True)
                self.assertEqual(self.assert_matches_review(self.run), expected)
        # Simulate persisted note progress, as in test_source_material.
        # A context trim must not erase the maintenance source watermark.
        import json
        refs = json.dumps(dict(format='context-v2', through_seq=expected, trimmed_seq=expected))
        self.store.db.execute('INSERT INTO working_memory VALUES(?,1,?,?,?)',
                              (self.session, 'test note', refs, expected))
        self.assertEqual(self.store.context_checkpoint(self.session)['trimmed_seq'], expected)
        self.assertEqual(self.assert_matches_review(self.run), expected)
        self.store.finish(self.run, 'completed')
        self.store.enqueue(self.session, 'newer input')
        other = self.store.claim(self.session)
        self.assertGreater(self.assert_matches_review(other), expected)
        self.assertEqual(self.assert_matches_review(self.run), expected)
        self.store.close()
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.assertEqual(self.assert_matches_review(self.run), expected)

    async def test_checkpoint_does_not_materialize_history(self):
        expected = self.assert_matches_review(self.run)
        queries = []
        self.store.db.set_trace_callback(queries.append)
        try:
            with patch.object(self.store, 'review_records', side_effect=AssertionError('history loaded')), \
                    patch('nova.store.context.message_record', side_effect=AssertionError('payload decoded')):
                result = await TaskMemoryPolicy(self.store).execute({
                    'goal': 'source', 'acceptance': 'verified', 'stage': 'working',
                    'verified': 'none', 'remaining': 'inspect', 'next': 'inspect',
                }, SimpleNamespace(run_id=self.run))
        finally:
            self.store.db.set_trace_callback(None)
        self.assertEqual(result.effect, 'confirmed')
        state = self.store.hook_state(self.run, ID, REVISION)
        self.assertEqual(state['source_through_seq'], expected)
        message_reads = [query for query in queries if 'FROM messages' in query]
        self.assertEqual(len(message_reads), 1)
        self.assertIn('MAX(seq)', message_reads[0])
