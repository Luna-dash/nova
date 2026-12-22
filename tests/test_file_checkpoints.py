"""Request checkpoints cover scripts, independent branches and guarded recovery."""
from plugin_fixture import PluginSpec
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.file_checkpoints import FileCheckpoints
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class CheckpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / 'workspace'
        self.root.mkdir()
        self.store = Store(base / 'state' / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.files = FileCheckpoints(self.store)

    async def run_task(self, text='task', replies=None, tools=()):
        c = Controller(self.store, self.session, FakeModel(replies or [ModelReply('done')]), Registry(tools), plugins=((PluginSpec('test.feature', request_files=self.files),)))
        c.send(text)
        await c.drain()
        return c.last_run

    async def test_script_changes_and_request_not_model_step_boundaries(self):
        self.files.configure(self.session, True)
        (self.root / 'a.txt').write_text('before')

        async def script(args, context):
            subprocess.run([sys.executable, '-c', "from pathlib import Path; Path('a.txt').write_text('after'); Path('new.txt').write_text('new')"], cwd=self.root, check=True)
            return {'ok': True}

        await self.run_task(replies=[ModelReply(calls=(ToolCall('script1', 'code_run', {}),)), ModelReply('done')], tools=[Tool('code_run', script)])
        rows = self.files.list(self.session)['checkpoints']
        self.assertEqual([r['phase'] for r in rows], ['start', 'end'])
        self.assertEqual(len({r['run'] for r in rows}), 1)
        start, end = [self.files.get(self.session, r['id']) for r in rows]
        self.assertNotEqual(start['manifest']['a.txt'], end['manifest']['a.txt'])
        self.assertIn('new.txt', end['manifest'])
        plan = self.files.preview(self.session, rows[0]['id'])
        self.assertEqual({x['action'] for x in plan['changes']}, {'overwrite', 'delete'})
        result = self.files.apply(self.session, plan['id'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual((self.root / 'a.txt').read_text(), 'before')
        self.assertFalse((self.root / 'new.txt').exists())
        self.assertIn('Workspace files and conversation', str(self.store.context(self.store.db.execute('SELECT id FROM runs ORDER BY rowid DESC LIMIT 1').fetchone()[0])))

    async def test_manual_conflict_stale_plan_and_undo(self):
        (self.root / 'a.txt').write_text('v1')
        first = self.files.capture(self.session, None, 'start')
        (self.root / 'a.txt').write_text('v2')
        self.files.capture(self.session, None, 'end')
        (self.root / 'a.txt').write_text('manual')
        plan = self.files.preview(self.session, first['id'])
        self.assertTrue(plan['changes'][0]['conflict'])
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            self.files.apply(self.session, plan['id'])
        (self.root / 'a.txt').write_text('newer')
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.files.apply(self.session, plan['id'], confirm_conflicts=True)
        plan = self.files.preview(self.session, first['id'])
        result = self.files.apply(self.session, plan['id'], confirm_conflicts=True)
        self.assertEqual(result['status'], 'completed')
        undo = self.files.preview(self.session, result['undo'])
        self.assertEqual(self.files.apply(self.session, undo['id'])['status'], 'completed')
        self.assertEqual((self.root / 'a.txt').read_text(), 'newer')

    async def test_scope_limits_and_protected_paths(self):
        (self.root / '.env').write_text('DO NOT SNAPSHOT')
        (self.root / 'secret.txt').write_text('DO NOT SNAPSHOT')
        (self.root / 'ok.txt').write_text('ok')
        manifest, errors = self.files.scan(self.root)
        self.assertEqual(set(manifest), {'ok.txt'})
        self.assertFalse(errors)
        # Single file above MAX_FILE is scope-excluded (skipped_large), not an error blocking recovery.
        with patch('nova.file_checkpoints.MAX_FILE', 1):
            skipped_cp = self.files.capture(self.session, None, 'start')
            self.assertFalse(skipped_cp['errors'])
            self.assertEqual(skipped_cp['skipped_large'], ['ok.txt'])
            preview = self.files.preview(self.session, skipped_cp['id'])
            self.assertEqual(preview['skipped_large'], ['ok.txt'])
        # Workspace total limit still marks snapshot incomplete and blocks restore preview.
        with patch('nova.file_checkpoints.MAX_TOTAL', 1):
            checkpoint = self.files.capture(self.session, None, 'start')
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            self.files.preview(self.session, checkpoint['id'])
        protected = FileCheckpoints(self.store, protected=[self.root / 'ok.txt'])
        self.assertFalse(protected.scan(self.root)[0])

    async def test_branch_is_frozen_and_does_not_restore_files(self):
        await self.run_task('first', [ModelReply('first answer')])
        cut = await self.run_task('second', [ModelReply('second answer')])
        (self.root / 'a.txt').write_text('untouched')
        branch = self.store.branch_session(self.session, cut, 'unique-key')
        self.assertEqual(branch, self.store.branch_session(self.session, cut, 'unique-key'))
        self.assertNotEqual(branch['session'], self.session)
        self.assertIn('second', str(branch['draft']))
        last = self.store.db.execute('SELECT id FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1', (branch['session'],)).fetchone()[0]
        context = str(self.store.context(last))
        self.assertIn('first answer', context)
        self.assertNotIn('second answer', context)
        await self.run_task('later', [ModelReply('later answer')])
        self.assertNotIn('later answer', str(self.store.context(last)))
        self.assertEqual((self.root / 'a.txt').read_text(), 'untouched')

    async def test_disabled_and_failed_runs(self):
        await self.run_task()
        self.assertFalse(self.files.list(self.session)['checkpoints'])
        self.files.configure(self.session, True)
        await self.run_task(replies=[RuntimeError('provider failed')])
        self.assertEqual([r['phase'] for r in self.files.list(self.session)['checkpoints']], ['start', 'end'])

    async def test_shared_workspace_busy_and_cross_session_target(self):
        checkpoint = self.files.capture(self.session, None, 'start')
        other = self.store.create_session(self.root)
        with self.assertRaisesRegex(ValueError, 'unknown_file_checkpoint'):
            self.files.preview(other, checkpoint['id'])
        controller = Controller(self.store, other, FakeModel([]), Registry([]))
        controller.send('queued')
        self.store.claim(other)
        with self.assertRaisesRegex(ValueError, 'workspace_has_active_run'):
            self.files.preview(self.session, checkpoint['id'])

    async def test_partial_restore_retains_undo_and_invalidates_context(self):
        (self.root / 'a.txt').write_text('a0')
        (self.root / 'b.txt').write_text('b0')
        target = self.files.capture(self.session, None, 'start')
        (self.root / 'a.txt').write_text('a1')
        (self.root / 'b.txt').write_text('b1')
        self.files.capture(self.session, None, 'end')
        plan = self.files.preview(self.session, target['id'])
        original = __import__('os').replace

        def fail_second(source, destination):
            if Path(destination).name == 'b.txt':
                raise OSError('injected failure')
            return original(source, destination)

        with patch('nova.file_checkpoints.os.replace', side_effect=fail_second):
            result = self.files.apply(self.session, plan['id'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['completed'], ['a.txt'])
        self.assertIn('injected failure', result['error'])
        undo = self.files.preview(self.session, result['undo'])
        self.assertEqual(self.files.apply(self.session, undo['id'])['status'], 'completed')
        self.assertEqual((self.root / 'a.txt').read_text(), 'a1')
        self.assertTrue(self.store.db.execute("SELECT 1 FROM events WHERE kind='workspace_context_invalidated'").fetchone())

    async def test_branch_clones_attachments_in_history_and_draft(self):
        from io import BytesIO
        from PIL import Image
        from nova.attachments import AttachmentService
        image = BytesIO()
        Image.new('RGB', (1, 1)).save(image, format='PNG')
        service = AttachmentService(self.store, self.store.path.parent / 'attachments')
        attachment = service.import_bytes(self.session, image.getvalue(), name='image.png')
        c = Controller(self.store, self.session, FakeModel([ModelReply('first'), ModelReply('second')]), Registry([]))
        self.store.enqueue(self.session, 'first', attachments=[attachment['id']])
        await c.drain()
        self.store.enqueue(self.session, 'second', attachments=[attachment['id']])
        await c.drain()
        branch = self.store.branch_session(self.session, c.last_run, 'with-images')
        new_ref = branch['draft']['attachments'][0]['artifact_id']
        self.assertNotEqual(new_ref, attachment['id'])
        self.assertEqual(self.store.attachment(branch['session'], new_ref)['sha256'], attachment['sha256'])
        self.assertEqual(service.read_verified(branch['session'], new_ref)[1], image.getvalue())
        latest_run = self.store.db.execute(
            'SELECT id FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
            (branch['session'],)).fetchone()[0]
        context = json.dumps(self.store.context(latest_run))
        self.assertIn(new_ref, context)
        self.assertNotIn(attachment['id'], context)

    async def test_checkpoint_failure_does_not_abort_request(self):
        self.files.configure(self.session, True)
        with patch.object(FileCheckpoints, 'capture', side_effect=OSError('unavailable')):
            run = await self.run_task()
        self.assertEqual(self.store.db.execute('SELECT status FROM runs WHERE id=?', (run,)).fetchone()[0], 'completed')
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM events WHERE kind='file_checkpoint_failed'").fetchone()[0], 2)

    async def test_desktop_contract_requires_confirmation_and_restores(self):
        from types import SimpleNamespace
        from nova.desktop import DesktopBridge
        bridge = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.addAsyncCleanup(bridge.close)
        async def request(op, **kwargs):
            return await bridge.handle({'op': op, 'session': self.session, **kwargs})
        await request('file_checkpoints_configure', enabled=True)
        (self.root / 'a.txt').write_text('before')
        target = self.files.capture(self.session, None, 'start')
        (self.root / 'a.txt').write_text('after')
        self.files.capture(self.session, None, 'end')
        plan = await request('file_restore_preview', checkpoint=target['id'])
        with self.assertRaisesRegex(ValueError, 'confirmation'):
            await request('file_restore', plan=plan['id'])
        result = await request('file_restore', plan=plan['id'], confirmed=True)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual((self.root / 'a.txt').read_text(), 'before')

    async def test_oversized_file_never_overwritten_on_stale_create_or_direct_preview(self):
        with patch('nova.file_checkpoints.MAX_FILE', 16):
            (self.root / 'a.txt').write_text('small', encoding='utf-8')
            (self.root / 'b.txt').write_text('b0', encoding='utf-8')
            target = self.files.capture(self.session, None, 'start')

            # Delete a.txt and capture an end checkpoint so preview plans create a.txt without conflict.
            (self.root / 'a.txt').unlink()
            self.files.capture(self.session, None, 'end')
            stale_plan = self.files.preview(self.session, target['id'])
            self.assertEqual([(c['path'], c['action'], c['conflict']) for c in stale_plan['changes']],
                             [('a.txt', 'create', False)])
            self.assertEqual(stale_plan['skipped_large'], [])

            # Before confirming, write an oversized file (>MAX_FILE) at a.txt.
            large_payload = b'L' * 32
            (self.root / 'a.txt').write_bytes(large_payload)
            with self.assertRaisesRegex(ValueError, 'restore_preview_stale'):
                self.files.apply(self.session, stale_plan['id'], confirm_conflicts=True)
            self.assertEqual((self.root / 'a.txt').read_bytes(), large_payload)

            # Even on a fresh preview, a currently oversized file is conservatively skipped (not overwritten),
            # while in-scope b.txt still restores cleanly and undo preserves skipped_large metadata.
            (self.root / 'b.txt').write_text('b1', encoding='utf-8')
            fresh_plan = self.files.preview(self.session, target['id'])
            self.assertEqual([c['path'] for c in fresh_plan['changes']], ['b.txt'])
            self.assertEqual(fresh_plan['skipped_large'], ['a.txt'])
            result = self.files.apply(self.session, fresh_plan['id'], confirm_conflicts=True)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual((self.root / 'b.txt').read_text(encoding='utf-8'), 'b0')
            self.assertEqual((self.root / 'a.txt').read_bytes(), large_payload)

            undo_cp = self.files.get(self.session, result['undo'])
            self.assertEqual(undo_cp['skipped_large'], ['a.txt'])

    async def test_oversized_file_in_target_checkpoint_never_deleted_after_shrinking(self):
        with patch('nova.file_checkpoints.MAX_FILE', 16):
            (self.root / 'big.bin').write_bytes(b'X' * 32)
            (self.root / 'app.txt').write_text('v1', encoding='utf-8')
            target = self.files.capture(self.session, None, 'start')
            self.assertEqual(target['skipped_large'], ['big.bin'])
            # Reload from DB to verify skipped_large_json persistence.
            reloaded = self.files.get(self.session, target['id'])
            self.assertEqual(reloaded['skipped_large'], ['big.bin'])

            # Shrink big.bin into normal size range and edit app.txt.
            (self.root / 'big.bin').write_bytes(b'tiny')
            (self.root / 'app.txt').write_text('v2', encoding='utf-8')

            plan = self.files.preview(self.session, target['id'])
            self.assertEqual([c['path'] for c in plan['changes']], ['app.txt'])
            self.assertEqual(plan['skipped_large'], ['big.bin'])

            result = self.files.apply(self.session, plan['id'], confirm_conflicts=True)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual((self.root / 'app.txt').read_text(encoding='utf-8'), 'v1')
            self.assertEqual((self.root / 'big.bin').read_bytes(), b'tiny')

    async def test_bridge_v2_restore_preview_accepts_skipped_large_contract(self):
        from types import SimpleNamespace
        from nova.desktop import DesktopBridge
        bridge = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.addAsyncCleanup(bridge.close)
        with patch('nova.file_checkpoints.MAX_FILE', 16):
            await bridge.bridge_runtime.call(
                'sessions.file_checkpoints_configure', {'session': self.session, 'enabled': True}
            )
            (self.root / 'app.txt').write_text('v1', encoding='utf-8')
            (self.root / 'big.bin').write_bytes(b'B' * 32)
            target = self.files.capture(self.session, None, 'start')
            (self.root / 'app.txt').write_text('v2', encoding='utf-8')

            plan = await bridge.bridge_runtime.call(
                'sessions.file_restore_preview', {'session': self.session, 'checkpoint': target['id']}
            )
            self.assertEqual(plan['skipped_large'], ['big.bin'])
            self.assertEqual([c['path'] for c in plan['changes']], ['app.txt'])

            res = await bridge.bridge_runtime.call(
                'sessions.file_restore',
                {'session': self.session, 'plan': plan['id'], 'confirmed': True, 'confirm_conflicts': True},
            )
            self.assertEqual(res['status'], 'completed')
            self.assertEqual((self.root / 'app.txt').read_text(encoding='utf-8'), 'v1')
            self.assertEqual((self.root / 'big.bin').read_bytes(), b'B' * 32)

    async def test_restore_propagates_workspace_invalidation_to_sibling_branch_across_reopen(self):
        from types import SimpleNamespace
        from nova.desktop import DesktopBridge

        self.files.configure(self.session, True)
        (self.root / 'doc.txt').write_text('version A', encoding='utf-8')
        await self.run_task('init A', [ModelReply('saw version A')])
        target_cp = self.files.list(self.session)['checkpoints'][0]['id']

        (self.root / 'doc.txt').write_text('version B', encoding='utf-8')
        run_b = await self.run_task('read B in parent', [ModelReply('parent read version B')])

        branch = self.store.branch_session(self.session, run_b, 'branch-shared-ws')
        child = branch['session']
        child_ctrl = Controller(self.store, child, FakeModel([ModelReply('child read version B')]), Registry([]))
        child_ctrl.send('read B in child')
        await child_ctrl.drain()

        # Unrelated session in another workspace must never be invalidated.
        other_root = Path(self.tmp.name) / 'other_workspace'
        other_root.mkdir()
        unrelated = self.store.create_session(other_root)
        other_ctrl = Controller(self.store, unrelated, FakeModel([ModelReply('other ready')]), Registry([]))
        other_ctrl.send('hello other')
        await other_ctrl.drain()

        # Restore via bridge v2 and verify sibling live controller is also discarded.
        bridge = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        try:
            bridge.host.controllers[child] = child_ctrl
            plan = await bridge.bridge_runtime.call(
                'sessions.file_restore_preview', {'session': self.session, 'checkpoint': target_cp}
            )
            restore_res = await bridge.bridge_runtime.call(
                'sessions.file_restore',
                {'session': self.session, 'plan': plan['id'], 'confirmed': True, 'confirm_conflicts': True},
            )
            self.assertEqual(restore_res['status'], 'completed')
            self.assertNotIn(child, bridge.host.controllers)
        finally:
            await bridge.close()

        # Close and reopen the database to verify persistence across restarts.
        db_path = self.store.path
        self.store.close()
        self.store = Store(db_path)
        self.addCleanup(self.store.close)
        self.files = FileCheckpoints(self.store)

        # Next turn on parent: has the restore invalidation once (not duplicated).
        self.store.enqueue(self.session, 'next parent prompt')
        parent_next = self.store.claim_next(self.session).run_id
        parent_ctx = self.store.context(parent_next)
        parent_restore_msgs = [
            m for m in parent_ctx
            if isinstance(m.get('content'), dict)
            and isinstance(m['content'].get('workspace_state_changed'), dict)
            and m['content']['workspace_state_changed'].get('undo') == restore_res['undo']
        ]
        self.assertEqual(len(parent_restore_msgs), 1)
        self.store.finish(parent_next, 'completed', 'done')

        # Next turn on child: retains 'child read version B' AND receives a NEW restore invalidation AFTER it.
        self.store.enqueue(child, 'next child prompt')
        child_next = self.store.claim_next(child).run_id
        child_ctx = self.store.context(child_next)
        read_b_idx = next(i for i, m in enumerate(child_ctx) if 'child read version B' in str(m.get('content')))
        restore_indices = [
            i for i, m in enumerate(child_ctx)
            if isinstance(m.get('content'), dict)
            and isinstance(m['content'].get('workspace_state_changed'), dict)
            and m['content']['workspace_state_changed'].get('undo') == restore_res['undo']
        ]
        self.assertEqual(len(restore_indices), 1)
        self.assertGreater(restore_indices[0], read_b_idx)
        payload = child_ctx[restore_indices[0]]['content']['workspace_state_changed']
        self.assertEqual(payload['target'], target_cp)
        self.assertEqual(payload['completed'], ['doc.txt'])
        self.assertEqual(payload['restored_by_session'], self.session)
        self.store.finish(child_next, 'completed', 'done')

        # Subsequent turn on child must not duplicate the same restore notice.
        self.store.enqueue(child, 'third child prompt')
        child_third = self.store.claim_next(child).run_id
        child_third_matches = [
            m for m in self.store.context(child_third)
            if isinstance(m.get('content'), dict)
            and isinstance(m['content'].get('workspace_state_changed'), dict)
            and m['content']['workspace_state_changed'].get('undo') == restore_res['undo']
        ]
        self.assertEqual(len(child_third_matches), 1)
        self.store.finish(child_third, 'completed', 'done')

        # Unrelated workspace session receives no restore notice.
        self.store.enqueue(unrelated, 'next other prompt')
        other_next = self.store.claim_next(unrelated).run_id
        self.assertFalse(any(
            isinstance(m.get('content'), dict) and 'workspace_state_changed' in m['content']
            for m in self.store.context(other_next)
        ))
        self.store.finish(other_next, 'completed', 'done')

        # Brand-new session created AFTER restore in same workspace receives no stale notice.
        fresh_session = self.store.create_session(self.root)
        self.store.enqueue(fresh_session, 'first fresh prompt')
        fresh_run = self.store.claim_next(fresh_session).run_id
        self.assertFalse(any(
            isinstance(m.get('content'), dict) and 'workspace_state_changed' in m['content']
            for m in self.store.context(fresh_run)
        ))
        self.store.finish(fresh_run, 'completed', 'done')

    def test_v26_legacy_checkpoint_and_plan_cannot_delete_shrunk_large_file_after_upgrade(self):
        import json
        import nova.store.migrations as migrations
        from nova.store.migrations import MIGRATIONS

        db_dir = Path(self.tmp.name) / 'legacy_v26_data'
        db_dir.mkdir()
        db_path = db_dir / 'state.db'
        ws = Path(self.tmp.name) / 'legacy_ws'
        ws.mkdir()
        keep = ws / 'keep.txt'
        big = ws / 'big.bin'
        keep.write_text('v1', encoding='utf-8')
        big.write_bytes(b'X' * 32)

        with patch('nova.file_checkpoints.MAX_FILE', 16):
            with patch.object(migrations, 'SCHEMA_VERSION', 26), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 26)
            ):
                with Store(db_path) as old_store:
                    old_files = FileCheckpoints(old_store)
                    sid = old_store.create_session(ws)
                    old_files.configure(sid, True)
                    manifest, errors, skipped = old_files._scan_full(ws.resolve())
                    self.assertEqual(errors, [])
                    self.assertEqual(skipped, ['big.bin'])
                    # Simulate v26 capture (table has no skipped_large_json column yet).
                    old_store.db.execute(
                        "INSERT INTO file_checkpoints VALUES ('cp_legacy', ?, NULL, 'start', ?, ?, '[]', 'now')",
                        (sid, str(ws.resolve()), json.dumps(manifest)),
                    )
                    # File shrinks below MAX_FILE before upgrade, and a v26 preview plan proposes deleting it.
                    big.write_bytes(b'tiny123')
                    current, cur_errors, _ = old_files._scan_full(ws.resolve())
                    self.assertEqual(cur_errors, [])
                    legacy_plan = {
                        'target': 'cp_legacy',
                        'current': current,
                        'changes': [{'path': 'big.bin', 'action': 'delete', 'conflict': True, 'diff': ''}],
                    }
                    old_store.db.execute(
                        "INSERT INTO file_restore_plans VALUES ('plan_legacy', ?, 'cp_legacy', ?, 'preview', 'now')",
                        (sid, json.dumps(legacy_plan)),
                    )

            with Store(db_path) as upgraded:
                files = FileCheckpoints(upgraded)
                listing = {c['id']: c for c in files.list(sid)['checkpoints']}
                self.assertFalse(listing['cp_legacy']['complete'])
                with self.assertRaisesRegex(ValueError, 'checkpoint_incomplete_or_workspace_changed'):
                    files.preview(sid, 'cp_legacy')
                with self.assertRaisesRegex(ValueError, 'restore_plan_not_available'):
                    files.apply(sid, 'plan_legacy', confirm_conflicts=True)

                # Defense-in-depth: even if a legacy preview plan row were still in state='preview',
                # apply() rejects both missing skipped_large metadata and incomplete target checkpoints.
                upgraded.db.execute("UPDATE file_restore_plans SET state='preview' WHERE id='plan_legacy'")
                with self.assertRaisesRegex(ValueError, 'restore_preview_stale'):
                    files.apply(sid, 'plan_legacy', confirm_conflicts=True)

                crafted = dict(legacy_plan, current_skipped_large=[], target_skipped_large=[])
                upgraded.db.execute(
                    "INSERT INTO file_restore_plans VALUES ('plan_crafted', ?, 'cp_legacy', ?, 'preview', 'now')",
                    (sid, json.dumps(crafted)),
                )
                with self.assertRaisesRegex(ValueError, 'checkpoint_incomplete_or_workspace_changed'):
                    files.apply(sid, 'plan_crafted', confirm_conflicts=True)

                # Shrunk file was never deleted.
                self.assertEqual(big.read_bytes(), b'tiny123')

    def test_v27_upgrade_and_post_upgrade_normal_delete_and_undo(self):
        import json
        import nova.store.migrations as migrations
        from nova.store.migrations import MIGRATIONS

        db_dir = Path(self.tmp.name) / 'legacy_v27_data'
        db_dir.mkdir()
        db_path = db_dir / 'state.db'
        ws = Path(self.tmp.name) / 'v27_ws'
        ws.mkdir()
        keep = ws / 'keep.txt'
        big = ws / 'big.bin'
        keep.write_text('v1', encoding='utf-8')
        big.write_bytes(b'X' * 32)

        with patch('nova.file_checkpoints.MAX_FILE', 16):
            with patch.object(migrations, 'SCHEMA_VERSION', 27), patch.object(
                migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 27)
            ):
                with Store(db_path) as v27_store:
                    v27_files = FileCheckpoints(v27_store)
                    sid = v27_store.create_session(ws)
                    v27_files.configure(sid, True)
                    # Captured with real v27 skipped_large_json -> must survive v28 upgrade.
                    cp_known = v27_files.capture(sid, None, 'start')
                    self.assertEqual(cp_known['skipped_large'], ['big.bin'])
                    # Ambiguous v27 row with empty skipped_large_json (as if migrated from v26) -> invalidated.
                    v27_store.db.execute(
                        "INSERT INTO file_checkpoints "
                        "(id, session_id, run_id, phase, workspace, manifest_json, errors_json, created_at, skipped_large_json) "
                        "VALUES ('cp_ambiguous', ?, NULL, 'start', ?, ?, '[]', 'now', '[]')",
                        (sid, str(ws.resolve()), json.dumps(cp_known['manifest'])),
                    )

            # Shrink big.bin and modify keep.txt before upgrading to v28.
            big.write_bytes(b'tiny123')
            keep.write_text('v2', encoding='utf-8')

            with Store(db_path) as upgraded:
                files = FileCheckpoints(upgraded)
                listing = {c['id']: c for c in files.list(sid)['checkpoints']}
                self.assertFalse(listing['cp_ambiguous']['complete'])
                self.assertTrue(listing[cp_known['id']]['complete'])

                with self.assertRaisesRegex(ValueError, 'checkpoint_incomplete_or_workspace_changed'):
                    files.preview(sid, 'cp_ambiguous')

                # Known v27 checkpoint still restores keep.txt safely while protecting shrunk big.bin.
                plan = files.preview(sid, cp_known['id'])
                self.assertEqual([c['path'] for c in plan['changes']], ['keep.txt'])
                self.assertEqual(plan['skipped_large'], ['big.bin'])
                res = files.apply(sid, plan['id'], confirm_conflicts=True)
                self.assertEqual(res['status'], 'completed')
                self.assertEqual(keep.read_text(encoding='utf-8'), 'v1')
                self.assertEqual(big.read_bytes(), b'tiny123')

                # Control: brand-new v28 checkpoint with empty skipped_large stays complete across reopen
                # and performs normal delete + undo.
                cp_v28 = files.capture(sid, None, 'start')
                self.assertEqual(cp_v28['skipped_large'], [])
                self.assertEqual(cp_v28['errors'], [])

            # Reopen DB to verify migration 28 does not re-run on fresh v28 checkpoints.
            with Store(db_path) as reopened:
                files = FileCheckpoints(reopened)
                listing = {c['id']: c for c in files.list(sid)['checkpoints']}
                self.assertTrue(listing[cp_v28['id']]['complete'])

                extra = ws / 'extra.txt'
                extra.write_text('created', encoding='utf-8')
                keep.write_text('v3', encoding='utf-8')

                plan2 = files.preview(sid, cp_v28['id'])
                actions = {c['path']: c['action'] for c in plan2['changes']}
                self.assertEqual(actions, {'extra.txt': 'delete', 'keep.txt': 'overwrite'})
                res2 = files.apply(sid, plan2['id'], confirm_conflicts=True)
                self.assertEqual(res2['status'], 'completed')
                self.assertFalse(extra.exists())
                self.assertEqual(keep.read_text(encoding='utf-8'), 'v1')

                undo_plan = files.preview(sid, res2['undo'])
                undo_res = files.apply(sid, undo_plan['id'], confirm_conflicts=True)
                self.assertEqual(undo_res['status'], 'completed')
                self.assertEqual(extra.read_text(encoding='utf-8'), 'created')
                self.assertEqual(keep.read_text(encoding='utf-8'), 'v3')
