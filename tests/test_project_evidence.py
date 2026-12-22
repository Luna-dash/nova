"""Evidence inspection stays outside ledger transactions and the event loop."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_projects
from nova.directories import state_database
from nova.project.evidence import ProjectEvidence
from nova.project.tools import ProjectTools
from nova.store.sqlite import Store


class EvidenceTests(test_projects.ProjectFixture):
    def test_capture_has_no_external_io_and_collect_needs_no_store(self):
        with patch('nova.project.evidence.snapshot', side_effect=AssertionError('Git in capture')):
            evidence = ProjectEvidence.capture(self.store, self.project['id'])
        with ThreadPoolExecutor(max_workers=1) as pool:
            # SQLite's owning-thread check would reject any accidental Store access.
            self.assertIs(pool.submit(evidence.collect).result(timeout=10), evidence)
        evidence.check(self.store, self.project['id'])

    def test_changed_ledger_rejects_snapshot_without_claim_side_effects(self):
        item = self.item()
        evidence = ProjectEvidence.capture(self.store, self.project['id']).collect()
        self.store.revise_work_item(item['id'], 1, 1, goal='Updated task',
                                    source='user', reason='Changed during inspection')
        with self.assertRaisesRegex(ValueError, 'changed while inspecting'):
            self.store.claim_work_item(item['id'], 2, 1, owner='main',
                session_id=self.session, source='test', reason='claim', evidence=evidence)
        self.assertEqual(self.store.work_attempts(item['id']), [])
        self.assertEqual(self.store.work_item(item['id'])['version'], 2)

    def test_register_review_and_refresh_inspect_outside_transaction(self):
        from nova.project.files import read_evidence
        from nova.project.git import snapshot
        calls = []

        def checked(function):
            def inspect(*args, **kwargs):
                self.assertFalse(self.store.db.in_transaction)
                calls.append(function.__name__)
                return function(*args, **kwargs)
            return inspect

        item = self.item()
        attempt = self.claim(item)
        (self.root / 'report.md').write_text('real evidence', encoding='utf8')
        with patch('nova.project.files.read_evidence', checked(read_evidence)), \
                patch('nova.project.evidence.snapshot', checked(snapshot)):
            artifact = self.store.register_work_artifact(attempt['id'], 2, 1, 'report.md',
                                                        source='test', reason='register')
            current = self.store.settle_work_attempt(attempt['id'], 2, 1,
                outcome='awaiting_review', source='test', reason='submit')
            self.store.review_work_attempt(attempt['id'], current['version'], 1,
                decision='accept', criteria=[{'criterion': 'Unicode', 'passed': True,
                    'evidence': [artifact['id']], 'reason': 'inspected'}],
                reviewer='main', reason='accept')
            (self.root / 'report.md').write_text('changed evidence', encoding='utf8')
            changed = self.store.refresh_project_evidence(self.project['id'])
            self.assertEqual([value['id'] for value in changed], [item['id']])
        self.assertIn('read_evidence', calls)
        self.assertIn('snapshot', calls)
        self.assertEqual(self.store.work_item(item['id'])['state'], 'done')

    def test_shared_database_helper_does_not_create_or_migrate(self):
        legacy = self.root / 'desktop.db'
        legacy.write_bytes(b'legacy placeholder')
        self.assertEqual(state_database(self.root), self.root / 'state.db')
        self.assertEqual(legacy.read_bytes(), b'legacy placeholder')


class AsyncEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(self.root)
        self.project = self.store.create_project(self.root, 'Goal', ['Done'],
                                                 source='user', reason='test')
        self.item = self.store.add_work_item(self.project['id'], 1, 'Task', ['Done'],
                                             source='user', reason='test')
        self.store.bind_project(self.session, self.project['id'])
        self.tools = ProjectTools(self.store, session=self.session)
        self.tools.parent = SimpleNamespace(active=None)

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_claim_does_not_collect_filesystem_evidence(self):
        args = {'item': self.item['id'], 'version': 1, 'project_version': 1,
                'owner': 'main', 'reason': 'test'}
        with patch.object(ProjectEvidence, 'collect', side_effect=AssertionError('No implicit review')):
            result = await self.tools.claim(args, SimpleNamespace(run_id=None))
        self.assertIn('attempt', result)
        self.assertFalse(self.store.db.in_transaction)

    async def test_rework_rolls_back_revision_when_claim_fails(self):
        before = self.store.work_item(self.item['id'])
        args = {'item': self.item['id'], 'version': 1, 'project_version': 1,
                'owner': 'main', 'reason': 'test', 'next_step': 'Try again'}
        with patch.object(self.store, 'claim_work_item', side_effect=ValueError('claim refused')):
            result = await self.tools.rework(args, None)
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'none')
        self.assertEqual(self.store.work_item(self.item['id']), before)
        self.assertEqual(self.store.work_attempts(self.item['id']), [])
