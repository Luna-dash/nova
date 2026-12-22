"""8B-5/6 regression tests: self-contained cold archives, incremental_vacuum & watermark coordination."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import io
import json
import os
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import time
import unittest

from PIL import Image

from nova.attachments import AttachmentService
from nova.file_checkpoints import FileCheckpoints
from nova.core.types import ModelReply
from nova.request_inspection import recorded
from nova.store import archive, lifecycle
from nova.store.lifecycle import run_maintenance
from nova.store.sqlite import Store


def _make_tiny_png() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (4, 4), (30, 144, 255)).save(buf, format='PNG')
    return buf.getvalue()


_TINY_PNG = _make_tiny_png()


def _seed_session_turn(store: Store, ws: Path, *, prompt: str = 'hello', reply: str = 'world', payload_pad: int = 0):
    sid = store.create_session(str(ws))
    store.enqueue(sid, prompt)
    run_id = store.claim(sid)
    req = {
        'model': {'profile_id': 'm1'},
        'messages': [
            {'role': 'system', 'content': 'sys-' + ('s' * max(64, payload_pad))},
            {'role': 'user', 'content': prompt + ('u' * payload_pad)},
        ],
        'media': {},
    }
    step_id = store.start_step(run_id, req)
    store.commit_reply(
        step_id,
        ModelReply(
            text=reply,
            calls=(),
            usage={'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
        ),
        {},
    )
    store.finish(run_id, 'completed', 'done')
    return sid, run_id, step_id


class ColdArchiveAndVacuumTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / 'data'
        self.state_dir = self.data_dir / 'state'
        self.state_dir.mkdir(parents=True)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        (self.ws / 'app.py').write_bytes(b'print("v1")\n')
        self.store = Store(self.state_dir / 'state.db')

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_cold_archive_self_contained_with_managed_attachments_and_checkpoints_survives_gc(self):
        sid, run_id, step_id = _seed_session_turn(self.store, self.ws, payload_pad=5000)
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        att_img = att_svc.import_bytes(sid, _TINY_PNG, name='pixel.png')
        att_doc = att_svc.import_bytes(sid, b'important design note\nline 2\n', name='note.txt')
        # Also test external source_path reference stays an external ref and does not break cold archive.
        ext_file = self.ws / 'external.txt'
        ext_file.write_bytes(b'external content untouched')
        att_ext = att_svc.reference_file(sid, str(ext_file))

        cp_svc = FileCheckpoints(self.store)
        cp_svc.configure(sid, True)
        cp1 = cp_svc.capture(sid, run_id, 'before_run')
        (self.ws / 'app.py').write_bytes(b'print("v2")\n')
        cp2 = cp_svc.capture(sid, run_id, 'after_run')

        # Move step to L4 too so all storage layers are exercised together.
        archive.archive(self.store, apply=True, keep_steps=0)

        res = self.store.archive_sessions_cold(
            [sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        self.assertEqual(len(res['archived']), 1)
        info = res['archived'][0]
        self.assertEqual(info['attachments_bundled'], 2)
        # app.py v1 + app.py v2 + external.txt = 3 distinct workspace checkpoint objects.
        self.assertEqual(info['checkpoint_objects_bundled'], 3)
        bundle_path = Path(info['bundle_path'])
        self.assertTrue(bundle_path.is_file())
        self.assertTrue(tarfile.is_tarfile(bundle_path))

        # Run aggressive GC with 0s grace: wipes all unreferenced managed attachments, checkpoint blobs, L4, blobs!
        gc_res = self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)
        self.assertGreaterEqual(gc_res['attachments_orphaned'], 2)
        self.assertGreaterEqual(gc_res['checkpoint_objects_orphaned'], 3)
        self.assertEqual(list((self.state_dir / 'attachments').glob('att_*')), [])
        self.assertEqual(list((self.state_dir / 'file-checkpoints' / 'objects').iterdir()), [])
        self.assertTrue(ext_file.is_file())

        # Restore from cold bundle alone -> attachments, checkpoints, L4 request & billing must all be intact!
        restored = self.store.restore_cold_session(bundle_path)
        self.assertTrue(restored['restored'])
        self.assertEqual(restored['restored_attachments'], 2)
        self.assertEqual(restored['restored_checkpoint_objects'], 3)

        for att in (att_img, att_doc, att_ext):
            rec, modified, _ = att_svc.verify_record(sid, att['id'])
            self.assertEqual(rec['sha256'], att['sha256'])
            self.assertFalse(modified)

        got_cp1 = cp_svc.get(sid, cp1['id'])
        got_cp2 = cp_svc.get(sid, cp2['id'])
        self.assertEqual(cp_svc.blob(got_cp1['manifest']['app.py']['hash']), b'print("v1")\n')
        self.assertEqual(cp_svc.blob(got_cp2['manifest']['app.py']['hash']), b'print("v2")\n')
        self.assertIn('sys-', recorded(self.store, sid, step_id)['request']['messages'][0]['content'])
        self.assertEqual(sum(r['total_tokens'] for r in self.store.usage_rollup_rows()), 0)

    def test_auto_maintenance_cold_archive_followed_by_gc_restores_losslessly(self):
        sid, run_id, _ = _seed_session_turn(self.store, self.ws, payload_pad=1200)
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        att = att_svc.import_bytes(sid, _TINY_PNG, name='old.png')
        cp_svc = FileCheckpoints(self.store)
        cp_svc.configure(sid, True)
        cp = cp_svc.capture(sid, run_id, 'before_run')

        # Backdate events & session so automatic cold archive triggers (with warm/checkpoint pruning disabled).
        old_iso = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        with self.store.transaction():
            self.store.db.execute('UPDATE sessions SET created_at=?, updated_at=? WHERE id=?', (old_iso, old_iso, sid))
            self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?', (old_iso, sid))

        report = run_maintenance(
            self.store,
            {
                'enabled': True,
                'warm_after_days': 0,
                'trash_retention_days': 0,
                'checkpoint_max_turns': 0,
                'checkpoint_retention_days': 0,
                'cold_archive_after_days': 90,
                'max_storage_mib': 0,
            },
            data_dir=self.data_dir,
            temp_dir=self.data_dir,
            apply=True,
        )
        self.assertEqual(len(report['cold']['archived']), 1)
        bundle_path = Path(report['cold']['archived'][0]['bundle_path'])
        # Run a second GC with grace=0 (matching production elapsed grace period after auto-maintenance).
        self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)

        restored = self.store.restore_cold_session(bundle_path)
        self.assertTrue(restored['restored'])
        rec, modified, _ = att_svc.verify_record(sid, att['id'])
        self.assertEqual(rec['sha256'], att['sha256'])
        self.assertFalse(modified)
        self.assertEqual(cp_svc.blob(cp_svc.get(sid, cp['id'])['manifest']['app.py']['hash']), b'print("v1")\n')

    def test_cold_archive_fails_closed_when_managed_asset_or_l4_missing_and_rejects_incomplete_v1(self):
        sid, run_id, _ = _seed_session_turn(self.store, self.ws, payload_pad=5000)
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        att = att_svc.import_bytes(sid, _TINY_PNG, name='lost.png')
        # Delete underlying managed attachment file before cold archive -> must abort WITHOUT purging DB!
        rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att['id'],)).fetchone()[0]
        (self.state_dir / 'attachments' / rel).unlink()
        with self.assertRaisesRegex(ValueError, 'Missing managed attachment'):
            self.store.archive_sessions_cold([sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True)
        # Session MUST still exist intact in DB!
        self.assertIsNotNone(self.store.session_info(sid))

        # Restore attachment file, then test corrupt/missing L4 fails closed too.
        att_svc._write_managed_bytes(rel, att['id'], _TINY_PNG)
        archive.archive(self.store, apply=True, keep_steps=0)
        l4_files = list(archive.root(self.store).glob('*.json.gz'))
        self.assertTrue(l4_files)
        l4_files[0].unlink()
        with self.assertRaises(archive.ArchiveError):
            self.store.archive_sessions_cold([sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True)
        self.assertIsNotNone(self.store.session_info(sid))

        # Legacy v1 bundle missing managed attachment on disk must refuse false-success restore!
        sid2, _, _ = _seed_session_turn(self.store, self.ws)
        att2 = att_svc.import_bytes(sid2, _TINY_PNG, name='v1.png')
        rel2 = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att2['id'],)).fetchone()[0]
        v1_payload = {
            'version': 1,
            'root_session_id': sid2,
            'tree_session_ids': [sid2],
            'exported_at': datetime.now(timezone.utc).isoformat(),
            'rolled_up_buckets': [],
            'tables': {
                'sessions': [dict(self.store.db.execute('SELECT * FROM sessions WHERE id=?', (sid2,)).fetchone())],
                'artifacts': [dict(self.store.db.execute('SELECT * FROM artifacts WHERE session_id=?', (sid2,)).fetchone())],
            },
            'transcript_markdown': '',
        }
        v1_path = self.root / 'legacy_v1.bundle.json.gz'
        v1_path.write_bytes(gzip.compress(json.dumps(v1_payload).encode('utf-8')))
        self.store.purge_sessions([sid2], force_soft_delete_first=True, temp_dir=self.data_dir, apply=True)
        (self.state_dir / 'attachments' / rel2).unlink()
        with self.assertRaisesRegex(ValueError, 'missing required managed assets'):
            self.store.restore_cold_session(v1_path)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid2,)).fetchone())

        # Tampered v2 bundle (corrupted asset bytes) must roll back cleanly without leaving dangling DB/files.
        sid3, _, _ = _seed_session_turn(self.store, self.ws)
        att3 = att_svc.import_bytes(sid3, b'authentic bytes', name='doc.txt')
        res3 = self.store.archive_sessions_cold([sid3], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True)
        b3 = Path(res3['archived'][0]['bundle_path'])
        self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)
        # Repack tar with tampered attachment member bytes.
        tampered_path = self.root / 'tampered.bundle.json.gz'
        with tarfile.open(b3, 'r:gz') as src_tf, tarfile.open(tampered_path, 'w:gz') as dst_tf:
            for m in src_tf.getmembers():
                data = src_tf.extractfile(m).read()
                if m.name.startswith('assets/attachments/'):
                    data = b'tampered  bytes'
                nm = tarfile.TarInfo(name=m.name)
                nm.size = len(data)
                dst_tf.addfile(nm, io.BytesIO(data))
        with self.assertRaisesRegex(ValueError, 'checksum/size mismatch'):
            self.store.restore_cold_session(tampered_path)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid3,)).fetchone())
        self.assertEqual(list((self.state_dir / 'attachments').glob(f"{att3['id']}*")), [])

    def test_incremental_vacuum_reclaims_full_requested_budget(self):
        self.assertEqual(self.store.db.execute('PRAGMA auto_vacuum').fetchone()[0], 2)
        # Create ~2500 pages (~10 MiB) of table data and delete it to build a large freelist.
        self.store.db.execute('CREATE TABLE _vac_test (id INTEGER PRIMARY KEY, pad BLOB)')
        self.store.db.executemany(
            'INSERT INTO _vac_test(pad) VALUES (?)',
            [(b'x' * 3800,) for _ in range(2500)],
        )
        self.store.db.execute('DELETE FROM _vac_test')
        self.store.db.execute('DROP TABLE _vac_test')
        free_before = self.store.db.execute('PRAGMA freelist_count').fetchone()[0]
        self.assertGreaterEqual(free_before, 2000)

        gc1 = self.store.gc_storage(
            data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, reclaim_pages=1000, apply=True,
        )
        free_after_1 = self.store.db.execute('PRAGMA freelist_count').fetchone()[0]
        self.assertTrue(gc1['incremental_vacuum_ran'])
        self.assertGreaterEqual(gc1['incremental_vacuum_pages'], 990)
        self.assertGreaterEqual(free_before - free_after_1, 990)
        self.assertGreaterEqual(gc1['incremental_vacuum_bytes'], 990 * 4096)

        gc2 = self.store.gc_storage(
            data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, reclaim_pages=1000, apply=True,
        )
        free_after_2 = self.store.db.execute('PRAGMA freelist_count').fetchone()[0]
        self.assertGreaterEqual(gc2['incremental_vacuum_pages'], 990)
        self.assertGreaterEqual(free_after_1 - free_after_2, 990)

    def test_watermark_drains_freelist_before_skeletonizing_fresh_sessions(self):
        # Create 6 fresh sessions (all within warm_after_days=30, so 0 should be degraded).
        sids = []
        for idx in range(6):
            sid, _, _ = _seed_session_turn(self.store, self.ws, prompt=f'fresh-{idx}', reply=f'ans-{idx}', payload_pad=600)
            sids.append(sid)

        # Bloat state.db beyond the legal 128 MiB watermark using reclaimable free pages (~135 MiB).
        self.store.db.execute('CREATE TABLE _bloat (id INTEGER PRIMARY KEY, pad BLOB)')
        chunk = [(os.urandom(32) + b'z' * 32000,) for _ in range(256)]
        for _ in range(18):
            self.store.db.executemany('INSERT INTO _bloat(pad) VALUES (?)', chunk)
        self.store.db.execute('DROP TABLE _bloat')
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()

        st_before = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
        self.assertGreater(st_before['managed_state_bytes'], 128 * 1024 * 1024)
        self.assertGreater(st_before['free_page_bytes'], 120 * 1024 * 1024)

        report = run_maintenance(
            self.store,
            {
                'enabled': True,
                'warm_after_days': 30,
                'trash_retention_days': 14,
                'checkpoint_max_turns': 60,
                'checkpoint_retention_days': 30,
                'cold_archive_after_days': 0,
                'max_storage_mib': 128,
            },
            data_dir=self.data_dir,
            temp_dir=self.data_dir,
            apply=True,
        )
        st_after = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
        self.assertTrue(report['watermark']['triggered'])
        self.assertEqual(report['warm']['sessions'], 0)
        # Crucial invariant: 0 fresh sessions should be degraded when free pages resolve the watermark!
        self.assertEqual(report['watermark']['extra_sessions'], 0)
        self.assertGreater(report['watermark']['reclaimed_pages'], 5000)
        self.assertLessEqual(st_after['managed_state_bytes'], int(128 * 1024 * 1024 * 0.85))
        self.assertEqual(st_after['warm_sessions_count'], 0)
        self.assertEqual(self.store.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_watermark_on_legacy_auto_vacuum_zero_flags_vacuum_instead_of_pointless_degradation(self):
        # Create a legacy DB with auto_vacuum=0 (NONE) where free pages exceed the watermark cap.
        legacy_dir = self.root / 'legacy'
        legacy_state = legacy_dir / 'state'
        legacy_state.mkdir(parents=True)
        legacy_db = legacy_state / 'state.db'
        conn = sqlite3.connect(legacy_db, isolation_level=None)
        conn.execute('PRAGMA auto_vacuum=NONE')
        conn.execute('CREATE TABLE _tmp_legacy (id INTEGER PRIMARY KEY)')
        conn.execute('DROP TABLE _tmp_legacy')
        conn.close()

        with Store(legacy_db) as legacy_store:
            self.assertEqual(legacy_store.db.execute('PRAGMA auto_vacuum').fetchone()[0], 0)
            for idx in range(4):
                _seed_session_turn(legacy_store, self.ws, prompt=f'leg-{idx}', reply=f'ans-{idx}', payload_pad=600)
            legacy_store.db.execute('CREATE TABLE _bloat (id INTEGER PRIMARY KEY, pad BLOB)')
            chunk = [(b'q' * 32000,) for _ in range(256)]
            for _ in range(18):
                legacy_store.db.executemany('INSERT INTO _bloat(pad) VALUES (?)', chunk)
            legacy_store.db.execute('DROP TABLE _bloat')
            legacy_store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()

            st_before = legacy_store.storage_status(data_dir=legacy_dir, temp_dir=legacy_dir)
            self.assertGreater(st_before['managed_state_bytes'], 128 * 1024 * 1024)
            report = run_maintenance(
                legacy_store,
                {
                    'enabled': True,
                    'warm_after_days': 30,
                    'trash_retention_days': 14,
                    'checkpoint_max_turns': 60,
                    'checkpoint_retention_days': 30,
                    'cold_archive_after_days': 0,
                    'max_storage_mib': 128,
                },
                data_dir=legacy_dir,
                temp_dir=legacy_dir,
                apply=True,
            )
            self.assertTrue(report['watermark']['triggered'])
            self.assertTrue(report['watermark']['needs_full_vacuum'])
            self.assertFalse(report['watermark']['reclaim_deferred'])
            self.assertGreater(report['watermark']['remaining_free_page_bytes'], 0)
            self.assertEqual(report['watermark']['extra_sessions'], 0)
            self.assertEqual(legacy_store.storage_status(data_dir=legacy_dir, temp_dir=legacy_dir)['warm_sessions_count'], 0)

    def test_watermark_exceeding_reclaim_budget_defers_instead_of_degrading_fresh_sessions(self):
        # Reproduce P2-1: existing SQLite freelist exceeds a single run's incremental_vacuum budget,
        # while net live data (managed_state_bytes - free_page_bytes) is far below the watermark target.
        for idx in range(12):
            _seed_session_turn(self.store, self.ws, prompt=f'recent-{idx}', reply=f'ans-{idx}', payload_pad=600)

        self.store.db.execute('CREATE TABLE _bloat_budget (id INTEGER PRIMARY KEY, pad BLOB)')
        chunk = [(os.urandom(32) + b'b' * 32000,) for _ in range(256)]
        for _ in range(25):  # ~200 MiB of free pages once dropped so pass 1 still ends > 128 MiB cap
            self.store.db.executemany('INSERT INTO _bloat_budget(pad) VALUES (?)', chunk)
        self.store.db.execute('DROP TABLE _bloat_budget')
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()

        policy = {
            'enabled': True,
            'warm_after_days': 30,
            'trash_retention_days': 14,
            'checkpoint_max_turns': 60,
            'checkpoint_retention_days': 30,
            'cold_archive_after_days': 0,
            'max_storage_mib': 128,
        }
        orig_rounds = lifecycle._WATERMARK_RECLAIM_MAX_ROUNDS
        try:
            # Cap single-pass watermark reclamation to 2 * 4096 * 4 KiB = 32 MiB (< ~160 MiB freelist).
            lifecycle._WATERMARK_RECLAIM_MAX_ROUNDS = 2
            report1 = run_maintenance(
                self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
            )
            self.assertTrue(report1['watermark']['triggered'])
            self.assertEqual(report1['warm']['sessions'], 0)
            # Zero fresh sessions may be degraded when budget exhaustion is the only reason physical size > target.
            self.assertEqual(report1['watermark']['extra_sessions'], 0)
            self.assertTrue(report1['watermark']['reclaim_deferred'])
            self.assertFalse(report1['watermark']['needs_full_vacuum'])
            self.assertGreater(report1['watermark']['remaining_free_page_bytes'], 0)
            self.assertEqual(
                self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)['warm_sessions_count'], 0,
            )
        finally:
            lifecycle._WATERMARK_RECLAIM_MAX_ROUNDS = orig_rounds

        # Subsequent maintenance pass drains the remaining deferred freelist below target with 0 degraded sessions.
        report2 = run_maintenance(
            self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
        )
        st_final = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
        self.assertEqual(report2['watermark']['extra_sessions'], 0)
        self.assertFalse(report2['watermark']['reclaim_deferred'])
        self.assertLessEqual(st_final['managed_state_bytes'], int(128 * 1024 * 1024 * 0.85))
        self.assertEqual(st_final['warm_sessions_count'], 0)

    def test_watermark_phase2_rechecks_net_occupancy_before_each_degradation_batch(self):
        # Seed 8 sessions first, then attach 8 SQLite-resident code_outputs (~18 MiB each, ~144 MiB total)
        # so automatic L4 archiving does not offload earlier rows during setup.
        # Skeletonizing the first batch of 5 frees ~90 MiB into SQLite freelist, dropping net occupancy (~54 MiB)
        # well below the 108.8 MiB target; even when physical page reclaim is budget-capped, batch 2 must NOT run.
        big_stream = json.dumps({'stdout': 'X' * (18 * 1024 * 1024)})
        seeded = [
            _seed_session_turn(self.store, self.ws, prompt=f'heavy-{idx}', reply=f'reply-{idx}', payload_pad=600)
            for idx in range(8)
        ]
        for idx, (sid, _run_id, _step_id) in enumerate(seeded):
            # Stagger recent activity timestamps (within warm_after_days=30) so oldest 5 are deterministic.
            ts = (datetime.now(timezone.utc) - timedelta(hours=24 - idx)).isoformat()
            with self.store.transaction():
                self.store.db.execute(
                    'INSERT INTO code_outputs(id, session_id, call_id, streams_json, counts_json, saved_chars, complete) '
                    'VALUES (?, ?, ?, ?, ?, ?, 1)',
                    (f'out-heavy-{idx}', sid, f'call-heavy-{idx}', big_stream, '{"stdout":18874368}', 18874368),
                )
                self.store.db.execute('UPDATE sessions SET created_at=?, updated_at=? WHERE id=?', (ts, ts, sid))
                self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?', (ts, sid))
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()
        st_before = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
        self.assertGreater(st_before['managed_state_bytes'] - st_before['free_page_bytes'], 128 * 1024 * 1024)

        policy = {
            'enabled': True,
            'warm_after_days': 30,
            'trash_retention_days': 14,
            'checkpoint_max_turns': 60,
            'checkpoint_retention_days': 30,
            'cold_archive_after_days': 0,
            'max_storage_mib': 128,
        }
        orig_rounds = lifecycle._WATERMARK_RECLAIM_MAX_ROUNDS
        orig_batch = lifecycle._WATERMARK_RECLAIM_BATCH_PAGES
        try:
            # Tiny reclaim budget (~2 MiB/call) so physical file stays > 108.8 MiB after batch 1
            # even though net live data has already dropped below 108.8 MiB.
            lifecycle._WATERMARK_RECLAIM_MAX_ROUNDS = 1
            lifecycle._WATERMARK_RECLAIM_BATCH_PAGES = 512
            report = run_maintenance(
                self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
            )
            self.assertTrue(report['watermark']['triggered'])
            # Must stop after the first 5-session batch instead of degrading the remaining 3 sessions!
            self.assertEqual(report['watermark']['extra_sessions'], 5)
            self.assertTrue(report['watermark']['reclaim_deferred'])
            self.assertGreater(report['watermark']['remaining_free_page_bytes'], 0)
        finally:
            lifecycle._WATERMARK_RECLAIM_MAX_ROUNDS = orig_rounds
            lifecycle._WATERMARK_RECLAIM_BATCH_PAGES = orig_batch

    def test_watermark_concurrent_reader_blocking_wal_truncate_does_not_degrade_fresh_sessions(self):
        # Reproduce 8B-6 concurrent-reader P2: 12 fresh sessions + ~140 MiB reclaimable free pages,
        # while a second SQLite connection holds an open read transaction blocking wal_checkpoint(TRUNCATE).
        for idx in range(12):
            _seed_session_turn(self.store, self.ws, prompt=f'concurrent-{idx}', reply=f'ans-{idx}', payload_pad=600)

        self.store.db.execute('CREATE TABLE _bloat_wal (id INTEGER PRIMARY KEY, pad BLOB)')
        chunk = [(os.urandom(32) + b'w' * 32000,) for _ in range(256)]
        for _ in range(18):  # ~144 MiB of free pages once dropped
            self.store.db.executemany('INSERT INTO _bloat_wal(pad) VALUES (?)', chunk)
        self.store.db.execute('DROP TABLE _bloat_wal')
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()

        policy = {
            'enabled': True,
            'warm_after_days': 30,
            'trash_retention_days': 14,
            'checkpoint_max_turns': 60,
            'checkpoint_retention_days': 30,
            'cold_archive_after_days': 0,
            'max_storage_mib': 128,
        }
        orig_busy_timeout = int(self.store.db.execute('PRAGMA busy_timeout').fetchone()[0])
        reader = sqlite3.connect(self.store.path, isolation_level=None)
        try:
            reader.execute('BEGIN')
            reader.execute('SELECT COUNT(*) FROM sessions').fetchall()

            t0 = time.perf_counter()
            report1 = run_maintenance(
                self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
            )
            elapsed = time.perf_counter() - t0

            self.assertLess(elapsed, 5.0, f'Blocked WAL truncate stalled maintenance for {elapsed:.2f}s')
            self.assertEqual(int(self.store.db.execute('PRAGMA busy_timeout').fetchone()[0]), orig_busy_timeout)
            self.assertTrue(report1['watermark']['triggered'])
            self.assertEqual(report1['warm']['sessions'], 0)
            self.assertEqual(report1['watermark']['extra_sessions'], 0)
            self.assertTrue(report1['watermark']['wal_checkpoint_blocked'])
            self.assertTrue(report1['watermark']['reclaim_deferred'])
            self.assertFalse(report1['watermark']['needs_full_vacuum'])
            self.assertGreater(report1['watermark']['pending_checkpoint_bytes'], 0)
            st_mid = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
            self.assertEqual(st_mid['warm_sessions_count'], 0)
            self.assertLess(st_mid['logical_managed_bytes'], int(128 * 1024 * 1024 * 0.85))
        finally:
            reader.execute('COMMIT')
            reader.close()

        # Once the concurrent read transaction finishes, the next maintenance pass truncates cleanly
        # below the target watermark while keeping all 12 fresh sessions intact.
        report2 = run_maintenance(
            self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
        )
        st_final = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
        self.assertEqual(report2['watermark']['extra_sessions'], 0)
        self.assertFalse(report2['watermark']['wal_checkpoint_blocked'])
        self.assertFalse(report2['watermark']['reclaim_deferred'])
        self.assertLessEqual(st_final['managed_state_bytes'], int(128 * 1024 * 1024 * 0.85))
        self.assertEqual(st_final['warm_sessions_count'], 0)
        self.assertEqual(self.store.db.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_watermark_concurrent_reader_still_degrades_genuine_uncheckpointed_overrun(self):
        # Positive test: real live data exceeding 128 MiB written while a concurrent reader prevents
        # WAL checkpointing MUST still be counted by logical_managed_bytes and degraded in bounded batches,
        # stopping immediately once logical live occupancy drops under target.
        big_stream = json.dumps({'stdout': 'Y' * (18 * 1024 * 1024)})
        seeded = [
            _seed_session_turn(self.store, self.ws, prompt=f'wal-heavy-{idx}', reply=f'reply-{idx}', payload_pad=600)
            for idx in range(8)
        ]
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()

        policy = {
            'enabled': True,
            'warm_after_days': 30,
            'trash_retention_days': 14,
            'checkpoint_max_turns': 60,
            'checkpoint_retention_days': 30,
            'cold_archive_after_days': 0,
            'max_storage_mib': 128,
        }
        reader = sqlite3.connect(self.store.path, isolation_level=None)
        try:
            reader.execute('BEGIN')
            reader.execute('SELECT COUNT(*) FROM sessions').fetchall()

            # Write ~144 MiB of real live session payloads while reader blocks checkpoint -> lives in WAL!
            for idx, (sid, _run_id, _step_id) in enumerate(seeded):
                ts = (datetime.now(timezone.utc) - timedelta(hours=24 - idx)).isoformat()
                with self.store.transaction():
                    self.store.db.execute(
                        'INSERT INTO code_outputs(id, session_id, call_id, streams_json, counts_json, saved_chars, complete) '
                        'VALUES (?, ?, ?, ?, ?, ?, 1)',
                        (f'out-wal-{idx}', sid, f'call-wal-{idx}', big_stream, '{"stdout":18874368}', 18874368),
                    )
                    self.store.db.execute('UPDATE sessions SET created_at=?, updated_at=? WHERE id=?', (ts, ts, sid))
                    self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?', (ts, sid))

            st_before = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
            self.assertGreater(st_before['wal_bytes'], 100 * 1024 * 1024)
            self.assertGreater(st_before['logical_managed_bytes'], 128 * 1024 * 1024)

            t0 = time.perf_counter()
            report1 = run_maintenance(
                self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
            )
            elapsed = time.perf_counter() - t0

            self.assertLess(elapsed, 10.0, f'Genuine overrun under blocked WAL stalled for {elapsed:.2f}s')
            self.assertTrue(report1['watermark']['triggered'])
            self.assertTrue(report1['watermark']['wal_checkpoint_blocked'])
            # Batch 1 degrades 5 oldest sessions (~90 MiB freed -> ~54 MiB live <= 108.8 MiB target);
            # must NOT degrade the remaining 3 sessions even though physical WAL stays un-truncated!
            self.assertEqual(report1['watermark']['extra_sessions'], 5)
            self.assertTrue(report1['watermark']['reclaim_deferred'])
        finally:
            reader.execute('COMMIT')
            reader.close()

        # Releasing the reader lets the next maintenance pass truncate physical disk usage below target
        # without degrading any of the 3 remaining fresh sessions.
        report2 = run_maintenance(
            self.store, policy, data_dir=self.data_dir, temp_dir=self.data_dir, apply=True,
        )
        st_final = self.store.storage_status(data_dir=self.data_dir, temp_dir=self.data_dir)
        self.assertEqual(report2['watermark']['extra_sessions'], 0)
        self.assertFalse(report2['watermark']['wal_checkpoint_blocked'])
        self.assertLessEqual(st_final['managed_state_bytes'], int(128 * 1024 * 1024 * 0.85))
        self.assertEqual(st_final['warm_sessions_count'], 5)
        self.assertEqual(self.store.db.execute('PRAGMA quick_check').fetchone()[0], 'ok')


if __name__ == '__main__':
    unittest.main()
