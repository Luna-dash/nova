from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from nova.core.types import ModelReply, ToolCall
from nova.store.lock import HomeLock
from nova.store.sqlite import Store


class RecoveryTests(unittest.TestCase):
    def test_process_lock_releases_without_deleting_lock_file(self):
        with tempfile.TemporaryDirectory() as directory:
            script = 'from nova.store.lock import HomeLock; import sys;\nwith HomeLock(sys.argv[1]): print("locked")'
            command = [sys.executable, '-X', 'utf8', '-c', script, directory]
            with HomeLock(directory):
                r = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
                self.assertNotEqual(r.returncode, 0)
                self.assertIn('already locked', r.stderr)
            r = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_recover_settles_stop_without_consuming_messages_or_losing_review(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.db'
            with Store(path) as store:
                session = store.create_session(Path(directory))
                store.enqueue(session, 'go')
                run = store.claim(session)
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'write', {}),)), {'write': '1'})
                store.dispatch(store.calls(run)[0]['id'], may_have_effect=True)
                store.accept(session, run, 'message', {'text': 'later'})
                store.accept(session, run, 'stop', {})
            with Store(path) as store:
                self.assertEqual(store.recover(), [run])
                self.assertEqual(store.run(run)['status'], 'needs_review')
                self.assertEqual([i['kind'] for i in store.pending(run)], ['message'])
                stop, = (i for i in store.inputs(session) if i['kind'] == 'stop')
                self.assertEqual(stop['state'], 'applied')
                self.assertIsNotNone(stop['applied_seq'])
                self.assertEqual(store.recover(), [])

    def test_recover_marks_inflight_unknown_and_never_replays(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.db'
            with Store(path) as store:
                session = store.create_session(Path(directory))
                store.enqueue(session, 'work')
                run = store.claim(session)
                step = store.start_step(run, {})
                store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'echo'), ToolCall('b', 'echo'))), {'echo': '1'})
                store.dispatch(store.calls(run)[0]['id'])
            with Store(path) as store:
                recovered = store.recover()
                self.assertEqual(recovered, [run])
                self.assertEqual(store.run(run)['status'], 'needs_review')
                self.assertEqual([c['state'] for c in store.calls(run)], ['unknown', 'not_started'])
                self.assertEqual(len([m for m in store.messages(run) if m['role'] == 'tool']), 2)
                self.assertEqual(store.recover(), [])
                self.assertIsNone(store.claim(session))

    def test_recover_before_dispatch_is_interrupted_not_unknown(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(Path(directory))
            store.enqueue(session, 'work')
            run = store.claim(session)
            store.start_step(run, {})
            store.recover()
            self.assertEqual(store.run(run)['status'], 'interrupted')
