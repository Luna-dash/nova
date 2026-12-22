"""Schema migration guarantees: atomic upgrades, safe concurrent opens, explicit refusals."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest

from nova.store.migrations import ADDITIVE, MIGRATIONS, SCHEMA_VERSION
from nova.store.sqlite import Store

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'schema_v3.sql'
WORKSPACE = (",\n  workspace_kind TEXT NOT NULL DEFAULT 'directory' "
             "CHECK(workspace_kind IN ('directory','scratch','retained')),\n  workspace_name TEXT")


def legacy_v1(path):
    text = FIXTURE.read_text(encoding='utf-8')
    text = text.replace(',\n  project_rules_path TEXT', '').replace(WORKSPACE, '')
    text = text.replace('PRAGMA user_version = 3;', 'PRAGMA user_version = 1;')
    with closing(sqlite3.connect(path)) as db:
        db.executescript(text)
        db.execute("INSERT INTO sessions VALUES ('old', '/w', 'date', 7)")
        db.commit()


def columns(path, table):
    with closing(sqlite3.connect(path)) as db:
        return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def version(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute('PRAGMA user_version').fetchone()[0]


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.db'

    def tearDown(self):
        self.tmp.cleanup()

    def test_v19_upgrade_preserves_sessions_and_adds_soft_delete(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        with patch.object(migrations, 'SCHEMA_VERSION', 19), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 19)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
        self.assertEqual(version(self.path), 19)
        for _ in range(2):
            with Store(self.path) as store:
                self.assertIsNone(store.session_info(session)['deleted_at'])
                self.assertEqual([s['id'] for s in store.desktop_sessions()], [session])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_v16_upgrade_adds_delegation_snapshots_and_preserves_sessions(self):
        legacy_v1(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            for number, steps in MIGRATIONS:
                if number <= 16:
                    for statement in steps:
                        db.execute(statement)
            db.execute('PRAGMA user_version=16')
            db.commit()
        self.assertEqual(columns(self.path, 'delegation_snapshots'), set())
        store = Store(self.path)
        try:
            self.assertEqual(store.db.execute('SELECT id FROM sessions').fetchone()[0], 'old')
            self.assertEqual(columns(self.path, 'delegation_snapshots'),
                             {'delegation_id', 'kind', 'content'})
            self.assertEqual(version(self.path), SCHEMA_VERSION)
        finally:
            store.close()

    def test_failed_step_rolls_back_the_whole_upgrade(self):
        legacy_v1(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            # A stray column makes the v6 step (ADD COLUMN title) fail after v2..v5 ran.
            db.execute('ALTER TABLE sessions ADD COLUMN title TEXT')
            db.commit()
        with self.assertRaises(sqlite3.OperationalError):
            Store(self.path)
        self.assertEqual(version(self.path), 1)
        self.assertNotIn('workspace_kind', columns(self.path, 'sessions'))
        self.assertNotIn('persona_id', columns(self.path, 'sessions'))
        self.assertNotIn('metadata_json', columns(self.path, 'artifacts'))

    def test_open_waiting_on_a_concurrent_upgrade_does_not_reapply_steps(self):
        legacy_v1(self.path)
        upgrader = sqlite3.connect(self.path, isolation_level=None)
        upgrader.execute('PRAGMA journal_mode=WAL')
        upgrader.execute('BEGIN IMMEDIATE')
        for _, steps in MIGRATIONS:
            for statement in steps:
                upgrader.execute(statement)
        for statement in ADDITIVE:
            upgrader.execute(statement)
        upgrader.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        outcome = {}

        def open_store():
            try:
                with Store(self.path) as store:
                    outcome['version'] = store.db.execute('PRAGMA user_version').fetchone()[0]
                    outcome['session'] = store.session_info('old')['last_seq']
            except BaseException as exc:  # reported through the main thread
                outcome['error'] = exc

        worker = threading.Thread(target=open_store)
        worker.start()
        time.sleep(0.5)  # worker has read the committed v1 snapshot and is waiting for the lock
        upgrader.execute('COMMIT')
        upgrader.close()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertNotIn('error', outcome, outcome.get('error'))
        self.assertEqual((outcome['version'], outcome['session']), (SCHEMA_VERSION, 7))

    def test_newer_schema_is_refused_without_changes(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE sessions (id TEXT)')
            db.execute(f'PRAGMA user_version={SCHEMA_VERSION + 1}')
            db.commit()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'Unsupported schema version'):
            Store(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(version(self.path), SCHEMA_VERSION + 1)
        self.assertEqual(columns(self.path, 'sessions'), {'id'})
        self.assertEqual(columns(self.path, 'session_access'), set())

    def test_unversioned_database_with_tables_is_refused(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE unrelated (x)')
            db.commit()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'Unversioned database'):
            Store(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(columns(self.path, 'sessions'), set())

    def test_incompatible_databases_are_refused_without_mutating_journal_mode_or_bytes(self):
        cases = (
            ('unversioned_table', 0, 'CREATE TABLE unrelated (payload TEXT)', 'Unversioned database'),
            ('unversioned_view', 0, 'CREATE VIEW unrelated_view AS SELECT 1 AS x', 'Unversioned database'),
            ('future_version', SCHEMA_VERSION + 1, 'CREATE TABLE saved (payload TEXT)', 'Unsupported schema version'),
            ('negative_version', -1, 'CREATE TABLE saved (payload TEXT)', 'Unsupported schema version'),
        )
        for label, ver, ddl, rw_regex in cases:
            for mode in ('delete', 'wal'):
                for read_only in (False, True):
                    with self.subTest(case=label, mode=mode, read_only=read_only):
                        db_path = Path(self.tmp.name) / f'{label}-{mode}-{read_only}.db'
                        with closing(sqlite3.connect(db_path, isolation_level=None)) as db:
                            db.execute(f'PRAGMA journal_mode={mode}')
                            db.execute(ddl)
                            if 'TABLE' in ddl:
                                db.execute(f"INSERT INTO {ddl.split()[2]} VALUES ('keep')")
                            db.execute(f'PRAGMA user_version={ver}')
                        before_bytes = db_path.read_bytes()
                        with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as ro:
                            before_mode = ro.execute('PRAGMA journal_mode').fetchone()[0]
                            before_dump = tuple(ro.iterdump())
                        expected_regex = 'Unsupported schema version' if read_only else rw_regex
                        with self.assertRaisesRegex(ValueError, expected_regex):
                            Store(db_path, read_only=read_only)
                        self.assertEqual(db_path.read_bytes(), before_bytes)
                        with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as ro:
                            self.assertEqual(ro.execute('PRAGMA journal_mode').fetchone()[0], before_mode)
                            self.assertEqual(ro.execute('PRAGMA user_version').fetchone()[0], ver)
                            self.assertEqual(tuple(ro.iterdump()), before_dump)
                        if mode == 'delete':
                            self.assertFalse(Path(str(db_path) + '-wal').exists())
                            self.assertFalse(Path(str(db_path) + '-shm').exists())

    def test_concurrent_future_schema_init_is_refused_under_write_lock(self):
        # Create an empty initialized WAL database so Store passes precheck on the
        # committed v0 empty snapshot, then hits the authoritative recheck inside migrate().
        future_opener = sqlite3.connect(self.path, isolation_level=None)
        future_opener.execute('PRAGMA journal_mode=WAL')
        future_opener.execute('BEGIN IMMEDIATE')
        future_opener.execute('CREATE TABLE future_table (id TEXT PRIMARY KEY)')
        future_opener.execute(f'PRAGMA user_version={SCHEMA_VERSION + 1}')
        outcome = {}

        def open_store():
            try:
                with Store(self.path):
                    outcome['opened'] = True
            except BaseException as exc:
                outcome['error'] = exc

        worker = threading.Thread(target=open_store)
        worker.start()
        time.sleep(0.3)
        future_opener.execute('COMMIT')
        future_opener.close()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertIsInstance(outcome.get('error'), ValueError)
        self.assertIn('Unsupported schema version', str(outcome['error']))
        self.assertEqual(version(self.path), SCHEMA_VERSION + 1)
        self.assertEqual(columns(self.path, 'future_table'), {'id'})
        self.assertEqual(columns(self.path, 'sessions'), set())

    def test_message_migration_preserves_approval_foreign_keys_and_receipts(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations

        with patch.object(migrations, 'SCHEMA_VERSION', 7), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 7)):
            with Store(self.path) as store:
                session = store.create_session(Path(self.tmp.name))
                receipt = store.accept(session, None, 'task', {'text': 'original'}, 'old-input')
                store.db.execute("INSERT INTO runs VALUES ('r',?,NULL,'running',NULL,'{}','date')", (session,))
                store.db.execute("INSERT INTO steps VALUES ('s','r',0,'{}','completed',NULL)")
                store.db.execute("INSERT INTO calls VALUES ('c','s',0,'provider','tool','1','{}','hash',"
                                 "'planned','none',NULL,NULL,NULL)")
                store.db.execute("INSERT INTO approvals VALUES ('a','c','binding','1','date','approved','old-input')")
                store.db.execute("INSERT INTO desktop_receipts VALUES ('receipt','fingerprint','{}')")
                original = tuple(store.db.execute("SELECT * FROM approvals").fetchone())
        self.assertEqual(version(self.path), 7)
        with Store(self.path) as store:
            self.assertEqual(tuple(store.db.execute('SELECT * FROM approvals').fetchone()), original)
            self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(store.accept(session, None, 'task', {'text': 'original'}, 'old-input'), receipt)
            self.assertEqual(store.db.execute('SELECT count(*) FROM desktop_receipts').fetchone()[0], 1)
            self.assertEqual(store.accept(session, 'r', 'message', {'text': 'new'}).kind, 'message')
        with Store(self.path) as store:
            self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def legacy_v10(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        with patch.object(migrations, 'SCHEMA_VERSION', 10), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 10)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
                receipt = store.enqueue(session, 'preserved task')
                return session, receipt

    def test_v10_delegation_upgrade_preserves_inputs_and_is_repeatable(self):
        session, receipt = self.legacy_v10()
        self.assertEqual(version(self.path), 10)
        for _ in range(2):
            with Store(self.path) as store:
                self.assertEqual(store.input(session, receipt.input_id)['state'], 'queued')
                self.assertEqual(store.db.execute('SELECT count(*) FROM delegations').fetchone()[0], 0)
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_failed_v11_ddl_rolls_back_prior_tables_and_version(self):
        self.legacy_v10()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE delegation_attempts (sentinel TEXT)')
            db.commit()
        with self.assertRaises(sqlite3.OperationalError):
            Store(self.path)
        self.assertEqual(version(self.path), 10)
        with closing(sqlite3.connect(self.path)) as db:
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('delegations', names)
            self.assertNotIn('delegation_inputs', names)
            self.assertEqual(columns(self.path, 'delegation_attempts'), {'sentinel'})

    def legacy_v11(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        with patch.object(migrations, 'SCHEMA_VERSION', 11), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 11)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
                receipt = store.enqueue(session, 'preserved through mailbox upgrade')
                return session, receipt

    def test_v11_mailbox_upgrade_preserves_inputs_and_reopens(self):
        session, receipt = self.legacy_v11()
        self.assertEqual(version(self.path), 11)
        for _ in range(2):
            with Store(self.path) as store:
                self.assertEqual(store.input(session, receipt.input_id)['state'], 'queued')
                self.assertEqual(store.db.execute('SELECT count(*) FROM mailbox_envelopes').fetchone()[0], 0)
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_failed_v12_index_rolls_back_table_and_version(self):
        self.legacy_v11()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE mailbox_by_target (sentinel TEXT)')
            db.commit()
        with self.assertRaises(sqlite3.OperationalError):
            Store(self.path)
        self.assertEqual(version(self.path), 11)
        with closing(sqlite3.connect(self.path)) as db:
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('mailbox_envelopes', names)
            self.assertEqual(columns(self.path, 'mailbox_by_target'), {'sentinel'})

    def test_v15_run_history_index_upgrade_preserves_latest_and_uses_index(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        with patch.object(migrations, 'SCHEMA_VERSION', 15), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 15)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
                empty = store.create_session(self.tmp.name)
                store.enqueue(session, 'old')
                first = store.claim_next(session).run_id
                store.finish(first, 'completed', 'done')
                store.enqueue(session, 'latest')
                last = store.claim_next(session).run_id
                store.finish(last, 'completed', 'done')
        self.assertEqual(version(self.path), 15)
        for _ in range(2):
            with Store(self.path) as store:
                queries = []
                store.db.set_trace_callback(queries.append)
                rows = {r['id']: r for r in store.session_summaries()}
                store.db.set_trace_callback(None)
                self.assertEqual(rows[session]['last_run'], last)
                self.assertEqual(rows[session]['last_run_status'], 'completed')
                self.assertIsNone(rows[empty]['last_run'])
                sql = next(q for q in queries if 'AS last_run' in q)
                plan = [r[3] for r in store.db.execute('EXPLAIN QUERY PLAN ' + sql)]
                self.assertTrue(any('runs_by_session' in r for r in plan), plan)
                self.assertFalse(any(r.startswith('SCAN r') for r in plan), plan)
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_v26_upgrade_adds_skipped_large_and_workspace_invalidations(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        with patch.object(migrations, 'SCHEMA_VERSION', 26), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 26)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
                ws = str(Path(self.tmp.name).resolve())
                store.db.execute(
                    "INSERT INTO file_checkpoints VALUES ('cp1', ?, NULL, 'start', ?, '{}', '[]', 'now')",
                    (session, ws),
                )
                store.db.execute(
                    "INSERT INTO file_checkpoints VALUES ('cp_err', ?, NULL, 'start', ?, '{}', '[\"x:snapshot_limit\"]', 'now')",
                    (session, ws),
                )
                store.db.execute(
                    "INSERT INTO file_restore_plans VALUES ('plan1', ?, 'cp1', '{\"target\":\"cp1\",\"current\":{},\"changes\":[]}', 'preview', 'now')",
                    (session,),
                )
        self.assertEqual(version(self.path), 26)
        self.assertNotIn('skipped_large_json', columns(self.path, 'file_checkpoints'))
        for _ in range(2):
            with Store(self.path) as store:
                self.assertIn('skipped_large_json', columns(self.path, 'file_checkpoints'))
                row = store.db.execute(
                    "SELECT skipped_large_json, errors_json FROM file_checkpoints WHERE id='cp1'"
                ).fetchone()
                self.assertEqual((row[0], row[1]), ('[]', '["legacy_skipped_large_unrecorded"]'))
                err_row = store.db.execute(
                    "SELECT errors_json FROM file_checkpoints WHERE id='cp_err'"
                ).fetchone()
                self.assertEqual(err_row[0], '["x:snapshot_limit"]')
                plan_row = store.db.execute(
                    "SELECT state FROM file_restore_plans WHERE id='plan1'"
                ).fetchone()
                self.assertEqual(plan_row[0], 'expired')
                self.assertEqual(
                    columns(self.path, 'workspace_file_invalidations'),
                    {'id', 'workspace', 'source_session_id', 'details_json', 'created_at'},
                )
                self.assertEqual(
                    columns(self.path, 'session_workspace_invalidations'),
                    {'session_id', 'last_invalidation_id'},
                )
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_v27_upgrade_invalidates_ambiguous_empty_checkpoints_and_preserves_known_large(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations
        with patch.object(migrations, 'SCHEMA_VERSION', 27), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 27)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
                ws = str(Path(self.tmp.name).resolve())
                # Could have come from v26 -> v27 DEFAULT '[]' backfill.
                store.db.execute(
                    "INSERT INTO file_checkpoints "
                    "(id, session_id, run_id, phase, workspace, manifest_json, errors_json, created_at, skipped_large_json) "
                    "VALUES ('cp_empty', ?, NULL, 'start', ?, '{}', '[]', 'now', '[]')",
                    (session, ws),
                )
                # Definitely captured by v27+ with explicit skipped_large_json.
                store.db.execute(
                    "INSERT INTO file_checkpoints "
                    "(id, session_id, run_id, phase, workspace, manifest_json, errors_json, created_at, skipped_large_json) "
                    "VALUES ('cp_large', ?, NULL, 'start', ?, '{}', '[]', 'now', '[\"big.bin\"]')",
                    (session, ws),
                )
                store.db.execute(
                    "INSERT INTO file_restore_plans VALUES "
                    "('plan_empty', ?, 'cp_empty', "
                    "'{\"target\":\"cp_empty\",\"current\":{},\"current_skipped_large\":[],\"target_skipped_large\":[],\"changes\":[]}', "
                    "'preview', 'now')",
                    (session,),
                )
                store.db.execute(
                    "INSERT INTO file_restore_plans VALUES "
                    "('plan_large', ?, 'cp_large', "
                    "'{\"target\":\"cp_large\",\"current\":{},\"current_skipped_large\":[],\"target_skipped_large\":[\"big.bin\"],\"changes\":[]}', "
                    "'preview', 'now')",
                    (session,),
                )
        self.assertEqual(version(self.path), 27)
        for _ in range(2):
            with Store(self.path) as store:
                self.assertEqual(
                    store.db.execute("SELECT errors_json FROM file_checkpoints WHERE id='cp_empty'").fetchone()[0],
                    '["legacy_skipped_large_unrecorded"]',
                )
                self.assertEqual(
                    store.db.execute("SELECT errors_json FROM file_checkpoints WHERE id='cp_large'").fetchone()[0],
                    '[]',
                )
                self.assertEqual(
                    store.db.execute("SELECT state FROM file_restore_plans WHERE id='plan_empty'").fetchone()[0],
                    'expired',
                )
                self.assertEqual(
                    store.db.execute("SELECT state FROM file_restore_plans WHERE id='plan_large'").fetchone()[0],
                    'preview',
                )
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_v28_upgrade_adds_session_context_state_and_readonly_pre29_degrades_cleanly(self):
        from unittest.mock import patch
        import nova.store.migrations as migrations

        with patch.object(migrations, 'SCHEMA_VERSION', 28), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 28)):
            with Store(self.path) as store:
                session = store.create_session(self.tmp.name)
        self.assertEqual(version(self.path), 28)
        self.assertEqual(columns(self.path, 'session_context_state'), set())

        # Read-only Store opening a v28 DB before v29 migration must degrade cleanly to {}.
        with Store(self.path, read_only=True) as ro_store:
            self.assertEqual(ro_store.context_runtime_state(session), {})
            ro_store.save_context_runtime_state(session, {'view': {'checkpoint_version': 0}})

        for _ in range(2):
            with Store(self.path) as store:
                self.assertEqual(
                    columns(self.path, 'session_context_state'),
                    {'session_id', 'state_json', 'updated_at'},
                )
                store.save_context_runtime_state(session, {
                    'view': {'checkpoint_version': 2, 'pruned_call_ids': ['c2', 'c1'], 'superseded_call_ids': ['c1', 'stray']},
                    'calibration': {'meter': 'anthropic', 'result_view': 'compact', 'model_id': 'claude', 'meter_scale': 1.35, 'usage_samples': 3},
                    'cache': {'last_activity_epoch': 1700000000.5, 'last_model_id': 'claude', 'cache_observed': True, 'last_cached_tokens': 1200},
                })
                loaded = store.context_runtime_state(session)
                self.assertEqual(loaded['view']['pruned_call_ids'], ['c1', 'c2'])
                self.assertEqual(loaded['view']['superseded_call_ids'], ['c1'])
                self.assertAlmostEqual(loaded['calibration']['meter_scale'], 1.35, places=4)
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(version(self.path), SCHEMA_VERSION)

    def test_migration_targets_are_strictly_increasing(self):
        targets = [target for target, _ in MIGRATIONS]
        self.assertEqual(targets, sorted(set(targets)))
        self.assertEqual(targets[-1], SCHEMA_VERSION)


def _seed_historical_db(path: Path, workspace: Path, target_version: int, *, include_additive: bool = True):
    """Build an authentic historical state.db at target_version with one completed session/run."""
    import json
    from datetime import datetime, timezone

    raw = FIXTURE.read_text(encoding='utf-8')
    v1_sql = raw.replace(',\n  project_rules_path TEXT', '').replace(WORKSPACE, '')
    v1_sql = v1_sql.replace('PRAGMA user_version = 3;', 'PRAGMA user_version = 1;')
    ts = datetime.now(timezone.utc).isoformat()
    sid = f'sessv{target_version:02d}'
    rid = f'runv{target_version:02d}'
    iid = f'inpv{target_version:02d}'
    stid = f'stepv{target_version:02d}'
    cid = f'callv{target_version:02d}'
    prompt_text = f'Historical task v{target_version}'

    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript(v1_sql)
        cur = 1
        for ver, stmts in MIGRATIONS:
            if ver <= target_version:
                for stmt in stmts:
                    db.execute(stmt)
                cur = ver
        assert cur == target_version
        db.execute(f'PRAGMA user_version={int(target_version)}')
        if include_additive:
            for stmt in ADDITIVE:
                db.execute(stmt)

        scols = {row[1] for row in db.execute("PRAGMA table_info('sessions')")}
        sess_cols = ['id', 'workspace', 'created_at', 'last_seq']
        sess_vals = [sid, str(workspace.resolve()), ts, 3]
        if 'updated_at' in scols:
            sess_cols.append('updated_at')
            sess_vals.append(ts)
        if 'task_preview' in scols:
            sess_cols.append('task_preview')
            sess_vals.append(prompt_text)
        ph = ','.join('?' for _ in sess_cols)
        db.execute(f"INSERT INTO sessions({','.join(sess_cols)}) VALUES ({ph})", tuple(sess_vals))

        db.execute(
            "INSERT INTO runs(id,session_id,parent_run_id,status,end_reason,config_json,created_at) "
            "VALUES (?, ?, NULL, 'completed', 'completed', '{}', ?)",
            (rid, sid, ts),
        )
        db.execute(
            "INSERT INTO inputs(id,session_id,run_id,kind,payload_json,state,accepted_seq,applied_seq) "
            "VALUES (?, ?, ?, 'task', ?, 'applied', 1, 1)",
            (iid, sid, rid, json.dumps({'text': prompt_text})),
        )
        req_payload = json.dumps({
            'model': {'profile_id': 'demo'},
            'messages': [{'role': 'user', 'content': {'text': prompt_text}}],
            'tools': [],
        })
        db.execute(
            "INSERT INTO steps(id,run_id,ordinal,request_json,state,usage_json) "
            "VALUES (?, ?, 1, ?, 'completed', ?)",
            (stid, rid, req_payload, json.dumps({'prompt_tokens': 10, 'completion_tokens': 5})),
        )
        db.execute(
            "INSERT INTO messages(id,session_id,run_id,step_id,seq,role,content_json,interrupted) "
            "VALUES (?, ?, ?, NULL, 1, 'user', ?, 0)",
            (f'm1_{target_version}', sid, rid, json.dumps({'text': prompt_text})),
        )
        db.execute(
            "INSERT INTO messages(id,session_id,run_id,step_id,seq,role,content_json,interrupted) "
            "VALUES (?, ?, ?, ?, 2, 'assistant', ?, 0)",
            (f'm2_{target_version}', sid, rid, stid, json.dumps({'text': f'Answer v{target_version}'})),
        )
        db.execute(
            "INSERT INTO calls(id,step_id,ordinal,provider_call_id,tool_name,tool_version,"
            "args_json,args_hash,state,effect,intent_seq,result_seq,result_json) "
            "VALUES (?, ?, 1, 'pc1', 'echo', '1', '{}', 'h1', 'succeeded', 'none', 2, 3, '{}')",
            (cid, stid),
        )
        db.execute(
            "INSERT INTO events(session_id,seq,run_id,kind,payload_json,created_at) VALUES (?, 1, ?, 'message', '{}', ?)",
            (sid, rid, ts),
        )
        db.execute(
            "INSERT INTO events(session_id,seq,run_id,kind,payload_json,created_at) VALUES (?, 2, ?, 'message', '{}', ?)",
            (sid, rid, ts),
        )
        db.execute(
            "INSERT INTO events(session_id,seq,run_id,kind,payload_json,created_at) VALUES (?, 3, ?, 'run_ended', '{}', ?)",
            (sid, rid, ts),
        )
    return sid, rid, prompt_text


class ReadOnlySchemaCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _run_cli(self, home: Path, argv: list[str]):
        import contextlib
        import io
        from nova.app import main

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = main(['--home', str(home), *argv])
        return rc, stdout.getvalue(), stderr.getvalue()

    def test_readonly_cli_matrix_across_schema_boundaries_preserves_bytes_and_upgrades_cleanly(self):
        import hashlib
        import json
        from nova.store.capabilities import LIFECYCLE_MIN_VERSION, SchemaUpgradeRequiredError

        cases = (
            (1, False),
            (4, False),
            (5, True),
            (10, True),
            (11, True),
            (13, True),
            (14, True),
            (17, True),
            (18, True),
            (19, True),
            (20, True),
            (29, True),
            (30, True),
            (SCHEMA_VERSION, True),
        )
        for ver, include_additive in cases:
            with self.subTest(version=ver, include_additive=include_additive):
                home = self.root / f'home_v{ver}_{int(include_additive)}'
                home.mkdir()
                db_path = home / 'state.db'
                sid, _rid, prompt_text = _seed_historical_db(
                    db_path, self.ws, ver, include_additive=include_additive,
                )
                self.assertEqual(version(db_path), ver)
                before_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()

                pure_ro_commands = (
                    ['sessions'],
                    ['inspect'],
                    ['request', '--session', sid],
                    ['session', 'export', sid],
                    ['session', 'journal', '--format', 'json'],
                    ['session', 'trash'],
                    ['records', 'status'],
                    ['records', 'verify'],
                    ['records', 'archive'],
                    ['project', 'list', '--workspace', str(self.ws)],
                    ['project', 'show', '--session', sid],
                )
                for cmd in pure_ro_commands:
                    rc, out, err = self._run_cli(home, cmd)
                    self.assertEqual(rc, 0, f'v{ver} {cmd} failed: {err}')
                    self.assertNotIn('OperationalError', err)
                    self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before_hash, cmd)
                    self.assertEqual(version(db_path), ver, cmd)
                    if cmd[0] == 'sessions':
                        body = json.loads(out)
                        self.assertTrue(body['read_only'])
                        self.assertEqual([s['id'] for s in body['sessions']], [sid])
                        self.assertEqual(body['sessions'][0]['task_preview'], prompt_text)
                    elif cmd[0] == 'inspect':
                        body = json.loads(out)
                        self.assertEqual([s['id'] for s in body['sessions']], [sid])
                    elif cmd[:2] == ['session', 'export']:
                        self.assertIn(prompt_text, out)
                        self.assertIn(f'Answer v{ver}', out)
                    elif cmd[:2] == ['session', 'journal']:
                        body = json.loads(out)
                        self.assertEqual(body['total_runs'], 1)
                    elif cmd[:2] == ['session', 'trash']:
                        self.assertEqual(json.loads(out), {'deleted': []})
                    elif cmd[:2] == ['records', 'status']:
                        body = json.loads(out)
                        self.assertEqual(body['lifecycle']['active_sessions_count'], 1)
                        self.assertEqual(body['lifecycle']['trash_sessions_count'], 0)
                    elif cmd[:2] == ['records', 'verify']:
                        self.assertFalse(json.loads(out)['restored'])
                    elif cmd[:2] == ['records', 'archive']:
                        self.assertFalse(json.loads(out)['applied'])
                    elif cmd[:2] == ['project', 'list']:
                        self.assertEqual(json.loads(out), [])
                    elif cmd[:2] == ['project', 'show']:
                        self.assertIsNone(json.loads(out))

                maintenance_dry_runs = (
                    ['session', 'purge', sid, '--force'],
                    ['session', 'archive-cold', sid],
                    ['records', 'skeletonize'],
                    ['records', 'maintain'],
                    ['records', 'gc'],
                    ['records', 'gc-checkpoints'],
                )
                for cmd in maintenance_dry_runs:
                    rc, out, err = self._run_cli(home, cmd)
                    self.assertNotIn('OperationalError', err)
                    self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before_hash, cmd)
                    self.assertEqual(version(db_path), ver, cmd)
                    if ver < LIFECYCLE_MIN_VERSION:
                        self.assertEqual(rc, 1, f'v{ver} {cmd} should refuse before v{LIFECYCLE_MIN_VERSION}')
                        self.assertIn('SchemaUpgradeRequiredError', err)
                        self.assertIn(f'v{LIFECYCLE_MIN_VERSION}+', err)
                        self.assertIn('nova recover', err)
                    else:
                        self.assertEqual(rc, 0, f'v{ver} {cmd} failed: {err}')
                        self.assertFalse(json.loads(out)['applied'])

                # Verify direct read-only Store API calls also stay free of OperationalError.
                with Store(db_path, read_only=True) as ro:
                    self.assertEqual(len(ro.visible_message_rows(sid)), 2)
                    self.assertEqual([s['id'] for s in ro.desktop_sessions_page()['sessions']], [sid])
                    self.assertEqual(ro.unresolved_reviews(sid), [])
                    self.assertEqual(ro.deleted_sessions(), [])
                    self.assertEqual(ro.active_sessions_with_main_model(), [])
                    self.assertEqual(ro.active_sessions_without_main_model(), [sid])
                    self.assertFalse(ro.is_child_delegation_session(sid))
                    self.assertFalse(ro.has_session_delegations(sid))
                    self.assertIsNone(ro.session_delegation(sid))
                    self.assertIsNone(ro.session_project(sid))
                    self.assertEqual(ro.context_runtime_state(sid), {})
                    self.assertEqual(ro.usage_rollup_rows(), [])
                    if ver < LIFECYCLE_MIN_VERSION:
                        with self.assertRaises(SchemaUpgradeRequiredError):
                            ro.run_maintenance(apply=False)
                self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before_hash)

                # Writable upgrade to current schema must preserve data and enable all 17 commands.
                with Store(db_path) as upgraded:
                    self.assertEqual(upgraded.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                    self.assertEqual(upgraded.db.execute('PRAGMA foreign_key_check').fetchall(), [])
                    summary = upgraded.session_summaries()[0]
                    self.assertEqual(summary['id'], sid)
                    self.assertEqual(summary['task_preview'], prompt_text)
                self.assertEqual(version(db_path), SCHEMA_VERSION)

                upgraded_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()
                for cmd in pure_ro_commands + maintenance_dry_runs:
                    rc, _out, err = self._run_cli(home, cmd)
                    self.assertEqual(rc, 0, f'post-upgrade v{ver} {cmd} failed: {err}')
                    self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), upgraded_hash, cmd)

    def test_readonly_v14_project_show_without_work_reviews_degrades_cleanly(self):
        import hashlib
        import json

        home = self.root / 'home_v14_project'
        home.mkdir()
        db_path = home / 'state.db'
        sid, _rid, _prompt = _seed_historical_db(db_path, self.ws, 14)
        with closing(sqlite3.connect(db_path)) as db:
            db.execute(
                "INSERT INTO projects(id,workspace,goal,criteria_json,constraints_text,version,control,created_at) "
                "VALUES ('p1', ?, 'Ship v14', '[\"done\"]', '', 1, 'active', '2026-01-01T00:00:00Z')",
                (str(self.ws.resolve()),),
            )
            db.execute("INSERT INTO session_projects(session_id, project_id) VALUES (?, 'p1')", (sid,))
            db.commit()

        before_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()
        rc_list, out_list, err_list = self._run_cli(home, ['project', 'list', '--workspace', str(self.ws)])
        self.assertEqual(rc_list, 0, err_list)
        self.assertEqual([p['id'] for p in json.loads(out_list)], ['p1'])

        rc_show, out_show, err_show = self._run_cli(home, ['project', 'show', '--session', sid])
        self.assertEqual(rc_show, 0, err_show)
        summary = json.loads(out_show)
        self.assertEqual(summary['project']['id'], 'p1')
        self.assertEqual(summary['reviews'], [])
        self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before_hash)
        self.assertEqual(version(db_path), 14)

    def test_capabilities_discover_external_automation_tables_on_writable_store(self):
        from nova.automation.repository import Repository

        db_path = self.root / 'auto_caps.db'
        with Store(db_path) as store:
            self.assertFalse(store.capabilities.automation_tasks)
            self.assertFalse(store.capabilities.automation_instances)
            Repository(store)
            self.assertTrue(store.capabilities.automation_tasks)
            self.assertTrue(store.capabilities.automation_instances)
            clauses = store._active_root_session_clauses()
            self.assertTrue(any('automation_tasks' in c for c in clauses))


if __name__ == '__main__':
    unittest.main()
