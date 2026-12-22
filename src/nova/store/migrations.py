"""Versioned schema migrations for the state database.

The whole upgrade runs in one BEGIN IMMEDIATE transaction and re-reads
user_version under that write lock, so concurrent openers cannot apply the
same ALTER twice and a failed step leaves the database at its old version.
executescript() is never used here because it commits any open transaction.
"""
from pathlib import Path

from nova.store.projects import PROJECT_SCHEMA
from nova.store.project_reviews import REVIEW_SCHEMA
import sqlite3

BASE_SCHEMA = Path(__file__).with_name('schema.sql')
BASE_VERSION = 4  # user_version set by schema.sql
from nova.file_checkpoints import SCHEMA as FILE_CHECKPOINT_SCHEMA

SESSION_BRANCH_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS session_branches (
        session_id TEXT PRIMARY KEY REFERENCES sessions(id), parent_id TEXT NOT NULL REFERENCES sessions(id),
        cut_run TEXT NOT NULL REFERENCES runs(id), request_key TEXT NOT NULL, draft_json TEXT NOT NULL,
        UNIQUE(parent_id, request_key))""",
)

SCHEMA_VERSION = 31

# (target version, statements). Applied in order to any database below target.
MIGRATIONS = (
    (2, (
        "ALTER TABLE sessions ADD COLUMN workspace_kind TEXT NOT NULL DEFAULT 'directory' "
        "CHECK(workspace_kind IN ('directory','scratch','retained'))",
        'ALTER TABLE sessions ADD COLUMN workspace_name TEXT',
    )),
    (3, (
        'ALTER TABLE sessions ADD COLUMN project_rules_path TEXT',
    )),
    (4, (
        "ALTER TABLE artifacts ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'",
        'CREATE UNIQUE INDEX artifacts_by_session_hash ON artifacts(session_id, sha256)',
    )),
    (5, (
        "ALTER TABLE sessions ADD COLUMN persona_id TEXT NOT NULL DEFAULT 'general'",
        'ALTER TABLE sessions ADD COLUMN main_model_json TEXT',
    )),
    (6, (
        'ALTER TABLE sessions ADD COLUMN title TEXT',
    )),
    (7, (
        'DROP INDEX artifacts_by_session_hash',
        'CREATE UNIQUE INDEX artifacts_by_session_hash ON artifacts(session_id, sha256)\n'
        " WHERE json_extract(metadata_json, '$.source_path') IS NULL",
    )),
    (8, (
        """CREATE TABLE inputs_new (
          id TEXT PRIMARY KEY,
          session_id TEXT NOT NULL REFERENCES sessions(id),
          run_id TEXT REFERENCES runs(id),
          kind TEXT NOT NULL CHECK(kind IN
            ('task','message','steer','stop','answer','approve','deny','resolve')),
          payload_json TEXT NOT NULL,
          state TEXT NOT NULL CHECK(state IN ('queued','applied','rejected')),
          accepted_seq INTEGER NOT NULL,
          applied_seq INTEGER,
          UNIQUE(session_id, accepted_seq))""",
        'INSERT INTO inputs_new SELECT * FROM inputs',
        # Preserve the sole incoming FK before replacing inputs, with FK checks on.
        'CREATE TEMP TABLE saved_approvals AS SELECT * FROM approvals',
        'DROP TABLE approvals',
        'DROP TABLE inputs',
        'ALTER TABLE inputs_new RENAME TO inputs',
        """CREATE TABLE approvals (
          id TEXT PRIMARY KEY,
          call_id TEXT NOT NULL REFERENCES calls(id),
          binding_hash TEXT NOT NULL,
          policy_version TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          state TEXT NOT NULL CHECK(state IN
            ('pending','approved','denied','consumed','expired','invalidated')),
          decision_input_id TEXT REFERENCES inputs(id))""",
        'INSERT INTO approvals SELECT * FROM saved_approvals',
        'DROP TABLE saved_approvals',
    )),
    (9, (
        '''CREATE TABLE input_messages (
          input_id TEXT PRIMARY KEY REFERENCES inputs(id),
          message_id TEXT NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE)''',
        '''CREATE TABLE input_request_receipts (
          input_id TEXT NOT NULL REFERENCES inputs(id),
          projected_step_id TEXT NOT NULL REFERENCES steps(id),
          observed_step_id TEXT REFERENCES steps(id),
          PRIMARY KEY(input_id,projected_step_id),
          CHECK(observed_step_id IS NULL OR observed_step_id=projected_step_id))''',
    )),
    (10, (
        '''CREATE TABLE input_messages_new (
          input_id TEXT PRIMARY KEY REFERENCES inputs(id),
          message_id TEXT NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE)''',
        'INSERT INTO input_messages_new SELECT input_id,message_id FROM input_messages',
        'DROP TABLE input_messages',
        'ALTER TABLE input_messages_new RENAME TO input_messages',
    )),
    (11, (
        '''CREATE TABLE delegations (
          id TEXT PRIMARY KEY,
          root_run_id TEXT NOT NULL REFERENCES runs(id),
          origin_run_id TEXT NOT NULL REFERENCES runs(id),
          origin_call_id TEXT NOT NULL UNIQUE REFERENCES calls(id),
          child_session_id TEXT NOT NULL UNIQUE REFERENCES sessions(id),
          profile_snapshot_json TEXT NOT NULL,
          effective_policy_json TEXT NOT NULL,
          budget_scope_id TEXT NOT NULL,
          request_json TEXT NOT NULL,
          created_seq INTEGER NOT NULL CHECK(created_seq > 0),
          closed_seq INTEGER CHECK(closed_seq >= created_seq))''',
        '''CREATE TABLE delegation_inputs (
          input_id TEXT PRIMARY KEY REFERENCES inputs(id),
          delegation_id TEXT NOT NULL REFERENCES delegations(id),
          parent_run_id TEXT NOT NULL REFERENCES runs(id))''',
        '''CREATE TABLE delegation_attempts (
          delegation_id TEXT NOT NULL REFERENCES delegations(id),
          child_run_id TEXT NOT NULL UNIQUE REFERENCES runs(id),
          triggering_input_id TEXT NOT NULL UNIQUE REFERENCES delegation_inputs(input_id),
          attempt_no INTEGER NOT NULL CHECK(attempt_no > 0),
          PRIMARY KEY(delegation_id,attempt_no))''',
        'CREATE INDEX delegations_by_root ON delegations(root_run_id)',
    )),
    (12, (
        '''CREATE TABLE mailbox_envelopes (
          input_id TEXT PRIMARY KEY REFERENCES inputs(id),
          delegation_id TEXT NOT NULL REFERENCES delegations(id),
          source_run_id TEXT NOT NULL REFERENCES runs(id),
          target_session_id TEXT NOT NULL REFERENCES sessions(id),
          kind TEXT NOT NULL CHECK(kind IN ('message','progress','question','answer','result')),
          dedup_key TEXT NOT NULL,
          correlation_id TEXT REFERENCES mailbox_envelopes(input_id),
          expires_at REAL,
          rejected_reason TEXT CHECK(rejected_reason IN ('expired','delegation_closed','unbound_target_run','stale_question_attempt')),
          UNIQUE(delegation_id,source_run_id,dedup_key))''',
        'CREATE INDEX mailbox_by_target ON mailbox_envelopes(target_session_id)',
    )),
    (13, (
        '''CREATE TABLE session_delegation_settings (
          session_id TEXT PRIMARY KEY REFERENCES sessions(id),
          spec_json TEXT NOT NULL)''',
    )),
    (14, PROJECT_SCHEMA),
    (15, REVIEW_SCHEMA),
    (16, (
        'CREATE INDEX runs_by_session ON runs(session_id)',
    )),
    (17, (
    """CREATE TABLE IF NOT EXISTS delegation_snapshots (
                delegation_id TEXT NOT NULL REFERENCES delegations(id), kind TEXT NOT NULL,
                content TEXT NOT NULL, PRIMARY KEY(delegation_id,kind))""",
    )),
    (18, FILE_CHECKPOINT_SCHEMA + SESSION_BRANCH_SCHEMA),
    (19, ('ALTER TABLE calls ADD COLUMN receipt_json TEXT',)),
    (20, ('ALTER TABLE sessions ADD COLUMN deleted_at TEXT',)),
    (21, ("CREATE TABLE project_codegraph (project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE)",)),
    (22, (
        """CREATE TABLE IF NOT EXISTS history_fts_meta (
          doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
          category INTEGER NOT NULL CHECK(category IN (0,1,2,3)),
          record_id TEXT NOT NULL,
          session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
          run_id TEXT NOT NULL,
          tool TEXT,
          state TEXT NOT NULL,
          ordinal INTEGER NOT NULL,
          UNIQUE(category, record_id))""",
        'CREATE INDEX IF NOT EXISTS history_fts_meta_session ON history_fts_meta(session_id, category, ordinal DESC)',
        """CREATE VIRTUAL TABLE IF NOT EXISTS history_fts USING fts5(
          body,
          content='',
          contentless_delete=1,
          tokenize="unicode61 tokenchars '_-'")""",
        """CREATE TABLE IF NOT EXISTS history_fts_state (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL)""",
    )),
    (23, (
        """CREATE TABLE IF NOT EXISTS request_blobs (
          sha256 TEXT PRIMARY KEY,
          kind TEXT NOT NULL,
          data BLOB NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS desktop_receipts (
          id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result_json TEXT NOT NULL)""",
        "ALTER TABLE desktop_receipts ADD COLUMN created_at TEXT NOT NULL DEFAULT ''",
        'CREATE INDEX IF NOT EXISTS desktop_receipts_created ON desktop_receipts(created_at)',
        'CREATE INDEX IF NOT EXISTS events_by_kind_run ON events(kind, run_id)',
    )),
    (24, (
        'CREATE TABLE IF NOT EXISTS workspace_codegraph (workspace TEXT PRIMARY KEY)',
        'INSERT OR IGNORE INTO workspace_codegraph(workspace) '
        'SELECT DISTINCT p.workspace FROM project_codegraph c JOIN projects p ON p.id=c.project_id',
    )),
    (25, (
        'CREATE INDEX IF NOT EXISTS inputs_by_run_state ON inputs(run_id, state)',
        'CREATE INDEX IF NOT EXISTS delegations_by_origin ON delegations(origin_run_id)',
        'CREATE INDEX IF NOT EXISTS delegation_inputs_by_delegation ON delegation_inputs(delegation_id)',
        'CREATE INDEX IF NOT EXISTS work_attempts_by_delegation ON work_attempts(delegation_id)',
        'CREATE INDEX IF NOT EXISTS mailbox_by_correlation ON mailbox_envelopes(correlation_id)',
    )),
    (26, (
        "CREATE INDEX IF NOT EXISTS inputs_applied_answers "
        "ON inputs(session_id, applied_seq) "
        "WHERE kind='answer' AND state='applied' AND applied_seq IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS runs_terminal_facts "
        "ON runs(session_id) "
        "WHERE status IN ('failed','cancelled','interrupted','needs_review')",
    )),
    (27, (
        "ALTER TABLE file_checkpoints ADD COLUMN skipped_large_json TEXT NOT NULL DEFAULT '[]'",
        """CREATE TABLE IF NOT EXISTS workspace_file_invalidations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace TEXT NOT NULL,
            source_session_id TEXT NOT NULL REFERENCES sessions(id),
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL)""",
        'CREATE INDEX IF NOT EXISTS workspace_file_invalidations_ws ON workspace_file_invalidations(workspace, id DESC)',
        """CREATE TABLE IF NOT EXISTS session_workspace_invalidations (
            session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
            last_invalidation_id INTEGER NOT NULL DEFAULT 0)""",
    )),
    (28, (
        "UPDATE file_checkpoints "
        "SET errors_json='[\"legacy_skipped_large_unrecorded\"]' "
        "WHERE TRIM(errors_json)='[]' AND TRIM(skipped_large_json)='[]'",
        "UPDATE file_restore_plans SET state='expired' "
        "WHERE state='preview' AND ("
        "payload_json NOT LIKE '%\"current_skipped_large\"%' "
        "OR payload_json NOT LIKE '%\"target_skipped_large\"%' "
        "OR target_id IN (SELECT id FROM file_checkpoints WHERE TRIM(errors_json)<>'[]')"
        ")",
    )),
    (29, (
        """CREATE TABLE IF NOT EXISTS session_context_state (
            session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
            state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL)""",
    )),
    (30, (
        'ALTER TABLE sessions ADD COLUMN pinned_at TEXT',
        'ALTER TABLE sessions ADD COLUMN skeletonized_at TEXT',
        'ALTER TABLE sessions ADD COLUMN cold_archive_path TEXT',
        'ALTER TABLE file_checkpoints ADD COLUMN released_at TEXT',
        "ALTER TABLE request_blobs ADD COLUMN created_at TEXT NOT NULL DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS usage_rollups (
            day_utc TEXT NOT NULL,
            workspace TEXT NOT NULL,
            profile_id TEXT NOT NULL,
            steps INTEGER NOT NULL DEFAULT 0,
            reported_steps INTEGER NOT NULL DEFAULT 0,
            input_reported_steps INTEGER NOT NULL DEFAULT 0,
            output_reported_steps INTEGER NOT NULL DEFAULT 0,
            total_reported_steps INTEGER NOT NULL DEFAULT 0,
            cache_reported_steps INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            cached_tokens INTEGER NOT NULL DEFAULT 0,
            cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
            cache_input_tokens INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day_utc, workspace, profile_id))""",
        'CREATE INDEX IF NOT EXISTS sessions_deleted_at ON sessions(deleted_at) WHERE deleted_at IS NOT NULL',
        'CREATE INDEX IF NOT EXISTS sessions_pinned_at ON sessions(pinned_at) WHERE pinned_at IS NOT NULL',
        'CREATE INDEX IF NOT EXISTS messages_by_session ON messages(session_id, seq)',
        'CREATE INDEX IF NOT EXISTS inputs_by_session ON inputs(session_id)',
        'CREATE INDEX IF NOT EXISTS file_checkpoints_by_session ON file_checkpoints(session_id)',
        'CREATE INDEX IF NOT EXISTS file_restore_plans_by_session ON file_restore_plans(session_id)',
    )),
    (31, (
        'ALTER TABLE sessions ADD COLUMN updated_at TEXT',
        'ALTER TABLE sessions ADD COLUMN task_preview TEXT',
        """UPDATE sessions
           SET updated_at = COALESCE(
               (SELECT created_at FROM events e WHERE e.session_id = sessions.id ORDER BY seq DESC LIMIT 1),
               created_at
           )
           WHERE updated_at IS NULL""",
        """UPDATE sessions
           SET task_preview = (
               SELECT COALESCE(substr(json_extract(payload_json, '$.text'), 1, 161), '')
               FROM inputs i
               WHERE i.session_id = sessions.id AND i.kind = 'task'
               ORDER BY i.accepted_seq LIMIT 1
           )
           WHERE task_preview IS NULL""",
        'CREATE INDEX IF NOT EXISTS sessions_active_updated ON sessions(updated_at DESC, id ASC) WHERE deleted_at IS NULL',
        'ALTER TABLE delegations ADD COLUMN origin_session_id TEXT',
        """UPDATE delegations
           SET origin_session_id = (SELECT r.session_id FROM runs r WHERE r.id = delegations.origin_run_id)
           WHERE origin_session_id IS NULL""",
        'CREATE INDEX IF NOT EXISTS delegations_by_origin_session ON delegations(origin_session_id, created_seq DESC)',
        """CREATE TRIGGER IF NOT EXISTS trg_delegations_origin_session
           AFTER INSERT ON delegations
           WHEN NEW.origin_session_id IS NULL
           BEGIN
             UPDATE delegations
             SET origin_session_id = (SELECT session_id FROM runs WHERE id = NEW.origin_run_id)
             WHERE id = NEW.id;
           END""",
        'CREATE INDEX IF NOT EXISTS events_by_session_kind_seq ON events(session_id, kind, seq DESC)',
        "CREATE INDEX IF NOT EXISTS inputs_queued_by_session ON inputs(session_id, accepted_seq) WHERE state = 'queued'",
        'CREATE INDEX IF NOT EXISTS inputs_by_session_state ON inputs(session_id, state)',
        "CREATE INDEX IF NOT EXISTS approvals_pending_by_call ON approvals(call_id) WHERE state = 'pending'",
        "CREATE INDEX IF NOT EXISTS calls_unknown_any ON calls(step_id) WHERE effect = 'unknown' OR state = 'unknown'",
        """CREATE TRIGGER IF NOT EXISTS trg_events_session_updated_at
           AFTER INSERT ON events
           WHEN NOT EXISTS (
               SELECT 1 FROM sessions
               WHERE id = NEW.session_id AND updated_at = NEW.created_at
           )
           BEGIN
             UPDATE sessions
             SET updated_at = COALESCE(
                 (SELECT created_at FROM events WHERE session_id = NEW.session_id ORDER BY seq DESC LIMIT 1),
                 created_at
             )
             WHERE id = NEW.session_id;
           END""",
        """CREATE TRIGGER IF NOT EXISTS trg_events_session_updated_at_upd
           AFTER UPDATE OF created_at ON events
           BEGIN
             UPDATE sessions
             SET updated_at = COALESCE(
                 (SELECT created_at FROM events WHERE session_id = NEW.session_id ORDER BY seq DESC LIMIT 1),
                 created_at
             )
             WHERE id = NEW.session_id;
           END""",
        """CREATE TRIGGER IF NOT EXISTS trg_inputs_session_task_preview
           AFTER INSERT ON inputs
           WHEN NEW.kind = 'task'
             AND EXISTS (SELECT 1 FROM sessions WHERE id = NEW.session_id AND task_preview IS NULL)
           BEGIN
             UPDATE sessions
             SET task_preview = COALESCE(substr(json_extract(NEW.payload_json, '$.text'), 1, 161), '')
             WHERE id = NEW.session_id AND task_preview IS NULL;
           END""",
        """CREATE TABLE IF NOT EXISTS session_usage_state (
             session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
             dirty INTEGER NOT NULL DEFAULT 1,
             max_step_rowid INTEGER NOT NULL DEFAULT 0,
             max_run_rowid INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS session_usage_buckets (
             session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
             profile_id TEXT NOT NULL,
             steps INTEGER NOT NULL DEFAULT 0,
             reported_steps INTEGER NOT NULL DEFAULT 0,
             input_reported_steps INTEGER NOT NULL DEFAULT 0,
             output_reported_steps INTEGER NOT NULL DEFAULT 0,
             total_reported_steps INTEGER NOT NULL DEFAULT 0,
             cache_reported_steps INTEGER NOT NULL DEFAULT 0,
             cost_eligible_steps INTEGER NOT NULL DEFAULT 0,
             prompt_tokens INTEGER NOT NULL DEFAULT 0,
             completion_tokens INTEGER NOT NULL DEFAULT 0,
             total_tokens INTEGER NOT NULL DEFAULT 0,
             cached_tokens INTEGER NOT NULL DEFAULT 0,
             cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
             cache_input_tokens INTEGER NOT NULL DEFAULT 0,
             PRIMARY KEY (session_id, profile_id))""",
        """CREATE TRIGGER IF NOT EXISTS trg_steps_usage_dirty_insert_old_run
           AFTER INSERT ON steps
           WHEN (SELECT rowid FROM runs WHERE id = NEW.run_id) < COALESCE(
               (SELECT max_run_rowid FROM session_usage_state
                WHERE session_id = (SELECT session_id FROM runs WHERE id = NEW.run_id)),
               0
           )
           BEGIN
             INSERT INTO session_usage_state(session_id, dirty, max_step_rowid, max_run_rowid)
             SELECT session_id, 1, 0, 0 FROM runs WHERE id = NEW.run_id
             ON CONFLICT(session_id) DO UPDATE SET dirty = 1;
           END""",
        """CREATE TRIGGER IF NOT EXISTS trg_steps_usage_dirty_update
           AFTER UPDATE OF usage_json, request_json, state ON steps
           WHEN OLD.rowid <= COALESCE(
               (SELECT max_step_rowid FROM session_usage_state
                WHERE session_id = (SELECT session_id FROM runs WHERE id = NEW.run_id)),
               0
           )
           BEGIN
             INSERT INTO session_usage_state(session_id, dirty, max_step_rowid, max_run_rowid)
             SELECT session_id, 1, 0, 0 FROM runs WHERE id = NEW.run_id
             ON CONFLICT(session_id) DO UPDATE SET dirty = 1;
           END""",
        """CREATE TRIGGER IF NOT EXISTS trg_steps_usage_dirty_delete
           AFTER DELETE ON steps
           WHEN OLD.rowid <= COALESCE(
               (SELECT max_step_rowid FROM session_usage_state
                WHERE session_id = (SELECT session_id FROM runs WHERE id = OLD.run_id)),
               0
           )
           BEGIN
             INSERT INTO session_usage_state(session_id, dirty, max_step_rowid, max_run_rowid)
             SELECT session_id, 1, 0, 0 FROM runs WHERE id = OLD.run_id
             ON CONFLICT(session_id) DO UPDATE SET dirty = 1;
           END""",
    )),
)

# Additive objects that predate versioning: created when missing on every open,
# without a version bump. New schema changes belong in MIGRATIONS instead.
ADDITIVE = (
    """CREATE TABLE IF NOT EXISTS session_access (
                session_id TEXT NOT NULL REFERENCES sessions(id), path TEXT NOT NULL,
                mode TEXT NOT NULL CHECK(mode IN ('read','write')), PRIMARY KEY(session_id,path))""",
    'CREATE INDEX IF NOT EXISTS messages_by_run ON messages(run_id, seq)',
    """CREATE TABLE IF NOT EXISTS hook_state (
 run_id TEXT NOT NULL REFERENCES runs(id), policy TEXT NOT NULL, revision TEXT NOT NULL,
 value_json TEXT NOT NULL, PRIMARY KEY(run_id,policy,revision))""",
    """CREATE TABLE IF NOT EXISTS hook_items (
 run_id TEXT NOT NULL REFERENCES runs(id), policy TEXT NOT NULL, revision TEXT NOT NULL,
 item_key TEXT NOT NULL, content TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 request_id TEXT, PRIMARY KEY(run_id,policy,revision,item_key))""",
    '''CREATE TABLE IF NOT EXISTS session_directories (
                session_id TEXT PRIMARY KEY REFERENCES sessions(id),
                files_dir TEXT NOT NULL, runtime_dir TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS code_outputs (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                call_id TEXT NOT NULL, streams_json TEXT NOT NULL, counts_json TEXT NOT NULL,
                saved_chars INTEGER NOT NULL, complete INTEGER NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS code_outputs_session ON code_outputs(session_id)',
    '''CREATE TABLE IF NOT EXISTS desktop_receipts (
                id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result_json TEXT NOT NULL)''',
    "CREATE INDEX IF NOT EXISTS runs_needs_review ON runs(id) WHERE status='needs_review'",
    "CREATE INDEX IF NOT EXISTS calls_unknown_effect ON calls(step_id) WHERE effect='unknown'",
    'CREATE INDEX IF NOT EXISTS events_by_run_kind ON events(run_id, kind)',
    'CREATE INDEX IF NOT EXISTS messages_by_step ON messages(step_id)',
    'CREATE INDEX IF NOT EXISTS approvals_by_call ON approvals(call_id)',
    'CREATE INDEX IF NOT EXISTS artifacts_by_call ON artifacts(call_id)',
)


def statements(script):
    """Split a SQL script into complete statements without executing it."""
    found, buffer = [], ''
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            found.append(buffer.strip())
            buffer = ''
    if buffer.strip():
        raise ValueError('Incomplete SQL statement in schema script')
    return found


def user_version(db):
    return db.execute('PRAGMA user_version').fetchone()[0]


def validate_writable_schema(db):
    """Validate database schema compatibility without mutating persistent PRAGMAs.

    Returns ``(version, is_empty)`` where ``is_empty`` is True only for an
    uninitialized database (``user_version == 0`` with no schema objects).
    """
    version = user_version(db)
    if version == 0:
        if db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
            raise ValueError('Unversioned database; refusing automatic overwrite')
        return 0, True
    if not 0 < version <= SCHEMA_VERSION:
        raise ValueError(f'Unsupported schema version: {version}')
    return version, False


def migrate(db):
    """Bring db to SCHEMA_VERSION. db must use isolation_level=None."""
    db.execute('BEGIN IMMEDIATE')
    try:
        version, is_empty = validate_writable_schema(db)
        if is_empty:
            for statement in statements(BASE_SCHEMA.read_text(encoding='utf-8')):
                db.execute(statement)
            version = BASE_VERSION
        for target, steps in MIGRATIONS:
            if version < target:
                for statement in steps:
                    db.execute(statement)
                version = target
        db.execute(f'PRAGMA user_version={int(version)}')
        for statement in ADDITIVE:
            db.execute(statement)
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    return version
