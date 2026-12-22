"""Same source, independent views and progress; no model or real memory writes."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.context.note_input import project_note_job
from nova.core.types import ModelReply
from nova.material_status import material_status
from nova.source_material import review_material, source_ref
from nova.store.sqlite import Store

IGNORED_TOOLS = frozenset({'task_checkpoint', 'memory_write', 'memory_search', 'memory_get'})


class MaintenanceBoundaryTests(unittest.TestCase):
    def row(self, seq, role, text, calls=()):
        return {'id': str(seq), 'seq': seq, 'run_id': 'run', 'step_id': str(seq),
                'tool_names': calls, 'message': {'role': role, 'content': text}}

    def test_checkpoint_does_not_hide_final_answer_across_windows(self):
        for calls in (('task_checkpoint',), ('memory_write', 'task_checkpoint')):
            records = [self.row(1, 'user', 'Task'),
                       self.row(2, 'assistant', 'Checkpoint', calls),
                       self.row(3, 'tool', 'Saved', calls),
                       self.row(4, 'assistant', 'Verified final result')]
            for after in (0, 2, 3):
                with self.subTest(calls=calls, after=after):
                    view = review_material(records, after, IGNORED_TOOLS)
                    self.assertIn('assistant: Verified final result', view.text)
                    self.assertNotIn('Checkpoint', view.text)
                    self.assertNotIn('Saved', view.text)
                    self.assertEqual(view.through_seq, 4)
                    self.assertEqual(view.references()[-1]['id'], '4')

    def test_checkpoint_ends_previous_memory_tail_but_pure_memory_stays_filtered(self):
        records = [self.row(1, 'assistant', 'Maintenance', ('memory_write',)),
                   self.row(2, 'assistant', 'Housekeeping done')]
        self.assertEqual(review_material(records, 1, IGNORED_TOOLS).text, '')
        records += [self.row(3, 'assistant', 'Checkpoint', ('task_checkpoint',)),
                    self.row(4, 'tool', 'Saved', ('task_checkpoint',)),
                    self.row(5, 'assistant', 'Task delivery')]
        view = review_material(records, 2, IGNORED_TOOLS)
        self.assertEqual(view.text, 'assistant: Task delivery')


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.tmp.name)
        self.store.enqueue(self.session, '中文 evidence')
        self.run = self.store.claim_next(self.session).run_id
        step = self.store.start_step(self.run, {'id': 'source-test'})
        self.store.commit_reply(step, ModelReply(text='verified answer'), {})

    def test_shared_identity_exact_text_and_detached_projection(self):
        records = self.store.review_records(self.run)
        context = self.store.context_records(self.run)
        view = review_material(records, 0, IGNORED_TOOLS)
        self.assertEqual(view.text, 'user: 中文 evidence\nassistant: verified answer')
        self.assertEqual(view.through_seq, records[-1]['seq'])
        self.assertEqual(view.step_count, 1)
        self.assertEqual([source_ref(r) for r in records], [source_ref(r) for r in context])
        projected = project_note_job({'records': context})['records']
        self.assertEqual([source_ref(r) for r in projected], [source_ref(r) for r in records])
        projected[0]['message']['content']['text'] = 'mutated'
        self.assertEqual(review_material(self.store.review_records(self.run), 0, IGNORED_TOOLS).text, view.text)
        for start, end, ref in view.sources:
            self.assertEqual(view.references(start, start + 1), [ref])
            self.assertEqual(view.references(end, end), [])
        self.assertEqual(view.references(0, len(view.text)), [source_ref(r) for r in records])
        bounded = review_material([r for r in records if r['seq'] <= records[0]['seq']], 0, IGNORED_TOOLS)
        self.assertEqual(bounded.text, 'user: 中文 evidence')

    def test_maintenance_before_window_and_tool_only_content(self):
        def row(seq, role, content, tools=()):
            return dict(id=str(seq), seq=seq, run_id='r', step_id=str(seq),
                        tool_names=tools, message={'role': role, 'content': content})
        records = [row(1, 'assistant', {'text': 'review'}, ['memory_write']),
                   row(2, 'assistant', {'text': 'maintenance tail'}),
                   row(3, 'user', {'text': 'new task'}),
                   row(4, 'tool', {'result': 'observable fact'}),
                   row(5, 'assistant', {'tool_calls': []}),
                   row(6, 'assistant', {'text': 'verified'})]
        view = review_material(records, 1, IGNORED_TOOLS)
        self.assertEqual(view.text, 'user: new task\ntool: observable fact\nassistant: verified')
        self.assertEqual(view.through_seq, 6)
        self.assertEqual(view.step_count, 3)
        self.assertEqual([ref['seq'] for _, _, ref in view.sources], [3, 4, 6])

    def test_status_is_read_only_and_scoped(self):
        view = review_material(self.store.review_records(self.run), 0, IGNORED_TOOLS)
        self.store.finish(self.run, 'completed')
        other = self.store.create_session(self.tmp.name)
        self.store.enqueue(other, 'private')
        self.store.claim_next(other)
        refs = json.dumps(dict(format='context-v2', through_seq=view.through_seq,
                               trimmed_seq=view.through_seq))
        self.store.db.execute('INSERT INTO working_memory VALUES(?,1,?,?,?)',
                              (self.session, 'test note', refs, view.through_seq))
        before = self.store.db.total_changes
        result = material_status(self.store, self.session)
        self.assertEqual(self.store.db.total_changes, before)
        self.assertEqual(result['note']['trimmed_seq'], view.through_seq)
        self.assertEqual(material_status(self.store, other)['note']['trimmed_seq'], 0)


class SurfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_snapshot_and_sync_expose_same_read_only_status(self):
        from nova.desktop import DesktopBridge
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'state.db')
            try:
                session = store.create_session(tmp)
                bridge = DesktopBridge(store, SimpleNamespace(), demo=True)
                try:
                    before = store.db.total_changes
                    snapshot = bridge.snapshot(session)
                    sync = bridge.sync(session, 0)
                    self.assertEqual(snapshot['materials'], sync['materials'])
                    self.assertEqual(store.db.total_changes, before)
                finally:
                    await bridge.close()
            finally:
                store.close()
