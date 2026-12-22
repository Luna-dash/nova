"""8D-5/6 regression tests: legacy v1 archive GC protection, fail-closed payload checks, and atomic v2 restore."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import gzip
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.attachments import AttachmentService
from nova.bridge.plugins import sessions as sessions_plugin
from nova.core.types import ModelReply
from nova.file_checkpoints import FileCheckpoints
from nova.request_inspection import recorded
from nova.store import archive, cold_archive, lifecycle
from nova.store.sqlite import Store


def _seed_turn(
    store: Store,
    ws: Path,
    *,
    prompt: str = 'hello',
    reply: str = 'world',
    payload_pad: int = 0,
    with_tools: bool = False,
):
    sid = store.create_session(str(ws))
    store.enqueue(sid, prompt)
    run_id = store.claim(sid)
    req: dict = {
        'model': {'profile_id': 'm1'},
        'messages': [
            {'role': 'system', 'content': 'sys-' + ('s' * max(64, payload_pad))},
            {'role': 'user', 'content': prompt + ('u' * payload_pad)},
        ],
        'media': {},
    }
    if with_tools:
        req['tools'] = [{'name': f'tool_{i}', 'description': 'd' * 400} for i in range(16)]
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


def _build_legacy_v1_bundle(
    store: Store,
    root_sid: str,
    bundle_path: Path,
    *,
    keep_l4_unhydrated: bool = False,
    keep_blobs_unhydrated: bool = False,
) -> Path:
    """Create a faithful legacy v1 json.gz bundle (no embedded managed assets) and purge from state.db."""
    db = store.db
    tree = lifecycle.expand_session_tree(db, [root_sid])
    rows_by_table = cold_archive._collect_bundle_rows(db, tree)
    if not keep_l4_unhydrated and not keep_blobs_unhydrated:
        cold_archive._validate_and_hydrate_bundle_payload_rows(store, rows_by_table)

    purge_res = store.purge_sessions([root_sid], force_soft_delete_first=True, apply=True)
    payload = {
        'version': 1,
        'root_session_id': root_sid,
        'tree_session_ids': tree,
        'exported_at': datetime.now(timezone.utc).isoformat(),
        'rolled_up_buckets': purge_res['rolled_up_buckets'],
        'tables': rows_by_table,
        'transcript_markdown': '',
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.write_bytes(gzip.compress(raw, compresslevel=6, mtime=0))
    return bundle_path


def _total_rollup_tokens(store: Store) -> int:
    return sum(r['total_tokens'] for r in store.usage_rollup_rows())


class ColdArchiveConsistencyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / 'data'
        self.state_dir = self.data_dir / 'state'
        self.state_dir.mkdir(parents=True)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        (self.ws / 'shared.py').write_bytes(b'SHARED = 1\n')
        self.store = Store(self.state_dir / 'state.db')

    def tearDown(self):
        if self.store.db is not None:
            self.store.close()
        self._tmp.cleanup()

    def _age_managed_files(self, seconds: int = 180) -> None:
        old = time.time() - seconds
        for folder in (
            self.state_dir / 'attachments',
            self.state_dir / 'file-checkpoints' / 'objects',
            archive.root(self.store),
        ):
            if folder.is_dir():
                for item in folder.iterdir():
                    if item.is_file():
                        os.utime(item, (old, old))

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, NOVA_DATA_DIR=str(self.data_dir))
        return subprocess.run(
            [sys.executable, '-X', 'utf8', '-m', 'nova', '--data-dir', str(self.data_dir), *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=30,
            env=env,
        )

    # ── P1 (8D-5-1): Legacy v1 cold archive protection across all GC entry points ──

    def test_managed_v1_cold_archive_survives_all_gc_and_maintenance_paths_while_orphans_and_v2_reclaim(self):
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        cp_svc = FileCheckpoints(self.store)

        # 1) Legacy v1 session with attachment, shared checkpoint object, and unhydrated L4 + request_blob.
        v1_sid, v1_run, v1_step = _seed_turn(self.store, self.ws, prompt='v1', payload_pad=5000, with_tools=True)
        v1_att = att_svc.import_bytes(v1_sid, b'legacy v1 attachment\n', name='v1.txt')
        cp_svc.configure(v1_sid, True)
        v1_cp = cp_svc.capture(v1_sid, v1_run, 'before_run')
        v1_att_rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (v1_att['id'],)).fetchone()[0]
        shared_cp_hash = v1_cp['manifest']['shared.py']['hash']

        archive.archive(self.store, apply=True, keep_steps=0)
        v1_l4_ref = archive.reference(
            self.store.db.execute('SELECT request_json FROM steps WHERE id=?', (v1_step,)).fetchone()[0]
        )
        self.assertIsNotNone(v1_l4_ref)
        v1_l4_file = archive.root(self.store) / (v1_l4_ref[archive.MARKER]['sha256'] + '.json.gz')
        self.assertTrue(v1_l4_file.is_file())

        v1_bundle = _build_legacy_v1_bundle(
            self.store,
            v1_sid,
            self.data_dir / 'archive' / 'sessions' / '2026-01' / f'{v1_sid}.bundle.json.gz',
            keep_l4_unhydrated=True,
            keep_blobs_unhydrated=True,
        )

        # 2) Purged unrelated session sharing shared.py checkpoint + owning true orphan attachment/checkpoint/L4.
        (self.ws / 'orphan_only.py').write_bytes(b'ORPHAN = 2\n')
        orph_sid, orph_run, orph_step = _seed_turn(self.store, self.ws, prompt='orphan', payload_pad=5100)
        orph_att = att_svc.import_bytes(orph_sid, b'true orphan attachment\n', name='orphan.txt')
        orph_cp = cp_svc.capture(orph_sid, orph_run, 'before_run')
        orph_att_rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (orph_att['id'],)).fetchone()[0]
        orph_only_cp_hash = orph_cp['manifest']['orphan_only.py']['hash']
        self.assertEqual(orph_cp['manifest']['shared.py']['hash'], shared_cp_hash)
        archive.archive(self.store, apply=True, keep_steps=0)
        orph_l4_ref = archive.reference(
            self.store.db.execute('SELECT request_json FROM steps WHERE id=?', (orph_step,)).fetchone()[0]
        )
        orph_l4_file = archive.root(self.store) / (orph_l4_ref[archive.MARKER]['sha256'] + '.json.gz')
        self.store.purge_sessions([orph_sid], force_soft_delete_first=True, temp_dir=self.data_dir, apply=True)

        # 3) Current v2 self-contained bundle whose on-disk copies MUST still be reclaimed by GC.
        (self.ws / 'v2_only.py').write_bytes(b'V2 = 3\n')
        v2_sid, v2_run, v2_step = _seed_turn(self.store, self.ws, prompt='v2', payload_pad=5200)
        v2_att = att_svc.import_bytes(v2_sid, b'v2 self contained attachment\n', name='v2.txt')
        v2_cp = cp_svc.capture(v2_sid, v2_run, 'before_run')
        v2_att_rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (v2_att['id'],)).fetchone()[0]
        v2_only_cp_hash = v2_cp['manifest']['v2_only.py']['hash']
        v2_res = self.store.archive_sessions_cold(
            [v2_sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        v2_bundle = Path(v2_res['archived'][0]['bundle_path'])

        self._age_managed_files(seconds=180)
        self.store.close()

        # Run all CLI cleanup entry points (with default grace, direct checkpoint GC, and maintain).
        for action in ('gc-checkpoints', 'gc', 'maintain'):
            proc = self._run_cli('records', action, '--apply')
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # Verify v1 assets + shared checkpoint + v1 L4 survived, while true orphans & v2 disk copies were reclaimed.
        self.assertTrue((self.state_dir / 'attachments' / v1_att_rel).is_file())
        self.assertTrue((self.state_dir / 'file-checkpoints' / 'objects' / shared_cp_hash).is_file())
        self.assertTrue(v1_l4_file.is_file())

        self.assertFalse((self.state_dir / 'attachments' / orph_att_rel).exists())
        self.assertFalse((self.state_dir / 'file-checkpoints' / 'objects' / orph_only_cp_hash).exists())
        self.assertFalse(orph_l4_file.exists())
        self.assertFalse((self.state_dir / 'attachments' / v2_att_rel).exists())
        self.assertFalse((self.state_dir / 'file-checkpoints' / 'objects' / v2_only_cp_hash).exists())

        # Both v1 and v2 bundles restore losslessly with intact requests, assets, and usage.
        self.store = Store(self.state_dir / 'state.db')
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        cp_svc = FileCheckpoints(self.store)

        res_v1 = self.store.restore_cold_session(v1_bundle)
        self.assertTrue(res_v1['restored'])
        self.assertFalse(att_svc.verify_record(v1_sid, v1_att['id'])[1])
        self.assertEqual(cp_svc.blob(cp_svc.get(v1_sid, v1_cp['id'])['manifest']['shared.py']['hash']), b'SHARED = 1\n')
        v1_req = recorded(self.store, v1_sid, v1_step)['request']
        self.assertEqual(len(v1_req['tools']), 16)
        self.assertIn('sys-', v1_req['messages'][0]['content'])

        res_v2 = self.store.restore_cold_session(v2_bundle)
        self.assertTrue(res_v2['restored'])
        self.assertFalse(att_svc.verify_record(v2_sid, v2_att['id'])[1])
        self.assertEqual(cp_svc.blob(cp_svc.get(v2_sid, v2_cp['id'])['manifest']['v2_only.py']['hash']), b'V2 = 3\n')
        self.assertIn('sys-', recorded(self.store, v2_sid, v2_step)['request']['messages'][0]['content'])
        archive.verify(self.store)
        # Only the purged orphan session's 120 tokens remain rolled up.
        self.assertEqual(_total_rollup_tokens(self.store), 120)

    def test_gc_fails_closed_on_unreadable_cold_archive_and_bridge_delete_remains_consistent(self):
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        cp_svc = FileCheckpoints(self.store)

        sid, run_id, _ = _seed_turn(self.store, self.ws, prompt='keep-me', payload_pad=5000)
        att = att_svc.import_bytes(sid, b'precious file\n', name='keep.txt')
        cp_svc.configure(sid, True)
        cp = cp_svc.capture(sid, run_id, 'before_run')
        att_rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att['id'],)).fetchone()[0]
        cp_hash = cp['manifest']['shared.py']['hash']
        self.store.purge_sessions([sid], force_soft_delete_first=True, temp_dir=self.data_dir, apply=True)

        # Place a corrupt .bundle.json.gz under managed archive/sessions/.
        bad_bundle = self.data_dir / 'archive' / 'sessions' / '2026-01' / 'corrupt.bundle.json.gz'
        bad_bundle.parent.mkdir(parents=True, exist_ok=True)
        bad_bundle.write_bytes(b'not-a-valid-gzip-archive')

        # Dry-run succeeds, reports block, and marks 0 external orphans.
        dry_gc = self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=False)
        self.assertTrue(dry_gc['archive_protection_blocked'])
        self.assertEqual(dry_gc['attachments_orphaned'], 0)
        self.assertEqual(dry_gc['checkpoint_objects_orphaned'], 0)
        self.assertEqual(len(dry_gc['unreadable_cold_archives']), 1)
        self.assertIn('corrupt.bundle.json.gz', dry_gc['unreadable_cold_archives'][0]['path'])

        dry_cp = cp_svc.gc_objects(apply=False, data_dir=self.data_dir)
        self.assertTrue(dry_cp['archive_protection_blocked'])
        self.assertEqual(dry_cp['orphan_objects'], 0)

        # Apply fails closed on all destructive GC entry points and deletes nothing.
        with self.assertRaisesRegex(ValueError, 'corrupt.bundle.json.gz'):
            self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)
        with self.assertRaisesRegex(ValueError, 'corrupt.bundle.json.gz'):
            cp_svc.gc_objects(apply=True, data_dir=self.data_dir)
        with self.assertRaisesRegex(ValueError, 'corrupt.bundle.json.gz'):
            self.store.run_maintenance(data_dir=self.data_dir, temp_dir=self.data_dir, apply=True)
        self.assertTrue((self.state_dir / 'attachments' / att_rel).is_file())
        self.assertTrue((self.state_dir / 'file-checkpoints' / 'objects' / cp_hash).is_file())

        # Bridge permanent delete isolates post-delete GC failure so session teardown & events still complete.
        other_sid, _, _ = _seed_turn(self.store, self.ws, prompt='delete-me')
        discarded: list[str] = []
        emitted: list[tuple] = []

        class _FakeHost:
            compacting_sessions = set()

            async def discard(self, session_id: str) -> None:
                discarded.append(session_id)

        bridge = SimpleNamespace(
            store=self.store,
            host=_FakeHost(),
            errors={},
            novalink=None,
            busy=lambda _s: False,
        )
        ctx = SimpleNamespace(
            bridge=bridge,
            host=bridge.host,
            store=self.store,
            args=SimpleNamespace(data_dir=self.data_dir, temp_dir=self.data_dir),
            principal=SimpleNamespace(surface='local'),
            emit_event=lambda *a, **kw: emitted.append((a, kw)),
        )
        res = asyncio.run(sessions_plugin._handle_delete(ctx, {'session': other_sid, 'permanent': True}))
        self.assertTrue(res['deleted'])
        self.assertTrue(res['permanent'])
        self.assertEqual(discarded, [other_sid])
        self.assertTrue(any(ev[0][0] == 'sessions.list' for ev in emitted))
        self.assertTrue((self.state_dir / 'attachments' / att_rel).is_file())
        self.assertTrue((self.state_dir / 'file-checkpoints' / 'objects' / cp_hash).is_file())

        # Once the corrupt bundle is removed, GC resumes normally.
        bad_bundle.unlink()
        gc_ok = self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)
        self.assertFalse(gc_ok['archive_protection_blocked'])
        self.assertEqual(gc_ok['attachments_orphaned'], 1)
        self.assertEqual(gc_ok['checkpoint_objects_orphaned'], 1)
        self.assertFalse((self.state_dir / 'attachments' / att_rel).exists())
        self.assertFalse((self.state_dir / 'file-checkpoints' / 'objects' / cp_hash).exists())

    # ── P2 (8D-5-2): Fail-closed L4 / request_blob verification & skeleton compatibility ──

    def test_restore_rejects_missing_l4_and_succeeds_after_restoring_l4_file(self):
        sid, _, step_id = _seed_turn(self.store, self.ws, payload_pad=5000)
        archive.archive(self.store, apply=True, keep_steps=0)
        l4_files = list(archive.root(self.store).glob('*.json.gz'))
        self.assertEqual(len(l4_files), 1)
        l4_path = l4_files[0]

        bundle = _build_legacy_v1_bundle(
            self.store,
            sid,
            self.root / 'v1_missing_l4.bundle.json.gz',
            keep_l4_unhydrated=True,
        )
        saved_l4 = self.root / 'saved_l4.json.gz'
        l4_path.rename(saved_l4)
        self.assertEqual(_total_rollup_tokens(self.store), 120)

        with self.assertRaises(archive.ArchiveError):
            self.store.restore_cold_session(bundle)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone())
        self.assertEqual(_total_rollup_tokens(self.store), 120)

        # Put L4 file back -> restore hydrates & succeeds, verify & reopen both pass.
        saved_l4.rename(l4_path)
        res = self.store.restore_cold_session(bundle)
        self.assertTrue(res['restored'])
        self.assertEqual(_total_rollup_tokens(self.store), 0)
        archive.verify(self.store)
        self.assertIn('sys-', recorded(self.store, sid, step_id)['request']['messages'][0]['content'])
        self.store.close()
        self.store = Store(self.state_dir / 'state.db')
        self.assertIn('sys-', recorded(self.store, sid, step_id)['request']['messages'][0]['content'])
        archive.verify(self.store)

    def test_invalid_blob_slots_fail_read_verify_and_legacy_restore(self):
        sid, _, step = _seed_turn(self.store, self.ws)
        bundle = _build_legacy_v1_bundle(self.store, sid, self.root / 'broken.bundle.json.gz')
        payload = json.loads(gzip.decompress(bundle.read_bytes()))
        row = payload['tables']['steps'][0]
        request = json.loads(row['request_json'])
        for digest in ('a' * 63, 'F' * 64, None):
            ref = {archive.BLOB_MARKER: digest}
            for field, value in (('messages', [ref]), ('tools', ref)):
                with self.subTest(digest=digest, field=field):
                    row['request_json'] = archive.dumps({**request, field: value})
                    bundle.write_bytes(gzip.compress(archive.dumps(payload).encode()))
                    with self.assertRaisesRegex(archive.ArchiveError, 'Invalid request blob'):
                        self.store.restore_cold_session(bundle)
                    self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone())
                    self.assertEqual(_total_rollup_tokens(self.store), 120)
        row['request_json'] = archive.dumps(request)
        bundle.write_bytes(gzip.compress(archive.dumps(payload).encode()))
        self.store.restore_cold_session(bundle)
        with self.store.transaction():
            self.store.db.execute('UPDATE steps SET request_json=? WHERE id=?', (
                archive.dumps({**request, 'messages': [{archive.BLOB_MARKER: 'short'}]}), step,
            ))
        with self.assertRaisesRegex(archive.ArchiveError, 'Invalid request blob'):
            recorded(self.store, sid, step)
        with self.assertRaisesRegex(archive.ArchiveError, 'Invalid request blob'):
            archive.verify(self.store)

    def test_blob_marker_in_schema_and_content_survives_cold_round_trip(self):
        sid, _, step = _seed_turn(self.store, self.ws)
        example = {archive.BLOB_MARKER: 'a' * 64}
        request = recorded(self.store, sid, step)['request']
        request['tools'] = [{'name': 'sample', 'input_schema': {'examples': [example]}}]
        request['messages'][0]['content'] = example
        with self.store.transaction():
            self.store.db.execute('UPDATE steps SET request_json=? WHERE id=?', (archive.dumps(request), step))
        self.assertEqual(archive.verify(self.store)['verified_blobs'], 0)
        result = self.store.archive_sessions_cold(
            [sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        self.store.restore_cold_session(result['archived'][0]['bundle_path'])
        self.assertEqual(recorded(self.store, sid, step)['request'], request)

    def test_verify_counts_inline_and_l4_blobs_once_during_restore(self):
        _seed_turn(self.store, self.ws, payload_pad=5000)
        archive.archive(self.store, apply=True, keep_steps=0)
        _seed_turn(self.store, self.ws, with_tools=True)
        for restore in (False, True, False):
            with self.subTest(restore=restore):
                result = archive.verify(self.store, restore=restore)
                self.assertEqual(result['verified_blobs'], 2)
        self.assertEqual(archive.verify(self.store)['verified_records'], 0)

    def test_nested_restore_rejected_before_staging_or_overwriting(self):
        sid, _, _ = _seed_turn(self.store, self.ws)
        svc = AttachmentService(self.store, self.state_dir / 'attachments')
        att = svc.import_bytes(sid, b'archived', name='note.txt')
        rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att['id'],)).fetchone()[0]
        path = self.state_dir / 'attachments' / rel
        result = self.store.archive_sessions_cold(
            [sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        bundle = result['archived'][0]['bundle_path']
        path.write_bytes(b'previous')
        with self.store.transaction(), patch.object(
            cold_archive, '_prepare_cold_bundle_restore', wraps=cold_archive._prepare_cold_bundle_restore,
        ) as prepare:
            with self.assertRaisesRegex(RuntimeError, 'top-level transaction'):
                self.store.restore_cold_session(bundle, overwrite_conflicts=True)
            prepare.assert_not_called()
        self.assertEqual(path.read_bytes(), b'previous')
        self.assertEqual(_total_rollup_tokens(self.store), 120)
        self.store.restore_cold_session(bundle, overwrite_conflicts=True)
        self.assertEqual(path.read_bytes(), b'archived')

    def test_restore_rejects_missing_request_blob_and_archive_verify_detects_missing_blob(self):
        sid, _, _ = _seed_turn(self.store, self.ws, payload_pad=2000, with_tools=True)
        blob_row = self.store.db.execute('SELECT sha256, kind, data, created_at FROM request_blobs LIMIT 1').fetchone()
        self.assertIsNotNone(blob_row)
        # Online archive.verify() verifies request_blobs and catches missing/corrupt blobs.
        ok = archive.verify(self.store)
        self.assertGreater(ok['verified_blobs'], 0)

        bundle = _build_legacy_v1_bundle(
            self.store,
            sid,
            self.root / 'v1_missing_blob.bundle.json.gz',
            keep_blobs_unhydrated=True,
        )
        with self.store.transaction():
            self.store.db.execute('DELETE FROM request_blobs WHERE sha256=?', (blob_row['sha256'],))

        with self.assertRaises(archive.ArchiveError):
            self.store.restore_cold_session(bundle)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone())
        self.assertEqual(_total_rollup_tokens(self.store), 120)

        # Re-seed an online session referencing a missing blob to verify archive.verify() catches it directly.
        sid2, _, _ = _seed_turn(self.store, self.ws, payload_pad=2000, with_tools=True)
        with self.store.transaction():
            self.store.db.execute('DELETE FROM request_blobs')
        with self.assertRaises(archive.ArchiveError):
            archive.verify(self.store)
        self.assertIsNotNone(self.store.session_info(sid2))

    def test_restore_preserves_valid_skeleton_and_rejects_malformed_skeleton(self):
        sid, _, step_id = _seed_turn(self.store, self.ws, payload_pad=5000)
        skel_res = self.store.skeletonize_sessions([sid], older_than_days=0, keep_recent_steps_per_session=0, apply=True)
        self.assertEqual(skel_res['steps_skeletonized'], 1)
        cold_res = self.store.archive_sessions_cold(
            [sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        bundle = Path(cold_res['archived'][0]['bundle_path'])
        restored = self.store.restore_cold_session(bundle)
        self.assertTrue(restored['restored'])
        raw = self.store.db.execute('SELECT request_json FROM steps WHERE id=?', (step_id,)).fetchone()[0]
        self.assertIsNotNone(archive.skeleton_reference(raw))

        # Tamper a v1 bundle with a malformed _nova_skeleton stub -> must be rejected.
        sid2, _, _ = _seed_turn(self.store, self.ws)
        bad_v1 = _build_legacy_v1_bundle(self.store, sid2, self.root / 'bad_skel.bundle.json.gz')
        payload = json.loads(gzip.decompress(bad_v1.read_bytes()).decode('utf-8'))
        payload['tables']['steps'][0]['request_json'] = json.dumps({'_nova_skeleton': 'not-a-dict'})
        bad_v1.write_bytes(gzip.compress(json.dumps(payload).encode('utf-8')))
        with self.assertRaisesRegex(ValueError, 'Invalid skeleton stub'):
            self.store.restore_cold_session(bad_v1)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid2,)).fetchone())
        self.assertEqual(_total_rollup_tokens(self.store), 120)

    # ── P2 (8D-6-1): Two-phase atomic v2 restore & rollback consistency ──

    def test_v2_restore_atomic_rollback_and_conflict_policy(self):
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        cp_svc = FileCheckpoints(self.store)

        sid, run_id, _ = _seed_turn(self.store, self.ws, payload_pad=5000)
        att = att_svc.import_bytes(sid, b'important design note\n', name='note.txt')
        cp_svc.configure(sid, True)
        cp = cp_svc.capture(sid, run_id, 'before_run')
        att_rel = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att['id'],)).fetchone()[0]
        cp_hash = cp['manifest']['shared.py']['hash']

        cold_res = self.store.archive_sessions_cold(
            [sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        bundle = Path(cold_res['archived'][0]['bundle_path'])
        att_path = self.state_dir / 'attachments' / att_rel
        cp_path = self.state_dir / 'file-checkpoints' / 'objects' / cp_hash
        expected_att = att_path.read_bytes()

        # 1) absent + SQL failure -> DB & FS unchanged, no stage files left.
        att_path.unlink()
        cp_path.unlink()
        self.store.db.execute(
            "CREATE TEMP TRIGGER stop_restore BEFORE INSERT ON steps BEGIN SELECT RAISE(ABORT, 'test stop'); END"
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'test stop'):
            self.store.restore_cold_session(bundle)
        self.assertEqual(_total_rollup_tokens(self.store), 120)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone())
        self.assertFalse(att_path.exists())
        self.assertFalse(cp_path.exists())
        self.assertEqual(list((self.state_dir / 'attachments').glob('.cold-*')), [])

        # 2) same content + SQL failure -> existing file reused untouched.
        att_path.write_bytes(expected_att)
        old_mtime = time.time() - 500
        os.utime(att_path, (old_mtime, old_mtime))
        before_mtime_ns = att_path.stat().st_mtime_ns
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'test stop'):
            self.store.restore_cold_session(bundle)
        self.assertEqual(att_path.read_bytes(), expected_att)
        self.assertEqual(att_path.stat().st_mtime_ns, before_mtime_ns)
        self.assertFalse(cp_path.exists())

        # 3) different content + default overwrite_conflicts=False -> rejected before SQL, original preserved.
        att_path.write_bytes(b'previous local file contents')
        with self.assertRaisesRegex(ValueError, 'different content; refusing to overwrite'):
            self.store.restore_cold_session(bundle)
        self.assertEqual(att_path.read_bytes(), b'previous local file contents')
        self.assertFalse(cp_path.exists())
        self.assertEqual(_total_rollup_tokens(self.store), 120)

        # 4) different content + overwrite_conflicts=True + SQL trigger failure -> original preserved!
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'test stop'):
            self.store.restore_cold_session(bundle, overwrite_conflicts=True)
        self.assertEqual(att_path.read_bytes(), b'previous local file contents')
        self.assertFalse(cp_path.exists())
        self.assertEqual(_total_rollup_tokens(self.store), 120)
        self.assertEqual(list((self.state_dir / 'attachments').glob('.cold-*')), [])

        # 5) different content + overwrite_conflicts=True + failure mid-publish (after replacing attachment, before cp)
        self.store.db.execute('DROP TRIGGER stop_restore')
        real_replace = os.replace

        def fail_on_cp(src, dst):
            if Path(dst) == cp_path:
                raise OSError('injected publish failure')
            return real_replace(src, dst)

        with patch('nova.store.cold_archive.os.replace', side_effect=fail_on_cp):
            with self.assertRaisesRegex(OSError, 'injected publish failure'):
                self.store.restore_cold_session(bundle, overwrite_conflicts=True)
        self.assertEqual(_total_rollup_tokens(self.store), 120)
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone())
        self.assertEqual(att_path.read_bytes(), b'previous local file contents')
        self.assertFalse(cp_path.exists())
        self.assertEqual(list((self.state_dir / 'attachments').glob('.cold-*')), [])
        self.assertEqual(list((self.state_dir / 'file-checkpoints' / 'objects').glob('.cold-*')), [])

        # 6) Retry with overwrite_conflicts=True succeeds; duplicate restore is rejected.
        res = self.store.restore_cold_session(bundle, overwrite_conflicts=True)
        self.assertTrue(res['restored'])
        self.assertEqual(_total_rollup_tokens(self.store), 0)
        self.assertEqual(att_path.read_bytes(), expected_att)
        self.assertTrue(cp_path.is_file())
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.store.restore_cold_session(bundle)
        self.assertEqual(_total_rollup_tokens(self.store), 0)

    def test_v2_restore_mid_stream_corruption_and_session_tree_collision(self):
        att_svc = AttachmentService(self.store, self.state_dir / 'attachments')
        sid, _, _ = _seed_turn(self.store, self.ws)
        att1 = att_svc.import_bytes(sid, b'first authentic file', name='a.txt')
        att2 = att_svc.import_bytes(sid, b'second authentic file', name='b.txt')
        rel1 = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att1['id'],)).fetchone()[0]
        rel2 = self.store.db.execute('SELECT relative_path FROM artifacts WHERE id=?', (att2['id'],)).fetchone()[0]
        cold_res = self.store.archive_sessions_cold(
            [sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True,
        )
        bundle = Path(cold_res['archived'][0]['bundle_path'])
        self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)

        # Tamper the second attachment (sorted order) so the first has already been staged.
        target_tamper = sorted([rel1, rel2])[1]
        tampered = self.root / 'mid_tampered.bundle.json.gz'
        with tarfile.open(bundle, 'r:gz') as src_tf, tarfile.open(tampered, 'w:gz') as dst_tf:
            for m in src_tf.getmembers():
                data = src_tf.extractfile(m).read()
                if m.name == f'assets/attachments/{target_tamper}':
                    data = b'corrupted bytes!!!!!'
                nm = tarfile.TarInfo(name=m.name)
                nm.size = len(data)
                dst_tf.addfile(nm, io.BytesIO(data))

        with self.assertRaisesRegex(ValueError, 'checksum/size mismatch'):
            self.store.restore_cold_session(tampered)
        self.assertEqual(list((self.state_dir / 'attachments').iterdir()), [])
        self.assertIsNone(self.store.db.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone())

        # Conflicting artifact metadata for same relative_path is rejected.
        bad_meta = self.root / 'bad_meta.bundle.json.gz'
        with tarfile.open(bundle, 'r:gz') as src_tf:
            payload = json.loads(src_tf.extractfile('payload.json').read().decode('utf-8'))
        dup = dict(payload['tables']['artifacts'][0])
        dup['id'] = dup['id'] + '_dup'
        dup['sha256'] = '0' * 64
        payload['tables']['artifacts'].append(dup)
        payload['version'] = 1
        bad_meta.write_bytes(gzip.compress(json.dumps(payload).encode('utf-8')))
        with self.assertRaisesRegex(ValueError, 'Conflicting managed attachment metadata'):
            self.store.restore_cold_session(bad_meta)

        # Child/tree session collision must be rejected without silently replacing existing rows.
        existing_child = self.store.create_session(str(self.ws))
        collision_v1 = self.root / 'collision.bundle.json.gz'
        with tarfile.open(bundle, 'r:gz') as src_tf:
            c_payload = json.loads(src_tf.extractfile('payload.json').read().decode('utf-8'))
        c_payload['version'] = 1
        c_payload['tree_session_ids'] = [sid, existing_child]
        collision_v1.write_bytes(gzip.compress(json.dumps(c_payload).encode('utf-8')))
        with self.assertRaisesRegex(ValueError, f'Session {existing_child} already exists'):
            self.store.restore_cold_session(collision_v1)


if __name__ == '__main__':
    unittest.main()
