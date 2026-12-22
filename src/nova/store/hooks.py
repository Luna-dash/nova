"""Hook state and queued hook items for Store."""
import json

from nova.store.records import encode


class HookMixin:
    """Mixin for Store; relies on self.db, self.transaction() and self._event()."""

    def hook_state(self, run, policy, revision):
        row = self.db.execute('SELECT value_json FROM hook_state WHERE run_id=? AND policy=? AND revision=?',
                              (run, policy, revision)).fetchone()
        return json.loads(row[0]) if row else {}

    def set_hook_state(self, run, policy, revision, value):
        with self.transaction():
            self.db.execute('INSERT OR REPLACE INTO hook_state VALUES(?,?,?,?)',
                            (run, policy, revision, encode(value)))

    def hook_audit(self, run, policy, event, boundary, decision, details=None):
        with self.transaction():
            self._event(self.run(run)['session_id'], run, 'hook_decision',
                        {'policy': policy, 'event': event, 'boundary': boundary,
                         'decision': decision, 'details': details or {}})

    def queue_hook_item(self, run, policy, revision, key, content):
        with self.transaction():
            row = self.db.execute('SELECT content FROM hook_items WHERE run_id=? AND policy=? AND revision=? AND item_key=?',
                                  (run, policy, revision, key)).fetchone()
            if row and row[0] != content:
                raise ValueError('Hook item identity reused with different content')
            cursor = self.db.execute('INSERT OR IGNORE INTO hook_items(run_id,policy,revision,item_key,content) VALUES(?,?,?,?,?)',
                                     (run, policy, revision, key, content))
            return bool(cursor.rowcount)

    def pending_hook_items(self, run):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM hook_items WHERE run_id=? AND status='pending' ORDER BY rowid", (run,))]

    def hook_request_items(self, run, request_id, items, *, consumed=False):
        with self.transaction():
            for item in items:
                self.db.execute('UPDATE hook_items SET request_id=?,status=? WHERE run_id=? AND policy=? AND revision=? AND item_key=?',
                                (request_id, 'consumed' if consumed else 'pending', run,
                                 item['policy'], item['revision'], item['item_key']))
            if items:
                self._event(self.run(run)['session_id'], run,
                            'hook_items_consumed' if consumed else 'hook_items_submitted',
                            {'request_id': request_id, 'items': [
                                {'policy': i['policy'], 'revision': i['revision'], 'key': i['item_key']} for i in items]})
