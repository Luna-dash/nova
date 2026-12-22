"""Regression suite for 8A persistence, crash recovery, and atomic durability contracts."""
from __future__ import annotations

import asyncio
import base64
from errno import ENOSPC
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from model_fixture import write_config
from nova.app import main as cli_main
from nova.attachments import AttachmentError, AttachmentService
from nova.bridge.plugins.sessions import _handle_attach
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.delegation.settlement import recover_application
from nova.file_checkpoints import FileCheckpoints
from nova.model import settings as settings_mod
from nova.model.profiles import load_model_config
from nova.model.schema import ModelConfigError
from nova.store.lock import HomeLock
from nova.store.sqlite import Store
from nova.workbench.repository import Repository as WorkbenchRepository


def _png_bytes(color: str = 'red', size: tuple[int, int] = (6, 7)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'PNG')
    return buf.getvalue()


_CONFIG_CRASH_CHILD = r"""
import os, sys
from pathlib import Path
from unittest.mock import patch
from nova.model import settings as st

cfg = Path(sys.argv[1])
real = st.atomic_text

def stop(path, *args, **kwargs):
    real(path, *args, **kwargs)
    if Path(path).name == 'settings.toml':
        os._exit(73)

rev = st.read_config(cfg)['revision']
with patch.object(st, 'atomic_text', side_effect=stop):
    st.save_config(cfg, {'kind': 'rename_model', 'name': 'main', 'values': {'new_name': 'main-v2'}, 'revision': rev})
"""


class ContentAddressedIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        self.store = Store(self.root / 'state' / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)
        self.att_root = self.root / 'state' / 'attachments'
        self.service = AttachmentService(self.store, self.att_root)

    def test_reupload_heals_missing_truncated_corrupt_and_bridge_attach(self):
        raw = _png_bytes('blue')
        first = self.service.import_bytes(self.session, raw, name='diagram.png')
        aid = first['id']
        stored = self.store.attachment(self.session, aid)
        target = self.att_root / stored['relative_path']
        orig_stat = target.stat()

        # Healthy duplicate upload reuses existing file without rewriting.
        again_ok = self.service.import_bytes(self.session, raw, name='diagram.png')
        self.assertEqual(again_ok['id'], aid)
        self.assertEqual(target.stat().st_mtime_ns, orig_stat.st_mtime_ns)

        # Case 1: entire attachments directory missing (incomplete backup restore).
        target.unlink()
        self.att_root.rmdir()
        with self.assertRaisesRegex(AttachmentError, 'attachment_missing'):
            self.service.read_verified(self.session, aid)
        healed_missing = self.service.import_bytes(self.session, raw, name='diagram.png')
        self.assertEqual(healed_missing['id'], aid)
        self.assertEqual(self.service.read_verified(self.session, aid)[1], raw)

        # Case 2: 1-byte corruption healed via Bridge _handle_attach handler.
        target.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0xFF]))
        with self.assertRaisesRegex(AttachmentError, 'attachment_hash_changed'):
            self.service.read_verified(self.session, aid)
        ctx = SimpleNamespace(
            bridge=SimpleNamespace(
                store=self.store,
                args=SimpleNamespace(data_dir=self.root, config_dir=self.root / 'config'),
            )
        )
        healed_bridge = asyncio.run(
            _handle_attach(
                ctx,
                {
                    'session': self.session,
                    'data': base64.b64encode(raw).decode('ascii'),
                    'name': 'diagram.png',
                },
            )
        )
        self.assertEqual(healed_bridge['id'], aid)
        self.assertEqual(self.service.read_verified(self.session, aid)[1], raw)

        # Case 3: 0-byte truncation healed cleanly.
        target.write_bytes(b'')
        with self.assertRaises(AttachmentError):
            self.service.read_verified(self.session, aid)
        healed_empty = self.service.import_bytes(self.session, raw, name='diagram.png')
        self.assertEqual(healed_empty['id'], aid)
        self.assertEqual(self.service.read_verified(self.session, aid)[1], raw)

    def test_reupload_refuses_unsafe_relative_path_or_nonregular_target(self):
        raw = _png_bytes('green')
        first = self.service.import_bytes(self.session, raw, name='safe.png')
        aid = first['id']
        stored = self.store.attachment(self.session, aid)
        target = self.att_root / stored['relative_path']

        # Replace target file with a directory: re-upload must refuse to clobber it.
        target.unlink()
        target.mkdir()
        with self.assertRaisesRegex(AttachmentError, 'invalid_attachment_path'):
            self.service.import_bytes(self.session, raw, name='safe.png')
        target.rmdir()

        # Tamper DB relative_path to attempt traversal: must fail closed.
        outside = self.root / 'escape.png'
        self.store.db.execute("UPDATE artifacts SET relative_path='../escape.png' WHERE id=?", (aid,))
        with self.assertRaisesRegex(AttachmentError, 'invalid_attachment_path'):
            self.service.import_bytes(self.session, raw, name='safe.png')
        self.assertFalse(outside.exists())

    def test_file_checkpoint_put_heals_corrupted_object_and_rejects_nonfile(self):
        checkpoints = FileCheckpoints(self.store)
        sample = self.ws / 'doc.txt'
        sample.write_text('important content', encoding='utf-8')
        cp1 = checkpoints.capture(self.session, None, 'start')
        digest = cp1['manifest']['doc.txt']['hash']
        obj_path = checkpoints.objects / digest

        # Corrupt object on disk -> blob() detects corruption.
        obj_path.write_bytes(b'truncated')
        with self.assertRaisesRegex(ValueError, 'checkpoint_object_corrupt'):
            checkpoints.blob(digest)

        # Re-capturing identical content verifies and heals the corrupt object instead of skipping!
        cp2 = checkpoints.capture(self.session, None, 'end')
        self.assertEqual(cp2['manifest']['doc.txt']['hash'], digest)
        self.assertEqual(checkpoints.blob(digest), b'important content')

        # Replacing object with a directory fails closed.
        obj_path.unlink()
        obj_path.mkdir()
        with self.assertRaisesRegex(ValueError, 'invalid_checkpoint_object'):
            checkpoints.put(b'important content')


class ConfigTxnRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _crash_rename_main(self, cfg_dir: Path) -> None:
        env = dict(__import__('os').environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        proc = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-c', _CONFIG_CRASH_CHILD, str(cfg_dir)],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=15,
        )
        self.assertEqual(proc.returncode, 73, proc.stderr)

    def test_transient_io_errors_preserve_txn_block_overwrite_and_recover_cleanly(self):
        normal_dir = write_config(self.root / 'normal')
        rev = settings_mod.read_config(normal_dir)['revision']
        settings_mod.save_config(
            normal_dir,
            {'kind': 'rename_model', 'name': 'main', 'values': {'new_name': 'main-v2'}, 'revision': rev},
        )
        expected = {n: (normal_dir / n).read_bytes() for n in ('channels.toml', 'models.toml', 'settings.toml')}

        for mode in ('enospc', 'perm', 'real_win_lock'):
            with self.subTest(mode=mode):
                cfg = write_config(self.root / mode)
                self._crash_rename_main(cfg)
                txn_path = cfg / settings_mod._TXN_FILENAME
                self.assertTrue(txn_path.is_file())

                if mode == 'real_win_lock':
                    if sys.platform != 'win32':
                        continue
                    with (cfg / 'models.toml').open('rb'):
                        with self.assertRaises(OSError):
                            settings_mod.recover_pending_config_txn(cfg)
                        # Subsequent save_config while locked must also fail closed without clobbering txn!
                        with self.assertRaises(OSError):
                            settings_mod.save_config(
                                cfg,
                                {'kind': 'settings', 'values': {'max_steps': 99}, 'revision': 'stale'},
                            )
                else:
                    injected = OSError(ENOSPC, 'no space') if mode == 'enospc' else PermissionError('file busy')
                    with patch.object(settings_mod, 'atomic_text', side_effect=injected):
                        with self.assertRaises(OSError):
                            settings_mod.recover_pending_config_txn(cfg)
                        with self.assertRaises(OSError):
                            settings_mod.read_raw_bundle(cfg)
                        with self.assertRaises(OSError):
                            settings_mod.save_config(
                                cfg,
                                {'kind': 'settings', 'values': {'max_steps': 99}, 'revision': 'stale'},
                            )

                self.assertTrue(txn_path.is_file(), 'transient I/O error must preserve .config_txn.json')
                self.assertEqual([p.name for p in cfg.iterdir() if 'corrupt' in p.name], [])

                # Fault cleared: retry rolls forward to exact normal state!
                self.assertTrue(settings_mod.recover_pending_config_txn(cfg))
                self.assertFalse(txn_path.exists())
                actual = {n: (cfg / n).read_bytes() for n in ('channels.toml', 'models.toml', 'settings.toml')}
                self.assertEqual(actual, expected)
                load_model_config(cfg)

                # Third call is an idempotent no-op.
                self.assertFalse(settings_mod.recover_pending_config_txn(cfg))
                self.assertEqual({n: (cfg / n).read_bytes() for n in ('channels.toml', 'models.toml', 'settings.toml')}, expected)

    def test_synced_bundle_crash_after_channel_swap_survives_transient_error_and_cli_recovers(self):
        cfg = write_config(self.root / 'sync_cfg')
        target_files = {
            'channels.toml': '[channels.cloud_gw]\nbase_url = "https://api.example.com/v1"\ndriver = "openai-compatible"\napi_key = "sk-cloud-secret"\n',
            'models.toml': '[models.cloud_main]\nchannel = "cloud_gw"\nmodel_id = "gpt-5"\nprotocol = "oai_chat"\ncontext_window = 128000\nmax_tokens = 4096\n',
            'settings.toml': '[selection]\nmain = "cloud_main"\n',
        }
        real_atomic = settings_mod.atomic_text

        def crash_after_channels(path, content, *args, **kwargs):
            real_atomic(path, content, *args, **kwargs)
            if Path(path).name == 'channels.toml':
                raise RuntimeError('power cut after channels.toml swap')

        with patch.object(settings_mod, 'atomic_text', side_effect=crash_after_channels):
            with self.assertRaisesRegex(RuntimeError, 'power cut'):
                settings_mod.apply_synced_bundle(cfg, target_files)

        # Unrecovered state has broken cross-file reference (channels=cloud_gw, models=gateway).
        with self.assertRaises(ModelConfigError):
            load_model_config(cfg)

        # Transient write failure during first recovery attempt must NOT quarantine journal!
        with patch.object(settings_mod, 'atomic_text', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                settings_mod.recover_pending_config_txn(cfg)
        self.assertTrue((cfg / settings_mod._TXN_FILENAME).is_file())

        # CLI `nova recover` under HomeLock recovers the pending config txn automatically!
        data_dir = self.root / 'cli_data'
        rc = cli_main(['--data-dir', str(data_dir), '--config-dir', str(cfg), 'recover'])
        self.assertEqual(rc, 0)
        self.assertFalse((cfg / settings_mod._TXN_FILENAME).exists())
        loaded = load_model_config(cfg)
        self.assertIn('cloud_main', loaded.models)
        self.assertNotIn('sk-cloud-secret', json.dumps(settings_mod.read_config(cfg)))

    def test_migrate_credential_validates_config_before_writing_vault(self):
        cfg = write_config(self.root / 'bad_cfg')
        # Break models.toml reference so _validate(docs) fails.
        (cfg / 'settings.toml').write_text('[selection]\nmain = "nonexistent_profile"\n', encoding='utf-8')
        vault = MagicMock()
        vault.status.return_value = {'locked': False, 'cards': []}
        with self.assertRaises(ModelConfigError):
            settings_mod.migrate_channel_credential_to_vault(cfg, 'gateway', vault)
        vault.save.assert_not_called()


class StoreCrashRecoveryBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        self.db_path = self.root / 'state' / 'state.db'

    def test_recover_rejects_unconsumed_answer_while_preserving_message_and_steer(self):
        with Store(self.db_path) as store:
            sid = store.create_session(self.ws)
            store.enqueue(sid, 'ask something')
            run = store.claim(sid)
            step = store.start_step(run, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('q1', 'ask_user', {'question': 'Continue?'}),)), {'ask_user': '2'})
            q_call = store.calls(run)[0]['id']
            store.dispatch(q_call, may_have_effect=False)
            store.waiting(run, {'id': q_call, 'text': 'Continue?'})
            ans = store.accept(sid, run, 'answer', {'question_id': q_call, 'text': 'yes'})
            msg = store.accept(sid, run, 'message', {'text': 'extra note'})
            steer = store.accept(sid, run, 'steer', {'text': 'be careful'})

        with Store(self.db_path) as store:
            self.assertEqual(store.recover(), [run])
            self.assertEqual(store.run(run)['status'], 'interrupted')
            self.assertEqual(store.input(sid, ans.input_id)['state'], 'rejected')
            self.assertEqual(store.input(sid, msg.input_id)['state'], 'queued')
            self.assertEqual(store.input(sid, steer.input_id)['state'], 'queued')

    def test_recover_application_cleans_orphan_input_on_closed_delegation(self):
        with Store(self.db_path) as store:
            sid = store.create_session(self.ws)
            proj = store.create_project(self.ws, 'Goal', ['Done'], source='user', reason='init')
            store.bind_project(sid, proj['id'])
            item = store.add_work_item(proj['id'], proj['version'], 'Item 1', ['ok'], source='user', reason='plan')
            store.enqueue(sid, 'delegate work')
            parent_run = store.claim(sid)
            attempt = store.claim_work_item(
                item['id'], item['version'], proj['version'],
                owner='worker', session_id=sid, run_id=parent_run, source='user', reason='claim',
            )
            step = store.start_step(parent_run, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'check'}),)), {})
            call_id = store.calls(parent_run)[-1]['id']
            store.dispatch(call_id, may_have_effect=True)
            svc = DelegationService(
                store, [WorkerProfile('readonly', 'm1')],
                parent_tools=lambda _: READ_TOOLS, budget_scope=lambda r: 'b:' + r,
            )
            rec = svc.create(origin_run_id=parent_run, origin_call_id=call_id, profile='readonly', task='check')
            store.db.execute('UPDATE work_attempts SET delegation_id=? WHERE id=?', (rec['id'], attempt['id']))
            # Simulate anomalous crash state: delegation closed before its unclaimed input was cancelled.
            store.close_delegation(rec['id'])

        with Store(self.db_path) as store:
            recovered = recover_application(store)
            self.assertEqual(recovered, [parent_run])
            self.assertEqual(store.queued_input_ids(rec['child_session_id']), [])
            self.assertTrue(store.work_attempt_execution_settled(attempt['id']))
            self.assertEqual(store.work_attempt(attempt['id'])['state'], 'blocked')

    def test_recover_converges_interrupted_file_restore_plan_and_invalidates_observations(self):
        valid_sha = 'a' * 64
        with Store(self.db_path) as store:
            sid = store.create_session(self.ws)
            sibling = store.create_session(self.ws)
            store.enqueue(sibling, 'prior turn')
            sib_run = store.claim(sibling)
            sib_step = store.start_step(sib_run, {})
            store.commit_reply(sib_step, ModelReply('observed'), {})
            store.finish(sib_run, 'completed')

            store.save_observed_file_hashes(sid, {'a.txt': valid_sha})
            store.save_observed_file_hashes(sibling, {'a.txt': valid_sha})

            files = FileCheckpoints(store)
            (self.ws / 'a.txt').write_text('v1', encoding='utf-8')
            (self.ws / 'b.txt').write_text('v1', encoding='utf-8')
            target = files.capture(sid, None, 'start')
            (self.ws / 'a.txt').write_text('v2', encoding='utf-8')
            (self.ws / 'b.txt').write_text('v2', encoding='utf-8')
            files.capture(sid, None, 'end')
            plan = files.preview(sid, target['id'])
            self.assertEqual(len(plan['changes']), 2)

        # Simulate a real hard process crash (os._exit) mid-apply after a.txt was restored and state='applying' committed.
        crash_script = (
            'import os, sys\n'
            'from pathlib import Path\n'
            'from unittest.mock import patch\n'
            'from nova.file_checkpoints import FileCheckpoints\n'
            'from nova.store.sqlite import Store\n'
            'db_path, sid, plan_id = Path(sys.argv[1]), sys.argv[2], sys.argv[3]\n'
            'real_replace = os.replace\n'
            'def die_on_b(src, dst):\n'
            '    if Path(dst).name == "b.txt":\n'
            '        os._exit(73)\n'
            '    return real_replace(src, dst)\n'
            'with Store(db_path) as store:\n'
            '    with patch("nova.file_checkpoints.os.replace", side_effect=die_on_b):\n'
            '        FileCheckpoints(store).apply(sid, plan_id)\n'
        )
        env = dict(__import__('os').environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
        proc = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-c', crash_script, str(self.db_path), sid, plan['id']],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=15,
        )
        self.assertEqual(proc.returncode, 73, proc.stderr)
        self.assertEqual((self.ws / 'a.txt').read_text(encoding='utf-8'), 'v1')
        self.assertEqual((self.ws / 'b.txt').read_text(encoding='utf-8'), 'v2')

        with HomeLock(self.root), Store(self.db_path) as store:
            store.recover()
            row = store.db.execute('SELECT state FROM file_restore_plans WHERE id=?', (plan['id'],)).fetchone()
            self.assertEqual(row[0], 'partial')
            # Session observations invalidated immediately.
            from nova.core.file_observations import INVALIDATED_HASH
            self.assertEqual(store.observed_file_hashes(sid).get('a.txt'), INVALIDATED_HASH)

            # Sibling session sharing the workspace also invalidates on next claim!
            store.enqueue(sibling, 'edit next')
            sib_next = store.claim(sibling)
            self.assertEqual(store.observed_file_hashes(sibling).get('a.txt'), INVALIDATED_HASH)
            store.finish(sib_next, 'completed')

            # Undo checkpoint recorded in files_restored event restores full v2 workspace cleanly!
            ev = store.db.execute(
                "SELECT payload_json FROM events WHERE session_id=? AND kind='files_restored' ORDER BY seq DESC LIMIT 1",
                (sid,),
            ).fetchone()
            undo_id = json.loads(ev[0])['undo']
            self.assertIsNotNone(undo_id)
            files = FileCheckpoints(store)
            undo_plan = files.preview(sid, undo_id)
            undo_res = files.apply(sid, undo_plan['id'], confirm_conflicts=True)
            self.assertEqual(undo_res['status'], 'completed')
            self.assertEqual((self.ws / 'a.txt').read_text(encoding='utf-8'), 'v2')
            self.assertEqual((self.ws / 'b.txt').read_text(encoding='utf-8'), 'v2')
            # Second recover is a no-op.
            self.assertEqual(store.recover(), [])


class WorkbenchRepositoryDurabilityTests(unittest.TestCase):
    def test_pragmas_atomic_rollback_and_corrupt_open_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'workbench.sqlite'
            with WorkbenchRepository(db_path) as repo:
                self.assertEqual(repo.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
                self.assertEqual(repo.db.execute('PRAGMA synchronous').fetchone()[0], 2)  # FULL
                self.assertEqual(repo.db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
                self.assertEqual(repo.db.execute('PRAGMA busy_timeout').fetchone()[0], 3000)

                seen = []
                repo.subscribe(lambda room, kind, seq: seen.append((room, kind, seq)))

                # Atomic rollback on create(): neither room row nor listener notification leaks.
                with patch.object(repo, '_event', side_effect= sqlite3.OperationalError('disk full')):
                    with self.assertRaises(sqlite3.OperationalError):
                        repo.create('Room A', tmp, True)
                self.assertEqual(repo.rooms(), [])
                self.assertEqual(seen, [])

                room = repo.create('Room A', tmp, True)
                self.assertEqual(len(repo.rooms()), 1)
                self.assertEqual([k for _, k, _ in seen], ['room_created'])

                # Atomic rollback on propose_task(): task row and event roll back together.
                seen.clear()
                with patch.object(repo, '_event', side_effect=sqlite3.OperationalError('disk full')):
                    with self.assertRaises(sqlite3.OperationalError):
                        repo.propose_task('t1', room, 'prov-1', 'req-1', 'prompt')
                self.assertEqual(repo.tasks(room), [])
                self.assertEqual(seen, [])

            # Corrupt DB fails fast and closes file handle cleanly (unlinks on Windows without PermissionError).
            corrupt_path = Path(tmp) / 'corrupt_wb.sqlite'
            corrupt_path.write_bytes(b'not a valid sqlite database header' * 8)
            with self.assertRaises(sqlite3.DatabaseError):
                WorkbenchRepository(corrupt_path)
            corrupt_path.unlink()
