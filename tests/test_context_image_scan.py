"""Text-only context must not decode historical image-consumption requests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nova.core.types import ModelReply
from nova.store.sqlite import Store


class ContextImageScanTests(unittest.TestCase):
    def test_text_only_and_empty_ranges_skip_historical_scan(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            session = store.create_session(tmp)
            store.enqueue(session, 'Text only')
            run = store.claim(session)
            for _ in range(80):
                step = store.start_step(run, {'messages': [{'role': 'user', 'content': 'x' * 32000}]})
                store.commit_reply(step, ModelReply('ok'), {})
            with patch.object(store, 'accepted_image_refs', wraps=store.accepted_image_refs) as scan:
                self.assertTrue(store.context_records(run))
                trimmed = store.context_records(run, after_seq=10**9)
                self.assertEqual([row['message']['content'] for row in trimmed], ['Text only'])
                scan.assert_not_called()

    def test_image_refs_are_scanned_once_and_keep_stable_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            session = store.create_session(tmp)
            # Registered metadata is enough; this test never projects image bytes.
            with store.transaction():
                store.db.execute('INSERT INTO artifacts '
                    '(id,session_id,relative_path,sha256,byte_count,media_type,metadata_json) '
                    'VALUES (?,?,?,?,?,?,?)',
                    ('image', session, 'image.png', 'a' * 64, 1, 'image/png', '{}'))
            store.enqueue(session, 'Look', attachments=['image'])
            run = store.claim(session)
            before = store.context_records(run)
            ref_id = before[0]['message']['content']['attachments'][0]['ref_id']
            self.assertFalse(before[0]['message']['content']['attachments'][0]['accepted'])
            step = store.start_step(run, {'media': {'sent_image_refs': [ref_id]}})
            store.commit_reply(step, ModelReply('Seen'), {})
            # An explicit reread is a distinct occurrence, not already consumed.
            with store.transaction():
                store._message(session, run, 'user', {'text': 'Again', 'attachments': [{'artifact_id': 'image'}]})
            with patch.object(store, 'accepted_image_refs', wraps=store.accepted_image_refs) as scan:
                rows = store.context_records(run)
                self.assertEqual(scan.call_count, 1)
            refs = [row['message']['content']['attachments'][0] for row in rows
                    if isinstance(row['message']['content'], dict)
                    and row['message']['content'].get('attachments')]
            self.assertEqual([r['accepted'] for r in refs], [True, False])
            self.assertEqual(refs[0]['ref_id'], ref_id)
            self.assertNotEqual(refs[0]['ref_id'], refs[1]['ref_id'])
