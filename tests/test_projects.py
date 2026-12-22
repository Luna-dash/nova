"""Project ledger invariants through the public Store facade."""
from pathlib import Path
import tempfile
import threading
import unittest

from nova.store.sqlite import Store


class ProjectFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'state.db'
        self.store = Store(self.path)
        self.session = self.store.create_session(self.root)
        self.project = self.store.create_project(self.root, 'Ship parser', ['Parses Unicode'],
                                                 source='user', reason='Requested')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def item(self, **kwargs):
        return self.store.add_work_item(self.project['id'], self.project['version'],
                                          'Parse', ['Unicode'], source='main', reason='Plan', **kwargs)

    def claim(self, item, store=None, session=None):
        return (store or self.store).claim_work_item(
            item['id'], item['version'], self.project['version'], owner='main',
            session_id=session or self.session, source='user', reason='Explicit continue')


class ProjectTests(ProjectFixture):
    def test_reopen_binding_history_and_stale_updates(self):
        item = self.item()
        self.store.bind_project(self.session, self.project['id'])
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.session_project(self.session), self.project)
        attempt = self.claim(item)
        self.assertEqual(attempt['session_id'], self.session)
        self.assertEqual(len(self.store.project_history(self.project['id'])), 3)
        with self.assertRaisesRegex(ValueError, 'Stale'):
            self.claim(item)
        self.assertEqual(len(self.store.work_attempts(item['id'])), 1)

    def test_two_connections_have_one_owner(self):
        item = self.item()
        session2 = self.store.create_session(self.root)
        barrier = threading.Barrier(2)
        results = []

        def claim(session):
            with Store(self.path) as store:
                barrier.wait(5)
                try:
                    self.claim(item, store, session)
                    results.append('claimed')
                except ValueError:
                    results.append('refused')

        threads = [threading.Thread(target=claim, args=(s,)) for s in (self.session, session2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertCountEqual(results, ['claimed', 'refused'])

    def test_dependencies_cycle_and_unaccepted_work(self):
        first = self.item()
        second = self.item(dependencies=[first['id']])
        with self.assertRaisesRegex(ValueError, 'cycle'):
            self.store.revise_work_item(first['id'], 1, 1, dependencies=[second['id']],
                                        source='user', reason='Cycle')
        with self.assertRaisesRegex(ValueError, 'Dependencies'):
            self.claim(second)
        attempt = self.claim(first)
        result = self.store.settle_work_attempt(attempt['id'], 2, 1, outcome='awaiting_review',
                                                source='main', reason='Execution ended')
        self.assertEqual(result['state'], 'awaiting_review')
        with self.assertRaises(ValueError):
            self.claim(second)
        done = self.store.revise_work_item(first['id'], result['version'], 1, state='done',
                                           source='main', reason='Claim completion')
        self.assertEqual(done['state'], 'done')
        self.assertIn(second['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])

    def test_scope_change_and_cancel_reject_late_completion(self):
        item = self.item()
        attempt = self.claim(item)
        self.project = self.store.revise_project(self.project['id'], 1, goal='New direction',
                                                source='user', reason='Scope changed')
        current = self.store.work_item(item['id'])
        self.assertEqual(current['state'], 'planned')
        self.assertEqual(self.store.work_attempt(attempt['id'])['state'], 'superseded')
        with self.assertRaises(ValueError):
            self.store.settle_work_attempt(attempt['id'], 2, 1, outcome='awaiting_review',
                                           source='main', reason='Late')
        self.project = self.store.revise_project(self.project['id'], 2, control='cancelled',
                                                source='user', reason='Stop')
        with self.assertRaises(ValueError):
            self.claim(self.store.work_item(item['id']))

    def test_workspace_owner_and_audit_required(self):
        other = self.root / 'other'
        other.mkdir()
        session = self.store.create_session(other)
        item = self.item()
        with self.assertRaisesRegex(ValueError, 'workspace'):
            self.claim(item, session=session)
        with self.assertRaisesRegex(ValueError, 'source'):
            self.store.revise_work_item(item['id'], 1, 1, source='', reason='')
        self.assertEqual(self.store.work_item(item['id'])['version'], 1)
