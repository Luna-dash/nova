"""SQLite is the only durable state writer; no transaction spans an await.

Store is the public facade. Its query groups live in the sibling mixin modules
(sessions, inputs, runs, context, hooks, artifacts) and share self.db,
self.transaction() and self._event().
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sqlite3

_LOG = logging.getLogger(__name__)

from nova.store.artifacts import ArtifactMixin
from nova.store.capabilities import SchemaCapabilities, SchemaUpgradeRequiredError
from nova.store.context import ContextMixin
from nova.store.mailbox import MailboxMixin
from nova.store.delegations import DelegationMixin
from nova.store.hooks import HookMixin
from nova.store.inputs import InputMixin
from nova.store.lifecycle import LifecycleMixin
from nova.store.migrations import migrate, validate_writable_schema
from nova.store.projects import ProjectMixin
from nova.store.project_reviews import ProjectReviewMixin
from nova.store.records import ClaimResult, Receipt, encode, now, uid
from nova.store.runs import RunMixin
from nova.store.branches import BranchMixin
from nova.store.sessions import SessionMixin

__all__ = ['ClaimResult', 'Receipt', 'SchemaCapabilities', 'SchemaUpgradeRequiredError', 'Store', 'encode', 'now', 'uid']


class Store(
    ArtifactMixin, SessionMixin, InputMixin, RunMixin, ContextMixin, HookMixin, DelegationMixin,
    MailboxMixin, ProjectMixin, ProjectReviewMixin, BranchMixin, LifecycleMixin,
):
    """Facade over the state database."""

    def __init__(self, path, *, read_only=False):
        path = Path(path)
        self._read_only = bool(read_only)
        self.path = path
        self._commit_callbacks = []
        self._event_listeners = set()
        if self._read_only:
            if not path.is_file():
                raise FileNotFoundError(f'State database does not exist: {path}')
            uri = path.resolve().as_uri() + '?mode=ro'
            self.db = sqlite3.connect(uri, uri=True, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            try:
                self.db.execute('PRAGMA busy_timeout=3000')
                self.db.execute('PRAGMA query_only=ON')
                from nova.store.migrations import SCHEMA_VERSION, user_version
                ver = user_version(self.db)
                if not 0 < ver <= SCHEMA_VERSION:
                    raise ValueError(f'Unsupported schema version: {ver}')
                self._schema_version = ver
                self.capabilities = SchemaCapabilities(self.db, ver, read_only=True)
                self._has_history_fts = self.capabilities.history_fts
            except BaseException:
                self.db.close()
                raise
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA busy_timeout=3000')
            # Reject incompatible databases before executing persistent PRAGMAs (auto_vacuum / WAL).
            # migrate() re-checks under BEGIN IMMEDIATE so concurrent openers remain serialized.
            _ver, is_empty = validate_writable_schema(self.db)
            if is_empty:
                self.db.execute('PRAGMA auto_vacuum=INCREMENTAL')
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            self._schema_version = migrate(self.db)
            self.capabilities = SchemaCapabilities(self.db, self._schema_version, read_only=False)
            self._has_history_fts = self.capabilities.history_fts
            if self._has_history_fts:
                self._ensure_history_fts_backfill()
            if self.db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Database integrity check failed')
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    @contextmanager
    def transaction(self):
        if self._read_only:
            raise RuntimeError('Store is opened read-only')
        # Desktop receipts wrap existing atomic store operations in one commit.
        nested = self.db.in_transaction
        if nested and not self._commit_callbacks:
            raise RuntimeError("Writes require an enclosing Store.transaction()")
        savepoint = 'tx_' + uid() if nested else None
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
        # Notifications cannot be rolled back. Run them only after the outer
        # COMMIT, outside the database error handler and with no active frame.
        if not nested:
            for callback in callbacks:
                callback()

    @contextmanager
    def read_snapshot(self):
        """Hold a consistent read-only SQLite snapshot without starting a write transaction."""
        owns = not self.db.in_transaction
        if owns:
            self.db.execute('BEGIN')
        try:
            yield
        finally:
            if owns and self.db.in_transaction:
                self.db.execute('ROLLBACK')

    def after_commit(self, callback):
        """Publish in-memory state only once the enclosing Store transaction commits."""
        if not self._commit_callbacks:
            raise RuntimeError("after_commit requires Store.transaction()")
        self._commit_callbacks[-1].append(callback)

    @property
    def in_write_transaction(self) -> bool:
        """True while inside an active Store.transaction() write block."""
        return bool(self._commit_callbacks)

    def subscribe_events(self, listener):
        """Observe committed (session, seq) changes; caller owns unsubscription.

        Listeners must be synchronous and must not raise or write to the Store.
        Reconnection uses durable sync, not replay of these invalidation hints.
        """
        self._event_listeners.add(listener)
        return lambda: self._event_listeners.discard(listener)

    def _event(self, session, run, kind, payload):
        ts = now()
        if self.capabilities.session_projections:
            self.db.execute(
                'UPDATE sessions SET last_seq=last_seq+1, updated_at=? WHERE id=?',
                (ts, session),
            )
        else:
            self.db.execute('UPDATE sessions SET last_seq=last_seq+1 WHERE id=?', (session,))
        seq = self.db.execute('SELECT last_seq FROM sessions WHERE id=?', (session,)).fetchone()[0]
        self.db.execute('INSERT INTO events VALUES (?,?,?,?,?,?)',
                        (session, seq, run, kind, encode(payload), ts))
        if self._has_history_fts and kind in ('runtime_injection', 'workspace_context_invalidated'):
            self._unindex_message_seq_fts(session, seq - 1)
        if self._event_listeners:
            listeners = tuple(self._event_listeners)
            def published():
                for listener in listeners:
                    if listener in self._event_listeners:
                        try:
                            listener(session, seq)
                        except Exception:
                            _LOG.warning('Store event listener failed for session %s seq %s', session, seq, exc_info=True)
            self.after_commit(published)
        return seq

    def _message(self, session, run, role, content, step=None, interrupted=False, *, index=True):
        self._validate_attachment_refs(session, content)
        seq = self._event(session, run, 'message', {'role': role})
        message = uid()
        self.db.execute('INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)',
                        (message, session, run, step, seq, role, encode(content), int(interrupted)))
        if index and self._has_history_fts and role in ('user', 'assistant'):
            rowid = self.db.execute('SELECT rowid FROM messages WHERE id=?', (message,)).fetchone()[0]
            self._index_message_fts(message, session, run, role, content, rowid)
        return message

    def load_payload(self, text, *, projection=False):
        from nova.store.archive import load
        return load(self, text, projection=projection)

    def prune_desktop_receipts(self, *, max_age_days=7, keep_latest=500):
        """Remove expired desktop idempotency receipts while preserving recent ones."""
        if self._read_only or not self.capabilities.desktop_receipt_created_at:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, int(max_age_days)))).isoformat()
        with self.transaction():
            cur = self.db.execute(
                "DELETE FROM desktop_receipts WHERE created_at != '' AND created_at < ? "
                "AND id NOT IN (SELECT id FROM desktop_receipts ORDER BY rowid DESC LIMIT ?)",
                (cutoff, max(0, int(keep_latest))),
            )
            return cur.rowcount
