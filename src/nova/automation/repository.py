"""Plugin-owned persistence using Store transactions, not a Store mixin."""
from datetime import datetime
import json
import time
from nova.store.records import uid
from nova.automation.triggers import next_due, validate

ACTIVE_STATUSES = ('queued', 'running', 'waiting_user', 'waiting_approval', 'stopping')
TERMINAL_STATUSES = ('completed', 'failed', 'interrupted', 'cancelled', 'needs_review')
_ACTIVE_SQL = "status IN ('queued','running','waiting_user','waiting_approval','stopping')"
_PENDING_CB_SQL = "callback='pending' AND status IN ('completed','failed','interrupted','cancelled','needs_review')"
_ACTIONABLE_SQL = (
    "status IN ('reminder','queued','running','waiting_user','waiting_approval','stopping','needs_review') "
    "OR callback='failed'"
)
_HISTORY_SQL = "status IN ('completed','failed','interrupted','cancelled') AND callback!='failed'"
_UNSEEN_SQL = "seen=0 AND status IN ('completed','failed','interrupted','needs_review')"


class Repository:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        with store.transaction():
            self.db.execute('''CREATE TABLE IF NOT EXISTS automation_tasks (
                id TEXT PRIMARY KEY, session TEXT NOT NULL, source TEXT NOT NULL,
                revision INTEGER NOT NULL, spec TEXT NOT NULL, due REAL,
                failures INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
                last_skipped_at REAL, last_skip_reason TEXT NOT NULL DEFAULT '',
                missed_count INTEGER NOT NULL DEFAULT 0, last_missed_at REAL)''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS automation_instances (
                id TEXT PRIMARY KEY, task TEXT NOT NULL, revision INTEGER NOT NULL,
                event_key TEXT NOT NULL, spec TEXT NOT NULL, session TEXT NOT NULL,
                input_id TEXT, status TEXT NOT NULL, created REAL NOT NULL,
                callback TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '', duration_s REAL,
                usage_json TEXT NOT NULL DEFAULT '', delivery_json TEXT NOT NULL DEFAULT '',
                seen INTEGER NOT NULL DEFAULT 0,
                UNIQUE(task,revision,event_key))''')
            self._ensure_columns('automation_tasks', (
                ('last_skipped_at', 'REAL'),
                ('last_skip_reason', "TEXT NOT NULL DEFAULT ''"),
                ('missed_count', 'INTEGER NOT NULL DEFAULT 0'),
                ('last_missed_at', 'REAL'),
            ))
            self._ensure_columns('automation_instances', (
                ('summary', "TEXT NOT NULL DEFAULT ''"),
                ('duration_s', 'REAL'),
                ('usage_json', "TEXT NOT NULL DEFAULT ''"),
                ('delivery_json', "TEXT NOT NULL DEFAULT ''"),
                ('seen', 'INTEGER NOT NULL DEFAULT 0'),
            ))
            self.db.execute('CREATE INDEX IF NOT EXISTS automation_due ON automation_tasks(due)')
            self.db.execute('CREATE INDEX IF NOT EXISTS automation_instances_created ON automation_instances(created DESC)')
            self.db.execute(
                'CREATE INDEX IF NOT EXISTS automation_instances_created_id '
                'ON automation_instances(created DESC, id DESC)'
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_active '
                f'ON automation_instances(created DESC) WHERE {_ACTIVE_SQL}'
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_active_task '
                f'ON automation_instances(task, created DESC) WHERE {_ACTIVE_SQL}'
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_pending_cb '
                f'ON automation_instances(created) WHERE {_PENDING_CB_SQL}'
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_actionable '
                f'ON automation_instances(created DESC) WHERE {_ACTIONABLE_SQL}'
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_actionable_cur '
                f'ON automation_instances(created DESC, id DESC) WHERE {_ACTIONABLE_SQL}'
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_history_cur '
                f'ON automation_instances(created DESC, id DESC) WHERE {_HISTORY_SQL}'
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS automation_instances_needs_review "
                "ON automation_instances(created) WHERE status='needs_review'"
            )
            self.db.execute(
                f'CREATE INDEX IF NOT EXISTS automation_instances_unseen '
                f'ON automation_instances(created DESC) WHERE {_UNSEEN_SQL}'
            )
            self.db.execute(
                'CREATE INDEX IF NOT EXISTS automation_instances_session_input '
                'ON automation_instances(session, input_id) WHERE input_id IS NOT NULL'
            )

    def _ensure_columns(self, table, columns):
        existing = {row[1] for row in self.db.execute(f'PRAGMA table_info({table})').fetchall()}
        for name, ddl in columns:
            if name not in existing:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}')

    def task(self, ident):
        row = self.db.execute('SELECT * FROM automation_tasks WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise ValueError('Unknown automation task')
        value = dict(row)
        value['spec'] = json.loads(value['spec'])
        return value

    def tasks(self):
        rows = self.db.execute('SELECT * FROM automation_tasks ORDER BY rowid DESC').fetchall()
        result = []
        for row in rows:
            value = dict(row)
            value['spec'] = json.loads(value['spec'])
            result.append(value)
        return result

    def task_sessions(self):
        return {row[0] for row in self.db.execute('SELECT session FROM automation_tasks')}

    def tracked_sessions(self):
        sessions = self.task_sessions()
        sessions.update(
            row[0] for row in self.db.execute(f'SELECT DISTINCT session FROM automation_instances WHERE {_ACTIVE_SQL}')
        )
        return sessions

    def has_event_key(self, task_id, revision, key):
        return self.db.execute(
            'SELECT 1 FROM automation_instances WHERE task=? AND revision=? AND event_key=? LIMIT 1',
            (task_id, revision, key),
        ).fetchone() is not None

    def unseen_count(self):
        return int(self.db.execute(
            f'SELECT COUNT(*) FROM automation_instances WHERE {_UNSEEN_SQL}'
        ).fetchone()[0])

    def mark_seen(self, ident=None):
        with self.store.transaction():
            if ident is not None:
                row = self.db.execute('SELECT id FROM automation_instances WHERE id=?', (ident,)).fetchone()
                if row is None:
                    raise ValueError('Unknown automation instance')
                self.db.execute('UPDATE automation_instances SET seen=1 WHERE id=?', (ident,))
                return 1
            cur = self.db.execute(f'UPDATE automation_instances SET seen=1 WHERE {_UNSEEN_SQL}')
            return int(cur.rowcount or 0)

    def instances(self, task=None, *, active=False):
        if active and task:
            rows = self.db.execute(
                f'SELECT * FROM automation_instances WHERE task=? AND {_ACTIVE_SQL} ORDER BY created DESC',
                (task,),
            )
        elif active:
            rows = self.db.execute(
                f'SELECT * FROM automation_instances WHERE {_ACTIVE_SQL} ORDER BY created DESC'
            )
        elif task:
            rows = self.db.execute(
                'SELECT * FROM automation_instances WHERE task=? ORDER BY created DESC LIMIT 100',
                (task,),
            )
        else:
            rows = self.db.execute(
                'SELECT * FROM automation_instances ORDER BY created DESC LIMIT 100'
            )
        return [dict(row) for row in rows]

    def has_active_instances(self):
        return self.db.execute(
            f'SELECT 1 FROM automation_instances WHERE {_ACTIVE_SQL} LIMIT 1'
        ).fetchone() is not None

    def has_pending_callbacks(self):
        return self.db.execute(
            f'SELECT 1 FROM automation_instances WHERE {_PENDING_CB_SQL} LIMIT 1'
        ).fetchone() is not None

    def pending_callbacks(self, *, limit=20):
        rows = self.db.execute(
            f'SELECT * FROM automation_instances WHERE {_PENDING_CB_SQL} ORDER BY created LIMIT ?',
            (max(1, int(limit)),),
        )
        return [dict(row) for row in rows]

    def needs_review_instances(self, *, limit=50):
        rows = self.db.execute(
            "SELECT * FROM automation_instances WHERE status='needs_review' ORDER BY created LIMIT ?",
            (max(1, int(limit)),),
        )
        return [dict(row) for row in rows]

    def actionable_instances(self, *, limit=200, before_created=None, before_id=None):
        limit = max(1, min(int(limit), 500))
        total = int(self.db.execute(
            f'SELECT COUNT(*) FROM automation_instances WHERE {_ACTIONABLE_SQL}'
        ).fetchone()[0])
        params = []
        clause = f'WHERE ({_ACTIONABLE_SQL})'
        if before_created is not None:
            if before_id is not None:
                clause += ' AND (created, id) < (?, ?)'
                params.extend((float(before_created), str(before_id)))
            else:
                clause += ' AND created < ?'
                params.append(float(before_created))
        params.append(limit + 1)
        rows = [
            dict(row)
            for row in self.db.execute(
                f'SELECT * FROM automation_instances {clause} ORDER BY created DESC, id DESC LIMIT ?',
                tuple(params),
            )
        ]
        has_more = len(rows) > limit
        return rows[:limit], total, has_more

    def history_instances(self, *, limit=100, before_created=None, before_id=None):
        limit = max(1, min(int(limit), 500))
        params = []
        clause = f'WHERE {_HISTORY_SQL}'
        if before_created is not None:
            if before_id is not None:
                clause += ' AND (created, id) < (?, ?)'
                params.extend((float(before_created), str(before_id)))
            else:
                clause += ' AND created < ?'
                params.append(float(before_created))
        params.append(limit + 1)
        rows = [
            dict(row)
            for row in self.db.execute(
                f'SELECT * FROM automation_instances {clause} ORDER BY created DESC, id DESC LIMIT ?',
                tuple(params),
            )
        ]
        has_more = len(rows) > limit
        return rows[:limit], has_more

    def dismiss_callback(self, ident):
        with self.store.transaction():
            row = self.db.execute('SELECT callback FROM automation_instances WHERE id=?', (ident,)).fetchone()
            if row is None or row['callback'] != 'failed':
                raise ValueError('Only a failed callback can be dismissed')
            self.db.execute("UPDATE automation_instances SET callback='dismissed' WHERE id=?", (ident,))

    def save(self, source, spec, *, ident=None, revision=None, clock=None, model_spec=None, clear_model=False):
        spec = validate(spec)
        clock = time.time() if clock is None else clock
        self.store.session_info(source)
        with self.store.transaction():
            if ident:
                old = self.task(ident)
                if revision != old['revision'] or old['source'] != source:
                    raise ValueError('Task changed; reload before saving')
                if self.instances(ident, active=True) and {k: v for k, v in spec.items() if k != 'enabled'} != {k: v for k, v in old['spec'].items() if k != 'enabled'}:
                    raise ValueError('Finish or cancel the active instance before editing')
                session = old['session']
                version = revision + 1
                target_info = self.store.session_info(session)
                if target_info.get('deleted_at') is None:
                    if model_spec is not None:
                        current_raw = target_info.get('main_model_json')
                        current = json.loads(current_raw) if current_raw else None
                        current_key = (
                            current.get('profile_id') if isinstance(current, dict) else None,
                            (current.get('spec') or {}).get('reasoning_effort') if isinstance(current, dict) else None,
                        )
                        next_key = (
                            model_spec.get('profile_id'),
                            (model_spec.get('spec') or {}).get('reasoning_effort'),
                        )
                        if current_key != next_key:
                            self.store.set_main_model(session, model_spec)
                    elif clear_model:
                        src_model = self.store.session_info(source).get('main_model_json')
                        if src_model:
                            self.store.set_main_model(session, json.loads(src_model))
            else:
                ident, version = uid(), 1
                info = self.store.session_info(source)
                session = self.store.create_session(info['workspace'])
                self.store.rename_session(session, '自动任务 · ' + spec['name'])
                if model_spec is not None:
                    self.store.set_main_model(session, model_spec)
                else:
                    model = info.get('main_model_json')
                    if model:
                        self.store.set_main_model(session, json.loads(model))
                src_approval = self.store.approval_mode(source)
                if src_approval != 'trusted':
                    self.store.set_approval_mode(session, src_approval)
            due = (spec['at'] if spec['kind'] == 'once' else next_due(spec, clock)) if spec.get('enabled') else None
            self.db.execute('''INSERT INTO automation_tasks(id,session,source,revision,spec,due)
                VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                revision=excluded.revision,spec=excluded.spec,due=excluded.due,failures=0,error='' ''',
                (ident, session, source, version, json.dumps(spec), due))
        return self.task(ident)

    def pause_invalid(self, task, reason):
        """Auto-pause an enabled task whose target session or workspace is no longer valid."""
        with self.store.transaction():
            row = self.db.execute(
                'SELECT revision, spec FROM automation_tasks WHERE id=?', (task['id'],)
            ).fetchone()
            if row is None or row['revision'] != task['revision']:
                return False
            spec = json.loads(row['spec'])
            spec['enabled'] = False
            self.db.execute(
                'UPDATE automation_tasks SET revision=?, spec=?, due=NULL, failures=0, error=? '
                'WHERE id=? AND revision=?',
                (row['revision'] + 1, json.dumps(spec), str(reason)[:2000], task['id'], row['revision']),
            )
            return True

    def _allocate_run_session(self, anchor_session, spec, clock):
        if spec.get('session_policy') != 'fresh':
            return anchor_session
        anchor = self.store.session_info(anchor_session)
        run_session = self.store.create_session(anchor['workspace'])
        stamp = datetime.fromtimestamp(clock).strftime('%m-%d %H:%M')
        self.store.rename_session(run_session, f"自动任务 · {spec['name']} · {stamp}")
        if anchor.get('main_model_json'):
            self.store.set_main_model(run_session, json.loads(anchor['main_model_json']))
        src_approval = self.store.approval_mode(anchor_session)
        if src_approval != 'trusted':
            self.store.set_approval_mode(run_session, src_approval)
        return run_session

    def prune_fresh_sessions(self, task_id, anchor_session, *, keep=5):
        keep = max(1, int(keep))
        rows = self.db.execute(
            "SELECT session, MAX(created) AS latest, MAX(rowid) AS latest_rowid FROM automation_instances "
            "WHERE task=? AND session!=? AND status IN ('completed','failed','interrupted','cancelled') "
            "GROUP BY session ORDER BY latest DESC, latest_rowid DESC",
            (task_id, anchor_session),
        ).fetchall()
        pruned = 0
        for row in rows[keep:]:
            sid = row['session']
            sess = self.db.execute('SELECT deleted_at FROM sessions WHERE id=?', (sid,)).fetchone()
            if sess is None or sess['deleted_at'] is not None:
                continue
            busy_inst = self.db.execute(
                f"SELECT 1 FROM automation_instances WHERE session=? AND ({_ACTIVE_SQL} OR status='needs_review') LIMIT 1",
                (sid,),
            ).fetchone()
            if busy_inst is not None:
                continue
            try:
                if self.store.unresolved_reviews(sid):
                    continue
                self.store.delete_session(sid)
                pruned += 1
            except ValueError:
                pass
        return pruned

    def record_skip(self, task_id, clock, *, reason='overlap'):
        with self.store.transaction():
            self.db.execute(
                'UPDATE automation_tasks SET last_skipped_at=?, last_skip_reason=? WHERE id=?',
                (float(clock), str(reason)[:200], task_id),
            )

    def run_now(self, ident, revision, *, clock=None):
        """Create and enqueue a one-off manual test instance without altering task.due."""
        if type(revision) is not int:
            raise ValueError('revision must be an integer')
        clock = time.time() if clock is None else clock
        with self.store.transaction():
            task = self.task(ident)
            if revision != task['revision']:
                raise ValueError('Task changed; reload before running')
            if self.instances(ident, active=True):
                raise ValueError('This task already has an active instance')
            instance_id = uid()
            key = f'manual_{instance_id}'
            spec = {**task['spec'], 'trigger': 'manual'}
            run_session = self._allocate_run_session(task['session'], spec, clock)
            input_id = 'automation_' + instance_id
            self.store.enqueue(run_session, spec['prompt'], input_id=input_id)
            self.db.execute(
                '''INSERT INTO automation_instances
                   (id,task,revision,event_key,spec,session,input_id,status,created)
                   VALUES(?,?,?,?,?,?,?,?,?)''',
                (instance_id, task['id'], task['revision'], key, json.dumps(spec),
                 run_session, input_id, 'queued', clock),
            )
            self.store._event(
                run_session, None, 'automation_triggered',
                {'task': task['id'], 'instance': instance_id, 'mode': 'manual', 'prompt': spec['prompt']},
            )
            return instance_id

    def enable(self, ident, enabled, revision):
        if type(enabled) is not bool:
            raise ValueError('enabled must be boolean')
        task = self.task(ident)
        return self.save(task['source'], {**task['spec'], 'enabled': enabled}, ident=ident, revision=revision)

    def delete(self, ident, revision):
        with self.store.transaction():
            old = self.task(ident)
            if revision != old['revision']:
                raise ValueError('Task changed; reload before deleting')
            if self.instances(ident, active=True):
                raise ValueError('Finish or cancel the active instance before deleting')
            fresh_sessions = {
                row[0]
                for row in self.db.execute(
                    'SELECT DISTINCT session FROM automation_instances WHERE task=?', (ident,)
                ).fetchall()
            }
            fresh_sessions.add(old['session'])
            self.db.execute('DELETE FROM automation_instances WHERE task=?', (ident,))
            self.db.execute('DELETE FROM automation_tasks WHERE id=?', (ident,))
            for sid in fresh_sessions:
                try:
                    self.store.delete_session(sid)
                except ValueError:
                    pass

    def emit(self, task, key, prompt, clock, *, missed=0):
        """Compare revision and insert instance + input as one durable operation."""
        with self.store.transaction():
            if self.task(task['id'])['revision'] != task['revision']:
                return None
            previous = self.db.execute('SELECT id FROM automation_instances WHERE task=? AND revision=? AND event_key=?',
                                       (task['id'], task['revision'], key)).fetchone()
            if previous:
                return previous[0]
            ident = uid()
            spec = {**task['spec'], 'prompt': prompt}
            if missed and missed > 0:
                spec['coalesced_missed'] = int(missed)
            input_id = None
            status = 'reminder'
            run_session = task['session']
            if spec['mode'] == 'auto':
                run_session = self._allocate_run_session(task['session'], spec, clock)
                input_id = 'automation_' + ident
                self.store.enqueue(run_session, prompt, input_id=input_id)
                status = 'queued'
            self.db.execute('''INSERT INTO automation_instances
                (id,task,revision,event_key,spec,session,input_id,status,created) VALUES(?,?,?,?,?,?,?,?,?)''',
                (ident, task['id'], task['revision'], key, json.dumps(spec), run_session, input_id, status, clock))
            self.store._event(run_session, None, 'automation_triggered',
                              {'task': task['id'], 'instance': ident, 'mode': spec['mode'], 'prompt': prompt})
            return ident

    def start_reminder(self, ident, *, clock=None):
        clock = time.time() if clock is None else clock
        with self.store.transaction():
            row = self.db.execute('SELECT * FROM automation_instances WHERE id=?', (ident,)).fetchone()
            if row is None or row['status'] != 'reminder':
                raise ValueError('Only a pending reminder can be started')
            if self.instances(row['task'], active=True):
                raise ValueError('This task already has an active instance')
            spec = json.loads(row['spec'])
            run_session = self._allocate_run_session(row['session'], spec, clock)
            input_id = 'automation_' + ident
            self.store.enqueue(run_session, spec['prompt'], input_id=input_id)
            self.db.execute(
                "UPDATE automation_instances SET session=?,input_id=?,status='queued' WHERE id=?",
                (run_session, input_id, ident),
            )
        return ident

    def advance(self, task, clock, *, error='', missed=0):
        failures = task['failures'] + 1 if error else 0
        due = clock + min(3600, 10 * 2 ** min(failures, 8)) if error else next_due(task['spec'], clock)
        with self.store.transaction():
            if missed and missed > 0:
                self.db.execute(
                    'UPDATE automation_tasks SET due=?,failures=?,error=?,missed_count=missed_count+?,last_missed_at=? '
                    'WHERE id=? AND revision=?',
                    (due, failures, error[:2000], int(missed), float(clock), task['id'], task['revision']),
                )
            else:
                self.db.execute(
                    'UPDATE automation_tasks SET due=?,failures=?,error=? WHERE id=? AND revision=?',
                    (due, failures, error[:2000], task['id'], task['revision']),
                )

    def update_instance(self, ident, **values):
        allowed = {'status', 'callback', 'error', 'summary', 'duration_s', 'usage_json', 'delivery_json', 'seen'}
        if not values or not set(values) <= allowed:
            raise ValueError('Invalid instance update')
        with self.store.transaction():
            self.db.execute('UPDATE automation_instances SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?',
                            (*values.values(), ident))
