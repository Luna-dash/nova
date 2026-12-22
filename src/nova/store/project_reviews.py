"""Immutable file evidence and version-bound, criterion-by-criterion reviews."""
import json

from nova.store.records import encode, now, uid
from pathlib import Path
from nova.project.evidence import ProjectEvidence, inspect_project


REVIEW_SCHEMA = (
    '''CREATE TABLE work_artifacts (
      id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES work_attempts(id),
      path TEXT NOT NULL, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
      content TEXT NOT NULL, run_id TEXT REFERENCES runs(id), call_id TEXT NOT NULL,
      created_at TEXT NOT NULL)''',
    '''CREATE TABLE work_reviews (
      id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES work_attempts(id),
      item_version INTEGER NOT NULL, project_version INTEGER NOT NULL,
      decision TEXT NOT NULL, criteria_json TEXT NOT NULL, reviewer TEXT NOT NULL,
      reason TEXT NOT NULL, created_at TEXT NOT NULL)''',
)




class ProjectReviewMixin:
    def bind_work_delegation(self, attempt, delegation):
        """Bind host-created execution without granting any additional capability."""
        with self.transaction():
            a = self.work_attempt(attempt)
            item = self._item_version(a['item_id'], a['item_version'])
            self._project_version(item['project_id'], a['project_version'], active=True)
            link = self.delegation(delegation)
            parent = self.run(link['origin_run_id'])
            if (a['state'] != 'active' or a['session_id'] != parent['session_id'] or
                    (a['run_id'] and a['run_id'] != parent['id']) or
                    a['delegation_id'] not in (None, delegation)):
                raise ValueError('Delegation differs from current assignment')
            if self.db.execute('SELECT 1 FROM work_attempts WHERE delegation_id=? AND id<>?',
                               (delegation, attempt)).fetchone():
                raise ValueError('Delegation already belongs to another attempt')
            self.db.execute('UPDATE work_attempts SET delegation_id=?,run_id=? WHERE id=?',
                            (delegation, parent['id'], attempt))
            self._project_change(item['project_id'], item['id'], 'host', 'Bound delegation ' + delegation)
        return self.work_attempt(attempt)

    def settle_work_delegation(self, delegation, status):
        """Late or cancelled reports remain history; execution never implies acceptance."""
        row = self.db.execute('SELECT id FROM work_attempts WHERE delegation_id=?', (delegation,)).fetchone()
        if row is None:
            return
        a = self.work_attempt(row[0])
        item = self.work_item(a['item_id'])
        project = self.project(item['project_id'])
        if (a['state'] != 'active' or item['version'] != a['item_version'] or
                project['version'] != a['project_version'] or project['control'] != 'active'):
            return
        if status == 'completed':
            # Execution is finished; only the parent decides task completion or review.
            return
        return self.settle_work_attempt(a['id'], item['version'], project['version'],
            outcome='blocked',
            source='host', reason='Worker execution ' + status + '; not an independent review')

    def work_artifacts(self, attempt):
        return [dict(r) for r in self.db.execute(
            'SELECT * FROM work_artifacts WHERE attempt_id=? ORDER BY rowid', (attempt,))]

    def work_reviews(self, item):
        result = []
        for row in self.db.execute('SELECT r.* FROM work_reviews r JOIN work_attempts a '
                                   'ON a.id=r.attempt_id WHERE a.item_id=? ORDER BY r.rowid', (item,)):
            value = dict(row)
            value['criteria'] = json.loads(value.pop('criteria_json'))
            result.append(value)
        return result

    def artifact_context(self, attempt, version, project_version, *, context=None):
        a = self.work_attempt(attempt)
        item = self._item_version(a['item_id'], version)
        project = self._project_version(item['project_id'], project_version, active=True)
        if a['state'] not in ('active', 'awaiting_review') or a['project_version'] != project_version:
            raise ValueError('Attempt is no longer current')
        expected = a['item_version'] + (a['state'] == 'awaiting_review')
        if version != expected:
            raise ValueError('Attempt evidence is stale')
        if context:
            same_session = (not a['run_id'] or context.run_id == a['run_id'] or
                            (context.run_id and a['session_id'] and
                             self.run(context.run_id)['session_id'] == a['session_id']))
            resumed_project = False
            if context.run_id and self.work_attempt_execution_settled(a):
                current_session = self.run(context.run_id)['session_id']
                bound = self.session_project(current_session)
                resumed_project = bool(bound and bound['id'] == project['id'])
            if (Path(context.workspace).resolve() != Path(project['workspace']) or
                    not (same_session or resumed_project)):
                raise ValueError('Evidence context differs from assignment')
        authority = a['authority']
        protected = tuple(authority.get('protected_paths', ()))
        if context:
            protected += tuple(context.protected_paths)
        return project, protected

    def register_work_artifact(self, attempt, version, project_version, path, *,
                               source, reason, context=None, evidence=None):
        project, protected = self.artifact_context(attempt, version, project_version, context=context)
        if evidence is None:
            evidence = ProjectEvidence.capture(self, project['id'],
                registration=(project['workspace'], path, tuple(protected))).collect()
        with self.transaction():
            self.artifact_context(attempt, version, project_version, context=context)
            evidence.check(self, project['id'])
            if evidence.registration != (project['workspace'], path, tuple(protected)):
                raise ValueError('Evidence registration context changed')
            a = self.work_attempt(attempt)
            item = self.work_item(a['item_id'])
            actual, content, sha, size = evidence.registered
            ident = uid()
            self.db.execute('INSERT INTO work_artifacts VALUES (?,?,?,?,?,?,?,?,?)',
                            (ident, attempt, actual, sha, size, content,
                             context.run_id if context and context.run_id else a['run_id'],
                             context.call_id if context else '', now()))
            self._project_change(item['project_id'], item['id'], source, reason)
        return dict(self.db.execute('SELECT * FROM work_artifacts WHERE id=?', (ident,)).fetchone())

    def prepare_work_review(self, item, project, *, evidence):
        evidence.check(self, project)
        item, attempt = self.claimed_work_item(item, project)
        if item['state'] != 'awaiting_review' or attempt['state'] != 'awaiting_review':
            raise ValueError('Item is not awaiting review; inspect project_status')
        project = self.project(item['project_id'])
        artifacts = [{**{k: a[k] for k in ('id', 'path', 'sha256', 'bytes')},
                      'current': self._artifact_current(a, evidence)}
                     for a in self.work_artifacts(attempt['id'])]
        validation_current = evidence.validation_current(self, project['version'])
        dependencies_current = self._dependencies_done(item, evidence=evidence)
        blockers = []
        if not any(a['current'] for a in artifacts):
            blockers.append('Register current file evidence with project_artifact')
        if not validation_current:
            blockers.append('Run validation on the clean integrated Git revision, then register its call_id with project_validation')
        if not dependencies_current:
            blockers.append('Refresh and accept changed dependencies before accepting this item')
        return {'item': item['id'], 'attempt': attempt['id'], 'version': item['version'],
                'project_version': project['version'], 'criteria': item['criteria'],
                'artifacts': artifacts,
                'review_template': {'item': item['id'], 'attempt': attempt['id'],
                                    'version': item['version'], 'project_version': project['version'],
                                    'decision': '',
                                    'criteria': [{'criterion': c, 'passed': False, 'evidence': []}
                                                 for c in item['criteria']], 'reason': ''},
                'validation_current': validation_current,
                'dependencies_current': dependencies_current,
                'acceptance_blockers': blockers,
                'instructions': 'Evidence must contain registered artifact IDs, not prose or paths. '
                                'Independently inspect each criterion and evidence; acceptance rechecks files. '
                                'A current Git validation receipt proves only that the bound code_run exited successfully '
                                'with an unchanged repository snapshot; it does not prove the script meaningfully tested '
                                'the changes. Inspect the actual validation script in the run history and assess whether '
                                'it adequately tests the criteria. Use the exact criterion text and explain your findings in reason.'}

    def _artifact_current(self, artifact, evidence=None):
        attempt = self.work_attempt(artifact['attempt_id'])
        project = self.work_item(attempt['item_id'])['project_id']
        evidence = evidence or inspect_project(self, project)
        evidence.check(self, project)
        return evidence.current.get(artifact['id'], False)

    def work_item_accepted(self, item, _seen=None, *, evidence=None):
        value = self.work_item(item)
        project = self.project(value['project_id'])
        if value['state'] != 'done' or value['project_version'] != project['version']:
            return False
        seen = set(_seen or ())
        if item in seen:
            return False
        seen.add(item)
        reviews = self.work_reviews(item)
        if not reviews:
            return False
        review = reviews[-1]
        a = self.work_attempt(review['attempt_id'])
        if (review['decision'] != 'accept' or review['project_version'] != project['version'] or
                review['item_version'] + 1 != value['version'] or a['state'] != 'accepted'):
            return False
        evidence = evidence or inspect_project(self, project['id'])
        evidence.check(self, project['id'])
        if not evidence.validation_current(self, project['version']):
            return False
        artifacts = {x['id']: x for x in self.work_artifacts(a['id'])}
        refs = {ref for entry in review['criteria'] for ref in entry['evidence']}
        if not refs or any(ref not in artifacts or not self._artifact_current(artifacts[ref], evidence)
                           for ref in refs):
            return False
        return all(self.work_item_accepted(dep, seen, evidence=evidence) for dep in value['dependencies'])

    def refresh_project_evidence(self, project, *, source='host', evidence=None):
        """Read current evidence without rewriting task completion or review history."""
        evidence = evidence or inspect_project(self, project)
        evidence.check(self, project)
        return self.work_items(project)

    def review_work_attempt(self, attempt, version, project_version, *, decision, criteria,
                            reviewer, reason, evidence=None):
        from nova.store.projects import text
        text(reviewer, 'reviewer')
        text(reason, 'reason')
        if decision not in ('accept', 'rework', 'blocked'):
            raise ValueError('Invalid review decision')
        project_id = self.work_item(self.work_attempt(attempt)['item_id'])['project_id']
        evidence = evidence or inspect_project(self, project_id)
        with self.transaction():
            evidence.check(self, project_id)
            a = self.work_attempt(attempt)
            item = self._item_version(a['item_id'], version)
            self._project_version(item['project_id'], project_version, active=True)
            if (a['state'] != 'awaiting_review' or a['project_version'] != project_version or
                    a['item_version'] + 1 != version or item['state'] != 'awaiting_review'):
                raise ValueError('Attempt is no longer awaiting current review')
            if not isinstance(criteria, list) or len(criteria) != len(item['criteria']):
                raise ValueError('Review must address every criterion')
            artifacts = {x['id']: x for x in self.work_artifacts(attempt)}
            for index, entry in enumerate(criteria):
                if (not isinstance(entry, dict) or entry.get('criterion') != item['criteria'][index] or
                        type(entry.get('passed')) is not bool):
                    raise ValueError('Invalid criterion or passed value; use exact current criteria from project_review_prepare')
                if (not isinstance(entry.get('evidence'), list) or
                        any(not isinstance(ref, str) or ref not in artifacts for ref in entry['evidence'])):
                    raise ValueError('Invalid evidence reference: use registered artifact IDs from project_review_prepare')
                text(entry.get('reason'), 'criterion reason')
                if decision == 'accept' and (not entry['passed'] or not entry['evidence'] or
                                            any(not self._artifact_current(artifacts[ref], evidence)
                                                for ref in entry['evidence'])):
                    raise ValueError('Acceptance requires passing criteria with current file evidence')
            if decision == 'accept' and not evidence.validation_current(self, project_version):
                raise ValueError('Acceptance requires validation of the current clean Git integration revision')
            if decision == 'accept' and not self._dependencies_done(item, evidence=evidence):
                raise ValueError('Dependency acceptance changed')
            ident = uid()
            self.db.execute('INSERT INTO work_reviews VALUES (?,?,?,?,?,?,?,?,?)',
                            (ident, attempt, version, project_version, decision, encode(criteria),
                             reviewer, reason, now()))
            state = {'accept': 'done', 'rework': 'ready', 'blocked': 'blocked'}[decision]
            self.db.execute('UPDATE work_attempts SET state=?,reason=? WHERE id=?',
                            ('accepted' if decision == 'accept' else decision, reason, attempt))
            self.db.execute('UPDATE work_items SET state=?,version=version+1,blocked_reason=?,next_step=? '
                            'WHERE id=?', (state, reason if decision == 'blocked' else '',
                                         '' if decision == 'accept' else reason, item['id']))
            self._project_change(item['project_id'], item['id'], reviewer, reason)
        return self.work_item(item['id'])
