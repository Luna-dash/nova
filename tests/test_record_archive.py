"""L4 reclamation tests: real SQLite and filesystem, no live user data."""
import json
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nova.core.types import ModelReply
from nova.request_inspection import recorded
from nova.store import archive
from nova.store.sqlite import Store


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.db'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(self.temp.name)
        self.store.enqueue(self.session, 'task')
        self.run = self.store.claim(self.session)

    def step(self, media=None, size=12000):
        request = {'messages': [{'role': 'user', 'content': '历史🙂' * size}],
                   'tools': [], 'media': media or {}}
        step = self.store.start_step(self.run, request)
        self.store.commit_reply(step, ModelReply(text='ok'), {})
        return step, request

    def raw(self, step):
        return self.store.db.execute('SELECT request_json FROM steps WHERE id=?', (step,)).fetchone()[0]

    def test_roundtrip_reopen_and_image_indexes_without_decompression(self):
        step, request = self.step({'sent_image_refs': ['m:0'], 'attachment_ids': ['image'],
                                  'sent_attachment_ids': ['image']})
        before = self.raw(step)
        self.store.save_code_output(self.session, 'call', {'stdout': '长输出' * 8000},
                                    {'stdout': 24000}, 100000)
        ident = self.store.db.execute('SELECT id FROM code_outputs').fetchone()[0]
        output = self.store.code_output(self.session, ident)
        dry = archive.archive(self.store, keep_steps=0)
        self.assertEqual(dry['records'], 2)
        self.assertEqual(before, self.raw(step))
        self.assertFalse(archive.root(self.store).exists())
        applied = archive.archive(self.store, apply=True, keep_steps=0)
        self.assertEqual(applied['records'], 2)
        self.assertIn(archive.MARKER, self.raw(step))
        self.assertEqual(recorded(self.store, self.session, step)['request'], request)
        self.assertEqual(self.store.code_output(self.session, ident), output)
        with patch('nova.store.archive._read', side_effect=AssertionError('no decompression')):
            self.assertEqual(self.store.accepted_image_refs(self.session), {'m:0'})
            self.assertEqual(self.store.sent_attachments(self.session), {'image'})
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(archive.verify(self.store)['verified_records'], 2)
        self.assertEqual(recorded(self.store, self.session, step)['request'], request)
        self.assertEqual(archive.verify(self.store, restore=True)['verified_records'], 2)
        self.assertEqual(self.raw(step), before)
        self.assertEqual(archive.status(self.store)['archived_records'], 0)
        self.assertEqual(self.store.code_output(self.session, ident), output)
        self.assertTrue(list(archive.root(self.store).glob('*.json.gz')))

    def test_keeps_recent_pending_and_small_payloads(self):
        old, _ = self.step()
        recent, _ = self.step()
        tiny, _ = self.step(size=1)
        pending = self.store.start_step(self.run, {'messages': [{'role': 'user', 'content': 'x' * 12000}]})
        result = archive.archive(self.store, apply=True, keep_steps=3)
        self.assertEqual(result['records'], 1)
        self.assertIn(archive.MARKER, self.raw(old))
        for step in (recent, tiny, pending):
            self.assertNotIn(archive.MARKER, self.raw(step))
        self.assertEqual(archive.archive(self.store, apply=True, keep_steps=3)['records'], 0)

    def test_disk_failure_rolls_back_and_automatic_warns(self):
        step, _ = self.step()
        before = self.raw(step)
        with patch('nova.store.archive.os.replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                archive.archive(self.store, apply=True, keep_steps=0)
        self.assertEqual(self.raw(step), before)
        self.assertEqual(list(archive.root(self.store).glob('.pending-*')), [])
        with patch('nova.store.archive.DEFAULT_TRIGGER', 1), patch('nova.store.archive.archive', side_effect=OSError('disk full')):
            with self.assertWarnsRegex(RuntimeWarning, 'hot records retained'):
                pending = self.store.start_step(self.run, {'messages': []})
        self.assertEqual(self.store.db.execute('SELECT state FROM steps WHERE id=?', (pending,)).fetchone()[0], 'request_started')
        self.assertEqual(self.raw(step), before)

    def test_sqlite_maintenance_failure_does_not_fail_new_step(self):
        self.step()
        with patch('nova.store.archive.DEFAULT_TRIGGER', 1), patch(
                'nova.store.archive.archive', side_effect=sqlite3.OperationalError('disk full')):
            with self.assertWarnsRegex(RuntimeWarning, 'hot records retained'):
                pending = self.store.start_step(self.run, {'messages': []})
        self.assertEqual(self.store.db.execute('SELECT state FROM steps WHERE id=?',
                         (pending,)).fetchone()[0], 'request_started')

    def test_automatic_scan_is_throttled_and_resumes_after_interval(self):
        # Many small hot rows or unrelated tables must not force a scan per step.
        with patch('nova.store.archive.DEFAULT_TRIGGER', 1), patch(
                'nova.store.archive.time.monotonic', return_value=100) as clock, patch(
                'nova.store.archive.status', return_value={'hot_bytes': 0}) as status, patch(
                'nova.store.archive.archive') as reclaim:
            archive.automatic(self.store)
            for _ in range(10):
                self.store.start_step(self.run, {'messages': []})
            self.assertEqual(status.call_count, 1)
            clock.return_value = 100 + archive.AUTO_CHECK_INTERVAL
            archive.automatic(self.store)
            self.assertEqual(status.call_count, 2)
            reclaim.assert_not_called()

    def test_automatic_failure_backs_off_without_losing_new_steps(self):
        with patch('nova.store.archive.DEFAULT_TRIGGER', 1), patch(
                'nova.store.archive.time.monotonic', return_value=100) as clock, patch(
                'nova.store.archive.status', return_value={'hot_bytes': 100}) as status, patch(
                'nova.store.archive.archive', side_effect=OSError('disk full')) as reclaim:
            with self.assertWarnsRegex(RuntimeWarning, 'hot records retained'):
                first = self.store.start_step(self.run, {'messages': []})
            second = self.store.start_step(self.run, {'messages': []})
            self.assertEqual(status.call_count, 1)
            self.assertEqual(reclaim.call_count, 1)
            self.assertIsNotNone(self.raw(first))
            self.assertIsNotNone(self.raw(second))
            clock.return_value += archive.AUTO_CHECK_INTERVAL
            with self.assertWarns(RuntimeWarning):
                archive.automatic(self.store)
            self.assertEqual(reclaim.call_count, 2)

    def test_small_database_does_not_delay_first_threshold_crossing(self):
        with patch('nova.store.archive.status', return_value={'hot_bytes': 0}) as status:
            archive.automatic(self.store)
            status.assert_not_called()
            with patch('nova.store.archive.DEFAULT_TRIGGER', 1):
                archive.automatic(self.store)
            status.assert_called_once_with(self.store)

    def test_later_failure_rolls_back_all_refs_and_retry_reuses_objects(self):
        first, _ = self.step()
        second, _ = self.step(size=12001)
        write = archive._write
        def fail_second(store, text, **kwargs):
            if text == self.raw(second):
                raise OSError('injected second failure')
            return write(store, text, **kwargs)
        with patch('nova.store.archive._write', side_effect=fail_second):
            with self.assertRaises(OSError):
                archive.archive(self.store, apply=True, keep_steps=0)
        for step in (first, second):
            self.assertNotIn(archive.MARKER, self.raw(step))
        self.assertEqual(archive.archive(self.store, apply=True, keep_steps=0)['records'], 2)
        self.assertEqual(len(list(archive.root(self.store).glob('*.json.gz'))), 2)

    def test_corruption_is_explicit_and_restore_is_atomic(self):
        first, _ = self.step()
        second, _ = self.step(size=12001)
        archive.archive(self.store, apply=True, keep_steps=0)
        ref = json.loads(self.raw(second))
        file = archive.root(self.store) / (ref[archive.MARKER]['sha256'] + '.json.gz')
        file.write_bytes(b'broken gzip')
        with self.assertRaises(archive.ArchiveError):
            archive.verify(self.store, restore=True)
        for step in (first, second):
            self.assertIn(archive.MARKER, self.raw(step))
        with self.assertRaises(archive.ArchiveError):
            recorded(self.store, self.session, second)
        file.unlink()
        with self.assertRaises(archive.ArchiveError):
            recorded(self.store, self.session, second)

    def test_automatic_archive_at_threshold_with_recent_steps_hot(self):
        steps = [self.step()[0] for _ in range(3)]
        with patch('nova.store.archive.DEFAULT_TRIGGER', 1):
            pending = self.store.start_step(self.run, {'messages': []})
        self.assertIn(archive.MARKER, self.raw(steps[0]))
        self.assertIn(archive.MARKER, self.raw(steps[1]))
        self.assertNotIn(archive.MARKER, self.raw(steps[2]))
        self.assertNotIn(archive.MARKER, self.raw(pending))

    def test_bounds_dedup_checksum_and_invalid_limits(self):
        steps = [self.step()[0] for _ in range(3)]
        self.assertEqual(archive.archive(self.store, apply=True, keep_steps=0, max_records=1)['records'], 1)
        self.assertEqual(archive.archive(self.store, apply=True, keep_steps=0, max_bytes=1)['records'], 1)
        archive.archive(self.store, apply=True, keep_steps=0)
        self.assertEqual(len(list(archive.root(self.store).glob('*.json.gz'))), 1)
        ref = json.loads(self.raw(steps[0]))
        ref[archive.MARKER]['bytes'] += 1
        with self.assertRaises(archive.ArchiveError):
            archive.load(self.store, json.dumps(ref))
        ref[archive.MARKER]['sha256'] = '../bad'
        with self.assertRaises(archive.ArchiveError):
            archive.load(self.store, json.dumps(ref))
        for kwargs in ({'keep_steps': -1}, {'max_records': 0}, {'max_bytes': 0}):
            with self.assertRaises(ValueError):
                archive.archive(self.store, **kwargs)

    def test_vacuum_physically_shrinks_and_preserves_history(self):
        for i in range(14):
            self.step(size=30000 + i)
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        before = self.path.stat().st_size
        messages = self.store.db.execute('SELECT COUNT(*) FROM messages').fetchone()[0]
        archive.archive(self.store, apply=True, keep_steps=0)
        after = archive.vacuum(self.store)
        self.assertLess(after['database_bytes'], before // 3)
        self.assertEqual(after['wal_bytes'], 0)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM messages').fetchone()[0], messages)
        self.assertEqual(archive.verify(self.store)['verified_records'], 14)
        self.assertEqual(self.store.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_cli_dry_run_apply_verify_restore_and_explicit_vacuum(self):
        self.step()
        def cli(*args):
            return subprocess.run([sys.executable, '-X', 'utf8', '-m', 'nova', '--home', self.temp.name,
                'records', *args], capture_output=True, text=True, encoding='utf-8')
        for args in [('status',), ('archive', '--keep-steps', '0'),
                     ('archive', '--keep-steps', '0', '--apply'), ('verify',),
                     ('vacuum', '--apply'), ('restore', '--apply')]:
            result = cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            json.loads(result.stdout)
        for action in ('restore', 'vacuum'):
            result = cli(action)
            self.assertEqual(result.returncode, 1)
            self.assertIn('requires --apply', result.stderr)
