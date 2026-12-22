"""Durable project coordination. No execution, implicit resume or permission grants."""
import json
from pathlib import Path

from nova.store.records import encode, now, uid


PROJECT_SCHEMA = (
    '''CREATE TABLE projects (
      id TEXT PRIMARY KEY, workspace TEXT NOT NULL, goal TEXT NOT NULL,
      criteria_json TEXT NOT NULL, constraints_text TEXT NOT NULL,
      version INTEGER NOT NULL, control TEXT NOT NULL, created_at TEXT NOT NULL)''',
    '''CREATE TABLE work_items (
      id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
      parent_id TEXT REFERENCES work_items(id), goal TEXT NOT NULL, criteria_json TEXT NOT NULL,
      priority INTEGER NOT NULL, state TEXT NOT NULL, blocked_reason TEXT NOT NULL,
      next_step TEXT NOT NULL, version INTEGER NOT NULL, project_version INTEGER NOT NULL)''',
    '''CREATE TABLE work_dependencies (
      item_id TEXT NOT NULL REFERENCES work_items(id), dependency_id TEXT NOT NULL REFERENCES work_items(id),
      PRIMARY KEY(item_id,dependency_id))''',
    '''CREATE TABLE work_attempts (
      id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES work_items(id),
      item_version INTEGER NOT NULL, project_version INTEGER NOT NULL, owner TEXT NOT NULL,
      session_id TEXT NOT NULL REFERENCES sessions(id), run_id TEXT REFERENCES runs(id),
      delegation_id TEXT REFERENCES delegations(id), authority_json TEXT NOT NULL,
      state TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, reason TEXT NOT NULL)''',
    "CREATE UNIQUE INDEX work_current_owner ON work_attempts(item_id) WHERE state='active'",
    '''CREATE TABLE project_changes (
      seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES projects(id),
      item_id TEXT REFERENCES work_items(id), source TEXT NOT NULL, reason TEXT NOT NULL,
      snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL)''',
    '''CREATE TABLE session_projects (
      session_id TEXT PRIMARY KEY REFERENCES sessions(id), project_id TEXT NOT NULL REFERENCES projects(id))''',
)


def text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name + ' must be nonempty')
    return value


def criteria(value):
    if not isinstance(value, list) or not value or any(not isinstance(v, str) or not v.strip() for v in value):
        raise ValueError('criteria must be a nonempty list of strings')
    if len(set(value)) != len(value):
        raise ValueError('criteria must be unique')
    return value


class ProjectMixin:
    def work_attempt_execution_settled(self, attempt):
        """Read-only recovery gate: terminal owner, no live descendant executions."""
        a = self.work_attempt(attempt) if isinstance(attempt, str) else attempt
        roots = ([row['child_run_id'] for row in self.delegation_attempts(a['delegation_id'])]
                 if a['delegation_id'] else [a['run_id']] if a['run_id'] else [])
        if not roots:
            if a['delegation_id']:
                # An explicitly cancelled, never-claimed input cannot execute.
                row = self.db.execute('''SELECT i.state,i.run_id FROM delegation_inputs d
                    JOIN inputs i ON i.id=d.input_id WHERE d.delegation_id=?''',
                    (a['delegation_id'],)).fetchone()
                return bool(row and row['state'] == 'rejected' and row['run_id'] is None)
            return False
        terminal = ('completed', 'failed', 'interrupted', 'cancelled', 'needs_review')
        for root in roots:
            live = self.db.execute("""WITH RECURSIVE tree(id,status) AS (
            SELECT id,status FROM runs WHERE id=?
            UNION ALL SELECT r.id,r.status FROM runs r JOIN tree t ON r.parent_run_id=t.id
        ) SELECT 1 FROM tree WHERE status NOT IN (?,?,?,?,?) LIMIT 1""",
                (root, *terminal)).fetchone()
            if live is not None:
                return False
        if a['delegation_id']:
            queued = self.db.execute(
                "SELECT 1 FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id "
                "WHERE d.delegation_id=? AND i.state='queued' AND i.run_id IS NULL LIMIT 1",
                (a['delegation_id'],),
            ).fetchone()
            if queued is not None:
                return False
        return True

    def project(self, ident):
        if not self.capabilities.projects:
            raise ValueError('Unknown project')
        row = self.db.execute('SELECT * FROM projects WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise ValueError('Unknown project')
        result = dict(row)
        result['criteria'] = json.loads(result.pop('criteria_json'))
        return result

    def projects(self, workspace):
        workspace = str(Path(workspace).resolve(strict=True))
        if not self.capabilities.projects:
            return []
        return [self.project(row[0]) for row in self.db.execute(
            'SELECT id FROM projects WHERE workspace=? ORDER BY created_at,id', (workspace,))]

    def work_item(self, ident):
        row = self.db.execute('SELECT * FROM work_items WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise ValueError('Unknown work item')
        result = dict(row)
        result['criteria'] = json.loads(result.pop('criteria_json'))
        result['dependencies'] = [r[0] for r in self.db.execute(
            'SELECT dependency_id FROM work_dependencies WHERE item_id=? ORDER BY dependency_id', (ident,))]
        return result

    def work_items(self, project):
        self.project(project)
        rows = self.db.execute(
            'SELECT * FROM work_items WHERE project_id=? ORDER BY priority,id', (project,)
        ).fetchall()
        if not rows:
            return []
        deps_by_item: dict[str, list[str]] = {}
        for item_id, dep_id in self.db.execute(
            'SELECT d.item_id, d.dependency_id FROM work_dependencies d '
            'JOIN work_items w ON w.id=d.item_id '
            'WHERE w.project_id=? ORDER BY d.item_id, d.dependency_id',
            (project,),
        ):
            deps_by_item.setdefault(item_id, []).append(dep_id)
        items = []
        for row in rows:
            result = dict(row)
            result['criteria'] = json.loads(result.pop('criteria_json'))
            result['dependencies'] = deps_by_item.get(result['id'], [])
            items.append(result)
        return items

    def work_attempt(self, ident):
        row = self.db.execute('SELECT * FROM work_attempts WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise ValueError('Unknown work attempt')
        result = dict(row)
        result['authority'] = json.loads(result.pop('authority_json'))
        return result

    def work_attempts(self, item):
        return [self.work_attempt(r[0]) for r in self.db.execute(
            'SELECT id FROM work_attempts WHERE item_id=? ORDER BY started_at,id', (item,))]

    def _project_change(self, project, item, source, reason):
        text(source, 'source')
        text(reason, 'reason')
        snapshot = {'project': self.project(project)}
        if item:
            snapshot['item'] = self.work_item(item)
            snapshot['attempts'] = self.work_attempts(item)
        self.db.execute('INSERT INTO project_changes '
                        '(project_id,item_id,source,reason,snapshot_json,created_at) VALUES (?,?,?,?,?,?)',
                        (project, item, source, reason, encode(snapshot), now()))

    def project_history(self, project):
        return [dict(r) for r in self.db.execute(
            'SELECT * FROM project_changes WHERE project_id=? ORDER BY seq', (project,))]

    def create_project(self, workspace, goal, acceptance, *, constraints='', source, reason):
        workspace = Path(workspace).resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError('Workspace must be a directory')
        text(goal, 'goal')
        criteria(acceptance)
        ident = uid()
        with self.transaction():
            self.db.execute('INSERT INTO projects VALUES (?,?,?,?,?,1,?,?)',
                            (ident, str(workspace), goal, encode(acceptance), constraints, 'active', now()))
            self._project_change(ident, None, source, reason)
        return self.project(ident)

    def _project_version(self, ident, version, *, active=False):
        project = self.project(ident)
        if type(version) is not int or project['version'] != version:
            raise ValueError('Stale project version')
        if active and project['control'] != 'active':
            raise ValueError('Project is paused or cancelled')
        return project

    def _item_version(self, ident, version):
        item = self.work_item(ident)
        if type(version) is not int or item['version'] != version:
            raise ValueError('Stale work item version')
        return item

    def revise_project(self, ident, version, *, goal=None, acceptance=None, constraints=None,
                       control=None, source, reason):
        with self.transaction():
            p = self._project_version(ident, version)
            if p['control'] == 'cancelled':
                raise ValueError('Cancelled project is terminal')
            if control is not None and control not in ('active', 'paused', 'cancelled'):
                raise ValueError('Unknown project control')
            changed_scope = goal is not None or acceptance is not None or constraints is not None
            self.db.execute('UPDATE projects SET goal=?,criteria_json=?,constraints_text=?,control=?,version=version+1 '
                            'WHERE id=?', (text(goal, 'goal') if goal is not None else p['goal'],
                            encode(criteria(acceptance) if acceptance is not None else p['criteria']),
                            constraints if constraints is not None else p['constraints_text'],
                            control or p['control'], ident))
            # A control revision also invalidates active attempts; nothing resumes automatically.
            for item in self.work_items(ident):
                state = ('cancelled' if control == 'cancelled' else
                         'planned' if changed_scope or item['state'] in ('in_progress', 'awaiting_review')
                         else item['state'])
                self.db.execute("UPDATE work_attempts SET state='superseded',ended_at=?,reason=? "
                                "WHERE item_id=? AND state IN ('active','awaiting_review')", (now(), reason, item['id']))
                self.db.execute('UPDATE work_items SET project_version=?,version=version+1,state=? WHERE id=?',
                                (version + 1, state, item['id']))
                self._project_change(ident, item['id'], source, reason)
            self._project_change(ident, None, source, reason)
        return self.project(ident)

    def _dependencies(self, project, item, dependencies):
        if not isinstance(dependencies, list) or len(set(dependencies)) != len(dependencies):
            raise ValueError('dependencies must be a unique list')
        for dep in dependencies:
            if dep == item or self.work_item(dep)['project_id'] != project:
                raise ValueError('Dependency must be another item in the same project')
            frontier, seen = [dep], set()
            while frontier:
                current = frontier.pop()
                if current == item:
                    raise ValueError('Dependency cycle')
                if current not in seen:
                    seen.add(current)
                    frontier.extend(self.work_item(current)['dependencies'])

    def add_work_item(self, project, project_version, goal, acceptance, *, dependencies=None,
                      parent_id=None, priority=0, next_step='', source, reason):
        text(goal, 'goal')
        criteria(acceptance)
        if type(priority) is not int:
            raise ValueError('priority must be integer')
        ident = uid()
        with self.transaction():
            self._project_version(project, project_version, active=True)
            if parent_id and self.work_item(parent_id)['project_id'] != project:
                raise ValueError('Parent belongs to another project')
            self._dependencies(project, ident, dependencies or [])
            self.db.execute('INSERT INTO work_items VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                            (ident, project, parent_id, goal, encode(acceptance), priority, 'planned', '',
                             next_step, 1, project_version))
            self.db.executemany('INSERT INTO work_dependencies VALUES (?,?)',
                                [(ident, dep) for dep in dependencies or []])
            self._project_change(project, ident, source, reason)
        return self.work_item(ident)

    def revise_work_item(self, ident, version, project_version, *, goal=None, acceptance=None,
                         dependencies=None, priority=None, state=None, blocked_reason='', next_step=None,
                         source, reason):
        with self.transaction():
            item = self._item_version(ident, version)
            self._project_version(item['project_id'], project_version, active=True)
            if state is not None and state not in ('planned', 'ready', 'blocked', 'cancelled', 'done'):
                raise ValueError('Unknown work item state')
            if priority is not None and type(priority) is not int:
                raise ValueError('priority must be integer')
            if state == 'done' and any(a['delegation_id'] and not self.work_attempt_execution_settled(a)
                                       for a in self.current_work_attempts(ident)):
                raise ValueError('Work execution is still active')
            deps = item['dependencies'] if dependencies is None else dependencies
            self._dependencies(item['project_id'], ident, deps)
            next_state = state or 'planned'
            if next_state == 'blocked' and not blocked_reason.strip():
                raise ValueError('Blocked work requires a reason')
            self.db.execute("UPDATE work_attempts SET state='superseded',ended_at=?,reason=? "
                            "WHERE item_id=? AND state IN ('active','awaiting_review')", (now(), reason, ident))
            self.db.execute('UPDATE work_items SET goal=?,criteria_json=?,priority=?,state=?,blocked_reason=?, '
                            'next_step=?,version=version+1 WHERE id=?',
                            (text(goal, 'goal') if goal is not None else item['goal'],
                             encode(criteria(acceptance) if acceptance is not None else item['criteria']),
                             priority if priority is not None else item['priority'], next_state, blocked_reason,
                             next_step if next_step is not None else item['next_step'], ident))
            self.db.execute('DELETE FROM work_dependencies WHERE item_id=?', (ident,))
            self.db.executemany('INSERT INTO work_dependencies VALUES (?,?)', [(ident, dep) for dep in deps])
            self._project_change(item['project_id'], ident, source, reason)
        return self.work_item(ident)

    def _dependencies_done(self, item, *, evidence=None):
        return all(self.work_item(dep)['state'] == 'done' for dep in item['dependencies'])

    def ready_work_items(self, project, *, evidence=None):
        if self.project(project)['control'] != 'active':
            return []
        items = self.work_items(project)
        state_by_id = {i['id']: i['state'] for i in items}
        return [
            i for i in items
            if i['state'] in ('planned', 'ready')
            and all(state_by_id.get(dep) == 'done' for dep in i['dependencies'])
        ]

    def project_current_work_attempts(self, project):
        """Batch-load current active/awaiting_review attempts for all items in a project."""
        p = self.project(project)
        rows = self.db.execute(
            "SELECT a.* FROM work_attempts a "
            "JOIN work_items w ON w.id=a.item_id "
            "WHERE w.project_id=? AND w.project_version=? AND a.project_version=? "
            "AND ((a.state='active' AND w.state='in_progress' AND a.item_version=w.version) "
            "  OR (a.state='awaiting_review' AND w.state='awaiting_review' AND a.item_version+1=w.version)) "
            "ORDER BY w.priority, w.id, a.started_at, a.id",
            (project, p['version'], p['version']),
        ).fetchall()
        attempts = []
        for row in rows:
            value = dict(row)
            value['authority'] = json.loads(value.pop('authority_json'))
            attempts.append(value)
        return attempts

    def project_latest_work_reviews(self, project):
        """Batch-load the latest review summary per item in project item ordering."""
        if not self.capabilities.work_reviews:
            return []
        rows = self.db.execute(
            'SELECT a.item_id, r.attempt_id, r.decision, r.reason '
            'FROM work_reviews r '
            'JOIN work_attempts a ON a.id=r.attempt_id '
            'JOIN work_items w ON w.id=a.item_id '
            'WHERE w.project_id=? '
            'ORDER BY w.priority, w.id, r.rowid',
            (project,),
        ).fetchall()
        latest = {}
        for row in rows:
            latest[row['item_id']] = {
                'item': row['item_id'],
                'attempt': row['attempt_id'],
                'decision': row['decision'],
                'reason': row['reason'],
            }
        return list(latest.values())

    def claimed_work_item(self, item, project):
        value = self.work_item(item)
        if value['project_id'] != project:
            raise ValueError('Work item belongs to another project')
        attempts = self.current_work_attempts(item)
        if not attempts:
            raise ValueError('Work item has no current attempt')
        if len(attempts) != 1:
            raise ValueError('Work item has ambiguous current attempts; inspect project_status')
        return value, attempts[0]

    def register_project_worktree(self, session, project, item, version, project_version,
                                  path, baseline, *, workspace, run_id=None):
        """Validate current ownership and atomically record one worktree binding."""
        from nova.project.git import git, records, snapshot, worktree_for
        # Fast pre-check before running blocking git subprocesses outside the SQLite write lock.
        item_row, attempt = self.claimed_work_item(item, project)
        self._item_version(item_row['id'], version)
        self._project_version(item_row['project_id'], project_version, active=True)
        if attempt['state'] != 'active' or attempt['delegation_id'] or worktree_for(self, attempt['id']):
            raise ValueError('Register one worktree before dispatching the active attempt')
        root = Path(path).resolve(strict=True)
        main = snapshot(workspace)
        child = snapshot(root)
        if (main is None or child is None or main['repository'] != child['repository']
                or root == workspace.resolve() or not child['clean']):
            raise ValueError('Expected a clean separate worktree in the project repository')
        resolved_baseline = git(root, 'rev-parse', '--verify', '--end-of-options', baseline + '^{commit}')
        if resolved_baseline != child['head']:
            raise ValueError('Worktree must start at the declared baseline')
        with self.transaction():
            item_row, attempt = self.claimed_work_item(item, project)
            self._item_version(item_row['id'], version)
            self._project_version(item_row['project_id'], project_version, active=True)
            if attempt['state'] != 'active' or attempt['delegation_id'] or worktree_for(self, attempt['id']):
                raise ValueError('Register one worktree before dispatching the active attempt')
            if any(x['root'] == str(root) and self.work_attempt(x['attempt'])['state'] in ('active', 'awaiting_review')
                   for x in records(self, 'project_worktree')):
                raise ValueError('Worktree already owned by an active attempt')
            value = {**child, 'baseline': resolved_baseline, 'attempt': attempt['id'],
                     'project': item_row['project_id'], 'item_version': item_row['version'],
                     'project_version': project_version}
            self._event(session, run_id, 'project_worktree', value)
            return value

    def current_work_attempts(self, item):
        """Filter legacy stale rows, preserving the review version transition."""
        value = self.work_item(item)
        project = self.project(value['project_id'])
        if value['project_version'] != project['version']:
            return []
        return [a for a in self.work_attempts(item)
                if a['project_version'] == project['version'] and (
                    (a['state'] == 'active' and value['state'] == 'in_progress'
                     and a['item_version'] == value['version']) or
                    (a['state'] == 'awaiting_review' and value['state'] == 'awaiting_review'
                     and a['item_version'] + 1 == value['version']))]

    def claim_work_item(self, ident, version, project_version, *, owner, session_id, run_id=None,
                        authority=None, source, reason, evidence=None):
        text(owner, 'owner')
        with self.transaction():
            if evidence is not None:
                evidence.check(self, self.work_item(ident)['project_id'])
            item = self._item_version(ident, version)
            p = self._project_version(item['project_id'], project_version, active=True)
            if self.session_info(session_id)['workspace'] != p['workspace']:
                raise ValueError('Session workspace differs from project')
            if run_id and self.run(run_id)['session_id'] != session_id:
                raise ValueError('Run belongs to another session')
            if item['state'] not in ('planned', 'ready'):
                raise ValueError('Work item is not ready')
            if not self._dependencies_done(item, evidence=evidence):
                raise ValueError('Dependencies have not been completed')
            attempt = uid()
            self.db.execute('INSERT INTO work_attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (attempt, ident, version + 1, project_version, owner, session_id, run_id, None,
                             encode(authority or {}), 'active', now(), None, reason))
            self.db.execute("UPDATE work_items SET state='in_progress',version=version+1,blocked_reason='' WHERE id=?",
                            (ident,))
            self._project_change(item['project_id'], ident, source, reason)
        return self.work_attempt(attempt)

    def settle_work_attempt(self, attempt, version, project_version, *, outcome, source, reason):
        if outcome not in ('done', 'awaiting_review', 'blocked'):
            raise ValueError('Unknown work attempt outcome')
        with self.transaction():
            a = self.work_attempt(attempt)
            item = self._item_version(a['item_id'], version)
            self._project_version(item['project_id'], project_version, active=True)
            if a['state'] != 'active' or a['item_version'] != version or a['project_version'] != project_version:
                raise ValueError('Attempt is no longer current')
            if a['delegation_id'] and not self.work_attempt_execution_settled(a):
                raise ValueError('Work execution is still active')
            self.db.execute('UPDATE work_attempts SET state=?,ended_at=?,reason=? WHERE id=?',
                            (outcome, now(), reason, attempt))
            self.db.execute('UPDATE work_items SET state=?,blocked_reason=?,version=version+1 WHERE id=?',
                            (outcome, reason if outcome == 'blocked' else '', item['id']))
            self._project_change(item['project_id'], item['id'], source, reason)
        return self.work_item(item['id'])

    def bind_project(self, session, project):
        with self.transaction():
            if self.session_info(session)['workspace'] != self.project(project)['workspace']:
                raise ValueError('Session workspace differs from project')
            self.db.execute('INSERT INTO session_projects VALUES (?,?) ON CONFLICT(session_id) '
                            'DO UPDATE SET project_id=excluded.project_id', (session, project))

    def session_project(self, session):
        if not self.capabilities.projects:
            return None
        row = self.db.execute('SELECT project_id FROM session_projects WHERE session_id=?', (session,)).fetchone()
        return self.project(row[0]) if row else None

    def workspace_codegraph_enabled(self, workspace):
        if not self.capabilities.has_table('workspace_codegraph'):
            return False
        key = str(Path(workspace).resolve())
        return self.db.execute(
            'SELECT 1 FROM workspace_codegraph WHERE workspace=?', (key,)
        ).fetchone() is not None

    def set_workspace_codegraph_enabled(self, workspace, enabled, *, project=None):
        key = str(Path(workspace).resolve())
        with self.transaction():
            if enabled:
                self.db.execute('INSERT OR IGNORE INTO workspace_codegraph VALUES (?)', (key,))
                if project:
                    self.db.execute('INSERT OR IGNORE INTO project_codegraph VALUES (?)', (project,))
            else:
                self.db.execute('DELETE FROM workspace_codegraph WHERE workspace=?', (key,))
                self.db.execute(
                    'DELETE FROM project_codegraph WHERE project_id IN '
                    '(SELECT id FROM projects WHERE workspace=?)', (key,)
                )

    def codegraph_enabled(self, project):
        if not self.capabilities.projects:
            return False
        row = self.db.execute('SELECT workspace FROM projects WHERE id=?', (project,)).fetchone()
        if row is None:
            return False
        has_proj_cg = (
            self.capabilities.has_table('project_codegraph')
            and self.db.execute('SELECT 1 FROM project_codegraph WHERE project_id=?', (project,)).fetchone() is not None
        )
        return has_proj_cg or self.workspace_codegraph_enabled(row['workspace'])

    def set_codegraph_enabled(self, project, enabled):
        row = self.db.execute('SELECT workspace FROM projects WHERE id=?', (project,)).fetchone()
        with self.transaction():
            if enabled:
                self.db.execute('INSERT OR IGNORE INTO project_codegraph VALUES (?)', (project,))
                if row is not None:
                    self.db.execute('INSERT OR IGNORE INTO workspace_codegraph VALUES (?)', (row['workspace'],))
            else:
                self.db.execute('DELETE FROM project_codegraph WHERE project_id=?', (project,))
                if row is not None:
                    other = self.db.execute(
                        'SELECT 1 FROM project_codegraph c JOIN projects p ON p.id=c.project_id '
                        'WHERE p.workspace=?', (row['workspace'],)
                    ).fetchone()
                    if not other:
                        self.db.execute('DELETE FROM workspace_codegraph WHERE workspace=?', (row['workspace'],))
