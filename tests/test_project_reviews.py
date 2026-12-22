"""Acceptance is based on current files, never a worker's completion claim."""
import test_projects
from nova.tools.workspace import ReadError


class ReviewTests(test_projects.ProjectFixture):
    def submit(self, item=None, name='report.md', content='actual result'):
        item = item or self.item()
        attempt = self.claim(item)
        path = self.root / name
        path.write_text(content, encoding='utf-8')
        artifact = self.store.register_work_artifact(attempt['id'], attempt['item_version'], 1, name,
                                                     source='worker', reason='deliver actual file')
        current = self.store.settle_work_attempt(attempt['id'], attempt['item_version'], 1, outcome='awaiting_review',
                                                  source='host', reason='execution ended')
        return attempt, artifact, current

    def review(self, attempt, current, artifact=None, decision='accept'):
        return self.store.review_work_attempt(attempt['id'], current['version'],
            self.store.project(self.project['id'])['version'], decision=decision,
            criteria=[{'criterion': c, 'passed': decision == 'accept',
                       'evidence': [artifact['id']] if artifact else [], 'reason': 'inspected actual content'}
                      for c in current['criteria']], reviewer='main agent', reason='specific review feedback')

    def test_false_complete_partial_missing_and_private_files(self):
        item = self.item()
        a = self.claim(item)
        for path in ['missing.md', '.env', '../outside.md']:
            with self.assertRaises((ReadError, ValueError, OSError)):
                self.store.register_work_artifact(a['id'], a['item_version'], 1, path, source='worker', reason='claim')
        current = self.store.settle_work_attempt(a['id'], a['item_version'], 1, outcome='awaiting_review',
                                                  source='host', reason='claimed done')
        self.assertEqual(current['state'], 'awaiting_review')
        with self.assertRaisesRegex(ValueError, 'evidence'):
            self.review(a, current)
        with self.assertRaisesRegex(ValueError, 'every criterion'):
            self.store.review_work_attempt(a['id'], current['version'], 1, decision='accept', criteria=[],
                                            reviewer='main', reason='partial')
        self.assertEqual(self.review(a, current, decision='rework')['state'], 'ready')

    def test_rework_new_attempt_history_and_changed_file(self):
        a, artifact, current = self.submit(content='incomplete result')
        revised = self.review(a, current, artifact, decision='rework')
        b = self.claim(revised)
        self.assertNotEqual(a['id'], b['id'])
        with self.assertRaises(ValueError):
            self.review(a, revised, artifact)
        (self.root / 'report.md').write_text('corrected result', encoding='utf-8')
        evidence = self.store.register_work_artifact(b['id'], b['item_version'], 1, 'report.md',
                                                      source='worker', reason='corrected missing details')
        current = self.store.settle_work_attempt(b['id'], b['item_version'], 1,
                          outcome='awaiting_review', source='host', reason='corrected execution ended')
        self.review(b, current, evidence)
        self.assertTrue(self.store.work_item_accepted(current['id']))
        dependent = self.item(dependencies=[current['id']])
        self.assertIn(dependent['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])
        (self.root / 'report.md').write_text('changed after review', encoding='utf-8')
        self.assertFalse(self.store.work_item_accepted(current['id']))
        self.assertEqual(self.claim(dependent)['state'], 'active')
        self.store.refresh_project_evidence(self.project['id'])
        self.assertEqual(self.store.work_item(current['id'])['state'], 'done')
        self.assertEqual(len(self.store.work_reviews(current['id'])), 2)
        self.assertEqual(self.store.work_artifacts(a['id'])[0]['content'], 'incomplete result')

    def test_stale_evidence_scope_and_cancel_late(self):
        a, artifact, current = self.submit()
        (self.root / 'report.md').unlink()
        with self.assertRaisesRegex(ValueError, 'current file evidence'):
            self.review(a, current, artifact)
        self.project = self.store.revise_project(self.project['id'], 1, source='user', reason='new scope', goal='new goal')
        with self.assertRaises(ValueError):
            self.review(a, current, artifact)
        item = self.store.work_item(current['id'])
        b = self.claim(item)
        self.store.revise_work_item(item['id'], b['item_version'], 2, source='user', reason='cancel', state='cancelled')
        with self.assertRaises(ValueError):
            self.store.register_work_artifact(b['id'], item['version'], 2, 'report.md', source='worker', reason='late')

