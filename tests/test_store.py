import tempfile
import unittest
from pathlib import Path

from nova.store.sqlite import Store


class StoreTests(unittest.TestCase):
    def test_commit_notifications_follow_outer_commit_and_savepoint_rollback(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            published = []
            with store.transaction():
                store.after_commit(lambda: published.append('outer'))
                with self.assertRaisesRegex(ValueError, 'rollback savepoint'):
                    with store.transaction():
                        store.after_commit(lambda: published.append('discarded'))
                        raise ValueError('rollback savepoint')
                with store.transaction():
                    store.after_commit(lambda: published.append('inner'))
                self.assertEqual([], published)
            self.assertEqual(['outer', 'inner'], published)
            with self.assertRaisesRegex(ValueError, 'rollback outer'):
                with store.transaction():
                    store.after_commit(lambda: published.append('discarded outer'))
                    raise ValueError('rollback outer')
            self.assertEqual(['outer', 'inner'], published)
            with self.assertRaisesRegex(RuntimeError, 'requires Store.transaction'):
                store.after_commit(lambda: None)
            store.db.execute('BEGIN')
            try:
                with self.assertRaisesRegex(RuntimeError, 'enclosing Store.transaction'):
                    store.create_session(Path(directory))
            finally:
                store.db.execute('ROLLBACK')

    def test_event_subscriptions_publish_only_committed_events_and_unsubscribe(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            events = []
            unsubscribe = store.subscribe_events(lambda s, seq: events.append((s, seq)))
            before = store.latest_event_seq(session)
            with store.transaction():
                store.enqueue(session, 'committed')
                with self.assertRaises(ValueError):
                    with store.transaction():
                        store.enqueue(session, 'rolled back savepoint')
                        raise ValueError('rollback')
                self.assertEqual(events, [])
            self.assertEqual(events, [(session, seq) for seq in
                                      range(before + 1, store.latest_event_seq(session) + 1)])
            events.clear()
            with self.assertRaises(ValueError):
                with store.transaction():
                    store.enqueue(session, 'rolled back outer')
                    raise ValueError('rollback')
            self.assertEqual(events, [])
            with store.transaction():
                store.enqueue(session, 'unsubscribe before commit')
                unsubscribe()
            self.assertEqual(events, [])
            store.enqueue(session, 'unsubscribed')
            self.assertEqual(events, [])

    def test_v5_title_migration_preserves_existing_session(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.db'
            with Store(path) as store:
                session = store.create_session(directory)
                store.enqueue(session, 'preserve me')
            from contextlib import closing
            with closing(sqlite3.connect(path)) as db:
                # Remove post-v5 project, lifecycle & scale objects before simulating the old schema.
                for trig in ('trg_delegations_origin_session', 'trg_events_session_updated_at',
                             'trg_events_session_updated_at_upd', 'trg_inputs_session_task_preview',
                             'trg_steps_usage_dirty_insert_old_run', 'trg_steps_usage_dirty_update',
                             'trg_steps_usage_dirty_delete'):
                    db.execute('DROP TRIGGER IF EXISTS ' + trig)
                for idx in ('sessions_deleted_at', 'sessions_pinned_at', 'sessions_active_updated',
                            'delegations_by_origin_session', 'events_by_session_kind_seq',
                            'inputs_queued_by_session', 'inputs_by_session_state',
                            'approvals_pending_by_call', 'calls_unknown_any',
                            'messages_by_session', 'inputs_by_session',
                            'file_checkpoints_by_session', 'file_restore_plans_by_session'):
                    db.execute('DROP INDEX IF EXISTS ' + idx)
                for table in ('session_usage_buckets', 'session_usage_state',
                              'usage_rollups', 'session_workspace_invalidations', 'workspace_file_invalidations',
                              'request_blobs', 'history_fts_state', 'history_fts', 'history_fts_meta',
                              'project_codegraph', 'work_reviews', 'work_artifacts', 'session_projects',
                              'project_changes', 'work_dependencies', 'work_attempts',
                              'work_items', 'projects'):
                    db.execute('DROP TABLE ' + table)
                db.execute('ALTER TABLE file_checkpoints DROP COLUMN released_at')
                db.execute('ALTER TABLE file_checkpoints DROP COLUMN skipped_large_json')
                db.execute('DROP INDEX desktop_receipts_created')
                db.execute('DROP INDEX events_by_kind_run')
                db.execute('ALTER TABLE desktop_receipts DROP COLUMN created_at')
                db.execute('DROP TABLE session_delegation_settings')
                db.execute('DROP TABLE mailbox_envelopes')
                db.execute('DROP TABLE delegation_attempts')
                db.execute('DROP TABLE delegation_inputs')
                db.execute('DROP TABLE delegations')
                db.execute('DROP TABLE input_request_receipts')
                db.execute('DROP TABLE input_messages')
                db.execute('ALTER TABLE calls DROP COLUMN receipt_json')
                db.execute('ALTER TABLE sessions DROP COLUMN updated_at')
                db.execute('ALTER TABLE sessions DROP COLUMN task_preview')
                db.execute('ALTER TABLE sessions DROP COLUMN cold_archive_path')
                db.execute('ALTER TABLE sessions DROP COLUMN skeletonized_at')
                db.execute('ALTER TABLE sessions DROP COLUMN pinned_at')
                db.execute('ALTER TABLE sessions DROP COLUMN title')
                db.execute('ALTER TABLE sessions DROP COLUMN deleted_at')
                db.execute('DROP INDEX runs_by_session')
                db.execute('PRAGMA user_version=5')
                db.commit()
            with Store(path) as store:
                self.assertIsNone(store.session_info(session)['title'])
                self.assertIsNone(store.session_info(session)['deleted_at'])
                self.assertIn('preserve me', store.inputs(session)[0]['payload_json'])
                from nova.store.migrations import SCHEMA_VERSION
                self.assertEqual(store.db.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
                store.rename_session(session, 'Migrated')
            with Store(path) as store:
                self.assertEqual(store.session_info(session)['title'], 'Migrated')

    def test_targeted_claim_and_cancel_are_scoped_and_durable(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            other = store.create_session(directory)
            first = store.enqueue(session, 'first')
            target = store.enqueue(session, 'target')
            cancelled = store.enqueue(session, 'cancel me')
            with self.assertRaises(ValueError):
                store.claim_next(other, target.input_id)
            store.cancel_input(session, cancelled.input_id)
            self.assertEqual(store.input(session, cancelled.input_id)['state'], 'rejected')
            # Repeating cancellation is harmless and must not create extra events.
            seq = store.sessions()[0]['last_seq']
            store.cancel_input(session, cancelled.input_id)
            self.assertEqual(store.sessions()[0]['last_seq'], seq)
            with self.assertRaises(ValueError):
                store.claim_next(session, cancelled.input_id)
            claimed = store.claim_next(session, target.input_id)
            self.assertEqual(claimed.input_id, target.input_id)
            self.assertEqual(store.input(session, first.input_id)['state'], 'queued')
            self.assertEqual(store.claim_next(session, first.input_id).status, 'busy')
            with self.assertRaises(ValueError):
                store.cancel_input(session, target.input_id)
            store.finish(claimed.run_id, 'needs_review', 'uncertain')
            store.resolve_review(session, claimed.run_id, 'checked')
            self.assertEqual(store.claim_next(session, first.input_id).status, 'claimed')

    def test_claim_next_distinguishes_empty_busy_held_and_claimed(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            self.assertEqual(store.claim_next(session).status, 'empty')
            receipt = store.enqueue(session, 'first')
            claimed = store.claim_next(session)
            self.assertEqual(claimed.status, 'claimed')
            self.assertEqual(claimed.input_id, receipt.input_id)
            self.assertEqual(store.run(claimed.run_id)['status'], 'running')
            store.enqueue(session, 'second')
            busy = store.claim_next(session)
            self.assertEqual(busy.status, 'busy')
            self.assertEqual(busy.blocking_runs, (claimed.run_id,))
            self.assertIsNone(busy.run_id)
            store.finish(claimed.run_id, 'needs_review', 'uncertain')
            blocked = store.claim_next(session)
            self.assertEqual(blocked.status, 'empty')
            self.assertEqual(blocked.blocking_runs, ())
            self.assertIsNone(blocked.run_id)
            self.assertEqual(store.inputs(session)[1]['state'], 'queued')
            store.resolve_review(session, claimed.run_id, 'verified')
            self.assertEqual(store.claim_next(session).status, 'empty')
            target = store.inputs(session)[1]['id']
            self.assertEqual(store.claim_next(session, target).status, 'claimed')

    def test_submit_claim_is_durable_and_not_reapplied(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite3'
            with Store(path) as store:
                session = store.create_session(Path(directory))
                receipt = store.enqueue(session, '统计文件', input_id='input-1')
                self.assertEqual(receipt.input_id, 'input-1')
                run = store.claim(session)
                self.assertIsNotNone(run)
                self.assertEqual(store.messages(run)[0]['content'], '统计文件')
                self.assertIsNone(store.claim(session))
            with Store(path) as store:
                self.assertEqual(store.run(run)['status'], 'running')
                self.assertEqual(len(store.inputs(session)), 1)
                self.assertEqual(store.enqueue(session, '统计文件', input_id='input-1'), receipt)


if __name__ == '__main__':
    unittest.main()
