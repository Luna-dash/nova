"""Delivery previews use session-owned reports and the workspace read boundary."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from symlink_fixture import create_symlink

from nova.core.types import ModelReply, ToolCall
from nova.desktop import DesktopBridge
from nova.deliverables import Deliverables, MAX_BYTES, report_items
from nova.store.sqlite import Store


class DeliverableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.root))
        self.store.enqueue(self.session, 'Build outputs')
        self.run = self.store.claim(self.session)
        self.service = Deliverables(self.store)

    def report(self, artifacts, tool='report_task', state='succeeded'):
        value = {'status': 'completed', 'summary': 'Done', 'artifacts': artifacts}
        step = self.store.start_step(self.run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('report', tool, value),)), {tool: '1'})
        call = self.store.calls(self.run)[-1]['id']
        self.store.dispatch(call, may_have_effect=False)
        self.store.result(call, state, 'none', value)
        return call

    def test_structured_and_legacy_references(self):
        (self.root / 'result.md').write_text('# Result', encoding='utf8')
        call = self.report(['some explanation', 'result.md', {'path': 'result.md', 'title': 'Result', 'role': 'evidence'}])
        self.assertEqual([r['index'] for r in report_items({'artifacts': ['prose', 'a.md']})], [1])
        self.assertEqual(self.service.preview(self.session, call, 1)['text'], '# Result')
        self.assertEqual(self.service.inspect(self.session, call, 2)['role'], 'evidence')
        with self.assertRaises(ValueError):
            self.service.reference(self.session, call, True)

    def test_cross_session_and_untrusted_calls_denied(self):
        other = self.store.create_session(str(self.root))
        call = self.report(['result.md'])
        with self.assertRaisesRegex(ValueError, 'artifact_not_found'):
            self.service.reference(other, call, 0)
        for tool, state in [('read_file', 'succeeded'), ('report_task', 'failed')]:
            call = self.report(['result.md'], tool, state)
            with self.assertRaisesRegex(ValueError, 'artifact_not_found'):
                self.service.reference(self.session, call, 0)

    def test_missing_boundary_and_private_directory(self):
        private = self.root / 'private'
        private.mkdir()
        (private / 'test.txt').write_text('fixture only')
        call = self.report(['missing.txt', '../outside.txt', 'private/test.txt'])
        self.assertNotEqual(self.service.inspect(self.session, call, 0)['state'], 'available')
        self.assertNotEqual(self.service.inspect(self.session, call, 1)['state'], 'available')
        bridge = DesktopBridge(self.store, SimpleNamespace(config_dir=private), demo=True)
        result = asyncio.run(bridge.handle({'op': 'artifact_info', 'session': self.session, 'call': call, 'index': 2}))
        self.assertEqual(result['state'], 'unavailable')

    def test_html_local_resources_and_remote_blocking(self):
        (self.root / 'site.js').write_text('document.body.dataset.ready="yes"', encoding='utf8')
        (self.root / 'site.css').write_text('body { color: red }', encoding='utf8')
        (self.root / 'index.html').write_text('<link rel="stylesheet" href="site.css"><script src="site.js"></script><img src="https://example.com/x.png"><iframe src="file:///test"></iframe><a href="https://example.com">link</a>', encoding='utf8')
        call = self.report(['index.html'])
        result = self.service.preview(self.session, call, 0)
        self.assertIn('document.body.dataset.ready', result['text'])
        self.assertIn('body { color: red }', result['text'])
        self.assertIn("connect-src &#x27;none&#x27;", result['text'])
        self.assertNotIn('<iframe', result['text'])
        self.assertNotIn('https://example.com', result['text'])
        self.assertTrue(result['warnings'])

    def test_size_encoding_and_external_action_limits(self):
        (self.root / 'large.txt').write_bytes(b'x' * (MAX_BYTES + 1))
        (self.root / 'encoded.txt').write_bytes(b'\xff')
        (self.root / 'run.exe').write_bytes(b'not executable')
        call = self.report(['large.txt', 'encoded.txt', 'run.exe'])
        with self.assertRaisesRegex(ValueError, 'size_limit'):
            self.service.preview(self.session, call, 0)
        with self.assertRaisesRegex(ValueError, 'requires_utf8'):
            self.service.preview(self.session, call, 1)
        with patch('nova.deliverables.subprocess.Popen') as launch:
            with self.assertRaisesRegex(ValueError, 'external_open_denied'):
                self.service.action(self.session, call, 2, 'open')
            launch.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'invalid_artifact_action'):
            self.service.action(self.session, call, 2, 'delete')

    def test_link_to_external_file_denied(self):
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / 'test.txt'
            target.write_text('fixture only')
            create_symlink(self.root / 'link.txt', target)
            call = self.report(['link.txt'])
            self.assertEqual(self.service.inspect(self.session, call, 0)['state'], 'unavailable')
