"""Hard process exits, not graceful Store.close(), exercise durable boundaries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from nova.store.sqlite import Store


CHILD = r'''
import json, os, sys
from pathlib import Path
from nova.store.lock import HomeLock
from nova.store.sqlite import Store
from nova.core.types import ModelReply, ToolCall
root, phase = Path(sys.argv[1]), sys.argv[2]
with HomeLock(root):
    store = Store(root / 'state.db')
    session = store.create_session(root)
    receipt = store.enqueue(session, 'work')
    print(json.dumps({'session': session, 'input': receipt.input_id}), flush=True)
    if phase == 'queued': os._exit(71)
    run = store.claim(session)
    step = store.start_step(run, {})
    if phase == 'model': os._exit(71)
    store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'write'), ToolCall('b', 'write'))), {'write': '1'})
    if phase == 'planned': os._exit(71)
    store.dispatch(store.calls(run)[0]['id'])
    if phase == 'effect':
        with (root / 'effect.txt').open('a', encoding='utf-8') as f:
            f.write('once\n')
            f.flush()
            os.fsync(f.fileno())
    os._exit(71)
'''


class HardExitTests(unittest.TestCase):
    def test_hard_exit_at_durable_boundaries(self):
        for phase in ('queued', 'model', 'planned', 'intent', 'effect'):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                child = subprocess.run([sys.executable, '-X', 'utf8', '-c', CHILD,
                                        directory, phase], capture_output=True, text=True,
                                       encoding='utf-8', timeout=15)
                self.assertEqual(child.returncode, 71, child.stderr)
                ids = json.loads(child.stdout)
                # Also prove the OS lock is released on an ungraceful exit.
                from nova.store.lock import HomeLock
                with HomeLock(root), Store(root / 'state.db') as store:
                    recovered = store.recover()
                    if phase == 'queued':
                        self.assertEqual(recovered, [])
                        self.assertEqual(store.input(ids['session'], ids['input'])['state'], 'queued')
                        claim = store.claim_next(ids['session'], ids['input'])
                        self.assertEqual(claim.status, 'claimed')
                    else:
                        self.assertEqual(len(recovered), 1)
                        run = recovered[0]
                        uncertain = phase in ('intent', 'effect')
                        self.assertEqual(store.run(run)['status'],
                                         'needs_review' if uncertain else 'interrupted')
                        calls = store.calls(run)
                        self.assertEqual([c['state'] for c in calls],
                                         [] if phase == 'model' else
                                         ['unknown', 'not_started'] if uncertain else
                                         ['not_started', 'not_started'])
                        self.assertEqual(store.recover(), [])
                        held = store.enqueue(ids['session'], 'old queued task', release=False)
                        self.assertEqual(store.claim_next(ids['session']).status, 'empty')
                        fresh = store.enqueue(ids['session'], 'inspect and continue')
                        claim = store.claim_next(ids['session'])
                        self.assertEqual(claim.input_id, fresh.input_id)
                        self.assertEqual(store.input(ids['session'], held.input_id)['state'], 'queued')
                        self.assertEqual(store.unresolved_reviews(ids['session']), [run] if uncertain else [])
                    marker = root / 'effect.txt'
                    self.assertEqual(marker.read_text(encoding='utf-8') if marker.exists() else '',
                                     'once\n' if phase == 'effect' else '')
