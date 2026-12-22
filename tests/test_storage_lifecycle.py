"""Comprehensive tests for Schema v30, L0 frame dedup, lifecycle tiering, guardrails, purge, GC, cold bundles, and memory salience."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nova.core.types import ModelReply, ToolCall
from nova.file_checkpoints import FileCheckpoints
from nova.memory import Memory, compute_entry_salience
from nova.model.schema import RETENTION_DEFAULTS, ModelConfigError, normalize_retention_config
from nova.request_inspection import recorded
from nova.store import archive, migrations
from nova.store.lifecycle import clean_eval_artifacts, protected_root_sessions
from nova.store.sqlite import Store
from nova.usage import session_usage


def _old_iso(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _create_sample_session_with_steps(store: Store, workspace: Path, *, num_steps: int = 4, msg_size: int = 4000,
                                      profile_id: str = 'gpt-sol', usage=None, include_output: bool = False):
    sid = store.create_session(str(workspace))
    store.enqueue(sid, 'build something')
    run_id = store.claim(sid)
    messages = []
    steps = []
    for idx in range(num_steps):
        if idx == 0:
            messages.append({'role': 'system', 'content': 'SYSTEM:' + ('s' * msg_size)})
        messages.append({'role': 'user', 'content': f'user-{idx}:' + ('u' * msg_size)})
        req = {
            'messages': list(messages),
            'tools': [{'name': 'file_read', 'description': 'd' * 4500}],
            'model': {'profile_id': profile_id},
            'media': {'sent_image_refs': [f'm:{idx}'], 'attachment_ids': ['att1'], 'sent_attachment_ids': ['att1']},
        }
        step_id = store.start_step(run_id, req)
        call = ToolCall(f'c-{idx}', 'code_run', {'script': f'print({idx})'})
        reply = ModelReply(
            text=f'reply-{idx}',
            calls=(call,),
            usage=usage or {'prompt_tokens': 1000, 'completion_tokens': 200, 'total_tokens': 1200},
        )
        store.commit_reply(step_id, reply, {'code_run': '1'})
        cid = store.calls(run_id)[-1]['id']
        store.dispatch(cid, may_have_effect=True)
        store.result(cid, 'succeeded', 'confirmed', {'ok': True})
        messages.append({'role': 'assistant', 'content': f'reply-{idx}:' + ('a' * msg_size)})
        steps.append((step_id, req))
    out_id = None
    if include_output:
        saved = store.save_code_output(
            sid, 'call-0', {'stdout': 'log-' * 3000, 'stderr': ''}, {'stdout': 12000, 'stderr': 0}, 100000,
        )
        out_id = saved['output_id']
    store.finish(run_id, 'completed', 'done')
    return sid, run_id, steps, out_id


class StorageLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name) / 'data'
        self.state_dir = self.data_dir / 'state'
        self.ws = Path(self.tmp.name) / 'workspace'
        self.ws.mkdir(parents=True)
        (self.ws / 'keep_me.txt').write_text('precious user file', encoding='utf-8')
        self.db_path = self.state_dir / 'state.db'
        self.store = Store(self.db_path)
        self.addCleanup(lambda: self.store.close())

    def test_fresh_db_uses_incremental_auto_vacuum_and_v30(self):
        self.assertEqual(self.store.db.execute('PRAGMA user_version').fetchone()[0], migrations.SCHEMA_VERSION)
        self.assertGreaterEqual(migrations.SCHEMA_VERSION, 30)
        self.assertEqual(self.store.db.execute('PRAGMA auto_vacuum').fetchone()[0], 2)
        tables = {r[0] for r in self.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn('usage_rollups', tables)
        scols = {r[1] for r in self.store.db.execute("PRAGMA table_info('sessions')")}
        self.assertTrue({'pinned_at', 'skeletonized_at', 'cold_archive_path'} <= scols)

    def test_v29_upgrade_to_v30_and_vacuum_enables_incremental(self):
        v29_path = Path(self.tmp.name) / 'legacy_v29.db'
        with patch.object(migrations, 'SCHEMA_VERSION', 29), patch.object(
            migrations, 'MIGRATIONS', tuple(m for m in migrations.MIGRATIONS if m[0] <= 29)
        ):
            with Store(v29_path) as old_store:
                sid = old_store.create_session(str(self.ws))
                old_store.db.execute('PRAGMA auto_vacuum=NONE')
        with Store(v29_path) as upgraded:
            self.assertEqual(upgraded.db.execute('PRAGMA user_version').fetchone()[0], migrations.SCHEMA_VERSION)
            self.assertIsNone(upgraded.session_info(sid)['pinned_at'])
            self.assertIsNone(upgraded.session_info(sid)['skeletonized_at'])
            vac = archive.vacuum(upgraded)
            self.assertEqual(vac['auto_vacuum'], 2)

    def test_l0_frame_dedup_prevents_quadratic_growth_and_hydrates_losslessly(self):
        sid, _run, steps, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=8, msg_size=5000)
        blob_count = self.store.db.execute('SELECT COUNT(*) FROM request_blobs').fetchone()[0]
        self.assertGreaterEqual(blob_count, 8)
        last_step_id, last_req = steps[-1]
        raw_last = self.store.db.execute('SELECT request_json FROM steps WHERE id=?', (last_step_id,)).fetchone()[0]
        self.assertIn(archive.BLOB_MARKER, raw_last)
        # Raw stored JSON for step 8 is much smaller than the full hydrated payload (~85KB+).
        raw_full = len(json.dumps(last_req, ensure_ascii=False))
        self.assertLess(len(raw_last), raw_full // 3)
        # Hydrated inspection matches exact original request.
        inspected = recorded(self.store, sid, last_step_id)
        self.assertEqual(inspected['kind'], 'recorded')
        self.assertEqual(inspected['request'], last_req)

    def test_l4_archive_preserves_blob_refs_so_gc_never_deletes_live_blobs(self):
        sid, _run, steps, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=5, msg_size=5000)
        # Archive all steps into L4 (keeping 0 hot).
        archived = archive.archive(self.store, apply=True, keep_steps=0)
        self.assertGreaterEqual(archived['records'], 1)
        # Ensure L4 stub includes blob_refs and model_projection.
        raw_first = self.store.db.execute('SELECT request_json FROM steps WHERE id=?', (steps[0][0],)).fetchone()[0]
        ref = archive.reference(raw_first)
        self.assertIsNotNone(ref)
        self.assertIn('blob_refs', ref)
        self.assertEqual(ref['model_projection']['model']['profile_id'], 'gpt-sol')
        # Add one genuinely orphaned blob with old created_at.
        orphan_sha = 'a' * 64
        self.store.db.execute(
            'INSERT INTO request_blobs(sha256, kind, data, created_at) VALUES (?,?,?,?)',
            (orphan_sha, 'message', b'fake', _old_iso(5)),
        )
        gc_res = self.store.gc_storage(data_dir=self.data_dir, grace_seconds=60, apply=True)
        self.assertEqual(gc_res['blobs_orphaned'], 1)
        # Every archived L4 step still hydrates cleanly!
        for step_id, orig_req in steps:
            self.assertEqual(recorded(self.store, sid, step_id)['request'], orig_req)
        self.assertIsNone(
            self.store.db.execute('SELECT 1 FROM request_blobs WHERE sha256=?', (orphan_sha,)).fetchone()
        )

    def test_l2_warm_skeletonization_keeps_dialogue_fts_usage_and_image_refs(self):
        sid, _run, steps, out_id = _create_sample_session_with_steps(
            self.store, self.ws, num_steps=4, msg_size=4000, profile_id='pro-model', include_output=True,
        )
        # Attach a file checkpoint before backdating session events.
        cp = FileCheckpoints(self.store)
        cp.configure(sid, True)
        cp_rec = cp.capture(sid, None, 'start')
        # Backdate events so session qualifies as >30 days old.
        self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?', (_old_iso(45), sid))
        self.store.db.execute('UPDATE sessions SET created_at=? WHERE id=?', (_old_iso(45), sid))

        pricing = {'pro-model': {'input_per_1m': 10.0, 'output_per_1m': 20.0, 'currency': 'USD'}}
        usage_before = session_usage(
            self.store.db, sid, pricing_by_profile=pricing, default_profile_id='fallback', db_path=self.db_path,
        )
        dry = self.store.skeletonize_sessions(older_than_days=30, keep_recent_steps_per_session=1, apply=False)
        self.assertEqual(dry['sessions'], 1)
        self.assertGreater(dry['estimated_reclaimed_bytes'], 10000)

        res = self.store.skeletonize_sessions(older_than_days=30, keep_recent_steps_per_session=1, apply=True)
        self.assertEqual(res['sessions'], 1)
        self.assertEqual(res['steps_skeletonized'], 3)
        self.assertEqual(res['outputs_skeletonized'], 1)
        self.assertEqual(res['checkpoints_released'], 1)

        # Conversation messages and FTS5 remain intact.
        self.assertGreaterEqual(len(self.store.visible_message_rows(sid)), 2)
        found = self.store.context_find(sid, query='reply-2')
        self.assertTrue(found['records'])

        # Image projections and billing stay exact without decompressing skeletonized steps!
        self.assertEqual(self.store.accepted_image_refs(sid), {'m:0', 'm:1', 'm:2', 'm:3'})
        usage_after = session_usage(
            self.store.db, sid, pricing_by_profile=pricing, default_profile_id='fallback', db_path=self.db_path,
        )
        self.assertEqual(usage_after['prompt_tokens'], usage_before['prompt_tokens'])
        self.assertEqual(usage_after['estimated_cost'], usage_before['estimated_cost'])

        # Request inspection & code_output return clear expired markers.
        skel_report = recorded(self.store, sid, steps[0][0])
        self.assertEqual(skel_report['kind'], 'skeletonized')
        self.assertTrue(self.store.code_output(sid, out_id)['expired'])
        self.assertTrue(cp.get(sid, cp_rec['id'])['released_at'])
        with self.assertRaisesRegex(ValueError, 'checkpoint_blobs_released'):
            cp.preview(sid, cp_rec['id'])

    def test_six_guardrails_protect_sessions_from_auto_skeletonization(self):
        # 1) pinned
        s_pin, _, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2000)
        self.store.pin_session(s_pin, True)
        # 2) retained
        s_ret, _, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2000)
        self.store.db.execute("UPDATE sessions SET workspace_kind='retained' WHERE id=?", (s_ret,))
        # 3) needs_review
        s_rev, r_rev, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2000)
        # 5) automation_tasks
        s_auto, _, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2000)
        self.store.db.execute('CREATE TABLE IF NOT EXISTS automation_tasks (id TEXT PRIMARY KEY, session TEXT NOT NULL)')
        self.store.db.execute("INSERT INTO automation_tasks VALUES ('t1', ?)", (s_auto,))
        # 6) workbench.sqlite
        s_wb, _, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2000)
        wb_db = self.state_dir / 'workbench.sqlite'
        conn = sqlite3.connect(wb_db)
        try:
            conn.execute('CREATE TABLE rooms (id TEXT PRIMARY KEY, native_session TEXT)')
            conn.execute("INSERT INTO rooms VALUES ('rm1', ?)", (s_wb,))
            conn.commit()
        finally:
            conn.close()
        # 7) eligible old session
        s_ok, _, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2000)
        # Mark needs_review and create active session after completed fixtures so claim() is unblocked.
        self.store.db.execute("UPDATE runs SET status='needs_review' WHERE id=?", (r_rev,))
        ws_act = Path(self.tmp.name) / 'ws_active'
        ws_act.mkdir(exist_ok=True)
        s_act = self.store.create_session(str(ws_act))
        self.store.enqueue(s_act, 'active')
        self.store.claim(s_act)

        for s in (s_pin, s_ret, s_rev, s_act, s_auto, s_wb, s_ok):
            self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?', (_old_iso(60), s))
            self.store.db.execute('UPDATE sessions SET created_at=? WHERE id=?', (_old_iso(60), s))

        pmap = protected_root_sessions(self.store)
        self.assertIn(s_pin, pmap['pinned_or_retained'])
        self.assertIn(s_ret, pmap['pinned_or_retained'])
        self.assertIn(s_rev, pmap['needs_review'])
        self.assertIn(s_act, pmap['active'])
        self.assertIn(s_auto, pmap['project_or_automation'])
        self.assertIn(s_wb, pmap['workbench'])

        res = self.store.skeletonize_sessions(older_than_days=30, keep_recent_steps_per_session=0, apply=True)
        self.assertEqual(res['session_ids'], [s_ok])

    def test_trash_restore_hard_purge_delegation_tree_and_billing_rollup(self):
        # Root session with child delegation session, sandbox dirs, attachment, and checkpoint.
        sid, run_id, _, _ = _create_sample_session_with_steps(
            self.store, self.ws, num_steps=3, msg_size=2000, profile_id='m1',
            usage={'prompt_tokens': 500, 'completion_tokens': 100, 'total_tokens': 600},
            include_output=True,
        )
        child_sid = self.store.create_session(str(self.ws))
        child_origin_call = self.store.db.execute(
            'SELECT c.id FROM calls c JOIN steps st ON st.id=c.step_id WHERE st.run_id=? LIMIT 1', (run_id,)
        ).fetchone()[0]
        self.store.db.execute(
            'INSERT INTO delegations(id, root_run_id, origin_run_id, origin_call_id, child_session_id, '
            'profile_snapshot_json, effective_policy_json, budget_scope_id, request_json, created_seq) '
            "VALUES ('del1', ?, ?, ?, ?, '{}', '{}', 'b1', '{\"task\":\"sub\"}', 1)",
            (run_id, run_id, child_origin_call, child_sid),
        )
        # Create sandbox dirs matching session IDs.
        task_dir = self.data_dir / 'tasks' / sid
        rt_dir = self.data_dir / 'runtime' / sid
        task_dir.mkdir(parents=True)
        rt_dir.mkdir(parents=True)
        (task_dir / 'scratch.txt').write_text('temp', encoding='utf-8')
        (rt_dir / 'runner.py').write_text('pass', encoding='utf-8')
        self.store.db.execute(
            'INSERT INTO session_directories(session_id, files_dir, runtime_dir) VALUES (?,?,?)',
            (sid, str(task_dir), str(rt_dir)),
        )
        # Soft-delete -> shows in trash -> restore -> soft-delete again.
        self.store.delete_session(sid)
        trash = self.store.deleted_sessions()
        self.assertEqual([item['id'] for item in trash], [sid])
        self.assertEqual(trash[0]['child_session_count'], 1)
        restored = self.store.restore_session(sid)
        self.assertTrue(restored['restored'])
        self.assertEqual(self.store.deleted_sessions(), [])
        self.assertIsNone(self.store.session_info(child_sid)['deleted_at'])

        # Branch protection prevents hard purge of parent.
        branch_res = self.store.branch_session(sid, run_id, 'rk-1')
        branch_sid = branch_res['session']
        self.store.delete_session(sid)
        with self.assertRaisesRegex(ValueError, 'surviving branched'):
            self.store.purge_sessions([sid], temp_dir=self.data_dir, apply=True)
        # Remove branch first, then purge parent.
        self.store.delete_session(branch_sid)
        self.store.purge_sessions([branch_sid], temp_dir=self.data_dir, apply=True)
        purge_res = self.store.purge_sessions([sid], temp_dir=self.data_dir, apply=True)
        self.assertEqual(purge_res['purged_roots'], 1)
        self.assertEqual(purge_res['purged_sessions'], 2)
        # Sandbox removed, user workspace untouched!
        self.assertFalse(task_dir.exists())
        self.assertFalse(rt_dir.exists())
        self.assertTrue((self.ws / 'keep_me.txt').is_file())
        # FTS5 & core tables have zero remnants.
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM history_fts_meta').fetchone()[0], 0)
        # Usage rollup preserved exact token totals (3 steps * 600 = 1800 tokens)!
        rollups = self.store.usage_rollup_rows()
        self.assertEqual(sum(r['total_tokens'] for r in rollups), 1800)
        self.assertEqual(sum(r['steps'] for r in rollups), 3)

        # Follow-up GC removes orphaned blobs/L4 cleanly.
        gc_res = self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)
        self.assertTrue(gc_res['incremental_vacuum_ran'])
        self.assertEqual(self.store.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_cold_archive_roundtrip_and_usage_rollup_conservation(self):
        sid, _run, steps, out_id = _create_sample_session_with_steps(
            self.store, self.ws, num_steps=2, msg_size=2000, profile_id='m1',
            usage={'prompt_tokens': 300, 'completion_tokens': 50, 'total_tokens': 350},
            include_output=True,
        )
        # Also archive one step to L4 before cold export to test hydration inside cold bundle.
        archive.archive(self.store, apply=True, keep_steps=0)
        res = self.store.archive_sessions_cold([sid], archive_dir=self.data_dir / 'archive', temp_dir=self.data_dir, apply=True)
        self.assertEqual(len(res['archived']), 1)
        bundle_path = Path(res['archived'][0]['bundle_path'])
        self.assertTrue(bundle_path.is_file())
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
        # Usage rollup holds 2 * 350 = 700 tokens.
        self.assertEqual(sum(r['total_tokens'] for r in self.store.usage_rollup_rows()), 700)
        # Purge GC wipes old L4 & blobs — bundle must be fully self-contained!
        self.store.gc_storage(data_dir=self.data_dir, temp_dir=self.data_dir, grace_seconds=0, apply=True)
        restored = self.store.restore_cold_session(bundle_path)
        self.assertTrue(restored['restored'])
        # Rollup debited back to 0 so totals are never double-counted!
        self.assertEqual(sum(r['total_tokens'] for r in self.store.usage_rollup_rows()), 0)
        self.assertEqual(recorded(self.store, sid, steps[-1][0])['request'], steps[-1][1])
        self.assertIn('log-', self.store.code_output(sid, out_id)['streams']['stdout'])
        self.assertTrue(self.store.context_find(sid, query='reply-1')['records'])

    def test_memory_salience_decay_orders_catalog_without_deleting_files(self):
        mem = Memory(self.data_dir / 'memory', index_path=self.state_dir / 'memory_index.db')
        now_dt = datetime.now(timezone.utc)
        s_hot = compute_entry_salience(
            kind='preference', scope='global', applicability='active', hit_count=12,
            updated_at=now_dt.isoformat(), last_used_at=now_dt.isoformat(), now=now_dt,
        )
        s_cold = compute_entry_salience(
            kind='playbook', scope='global', applicability='active', hit_count=0,
            updated_at=(now_dt - timedelta(days=120)).isoformat(), last_used_at='', now=now_dt,
        )
        s_expired = compute_entry_salience(
            kind='fact', scope='global', applicability='expired', hit_count=5,
            updated_at=now_dt.isoformat(), last_used_at=now_dt.isoformat(), now=now_dt,
        )
        self.assertGreater(s_hot, s_cold)
        self.assertGreater(s_hot, s_expired)
        # Verify catalog_entries assigns salience and keeps pinned entries first.
        mem.apply_write({
            'action': 'create', 'id': 'pref-old', 'kind': 'preference', 'scope': 'global',
            'title': 'Old Pref', 'summary': 'old summary', 'body': 'old body', 'basis': 'user',
        }, actor='user')
        mem.apply_write({
            'action': 'create', 'id': 'pref-pin', 'kind': 'preference', 'scope': 'global',
            'title': 'Pinned Pref', 'summary': 'pin summary', 'body': 'pin body',
            'pinned': True, 'basis': 'user',
        }, actor='user')
        cat = mem.catalog_entries()
        self.assertEqual(cat['entries'][0]['id'], 'pref-pin')
        self.assertIn('salience', cat['entries'][1])
        old_before = next(e for e in cat['entries'] if e['id'] == 'pref-old')['salience']
        mem.get(['pref-old'])
        cat_after = mem.catalog_entries()
        old_after = next(e for e in cat_after['entries'] if e['id'] == 'pref-old')['salience']
        self.assertGreater(old_after, old_before)
        self.assertTrue((self.data_dir / 'memory' / 'pref-old.md').is_file())

    def test_retention_config_validation_and_clean_eval_artifacts(self):
        cfg = normalize_retention_config({'warm_after_days': 14, 'max_storage_mib': 1024})
        self.assertEqual(cfg['warm_after_days'], 14)
        self.assertEqual(cfg['trash_retention_days'], RETENTION_DEFAULTS['trash_retention_days'])
        with self.assertRaises(ModelConfigError):
            normalize_retention_config({'max_storage_mib': 10})
        with self.assertRaises(ModelConfigError):
            normalize_retention_config({'unknown_key': 1})

        eval_old = self.data_dir / 'evals' / 'run-old'
        eval_new = self.data_dir / 'evals' / 'run-new'
        eval_old.mkdir(parents=True)
        eval_new.mkdir(parents=True)
        ro_file = eval_old / 'a.bin'
        ro_file.write_bytes(b'x' * 4096)
        os.chmod(ro_file, 0o444)
        (eval_new / 'b.bin').write_bytes(b'y' * 2048)
        os.utime(eval_old, (1000000, 1000000))
        dry = clean_eval_artifacts(self.data_dir, keep_latest=1, apply=False)
        self.assertEqual(dry['matched_runs'], 1)
        self.assertEqual(dry['matched_bytes'], 4096)
        done = clean_eval_artifacts(self.data_dir, keep_latest=1, apply=True)
        self.assertEqual(done['removed_runs'], 1)
        self.assertFalse(eval_old.exists())
        self.assertTrue(eval_new.exists())

    def test_cli_records_and_session_lifecycle_commands(self):
        sid, _, _, _ = _create_sample_session_with_steps(self.store, self.ws, num_steps=2, msg_size=2500)
        self.store.close()
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))

        def cli(*args):
            return subprocess.run(
                [sys.executable, '-X', 'utf8', '-m', 'nova', '--data-dir', str(self.data_dir), *args],
                env=env, capture_output=True, text=True, encoding='utf-8',
            )

        for args in (
            ('records', 'status'),
            ('records', 'gc'),
            ('records', 'maintain'),
            ('records', 'skeletonize', '--older-than-days', '0'),
            ('session', 'pin', sid),
            ('session', 'unpin', sid),
            ('session', 'trash'),
        ):
            r = cli(*args)
            self.assertEqual(r.returncode, 0, f'{args}: {r.stderr}')
            json.loads(r.stdout)

        status_data = json.loads(cli('records', 'status').stdout)
        self.assertIn('lifecycle', status_data)
        self.assertEqual(status_data['lifecycle']['active_sessions_count'], 1)


class BridgeStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_storage_and_session_lifecycle_bridge_ops(self):
        from types import SimpleNamespace
        from nova.bridge import BridgeRegistry, BridgeRuntime, DomainEventBus, Principal
        from nova.bridge.plugins import register_default_plugins
        from nova.execution import ExecutionHost

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'data'
            cfg_dir = data_dir / 'config'
            cfg_dir.mkdir(parents=True)
            (cfg_dir / 'channels.toml').write_text('[channels.c1]\nbase_url = "https://example.com"\napi_key = "k"\n', encoding='utf-8')
            (cfg_dir / 'models.toml').write_text(
                '[models.m1]\nchannel = "c1"\nmodel_id = "gpt-test"\nprotocol = "oai_chat"\n'
                'context_window = 128000\nmax_tokens = 16384\n',
                encoding='utf-8',
            )
            (cfg_dir / 'settings.toml').write_text('[selection]\nmain = "m1"\n', encoding='utf-8')
            ws = root / 'ws'
            ws.mkdir()
            store = Store(data_dir / 'state' / 'state.db')
            try:
                sid, _, _, _ = _create_sample_session_with_steps(store, ws, num_steps=2, msg_size=1500)
                args = SimpleNamespace(
                    home=data_dir / 'state', data_dir=data_dir, temp_dir=data_dir,
                    config_dir=cfg_dir, retention=dict(RETENTION_DEFAULTS),
                )

                class _FakeBridge:
                    RUNTIME_BOOL_KEYS = ()
                    RUNTIME_EXTRA_KEYS = ()

                    def __init__(self):
                        self.store = store
                        self.args = args
                        self.demo = False
                        self.host = ExecutionHost()
                        self.controllers = self.host.controllers
                        self.errors = self.host.errors
                        self.compacting_sessions = set()
                        self.novalink = None
                        self._mutation_lock = asyncio.Lock()

                    def busy(self, _sid):
                        return False

                    def mutation_lock(self):
                        return self._mutation_lock

                    def features(self):
                        return {}

                    def default_approval_mode(self):
                        return 'trusted'

                bridge = _FakeBridge()
                reg = BridgeRegistry()
                bus = DomainEventBus(store)
                rt = BridgeRuntime(bridge, reg, bus)
                register_default_plugins(reg, None)
                desktop = Principal(surface='desktop', owner=None, client='test')
                remote = Principal(surface='remote', owner='u1', client='test')

                st = await rt.call('storage.get_state', {}, principal=desktop)
                self.assertEqual(st['policy']['warm_after_days'], 30)
                updated = await rt.call(
                    'storage.update_policy',
                    {'revision': st['settings_revision'], 'policy': {'warm_after_days': 14}},
                    principal=desktop,
                )
                self.assertEqual(updated['policy']['warm_after_days'], 14)

                # Pin / unpin via Bridge
                pinned = await rt.call('sessions.pin', {'session': sid, 'pinned': True}, principal=desktop)
                self.assertIsNotNone(pinned['session']['pinned_at'])

                # Remote permanent delete must be denied.
                from nova.bridge.errors import BRIDGE_ACCESS_DENIED, NovaError
                with self.assertRaises(NovaError) as denied:
                    await rt.call('sessions.delete', {'session': sid, 'permanent': True}, principal=remote)
                self.assertEqual(denied.exception.code, BRIDGE_ACCESS_DENIED)

                # Soft delete -> list_deleted -> restore -> purge
                await rt.call('sessions.delete', {'session': sid, 'permanent': False}, principal=desktop)
                deleted = await rt.call('sessions.list_deleted', {}, principal=desktop)
                self.assertEqual([d['id'] for d in deleted['deleted']], [sid])
                await rt.call('sessions.restore', {'session': sid}, principal=desktop)
                await rt.call('sessions.delete', {'session': sid, 'permanent': False}, principal=desktop)
                purged = await rt.call('sessions.purge', {'sessions': [sid], 'all_deleted': False}, principal=desktop)
                self.assertEqual(purged['purged_roots'], 1)
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
