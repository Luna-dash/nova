"""Phase 2B audit regression tests: workspace reading/searching, file commit concurrency, and contracts."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.app import build_parser
from nova.core.types import ToolContext
from nova.runtime import base_tools
from nova.store.sqlite import Store
from nova.tools import files as files_mod
from nova.tools import workspace as ws_mod
from nova.tools.files import file_tools
from nova.tools.workspace import MAX_FILE, Workspace, workspace_tools


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Phase2BFileCommitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.tools = {t.name: t for t in (*workspace_tools(), *file_tools())}

    def tearDown(self):
        self.tmp.cleanup()

    def _ctx(self, observed: dict | None = None) -> ToolContext:
        return ToolContext(
            self.root,
            asyncio.Event(),
            runtime_dir=self.root,
            observed_file_hashes={} if observed is None else observed,
        )

    async def test_external_concurrent_write_at_publish_is_detected_and_restored(self):
        """2B-01: External write landing right before atomic publish must not be silently lost."""
        target = self.root / 'doc.txt'
        target.write_bytes(b'A')
        observed = {}
        ctx = self._ctx(observed)

        read_res = await self.tools['file_read'].execute({'path': 'doc.txt'}, ctx)
        self.assertTrue(read_res.success, read_res.content)
        self.assertEqual(observed[str(target)], _sha256(b'A'))

        orig_publish = files_mod._publish_replace
        injected = False
        publish_status = None

        def inject_external_before_publish(src: Path, dst: Path, **kwargs):
            nonlocal injected, publish_status
            if not injected and dst == target:
                injected = True
                # Simulate an uncooperative external editor replacing the file right before publish.
                ext_tmp = dst.parent / 'ext_editor.tmp'
                ext_tmp.write_bytes(b'external')
                os.replace(ext_tmp, dst)
            pub = orig_publish(src, dst, **kwargs)
            if publish_status is None:
                publish_status = pub.status
            return pub

        with patch('nova.tools.files._publish_replace', side_effect=inject_external_before_publish):
            res = await self.tools['file_write'].execute(
                {'path': 'doc.txt', 'content': 'Z', 'mode': 'append'},
                ctx,
            )

        self.assertTrue(injected)
        self.assertEqual(publish_status, 'captured')
        self.assertFalse(res.success)
        self.assertEqual(res.effect, 'unknown')
        self.assertEqual(res.content['code'], 'concurrent_modification')
        self.assertTrue(res.content['restored_previous'])
        self.assertFalse(res.content['changed'])
        self.assertEqual(res.content['current_sha256'], _sha256(b'external'))
        self.assertEqual(res.content['current_bytes'], len(b'external'))
        self.assertEqual(res.content['displaced_sha256'], _sha256(b'external'))
        self.assertEqual(res.content['displaced_bytes'], len(b'external'))
        # External editor's exact bytes are intact on disk, and no leftover temp files remain.
        self.assertEqual(target.read_bytes(), b'external')
        self.assertEqual([p.name for p in self.root.iterdir()], ['doc.txt'])
        # Observed hash must NOT advance to AZ.
        self.assertEqual(observed[str(target)], _sha256(b'A'))

        # Subsequent edit with stale observed hash is rejected with hash_conflict + hint.
        stale = await self.tools['file_write'].execute(
            {'path': 'doc.txt', 'content': 'Z', 'mode': 'append'},
            ctx,
        )
        self.assertFalse(stale.success)
        self.assertEqual(stale.effect, 'none')
        self.assertEqual(stale.content['code'], 'hash_conflict')
        self.assertEqual(stale.content['current_sha256'], _sha256(b'external'))
        self.assertIn('Re-read', stale.content.get('hint', ''))

    async def test_triple_concurrent_race_preserves_conflict_backup_without_losing_bytes(self):
        """2B-01: If a third writer lands during rollback, its bytes are preserved as a conflict backup."""
        target = self.root / 'triple.txt'
        target.write_bytes(b'A')
        observed = {}
        ctx = self._ctx(observed)
        await self.tools['file_read'].execute({'path': 'triple.txt'}, ctx)

        orig_publish = files_mod._publish_replace
        call_no = 0

        def inject_two_external_writers(src: Path, dst: Path, **kwargs):
            nonlocal call_no
            call_no += 1
            if call_no == 1:
                dst.write_bytes(b'external_v2')
            elif call_no == 2:
                dst.write_bytes(b'external_v3')
            return orig_publish(src, dst, **kwargs)

        with patch('nova.tools.files._publish_replace', side_effect=inject_two_external_writers):
            res = await self.tools['file_write'].execute(
                {'path': 'triple.txt', 'content': 'Z', 'mode': 'append'},
                ctx,
            )

        self.assertFalse(res.success)
        self.assertEqual(res.effect, 'unknown')
        self.assertEqual(res.content['code'], 'concurrent_modification')
        self.assertFalse(res.content['restored_previous'])
        self.assertNotIn('current_sha256', res.content)
        self.assertNotIn('current_bytes', res.content)
        self.assertEqual(res.content['displaced_sha256'], _sha256(b'external_v2'))
        self.assertEqual(res.content['displaced_bytes'], len(b'external_v2'))
        backup_rel = res.content.get('conflict_backup')
        self.assertIsNotNone(backup_rel)
        backup_path = self.root / backup_rel
        self.assertTrue(backup_path.exists())
        # Neither external_v2 nor external_v3 was silently lost; observed hash stays at A.
        self.assertEqual({target.read_bytes(), backup_path.read_bytes()}, {b'external_v2', b'external_v3'})
        self.assertEqual(observed[str(target)], _sha256(b'A'))

    async def test_unsupported_filesystem_fails_closed_for_existing_edits_without_touching_disk(self):
        """R1-01A: Unsupported FS must refuse overwrite/append/patch fail-closed, never silently os.replace."""
        target = self.root / 'fs_check.txt'
        target.write_bytes(b'A')
        observed = {}
        ctx = self._ctx(observed)
        await self.tools['file_read'].execute({'path': 'fs_check.txt'}, ctx)
        h0 = _sha256(b'A')

        # Even if an external editor writes right before publish on an unsupported FS, target stays untouched.
        def unsupported_publish_with_external_write(src: Path, dst: Path, **kwargs):
            dst.write_bytes(b'external')
            return files_mod._PublishResult('unsupported')

        cases = [
            ('append', 'file_write', {'path': 'fs_check.txt', 'content': 'Z', 'mode': 'append'}),
            ('overwrite', 'file_write', {'path': 'fs_check.txt', 'content': 'AZ', 'mode': 'overwrite'}),
            ('patch', 'file_patch', {'path': 'fs_check.txt', 'old_content': 'A', 'new_content': 'AZ'}),
        ]
        for label, tool_name, args in cases:
            with self.subTest(mode=label):
                target.write_bytes(b'A')
                observed[str(target)] = h0
                with patch('nova.tools.files._publish_replace', side_effect=unsupported_publish_with_external_write):
                    res = await self.tools[tool_name].execute(args, ctx)
                self.assertFalse(res.success, res.content)
                self.assertEqual(res.effect, 'none')
                self.assertEqual(res.content['code'], 'atomic_capture_unsupported')
                self.assertFalse(res.content['changed'])
                self.assertEqual(target.read_bytes(), b'external')
                self.assertEqual([p.name for p in self.root.iterdir()], ['fs_check.txt'])
                self.assertEqual(observed[str(target)], h0)

        # New file creation (mode=create) uses O_CREAT|O_EXCL and remains unaffected.
        with patch('nova.tools.files._publish_replace', return_value=files_mod._PublishResult('unsupported')):
            created = await self.tools['file_write'].execute(
                {'path': 'brand_new.txt', 'content': 'fresh', 'mode': 'create'},
                ctx,
            )
        self.assertTrue(created.success, created.content)
        self.assertEqual(created.effect, 'confirmed')
        self.assertEqual((self.root / 'brand_new.txt').read_text(encoding='utf-8'), 'fresh')

        # Explicit host opt-in (allow_unsafe_replace=True) works and explicitly marks external_race_protection=False.
        target.write_bytes(b'A')
        observed[str(target)] = h0
        weak_tools = {t.name: t for t in file_tools(allow_unsafe_replace=True)}

        def weak_fallback_publish(src: Path, dst: Path, *, allow_unsafe_replace: bool = False):
            if not allow_unsafe_replace:
                return files_mod._PublishResult('unsupported')
            os.replace(src, dst)
            return files_mod._PublishResult('unsafe_replaced')

        with patch('nova.tools.files._publish_replace', side_effect=weak_fallback_publish):
            weak_res = await weak_tools['file_write'].execute(
                {'path': 'fs_check.txt', 'content': 'Z', 'mode': 'append'},
                ctx,
            )
        self.assertTrue(weak_res.success, weak_res.content)
        self.assertEqual(weak_res.effect, 'confirmed')
        self.assertIs(weak_res.content.get('external_race_protection'), False)
        self.assertEqual(target.read_bytes(), b'AZ')

    async def test_displaced_read_error_rollback_read_error_and_backup_rename_failure_preserve_external_bytes(self):
        """R1-01B: Captured displaced files are default-preserved and always reported on any read/rename failure."""
        orig_publish = files_mod._publish_replace
        orig_read_bytes = Path.read_bytes

        # 1. Read failure on first captured displaced file (simulates 0200 or I/O error): NEVER delete external!
        t1 = self.root / 'read_err.txt'
        t1.write_bytes(b'A')
        obs1 = {}
        ctx1 = self._ctx(obs1)
        await self.tools['file_read'].execute({'path': 'read_err.txt'}, ctx1)
        captured_p1: list[Path] = []

        def pub_inject_ext1(src: Path, dst: Path, **kwargs):
            if dst == t1 and not captured_p1:
                dst.write_bytes(b'external_secret')
            pub = orig_publish(src, dst, **kwargs)
            if pub.displaced is not None:
                captured_p1.append(pub.displaced)
            return pub

        def fail_read_displaced1(self_path: Path):
            if captured_p1 and self_path == captured_p1[0]:
                raise PermissionError('unreadable displaced external file')
            return orig_read_bytes(self_path)

        with patch('nova.tools.files._publish_replace', side_effect=pub_inject_ext1), \
             patch.object(Path, 'read_bytes', fail_read_displaced1):
            r1 = await self.tools['file_write'].execute(
                {'path': 'read_err.txt', 'content': 'Z', 'mode': 'append'},
                ctx1,
            )
        self.assertFalse(r1.success)
        self.assertEqual(r1.effect, 'unknown')
        self.assertIsNone(r1.content['changed'])
        self.assertEqual(r1.content['code'], 'PermissionError')
        self.assertIn('conflict_backup', r1.content)
        b1 = self.root / r1.content['conflict_backup']
        self.assertTrue(b1.exists())
        self.assertEqual(orig_read_bytes(b1), b'external_secret')
        self.assertEqual(t1.read_bytes(), b'AZ')
        self.assertEqual(obs1[str(t1)], _sha256(b'A'))

        # 2. Rollback read failure (third writer 'later' lands before rollback, then reading rb.displaced fails):
        # 'later' MUST be promoted and reported via conflict_backup (never stranded under unnamed temp path).
        t2 = self.root / 'later_err.txt'
        t2.write_bytes(b'A')
        obs2 = {}
        ctx2 = self._ctx(obs2)
        await self.tools['file_read'].execute({'path': 'later_err.txt'}, ctx2)
        call_no = 0
        rb_displaced: list[Path] = []

        def pub_inject_later(src: Path, dst: Path, **kwargs):
            nonlocal call_no
            call_no += 1
            if call_no == 1:
                dst.write_bytes(b'external_v2')
            elif call_no == 2:
                dst.write_bytes(b'later_v3')
            pub = orig_publish(src, dst, **kwargs)
            if call_no == 2 and pub.displaced is not None:
                rb_displaced.append(pub.displaced)
            return pub

        def fail_read_rb(self_path: Path):
            if rb_displaced and self_path == rb_displaced[0]:
                raise PermissionError('unreadable rollback displaced file')
            return orig_read_bytes(self_path)

        with patch('nova.tools.files._publish_replace', side_effect=pub_inject_later), \
             patch.object(Path, 'read_bytes', fail_read_rb):
            r2 = await self.tools['file_write'].execute(
                {'path': 'later_err.txt', 'content': 'Z', 'mode': 'append'},
                ctx2,
            )
        self.assertFalse(r2.success)
        self.assertEqual(r2.effect, 'unknown')
        self.assertEqual(r2.content['code'], 'concurrent_modification')
        self.assertFalse(r2.content['restored_previous'])
        self.assertNotIn('current_sha256', r2.content)
        self.assertNotIn('current_bytes', r2.content)
        self.assertEqual(r2.content['displaced_sha256'], _sha256(b'external_v2'))
        self.assertEqual(r2.content['displaced_bytes'], len(b'external_v2'))
        self.assertIn('conflict_backup', r2.content)
        b2 = self.root / r2.content['conflict_backup']
        self.assertTrue(b2.exists())
        self.assertEqual({t2.read_bytes(), orig_read_bytes(b2)}, {b'external_v2', b'later_v3'})
        self.assertEqual(obs2[str(t2)], _sha256(b'A'))

        # 3. Backup promotion rename ALSO fails: displaced file still stays intact and its actual path is reported.
        t3 = self.root / 'rename_fail.txt'
        t3.write_bytes(b'A')
        obs3 = {}
        ctx3 = self._ctx(obs3)
        await self.tools['file_read'].execute({'path': 'rename_fail.txt'}, ctx3)
        captured_p3: list[Path] = []

        def pub_inject_ext3(src: Path, dst: Path, **kwargs):
            if dst == t3 and not captured_p3:
                dst.write_bytes(b'external_unrenamed')
            pub = orig_publish(src, dst, **kwargs)
            if pub.displaced is not None:
                captured_p3.append(pub.displaced)
            return pub

        def fail_read_displaced3(self_path: Path):
            if captured_p3 and self_path == captured_p3[0]:
                raise PermissionError('unreadable')
            return orig_read_bytes(self_path)

        with patch('nova.tools.files._publish_replace', side_effect=pub_inject_ext3), \
             patch.object(Path, 'read_bytes', fail_read_displaced3), \
             patch('nova.tools.files.os.replace', side_effect=PermissionError('cannot rename backup')):
            r3 = await self.tools['file_write'].execute(
                {'path': 'rename_fail.txt', 'content': 'Z', 'mode': 'append'},
                ctx3,
            )
        self.assertFalse(r3.success)
        self.assertEqual(r3.effect, 'unknown')
        self.assertIn('conflict_backup', r3.content)
        b3 = self.root / r3.content['conflict_backup']
        self.assertTrue(b3.exists())
        self.assertEqual(b3, captured_p3[0])
        self.assertEqual(orig_read_bytes(b3), b'external_unrenamed')

        # 4. Real POSIX 0200 (write-only) permission test when running as non-root on POSIX.
        if os.name != 'nt' and getattr(os, 'geteuid', lambda: 0)() != 0:
            t4 = self.root / 'posix_0200.txt'
            t4.write_bytes(b'A')
            obs4 = {}
            ctx4 = self._ctx(obs4)
            await self.tools['file_read'].execute({'path': 'posix_0200.txt'}, ctx4)
            injected4 = False

            def pub_inject_0200(src: Path, dst: Path, **kwargs):
                nonlocal injected4
                if not injected4 and dst == t4:
                    injected4 = True
                    ext = dst.parent / 'ext_0200.tmp'
                    ext.write_bytes(b'external_0200')
                    os.chmod(ext, 0o200)
                    os.replace(ext, dst)
                return orig_publish(src, dst, **kwargs)

            with patch('nova.tools.files._publish_replace', side_effect=pub_inject_0200):
                r4 = await self.tools['file_write'].execute(
                    {'path': 'posix_0200.txt', 'content': 'Z', 'mode': 'append'},
                    ctx4,
                )
            self.assertFalse(r4.success)
            self.assertEqual(r4.effect, 'unknown')
            self.assertEqual(r4.content['code'], 'PermissionError')
            self.assertIn('conflict_backup', r4.content)
            b4 = self.root / r4.content['conflict_backup']
            self.assertTrue(b4.exists())
            os.chmod(b4, 0o600)
            self.assertEqual(b4.read_bytes(), b'external_0200')
            self.assertEqual(obs4[str(t4)], _sha256(b'A'))

    async def test_rollback_failure_missing_target_and_post_rollback_change_report_truthful_receipts(self):
        """R2-01: Never report displaced bytes as current_* when rollback fails, target vanishes, or post-rollback state changes."""
        orig_publish = files_mod._publish_replace
        orig_read_bytes = Path.read_bytes

        # 1. Rollback publish fails: disk still holds AZ, backup holds external; omit current_* and report displaced_*.
        with self.subTest(case='rollback_publish_fails'):
            t1 = self.root / 'rb_fail.txt'
            t1.write_bytes(b'A')
            obs1 = {}
            ctx1 = self._ctx(obs1)
            await self.tools['file_read'].execute({'path': 'rb_fail.txt'}, ctx1)
            call_no = 0

            def pub_fail_rollback(src: Path, dst: Path, **kwargs):
                nonlocal call_no
                call_no += 1
                if call_no == 1:
                    dst.write_bytes(b'external')
                    return orig_publish(src, dst, **kwargs)
                raise PermissionError('rollback blocked')

            with patch('nova.tools.files._publish_replace', side_effect=pub_fail_rollback):
                r1 = await self.tools['file_write'].execute(
                    {'path': 'rb_fail.txt', 'content': 'Z', 'mode': 'append'},
                    ctx1,
                )
            self.assertFalse(r1.success)
            self.assertEqual(r1.effect, 'unknown')
            self.assertEqual(r1.content['code'], 'concurrent_modification')
            self.assertFalse(r1.content['restored_previous'])
            self.assertIsNone(r1.content['changed'])
            self.assertNotIn('current_sha256', r1.content)
            self.assertNotIn('current_bytes', r1.content)
            self.assertEqual(r1.content['displaced_sha256'], _sha256(b'external'))
            self.assertEqual(r1.content['displaced_bytes'], len(b'external'))
            self.assertIn('conflict_backup', r1.content)
            self.assertIn('conflict_backup', r1.content['hint'])
            self.assertEqual((self.root / r1.content['conflict_backup']).read_bytes(), b'external')
            self.assertEqual(t1.read_bytes(), b'AZ')
            self.assertEqual(obs1[str(t1)], _sha256(b'A'))

        # 2. Target file is deleted before rollback: omit current_*, preserve external in conflict_backup.
        with self.subTest(case='target_deleted_before_rollback'):
            t2 = self.root / 'rb_missing.txt'
            t2.write_bytes(b'A')
            obs2 = {}
            ctx2 = self._ctx(obs2)
            await self.tools['file_read'].execute({'path': 'rb_missing.txt'}, ctx2)
            call_no = 0

            def pub_delete_before_rollback(src: Path, dst: Path, **kwargs):
                nonlocal call_no
                call_no += 1
                if call_no == 1:
                    dst.write_bytes(b'external')
                elif call_no == 2:
                    dst.unlink()
                return orig_publish(src, dst, **kwargs)

            with patch('nova.tools.files._publish_replace', side_effect=pub_delete_before_rollback):
                r2 = await self.tools['file_write'].execute(
                    {'path': 'rb_missing.txt', 'content': 'Z', 'mode': 'append'},
                    ctx2,
                )
            self.assertFalse(r2.success)
            self.assertEqual(r2.effect, 'unknown')
            self.assertEqual(r2.content['code'], 'concurrent_modification')
            self.assertFalse(r2.content['restored_previous'])
            self.assertIsNone(r2.content['changed'])
            self.assertNotIn('current_sha256', r2.content)
            self.assertNotIn('current_bytes', r2.content)
            self.assertEqual(r2.content['displaced_sha256'], _sha256(b'external'))
            self.assertEqual(r2.content['displaced_bytes'], len(b'external'))
            self.assertIn('conflict_backup', r2.content)
            self.assertEqual((self.root / r2.content['conflict_backup']).read_bytes(), b'external')
            self.assertFalse(t2.exists())
            self.assertEqual(obs2[str(t2)], _sha256(b'A'))

        # 3. External writes again right after rollback swap (no backup preserved):
        # report observed post-rollback current_*, distinct displaced_*, and never mention nonexistent backup.
        with self.subTest(case='changed_again_after_rollback'):
            t3 = self.root / 'rb_changed_again.txt'
            t3.write_bytes(b'A')
            obs3 = {}
            ctx3 = self._ctx(obs3)
            await self.tools['file_read'].execute({'path': 'rb_changed_again.txt'}, ctx3)
            injected3 = False
            post_rb_reads = 0

            def pub_inject_once3(src: Path, dst: Path, **kwargs):
                nonlocal injected3
                if not injected3 and dst == t3:
                    injected3 = True
                    dst.write_bytes(b'external')
                return orig_publish(src, dst, **kwargs)

            def read_changed_after_rb(self_path: Path):
                nonlocal post_rb_reads
                if injected3 and self_path == t3:
                    post_rb_reads += 1
                    t3.write_bytes(b'external_v3')
                return orig_read_bytes(self_path)

            with patch('nova.tools.files._publish_replace', side_effect=pub_inject_once3), \
                 patch.object(Path, 'read_bytes', read_changed_after_rb):
                r3 = await self.tools['file_write'].execute(
                    {'path': 'rb_changed_again.txt', 'content': 'Z', 'mode': 'append'},
                    ctx3,
                )
            self.assertEqual(post_rb_reads, 1)
            self.assertFalse(r3.success)
            self.assertEqual(r3.effect, 'unknown')
            self.assertEqual(r3.content['code'], 'concurrent_modification')
            self.assertFalse(r3.content['restored_previous'])
            self.assertIsNone(r3.content['changed'])
            self.assertNotIn('conflict_backup', r3.content)
            self.assertEqual(r3.content['current_sha256'], _sha256(b'external_v3'))
            self.assertEqual(r3.content['current_bytes'], len(b'external_v3'))
            self.assertEqual(r3.content['displaced_sha256'], _sha256(b'external'))
            self.assertEqual(r3.content['displaced_bytes'], len(b'external'))
            self.assertNotIn('backup', r3.content['hint'].lower())
            self.assertIn('file_read', r3.content['hint'])
            self.assertEqual(obs3[str(t3)], _sha256(b'A'))

        # 4. Target vanishes right after rollback swap (no backup preserved):
        # omit current_*, report displaced_*, and never mention nonexistent backup.
        with self.subTest(case='target_vanishes_after_rollback'):
            t4 = self.root / 'rb_vanished_after.txt'
            t4.write_bytes(b'A')
            obs4 = {}
            ctx4 = self._ctx(obs4)
            await self.tools['file_read'].execute({'path': 'rb_vanished_after.txt'}, ctx4)
            injected4 = False
            post_rb_reads = 0

            def pub_inject_once4(src: Path, dst: Path, **kwargs):
                nonlocal injected4
                if not injected4 and dst == t4:
                    injected4 = True
                    dst.write_bytes(b'external')
                return orig_publish(src, dst, **kwargs)

            def read_vanished_after_rb(self_path: Path):
                nonlocal post_rb_reads
                if injected4 and self_path == t4:
                    post_rb_reads += 1
                    t4.unlink()
                return orig_read_bytes(self_path)

            with patch('nova.tools.files._publish_replace', side_effect=pub_inject_once4), \
                 patch.object(Path, 'read_bytes', read_vanished_after_rb):
                r4 = await self.tools['file_write'].execute(
                    {'path': 'rb_vanished_after.txt', 'content': 'Z', 'mode': 'append'},
                    ctx4,
                )
            self.assertEqual(post_rb_reads, 1)
            self.assertFalse(r4.success)
            self.assertEqual(r4.effect, 'unknown')
            self.assertEqual(r4.content['code'], 'concurrent_modification')
            self.assertFalse(r4.content['restored_previous'])
            self.assertIsNone(r4.content['changed'])
            self.assertNotIn('conflict_backup', r4.content)
            self.assertNotIn('current_sha256', r4.content)
            self.assertNotIn('current_bytes', r4.content)
            self.assertEqual(r4.content['displaced_sha256'], _sha256(b'external'))
            self.assertEqual(r4.content['displaced_bytes'], len(b'external'))
            self.assertNotIn('backup', r4.content['hint'].lower())
            self.assertIn('file_read', r4.content['hint'])
            self.assertEqual(obs4[str(t4)], _sha256(b'A'))

    async def test_cooperative_cross_thread_and_cross_process_writers_serialize_cleanly(self):
        """2B-01 Tier 1: Concurrent NOVA writers serialize via cross-process lock; loser gets clean file_changed/none."""
        target = self.root / 'shared.txt'
        target.write_bytes(b'base')
        h0 = _sha256(b'base')

        # Part A: Cross-thread NOVA writers racing on the same file.
        entered_lock = threading.Event()
        release_first = threading.Event()
        orig_publish = files_mod._publish_replace
        first_call = True

        def slow_first_publish(src: Path, dst: Path, **kwargs):
            nonlocal first_call
            if first_call:
                first_call = False
                entered_lock.set()
                release_first.wait(timeout=5)
            return orig_publish(src, dst, **kwargs)

        ctx1 = self._ctx({str(target): h0})
        ctx2 = self._ctx({str(target): h0})
        results: dict[str, object] = {}

        def run_writer(key: str, content: str, ctx: ToolContext):
            results[key] = files_mod.edit(
                {'path': 'shared.txt', 'content': content, 'mode': 'append', 'expected_hash': h0},
                ctx,
                (),
            )

        with patch('nova.tools.files._publish_replace', side_effect=slow_first_publish):
            t1 = threading.Thread(target=run_writer, args=('w1', '_one', ctx1))
            t1.start()
            self.assertTrue(entered_lock.wait(timeout=5))
            t2 = threading.Thread(target=run_writer, args=('w2', '_two', ctx2))
            t2.start()
            await asyncio.sleep(0.1)
            # Writer 2 must wait on the target lock until writer 1 commits.
            self.assertTrue(t2.is_alive())
            release_first.set()
            t1.join(timeout=10)
            t2.join(timeout=10)

        r1, r2 = results['w1'], results['w2']
        self.assertTrue(r1.success, r1.content)
        self.assertEqual(r1.effect, 'confirmed')
        self.assertFalse(r2.success)
        self.assertEqual(r2.effect, 'none')
        self.assertEqual(r2.content['code'], 'file_changed')
        self.assertFalse(r2.content['changed'])
        self.assertEqual(r2.content['current_sha256'], _sha256(b'base_one'))
        self.assertEqual(target.read_bytes(), b'base_one')
        self.assertEqual([p.name for p in self.root.iterdir()], ['shared.txt'])

        # Part B: Real separate OS process holding NOVA's cross-process target commit lock.
        h1 = _sha256(b'base_one')
        ready_flag = self.root / 'proc_lock_ready.txt'
        release_flag = self.root / 'proc_lock_release.txt'
        holder_script = (
            'import asyncio, time\n'
            'from pathlib import Path\n'
            'import threading\n'
            'from nova.core.types import ToolContext\n'
            'from nova.tools.workspace import Workspace\n'
            'from nova.tools.files import _target_commit_lock\n'
            f'root = Path({str(self.root)!r})\n'
            f'target = Path({str(target)!r})\n'
            f'ready = Path({str(ready_flag)!r})\n'
            f'release = Path({str(release_flag)!r})\n'
            'ws = Workspace(ToolContext(root, asyncio.Event()), (), threading.Event())\n'
            'with _target_commit_lock(target, ws):\n'
            '    ready.write_text("locked", encoding="utf-8")\n'
            '    deadline = time.monotonic() + 5.0\n'
            '    while not release.exists() and time.monotonic() < deadline:\n'
            '        time.sleep(0.02)\n'
            '    target.write_bytes(b"base_one_other_proc")\n'
        )
        env = dict(os.environ)
        src_dir = str(Path(__file__).resolve().parents[1] / 'src')
        env['PYTHONPATH'] = src_dir + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        proc = subprocess.Popen(
            [sys.executable, '-B', '-c', holder_script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 5.0
            while not ready_flag.exists() and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            if not ready_flag.exists():
                self.fail(f'holder did not acquire lock: stderr={proc.stderr.read().decode("utf-8", "replace")}')

            ctx_local = self._ctx({str(target): h1})
            local_done: list = []

            def run_local():
                local_done.append(files_mod.edit(
                    {'path': 'shared.txt', 'content': '_local', 'mode': 'append', 'expected_hash': h1},
                    ctx_local,
                    (),
                ))

            th = threading.Thread(target=run_local)
            th.start()
            await asyncio.sleep(0.15)
            # Local process must block on OS file lock rather than overwriting while other process holds lock.
            self.assertTrue(th.is_alive())
            release_flag.write_text('go', encoding='utf-8')
            th.join(timeout=10)
            proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0, proc.stderr.read().decode('utf-8', 'replace'))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

        self.assertEqual(len(local_done), 1)
        res_local = local_done[0]
        self.assertFalse(res_local.success)
        self.assertEqual(res_local.effect, 'none')
        self.assertEqual(res_local.content['code'], 'file_changed')
        self.assertEqual(target.read_bytes(), b'base_one_other_proc')

    async def test_create_parents_staged_side_effects_and_preview_readonly(self):
        """2B-03: Distinguish no-op failure, parents-only side effect, file-touched failure, and preview."""
        ctx = self._ctx()

        # 1. Preview with create_parents=True must NOT create directories on disk.
        preview = self.tools['file_write'].preview(
            {'path': 'preview_dir/sub/f.txt', 'content': 'hi', 'mode': 'create', 'create_parents': True},
            ctx,
        )
        self.assertTrue(preview['create_parents'])
        self.assertFalse((self.root / 'preview_dir').exists())

        # 2. Parent created, then os.open on target file raises PermissionError -> parents_created=True, changed=False, effect=unknown.
        orig_open = os.open
        target_created_only = self.root / 'created_only/f.txt'

        def fail_target_open(path_arg, *args, **kwargs):
            if Path(path_arg) == target_created_only:
                raise PermissionError('denied')
            return orig_open(path_arg, *args, **kwargs)

        with patch('nova.tools.files.os.open', side_effect=fail_target_open):
            res = await self.tools['file_write'].execute(
                {'path': 'created_only/f.txt', 'content': 'hi', 'mode': 'create', 'create_parents': True},
                ctx,
            )
        self.assertFalse(res.success)
        self.assertEqual(res.effect, 'unknown')
        self.assertFalse(res.content['changed'])
        self.assertTrue(res.content.get('parents_created'))
        self.assertEqual(res.content['code'], 'PermissionError')
        self.assertTrue((self.root / 'created_only').is_dir())
        self.assertFalse(target_created_only.exists())

        # 3. Nested mkdir partially creates top dir then fails -> parents_created=True, effect=unknown, top dir kept.
        orig_mkdir = Path.mkdir

        def partial_mkdir(self_path: Path, *args, **kwargs):
            if self_path == self.root / 'nested_top/nested_mid':
                orig_mkdir(self.root / 'nested_top', exist_ok=True)
                raise PermissionError('mid denied')
            return orig_mkdir(self_path, *args, **kwargs)

        with patch.object(Path, 'mkdir', partial_mkdir):
            res_partial = await self.tools['file_write'].execute(
                {'path': 'nested_top/nested_mid/f.txt', 'content': 'hi', 'mode': 'create', 'create_parents': True},
                ctx,
            )
        self.assertFalse(res_partial.success)
        self.assertEqual(res_partial.effect, 'unknown')
        self.assertFalse(res_partial.content['changed'])
        self.assertTrue(res_partial.content.get('parents_created'))
        self.assertTrue((self.root / 'nested_top').is_dir())

        # 4. Top-level mkdir fails without creating anything -> effect=none, changed=False, no parents_created.
        def blocked_mkdir(self_path: Path, *args, **kwargs):
            if self_path == self.root / 'blocked_top':
                raise PermissionError('top denied')
            return orig_mkdir(self_path, *args, **kwargs)

        with patch.object(Path, 'mkdir', blocked_mkdir):
            res_none = await self.tools['file_write'].execute(
                {'path': 'blocked_top/f.txt', 'content': 'hi', 'mode': 'create', 'create_parents': True},
                ctx,
            )
        self.assertFalse(res_none.success)
        self.assertEqual(res_none.effect, 'none')
        self.assertFalse(res_none.content['changed'])
        self.assertNotIn('parents_created', res_none.content)
        self.assertFalse((self.root / 'blocked_top').exists())

        # 5. Existing parent + os.open on target failure -> effect=none, changed=False.
        (self.root / 'existing_dir').mkdir()
        target_existing = self.root / 'existing_dir/f.txt'

        def fail_existing_open(path_arg, *args, **kwargs):
            if Path(path_arg) == target_existing:
                raise PermissionError('denied')
            return orig_open(path_arg, *args, **kwargs)

        with patch('nova.tools.files.os.open', side_effect=fail_existing_open):
            res_exist = await self.tools['file_write'].execute(
                {'path': 'existing_dir/f.txt', 'content': 'hi', 'mode': 'create', 'create_parents': True},
                ctx,
            )
        self.assertFalse(res_exist.success)
        self.assertEqual(res_exist.effect, 'none')
        self.assertFalse(res_exist.content['changed'])
        self.assertNotIn('parents_created', res_exist.content)

        # 6. Normal create_parents success -> confirmed, changed=True, parents_created=True.
        ok = await self.tools['file_write'].execute(
            {'path': 'good_dir/sub/f.txt', 'content': 'hello', 'mode': 'create', 'create_parents': True},
            ctx,
        )
        self.assertTrue(ok.success, ok.content)
        self.assertEqual(ok.effect, 'confirmed')
        self.assertTrue(ok.content['changed'])
        self.assertTrue(ok.content.get('parents_created'))
        self.assertEqual((self.root / 'good_dir/sub/f.txt').read_text(encoding='utf-8'), 'hello')

    async def test_replace_all_reports_actual_non_overlapping_count_while_unique_keeps_ambiguity_check(self):
        """2B-04: replace_all counts non-overlapping replacements; default unique mode still rejects overlaps."""
        ctx = self._ctx()
        target = self.root / 'rep.txt'

        for old, expected_text, expected_count in (
            ('aaa', 'Za', 1),
            ('aa', 'ZZ', 2),
            ('a', 'ZZZZ', 4),
        ):
            with self.subTest(old=old):
                target.write_text('aaaa', encoding='utf-8')
                await self.tools['file_read'].execute({'path': 'rep.txt'}, ctx)
                res = await self.tools['file_patch'].execute(
                    {'path': 'rep.txt', 'old_content': old, 'new_content': 'Z', 'replace_all': True},
                    ctx,
                )
                self.assertTrue(res.success, res.content)
                self.assertEqual(res.content['replacements'], expected_count)
                self.assertEqual(target.read_text(encoding='utf-8'), expected_text)

        # Zero matches in replace_all rejected cleanly.
        target.write_text('aaaa', encoding='utf-8')
        await self.tools['file_read'].execute({'path': 'rep.txt'}, ctx)
        zero = await self.tools['file_patch'].execute(
            {'path': 'rep.txt', 'old_content': 'bbb', 'new_content': 'Z', 'replace_all': True},
            ctx,
        )
        self.assertFalse(zero.success)
        self.assertEqual(zero.content['code'], 'replacement_not_unique')
        self.assertEqual(zero.content['matches'], 0)

        # Default unique mode MUST still reject overlapping 'aaa' in 'aaaa' as ambiguous (matches == 2).
        unique_overlap = await self.tools['file_patch'].execute(
            {'path': 'rep.txt', 'old_content': 'aaa', 'new_content': 'Z'},
            ctx,
        )
        self.assertFalse(unique_overlap.success)
        self.assertEqual(unique_overlap.content['code'], 'replacement_not_unique')
        self.assertEqual(unique_overlap.content['matches'], 2)
        self.assertEqual(target.read_text(encoding='utf-8'), 'aaaa')

        # Multi-item edits list with replace_all sums actual non-overlapping counts across items.
        multi = await self.tools['file_patch'].execute(
            {
                'path': 'rep.txt',
                'replace_all': True,
                'edits': [
                    {'old_content': 'aaa', 'new_content': 'Z'},
                    {'old_content': 'a', 'new_content': 'Y'},
                ],
            },
            ctx,
        )
        self.assertTrue(multi.success, multi.content)
        self.assertEqual(multi.content['replacements'], 2)
        self.assertEqual(target.read_text(encoding='utf-8'), 'ZY')


class Phase2BReadingAndSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.tools = {t.name: t for t in (*workspace_tools(), *file_tools())}

    def tearDown(self):
        self.tmp.cleanup()

    def _ctx(self) -> ToolContext:
        return ToolContext(self.root, asyncio.Event(), runtime_dir=self.root)

    async def test_large_file_reading_matches_small_file_line_semantics_and_encodings(self):
        """2B-02: Mixed CR/CRLF/LF, pure CR, UTF-16, GB18030, and chunk-boundary splits match small-file semantics."""
        ctx = self._ctx()

        # 1. Mixed CR/CRLF/LF file >1MB (exact audit repro: a\rb\r\nc\n + 1500 lines of 900 'x' + \n).
        big_mix = self.root / 'big_mix.txt'
        payload = ('a\rb\r\nc\n' + ('x' * 900 + '\n') * 1500).encode('utf-8')
        self.assertGreater(len(payload), MAX_FILE)
        big_mix.write_bytes(payload)

        p1 = await self.tools['file_read'].execute({'path': 'big_mix.txt', 'start': 1, 'count': 4}, ctx)
        self.assertTrue(p1.success, p1.content)
        self.assertTrue(p1.content['read_only_large_file'])
        self.assertIsNone(p1.content['sha256'])
        self.assertEqual(p1.content['total_lines'], 1503)
        self.assertEqual(p1.content['line_endings'], {'crlf': 1, 'lf': 1501, 'cr': 1})
        lines1 = p1.content['content'].splitlines()
        self.assertEqual(lines1[:3], ['1: a', '2: b', '3: c'])
        self.assertEqual(lines1[3], '4: ' + 'x' * 900)

        p2 = await self.tools['file_read'].execute({'path': 'big_mix.txt', 'start': 3, 'count': 2}, ctx)
        self.assertEqual(p2.content['content'].splitlines()[0], '3: c')

        tail = await self.tools['file_read'].execute({'path': 'big_mix.txt', 'tail': True, 'count': 2}, ctx)
        self.assertEqual(tail.content['start_line'], 1502)
        self.assertEqual(tail.content['end_line'], 1503)

        # 2. Pure-CR >1MB multi-line file must succeed with exact line count (not false file_too_large).
        big_cr = self.root / 'big_cr.txt'
        cr_payload = (('y' * 900 + '\r') * 1500).encode('utf-8')
        self.assertGreater(len(cr_payload), MAX_FILE)
        big_cr.write_bytes(cr_payload)
        cr_res = await self.tools['file_read'].execute({'path': 'big_cr.txt', 'start': 1, 'count': 3}, ctx)
        self.assertTrue(cr_res.success, cr_res.content)
        self.assertEqual(cr_res.content['total_lines'], 1500)
        self.assertEqual(cr_res.content['line_endings'], {'crlf': 0, 'lf': 0, 'cr': 1500})

        # 3. Single-line limit vs whole-file limit distinction (R1-02):
        # 3a. Exactly 1,000,000 content chars + CRLF + short 2nd line (>1MB total) MUST succeed.
        exact_limit = self.root / 'exact_line_limit.txt'
        exact_limit.write_bytes((b'a' * MAX_FILE) + b'\r\nok\n')
        exact_res = await self.tools['file_read'].execute(
            {'path': 'exact_line_limit.txt', 'start': 2, 'count': 1},
            ctx,
        )
        self.assertTrue(exact_res.success, exact_res.content)
        self.assertEqual(exact_res.content['total_lines'], 2)
        self.assertEqual(exact_res.content['line_endings'], {'crlf': 1, 'lf': 1, 'cr': 0})
        self.assertEqual(exact_res.content['content'], '2: ok')

        # 3b. 1,000,001-char single line rejects with code=file_too_large, reason=line_too_long.
        single_blob = self.root / 'single_blob.txt'
        single_blob.write_bytes(b'z' * (MAX_FILE + 1))
        blob_res = await self.tools['file_read'].execute({'path': 'single_blob.txt'}, ctx)
        self.assertFalse(blob_res.success)
        self.assertEqual(blob_res.content['code'], 'file_too_large')
        self.assertEqual(blob_res.content.get('reason'), 'line_too_long')
        self.assertEqual(blob_res.content.get('max_line_chars'), MAX_FILE)
        self.assertIn('total_lines', blob_res.content.get('hint', ''))

        # 3c. Normal first line + oversized second line, even when requesting only line 1, reports reason=line_too_long.
        normal_first = self.root / 'normal_first_then_long.txt'
        normal_first.write_bytes(b'ok\n' + b'z' * (MAX_FILE + 1))
        nf_res = await self.tools['file_read'].execute(
            {'path': 'normal_first_then_long.txt', 'start': 1, 'count': 1},
            ctx,
        )
        self.assertFalse(nf_res.success)
        self.assertEqual(nf_res.content['code'], 'file_too_large')
        self.assertEqual(nf_res.content.get('reason'), 'line_too_long')
        self.assertEqual(nf_res.content.get('max_line_chars'), MAX_FILE)

        # 3d. Whole-file size exceeding MAX_LARGE_READ_FILE reports reason=file_size_limit.
        with patch.object(ws_mod, 'MAX_LARGE_READ_FILE', MAX_FILE + 100):
            oversized = await self.tools['file_read'].execute({'path': 'big_mix.txt', 'start': 1, 'count': 1}, ctx)
        self.assertFalse(oversized.success)
        self.assertEqual(oversized.content['code'], 'file_too_large')
        self.assertEqual(oversized.content.get('reason'), 'file_size_limit')
        self.assertEqual(oversized.content.get('max_bytes'), MAX_FILE + 100)

        # 4. UTF-16LE >1MB file reads cleanly with exact line numbers and encoding='utf-16'.
        big_utf16 = self.root / 'big_utf16.txt'
        utf16_lines = [f'中文行-{i}-' + ('a' * 100) for i in range(1, 5201)]
        utf16_bytes = ('\r\n'.join(utf16_lines) + '\r\n').encode('utf-16')
        self.assertGreater(len(utf16_bytes), MAX_FILE)
        big_utf16.write_bytes(utf16_bytes)
        u_res = await self.tools['file_read'].execute({'path': 'big_utf16.txt', 'start': 1, 'count': 2}, ctx)
        self.assertTrue(u_res.success, u_res.content)
        self.assertEqual(u_res.content['encoding'], 'utf-16')
        self.assertEqual(u_res.content['total_lines'], 5200)
        self.assertEqual(u_res.content['line_endings'], {'crlf': 5200, 'lf': 0, 'cr': 0})
        self.assertEqual(u_res.content['content'].splitlines()[0], f'1: {utf16_lines[0]}')

        # 5. Tiny chunk boundary test: verify cross-chunk CRLF + multibyte UTF-8 + exact threshold parity.
        sample = self.root / 'boundary.txt'
        sample_text = '第一行\r\n第二行\r第三行\n最后一行'
        sample.write_bytes(b'\xef\xbb\xbf' + sample_text.encode('utf-8'))
        ws = Workspace(ctx, (), threading.Event())
        small_res = ws.reading({'path': 'boundary.txt', 'start': 1, 'count': 10})
        with patch.object(ws_mod, '_STREAM_CHUNK_BYTES', 5):
            large_res = ws._reading_large(sample, {'path': 'boundary.txt', 'start': 1, 'count': 10}, sample.stat().st_size)
        self.assertEqual(large_res['total_lines'], small_res['total_lines'])
        self.assertEqual(large_res['content'], small_res['content'])
        self.assertEqual(large_res['line_endings'], small_res['line_endings'])

        # 6. ASCII header followed by GB18030 body after initial 8KB probe succeeds identically.
        gb_file = self.root / 'late_gb.txt'
        gb_bytes = (b'ascii line\n' * 1000) + ('中文GB18030末行\n'.encode('gb18030'))
        gb_file.write_bytes(gb_bytes)
        small_gb = ws.reading({'path': 'late_gb.txt', 'tail': True, 'count': 2})
        large_gb = ws._reading_large(gb_file, {'path': 'late_gb.txt', 'tail': True, 'count': 2}, len(gb_bytes))
        self.assertEqual(large_gb['total_lines'], small_gb['total_lines'])
        self.assertEqual(large_gb['content'], small_gb['content'])
        self.assertEqual(large_gb.get('encoding'), 'gb18030')

    async def test_search_distinguishes_policy_skips_from_decoding_and_size_gaps(self):
        """2B-07 + 2B-05: Policy/binary/denied skips stay silent; undecodable/oversized candidates surface in reason."""
        ctx = self._ctx()

        # 1. Empty directory -> truncated=False, reason=[].
        empty_res = await self.tools['search_text'].execute({'query': 'nope'}, ctx)
        self.assertTrue(empty_res.success)
        self.assertFalse(empty_res.content['truncated'])
        self.assertEqual(empty_res.content['reason'], [])

        # 2. Pure policy/binary/denied tree -> skipped > 0, truncated=False, reason=[] (no leak of denied paths!).
        (self.root / '.gitignore').write_text('ignored.txt\n', encoding='utf-8')
        (self.root / 'ignored.txt').write_text('nope', encoding='utf-8')
        (self.root / 'build').mkdir()
        (self.root / 'build/out.txt').write_text('nope', encoding='utf-8')
        (self.root / 'img.png').write_bytes(b'\x89PNG\r\n\x1a\nnope')
        (self.root / 'raw.bin').write_bytes(b'nope\x00data')
        (self.root / 'secret').mkdir()
        (self.root / 'secret/hide.txt').write_text('nope', encoding='utf-8')
        denied_tools = {t.name: t for t in workspace_tools(denied_paths=('secret',))}
        policy_res = await denied_tools['search_text'].execute({'query': 'nope'}, ctx)
        self.assertTrue(policy_res.success)
        self.assertEqual(policy_res.content['matches'], [])
        self.assertGreater(policy_res.content['skipped'], 0)
        self.assertFalse(policy_res.content['truncated'])
        self.assertEqual(policy_res.content['reason'], [])

        # 3. Authorized undecodable candidate file (invalid UTF-8/GB18030 bytes) surfaces unsupported_encoding.
        (self.root / 'invalid.txt').write_bytes(b'\xff\xff\xff')
        gap_res = await denied_tools['search_text'].execute({'query': 'nope'}, ctx)
        self.assertTrue(gap_res.success)
        self.assertEqual(gap_res.content['matches'], [])
        self.assertTrue(gap_res.content['truncated'])
        self.assertEqual(gap_res.content['reason'], ['unsupported_encoding'])

        # 4. Mixed tree: one hit + undecodable file + >1MB text file -> hit returned AND both gap reasons reported.
        (self.root / 'ok.txt').write_text('hello needle_hit\n', encoding='utf-8')
        (self.root / 'huge.log').write_bytes(b'a' * (MAX_FILE + 10))
        mixed_res = await denied_tools['search_text'].execute({'query': 'needle_hit'}, ctx)
        self.assertTrue(mixed_res.success)
        self.assertEqual(len(mixed_res.content['matches']), 1)
        self.assertTrue(mixed_res.content['matches'][0].startswith('ok.txt:1:'))
        self.assertTrue(mixed_res.content['truncated'])
        self.assertEqual(mixed_res.content['reason'], ['file_too_large', 'unsupported_encoding'])

        # 5. Reversed creation order & limit=1 contract (2B-05).
        rev_dir = self.root / 'rev'
        rev_dir.mkdir()
        (rev_dir / 'z_sub').mkdir()
        (rev_dir / 'z_sub/b.txt').write_text('tok\n', encoding='utf-8')
        (rev_dir / 'a_file.txt').write_text('tok\n', encoding='utf-8')
        r_all = await self.tools['search_text'].execute({'query': 'tok', 'path': 'rev'}, ctx)
        self.assertCountEqual(
            [m.split(':', 1)[0] for m in r_all.content['matches']],
            ['rev/a_file.txt', 'rev/z_sub/b.txt'],
        )
        r_one = await self.tools['search_text'].execute({'query': 'tok', 'path': 'rev', 'limit': 1}, ctx)
        self.assertEqual(len(r_one.content['matches']), 1)
        self.assertTrue(r_one.content['truncated'])
        self.assertIn('match_limit', r_one.content['reason'])

    async def test_tool_assembly_cli_help_and_guidance_contract_sync(self):
        """2B-06: Native workspace tools are registered regardless of code_run; CLI help and guidance match."""
        store = Store(self.root / 'store.db')
        try:
            sid = store.create_session(str(self.root))
            for code_run_flag in (True, False):
                for write_flag in (True, False):
                    args = SimpleNamespace(
                        enable_code_run=code_run_flag,
                        enable_file_writes=write_flag,
                        file_scope='workspace',
                        enable_projects=False,
                    )
                    assembled = base_tools(
                        store, sid, args, denied=(), native_denied=(), vault=None,
                    )
                    names = {t.name for t in assembled}
                    self.assertTrue({'list_files', 'file_read', 'search_text'} <= names)
                    self.assertEqual('code_run' in names, code_run_flag)
                    self.assertEqual({'file_write', 'file_patch'} <= names, write_flag)
                    if write_flag:
                        by_name = {t.name: t for t in assembled}
                        for wname in ('file_write', 'file_patch'):
                            g = ' '.join(by_name[wname].guidance)
                            self.assertIn('expected_hash', g)
                            self.assertIn('通过 expected_hash 显式传 sha256', g)
        finally:
            store.close()

        # CLI help text for --disable-code-run must not falsely claim it restores list_files/search_text.
        parser, _ = build_parser()
        run_help = ' '.join(parser._subparsers._group_actions[0].choices['run'].format_help().split())
        self.assertNotIn('restore list_files/search_text', run_help)
        self.assertIn('native workspace tools remain available', run_help)


if __name__ == '__main__':
    unittest.main()
