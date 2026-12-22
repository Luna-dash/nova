import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from nova.app import main
from nova.chat import Conversation
from nova.core.controller import Controller
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class SessionSummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'state'
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)

    def test_empty_bounded_and_validated(self):
        self.assertEqual(self.store.session_summaries(), [])
        for value in (0, 101, -1, True, 2.5):
            with self.assertRaises(ValueError):
                self.store.session_summaries(limit=value)
        for i in range(3):
            workspace = self.root / str(i)
            workspace.mkdir()
            self.store.create_session(workspace)
        self.assertEqual(len(self.store.session_summaries(limit=2)), 2)

    def test_activity_order_preview_and_workspace_filter(self):
        first = self.store.create_session(self.root)
        (self.root / 'other').mkdir()
        second = self.store.create_session(self.root / 'other')
        self.store.enqueue(second, 'second')
        self.store.enqueue(first, 'hello\n\x1b world ' + 'x' * 200)
        # Distinct fixed times avoid relying on filesystem/clock precision.
        self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?',
                              ('2026-01-02T00:00:00+00:00', first))
        self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?',
                              ('2026-01-01T00:00:00+00:00', second))
        summaries = self.store.session_summaries()
        self.assertEqual([s['id'] for s in summaries], [first, second])
        preview = summaries[0]['task_preview']
        self.assertTrue(preview.startswith('hello'))
        self.assertNotIn('\x1b', preview)
        self.assertNotIn('\n', preview)
        self.assertLessEqual(len(preview), 161)
        self.assertTrue(preview.endswith('…'))
        self.assertEqual([s['id'] for s in self.store.session_summaries(workspace=self.root)], [first])
        self.assertEqual(self.store.session_summaries(workspace=self.root / 'missing'), [])

    def test_queued_last_run_reviews_and_read_only(self):
        session = self.store.create_session(self.root)
        a = self.store.enqueue(session, 'first')
        cancelled = self.store.enqueue(session, 'cancelled')
        self.store.cancel_input(session, cancelled.input_id)
        claim = self.store.claim_next(session, a.input_id)
        self.store.enqueue(session, 'queued next')
        before = self.store.db.total_changes
        summary = self.store.session_summaries(session=session)[0]
        self.assertEqual(self.store.db.total_changes, before)
        self.assertEqual(summary['queued_count'], 1)
        self.assertEqual(summary['last_run'], claim.run_id)
        self.assertEqual(summary['last_run_status'], 'running')
        self.assertEqual(self.store.run(claim.run_id)['status'], 'running')
        self.store.finish(claim.run_id, 'needs_review', 'uncertain')
        summary = self.store.session_summaries(session=session)[0]
        self.assertEqual(summary['unresolved_reviews'], [claim.run_id])
        self.store.resolve_review(session, claim.run_id, 'checked')
        self.assertEqual(self.store.session_summaries(session=session)[0]['unresolved_reviews'], [])
        with self.assertRaises(ValueError):
            self.store.session_summaries(session='missing')

    def test_cli_is_read_only_and_keeps_inspect(self):
        session = self.store.create_session(self.root)
        self.store.enqueue(session, 'work')
        claim = self.store.claim_next(session)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = main(['--home', str(self.home), 'sessions', '--limit', '1'])
        self.assertEqual(rc, 0)
        body = json.loads(out.getvalue())
        self.assertTrue(body['read_only'])
        self.assertEqual(body['sessions'][0]['last_run_status'], 'running')
        self.assertEqual(self.store.run(claim.run_id)['status'], 'running')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = main(['--home', str(self.home), 'inspect'])
        self.assertEqual(rc, 0)
        self.assertIn('runs', json.loads(out.getvalue())['sessions'][0])

    def test_chat_status_separates_live_and_durable(self):
        session = self.store.create_session(self.root)
        self.store.enqueue(session, 'queued')
        output = []
        c = Controller(self.store, session, FakeModel([]), Registry([]))
        conversation = Conversation(self.store, c, output.append)
        before = self.store.db.total_changes
        conversation.status()
        self.assertEqual(self.store.db.total_changes, before)
        live = next(line for line in output if line.startswith('[status]'))
        self.assertIn('paused=False', live)
        durable = json.loads(next(line for line in output if line.startswith('[session]'))[10:])
        self.assertEqual(durable['id'], session)
        self.assertEqual(durable['queued_count'], 1)
        self.assertIsNone(durable['last_run_status'])


if __name__ == '__main__':
    unittest.main()
