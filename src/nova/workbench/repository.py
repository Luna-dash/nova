"""Workbench journal, separate from the NOVA agent Store schema."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS rooms (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, workspace TEXT NOT NULL,
        provider_session TEXT, native_session TEXT, assistant INTEGER NOT NULL DEFAULT 0,
        created REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL REFERENCES rooms(id),
        kind TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL)""",
    'CREATE INDEX IF NOT EXISTS wb_event_room ON events(room,seq)',
    """CREATE TABLE IF NOT EXISTS tasks (
        id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), dedup TEXT NOT NULL,
        prompt TEXT NOT NULL, session TEXT, status TEXT NOT NULL,
        provider_session TEXT, UNIQUE(room,provider_session,dedup))""",
    'CREATE TABLE IF NOT EXISTS task_inputs (task TEXT PRIMARY KEY REFERENCES tasks(id), input_id TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS handoffs (room TEXT PRIMARY KEY REFERENCES rooms(id), text TEXT NOT NULL)',
)


def uid():
    return uuid.uuid4().hex


class Repository:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._listeners = set()
        self._commit_callbacks = []
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA busy_timeout=3000')
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            with self.transaction():
                for statement in _SCHEMA:
                    self.db.execute(statement)
                if 'provider_session' not in {row['name'] for row in self.db.execute('PRAGMA table_info(tasks)')}:
                    # Old workbenches had at most one AGY session per room. Keep task ids and NOVA sessions.
                    self.db.execute('ALTER TABLE tasks RENAME TO tasks_legacy')
                    self.db.execute('''CREATE TABLE tasks (
                        id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), dedup TEXT NOT NULL,
                        prompt TEXT NOT NULL, session TEXT, status TEXT NOT NULL,
                        provider_session TEXT, UNIQUE(room,provider_session,dedup))''')
                    self.db.execute('''INSERT INTO tasks(id,room,dedup,prompt,session,status,provider_session)
                        SELECT t.id,t.room,t.dedup,t.prompt,t.session,t.status,r.provider_session
                        FROM tasks_legacy t LEFT JOIN rooms r ON r.id=t.room ORDER BY t.rowid''')
                    self.db.execute('DROP TABLE tasks_legacy')
                # Runtime promises cannot survive a desktop restart. Never replay a task automatically.
                self.db.execute("UPDATE tasks SET status='interrupted' WHERE status IN ('starting','running')")
            if self.db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Workbench database integrity check failed')
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def transaction(self):
        nested = self.db.in_transaction
        if nested and not self._commit_callbacks:
            raise RuntimeError('Writes require an enclosing Repository.transaction()')
        savepoint = 'wb_tx_' + uid() if nested else None
        self.db.execute(f'SAVEPOINT {savepoint}' if nested else 'BEGIN IMMEDIATE')
        callbacks = []
        self._commit_callbacks.append(callbacks)
        try:
            yield
            self.db.execute(f'RELEASE {savepoint}' if nested else 'COMMIT')
        except BaseException:
            if self.db.in_transaction:
                if nested:
                    self.db.execute(f'ROLLBACK TO {savepoint}')
                    self.db.execute(f'RELEASE {savepoint}')
                else:
                    self.db.execute('ROLLBACK')
            raise
        else:
            if nested:
                self._commit_callbacks[-2].extend(callbacks)
        finally:
            self._commit_callbacks.pop()
        if not nested:
            for callback in callbacks:
                callback()

    def after_commit(self, callback):
        if not self._commit_callbacks:
            raise RuntimeError('after_commit requires Repository.transaction()')
        self._commit_callbacks[-1].append(callback)

    def create(self, title, workspace, assistant=False):
        room = uid()
        with self.transaction():
            self.db.execute(
                'INSERT INTO rooms(id,title,workspace,assistant,created) VALUES (?,?,?,?,?)',
                (room, title[:120], workspace, int(assistant), time.time()),
            )
            self._event(room, 'room_created', {'assistant': bool(assistant)})
        return room

    def room(self, ident):
        row = self.db.execute('SELECT * FROM rooms WHERE id=?', (ident,)).fetchone()
        if not row:
            raise ValueError('Unknown workbench room')
        return dict(row)

    def rooms(self):
        return [dict(x) for x in self.db.execute('SELECT * FROM rooms ORDER BY created DESC')]

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _emit(self, room, kind, seq=None):
        for cb in list(self._listeners):
            try:
                cb(room, kind, seq)
            except Exception:
                pass

    def bind_provider_session(self, room, session, previous, *, fresh, handoff):
        # Commit the room cursor, boundary, and optional handoff together.
        with self.transaction():
            self.db.execute('UPDATE rooms SET provider_session=? WHERE id=?', (session, room))
            if fresh:
                self.db.execute('DELETE FROM handoffs WHERE room=?', (room,))
                if handoff:
                    self.db.execute('INSERT INTO handoffs(room,text) VALUES (?,?)', (room, handoff))
                self._event(room, 'provider_session_replaced', {
                    'previous_provider_session': previous, 'provider_session': session,
                    'handoff_pending': bool(handoff)})
            self._event(room, 'connected', {'provider_session': session})

    def handoff_pending(self, room):
        return self.db.execute('SELECT 1 FROM handoffs WHERE room=?', (room,)).fetchone() is not None

    def record_prompt(self, room, text):
        # Consume at submission, not at response: never silently replay context after a failed turn.
        with self.transaction():
            handoff = self.db.execute('SELECT text FROM handoffs WHERE room=?', (room,)).fetchone()
            self._event(room, 'user_message', {'text': text})
            if handoff:
                self._event(room, 'handoff_attached', {'text': handoff['text']})
                self.db.execute('DELETE FROM handoffs WHERE room=?', (room,))
        return handoff['text'] if handoff else ''

    def _event(self, room, kind, payload):
        cur = self.db.execute('INSERT INTO events(room,kind,payload,created) VALUES (?,?,?,?)',
                              (room, kind, json.dumps(payload, ensure_ascii=False), time.time()))
        seq = int(cur.lastrowid)
        self.after_commit(lambda: self._emit(room, kind, seq))
        return seq

    def event(self, room, kind, payload):
        with self.transaction():
            return self._event(room, kind, payload)

    def event_bounds(self, room):
        row = self.db.execute('SELECT MIN(seq) AS min_seq, MAX(seq) AS max_seq FROM events WHERE room=?', (room,)).fetchone()
        if not row or row['max_seq'] is None:
            return 0, 0
        return int(row['min_seq']), int(row['max_seq'])

    def events_after(self, room, after=0, limit=200, kinds=None):
        lim = max(1, min(1000, int(limit)))
        kind_list = [k for k in (kinds or ()) if isinstance(k, str) and k]
        if kind_list:
            placeholders = ','.join('?' for _ in kind_list)
            if after and after > 0:
                rows = self.db.execute(
                    f'SELECT * FROM events WHERE room=? AND seq>? AND kind IN ({placeholders}) ORDER BY seq ASC LIMIT ?',
                    (room, int(after), *kind_list, lim),
                ).fetchall()
            else:
                rows = list(reversed(self.db.execute(
                    f'SELECT * FROM events WHERE room=? AND kind IN ({placeholders}) ORDER BY seq DESC LIMIT ?',
                    (room, *kind_list, lim),
                ).fetchall()))
        else:
            if after and after > 0:
                rows = self.db.execute(
                    'SELECT * FROM events WHERE room=? AND seq>? ORDER BY seq ASC LIMIT ?',
                    (room, int(after), lim),
                ).fetchall()
            else:
                rows = list(reversed(self.db.execute(
                    'SELECT * FROM events WHERE room=? ORDER BY seq DESC LIMIT ?',
                    (room, lim),
                ).fetchall()))
        return [dict(seq=x['seq'], kind=x['kind'], payload=json.loads(x['payload']), created=x['created'])
                for x in rows]

    def events(self, room, cursor=None, limit=200):
        if cursor is None:
            rows = reversed(self.db.execute(
                'SELECT * FROM events WHERE room=? ORDER BY seq DESC LIMIT ?', (room, limit)).fetchall())
        else:
            rows = self.db.execute('SELECT * FROM events WHERE room=? AND seq>? ORDER BY seq LIMIT ?',
                                   (room, cursor, limit))
        return [dict(seq=x['seq'], kind=x['kind'], payload=json.loads(x['payload']), created=x['created'])
                for x in rows]

    def add_task(self, ident, room, provider_session, dedup, prompt):
        with self.transaction():
            self.db.execute('''INSERT INTO tasks(id,room,provider_session,dedup,prompt,status)
                VALUES (?,?,?,?,?,'pending')''', (ident, room, provider_session, dedup, prompt))

    def propose_task(self, ident, room, provider_session, dedup, prompt):
        with self.transaction():
            self.db.execute('''INSERT INTO tasks(id,room,provider_session,dedup,prompt,status)
                VALUES (?,?,?,?,?,'pending')''', (ident, room, provider_session, dedup, prompt))
            self._event(room, 'assistant_proposed', {'task': ident, 'prompt': prompt})
        return self.task(room, ident)

    def bind_task_session(self, ident, session):
        with self.transaction():
            self.db.execute('UPDATE tasks SET session=? WHERE id=?', (session, ident))

    def set_task_status(self, ident, status):
        with self.transaction():
            self.db.execute('UPDATE tasks SET status=? WHERE id=?', (status, ident))

    def task_by_request(self, room, provider_session, dedup):
        row = self.db.execute('SELECT * FROM tasks WHERE room=? AND provider_session=? AND dedup=?',
                              (room, provider_session, dedup)).fetchone()
        return dict(row) if row else None

    def tasks(self, room):
        return [dict(x) for x in self.db.execute('SELECT * FROM tasks WHERE room=? ORDER BY rowid', (room,))]

    def bind_input(self, task, input_id):
        with self.transaction():
            self.db.execute('INSERT INTO task_inputs(task,input_id) VALUES(?,?)', (task, input_id))

    def task_input(self, task):
        row = self.db.execute('SELECT input_id FROM task_inputs WHERE task=?', (task,)).fetchone()
        return row['input_id'] if row else None

    def task(self, room, ident):
        row = self.db.execute('SELECT * FROM tasks WHERE id=? AND room=?', (ident, room)).fetchone()
        if not row:
            raise ValueError('Unknown assistant task')
        return dict(row)

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
