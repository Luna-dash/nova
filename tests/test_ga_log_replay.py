"""Synthetic parser fixtures; no private GA history in the repository."""
import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('ga_log_replay',
    Path(__file__).resolve().parents[1] / 'tools' / 'ga_log_replay.py')
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def text(value):
    return {'type': 'text', 'text': value}


def call(name='file_read', ident='c1'):
    return {'type': 'tool_use', 'id': ident, 'name': name, 'input': {'path': 'unused'}}


def result(ident='c1'):
    return {'type': 'tool_result', 'tool_use_id': ident, 'content': 'observed result'}


class GALogReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def extract(self, blocks):
        parts = []
        for label, values in blocks + [('Prompt', [text('sentinel')])]:
            body = json.dumps({'role': 'user', 'content': values}) if label == 'Prompt' else repr(values)
            parts.append(f'=== {label} === 2026-10-22 12:00:00\n{body}\n\n')
        source = self.root / 'source.txt'
        source.write_text(''.join(parts), encoding='utf-8')
        return replay.extract(source, 0, len(blocks))

    def test_pairing_and_memory_removal_preserve_real_output(self):
        events, manifest = self.extract([
            ('Prompt', [text('task')]),
            ('Response', [call(), call('update_working_checkpoint', 'm')]),
            ('Prompt', [result(), result('m'), text('\n### [WORKING MEMORY]\nold note')]),
            ('Response', [text('done')]),
        ])
        self.assertEqual([e['role'] for e in events], ['user', 'assistant', 'tool', 'assistant'])
        self.assertEqual(events[2]['content']['historical_output'], 'observed result')
        self.assertEqual(len(events[1]['content']['calls']), 1)
        self.assertEqual(len(manifest['excluded']), 3)
        self.assertEqual(len(manifest['segment_sha256']), 64)

    def test_unpaired_result_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unpaired'):
            self.extract([('Prompt', [text('task'), result()])])

    def test_missing_result_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unclosed'):
            self.extract([('Prompt', [text('task')]), ('Response', [call()])])

    def test_duplicate_call_rejected(self):
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.extract([('Prompt', [text('task')]), ('Response', [call(), call()])])

    def test_unknown_content_not_silently_discarded(self):
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            self.extract([('Prompt', [{'type': 'image', 'data': 'unknown'}])])

    def test_user_inside_pending_batch_rejected(self):
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            self.extract([('Prompt', [text('task')]), ('Response', [call()]),
                          ('Prompt', [text('new task')])])

    def test_replay_imports_without_dispatch_and_keeps_source_mapping(self):
        events, _ = self.extract([
            ('Prompt', [text('first task')]), ('Response', [call('must_not_execute')]),
            ('Prompt', [result()]), ('Response', [text('done')]),
            ('Prompt', [text('second task')]), ('Response', [text('done again')]),
        ])
        output = self.root / 'replay'
        report = asyncio.run(replay.replay(events, output))
        self.assertEqual(report['failures'], [])
        self.assertEqual(report['requests'], 3)
        self.assertEqual(report['historical_tools_executed'], 0)
        mapping = json.loads((output / 'source-map.json').read_text(encoding='utf-8'))
        self.assertEqual([s['block'] for s in mapping], [e['block'] for e in events])
        self.assertEqual(report['database_integrity'], 'ok')
