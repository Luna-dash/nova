"""SQLite discovery through real code_run and source-preserving history paging."""
import asyncio
import json
import sqlite3
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.runtime import make_controller, make_model
from nova.store.sqlite import Store


class HistoryDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        # Exercise encoded URI paths and the protected home-directory exception.
        self.path = self.root / 'home #历史' / 'state.db'
        self.path.parent.mkdir()
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(str(self.root))
        self.store.enqueue(self.session, '旧轮次纠偏：只能只读核对')
        self.run = self.store.claim_next(self.session).run_id
        self.original = self.store.db.execute(
            'SELECT id FROM messages WHERE run_id=?', (self.run,)).fetchone()[0]

    def inject(self, text):
        with self.store.transaction():
            self.store._message(self.session, self.run, 'user', {'text': text})
            self.store._event(self.session, self.run, 'runtime_injection', {'test': True})

    def controller(self, **options):
        from model_fixture import data, write_config
        config = write_config(self.root / 'config', data())
        model = make_model(SimpleNamespace(config_dir=config, cli_options=frozenset()))
        args = SimpleNamespace(workspace=self.root, home=self.path.parent, deny_path=[], max_steps=8,
                               run_timeout=30, question_timeout=10, max_tokens=1024, no_usage=True,
                               memory_review_enabled=False)
        vars(args).update(options)
        return make_controller(self.store, self.session, model, args)

    def test_real_sqlite_discovery_after_compaction_and_reopen(self):
        self.inject('旧轮次纠偏：维护提醒')
        step = self.store.start_step(self.run, {'id': 'request'})
        self.store.commit_reply(step, ModelReply(text='user: 旧轮次纠偏：模型自己的说法'), {})
        self.store.finish(self.run, 'completed')
        archived = self.store.context_records(self.run)
        checkpoint = self.store.publish_context(self.session, 0, archived, '故意遗漏纠偏的便签', {})
        other = self.store.create_session(str(self.root))
        self.store.enqueue(other, '旧轮次纠偏：其他会话')
        other_run = self.store.claim_next(other).run_id
        self.store.finish(other_run, 'completed')
        self.store.close()
        self.store = Store(self.path)
        controller = self.controller()
        self.assertNotIn('context_search', {s['name'] for s in controller.tools.schemas()})
        frame = controller.request_frame()
        entry = frame.prefix.prepend([])[1]['content']['history_database']
        script = '''import json, sqlite3
entry = ENTRY
with sqlite3.connect(entry['uri'], uri=True) as db:
    rows = db.execute("""
        SELECT m.id,m.role,m.run_id FROM messages m
        WHERE m.session_id=? AND m.role='user'
        AND instr(CASE json_type(m.content_json)
                    WHEN 'text' THEN json_extract(m.content_json,'$')
                    WHEN 'object' THEN coalesce(json_extract(m.content_json,'$.text'),'')
                    ELSE '' END, ?) > 0
        AND NOT EXISTS (SELECT 1 FROM events e WHERE e.session_id=m.session_id
                        AND e.seq=m.seq+1 AND e.kind='runtime_injection')
        ORDER BY m.seq DESC LIMIT 5
    """, (entry['session_id'], '旧轮次纠偏')).fetchall()
    try:
        db.execute('DELETE FROM messages')
    except sqlite3.OperationalError as exc:
        assert 'readonly' in str(exc), str(exc)
    else:
        raise AssertionError('mode=ro allowed a write')
db.close()
print(json.dumps(rows, ensure_ascii=False))
'''.replace('ENTRY', repr(entry))

        async def read_hit(request):
            result = request.messages[-1]['content']
            if isinstance(result, str):
                result = json.loads(result)
            content = result['result']
            self.assertEqual(content['exit_code'], 0, content)
            self.assertEqual(json.loads(content['stdout']), [[self.original, 'user', self.run]])
            return ModelReply(calls=(ToolCall('page', 'context_page', {'record_id': self.original}),))

        async def verify_original(request):
            page = request.messages[-1]['content']
            if isinstance(page, str):
                page = json.loads(page)
            page = page['result']
            self.assertIn('只能只读核对', page['text'])
            self.assertEqual(page['source']['role'], 'user')
            self.assertEqual(page['source']['run_id'], self.run)
            self.assertFalse(page['source']['runtime_injection'])
            return ModelReply(text='已回查原文，保持只读')

        controller.model = FakeModel([
            ModelReply(calls=(ToolCall('search', 'code_run', {'script': script}),)),
            read_hit, verify_original])
        # The verification script intentionally contains 'DELETE FROM messages' to assert mode=ro rejects writes.
        controller.on_approval = lambda p: controller.decide_approval(p['id'], True) if p is not None else None
        controller.send('继续核对历史')
        asyncio.run(asyncio.wait_for(controller.drain(), 15))
        self.assertIsNone(controller.approval)
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed',
                         self.store.run(controller.last_run)['end_reason'])
        calls = self.store.calls(controller.last_run)
        self.assertEqual([c['tool_name'] for c in calls], ['code_run', 'context_page'])
        self.assertTrue(all(c['state'] == 'succeeded' for c in calls))
        self.assertEqual(self.store.context_checkpoint(self.session)['through_seq'], checkpoint['through_seq'])

    def test_other_session_originals_follow_host_history_permission(self):
        self.store.finish(self.run, 'completed')
        other = self.store.create_session(str(self.root))
        self.store.enqueue(other, '跨会话原文：只读核对')
        run = self.store.claim_next(other).run_id
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('p', 'read', {'path': '原文'}),)),
                                {'read': '1'})
        call = self.store.calls(run)[0]
        self.store.dispatch(call['id'])
        self.store.result(call['id'], 'succeeded', 'confirmed', {'text': '其他会话结果'})
        self.store.finish(run, 'completed')
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            message = db.execute(
                "SELECT id,role,content_json FROM messages WHERE session_id=? AND role='user'",
                (other,)).fetchone()
            self.assertEqual(message[1], 'user')
            self.assertIn('跨会话原文', message[2])
            detail = db.execute('''SELECT c.args_json,c.result_json FROM calls c
                JOIN steps s ON c.step_id=s.id JOIN runs r ON r.id=s.run_id
                WHERE r.session_id=? AND c.id=?''', (other, call['id'])).fetchone()
            self.assertEqual(json.loads(detail[0]), {'path': '原文'})
            self.assertEqual(json.loads(detail[1]), {'text': '其他会话结果'})
            with self.assertRaisesRegex(sqlite3.OperationalError, 'readonly'):
                db.execute('DELETE FROM messages')
        finally:
            db.close()
        record_ids = (message[0], run, f'facts:{run}', call['id'])
        for record_id in record_ids:
            with self.subTest(record_id=record_id):
                with self.assertRaisesRegex(ValueError, 'Unknown session record'):
                    self.store.context_page(self.session, record_id)
                first = self.store.context_page(self.session, record_id, cross_session=True, limit=2)
                tail = self.store.context_page(self.session, record_id, cross_session=True,
                                               offset=first['next_offset'], limit=16000)
                self.assertEqual(first['source']['session_id'], other)
                self.assertEqual(first['source'], tail['source'])
                original = json.loads(first['text'] + tail['text'])
                if record_id == call['id']:
                    self.assertEqual(original['args'], {'path': '原文'})
                    self.assertEqual(original['result'], {'text': '其他会话结果'})
                elif record_id == message[0]:
                    self.assertIn('跨会话原文', original)
                else:
                    self.assertEqual(original['calls'][0]['call_id'], call['id'])

        async def check_host_scope():
            for options, allowed in (({}, True), ({'enable_code_run': False}, False),
                                     ({'hook_denied_tools': ('code_run',)}, False)):
                with self.subTest(options=options):
                    controller = self.controller(**options)
                    try:
                        environment = controller.request_frame().prefix.prepend([])[1]['content']
                        self.assertEqual('history_database' in environment, allowed)
                        tool = controller.tools.get('context_page')
                        self.assertEqual(set(tool.schema['properties']), {'record_id', 'offset', 'limit'})
                        local = await tool.execute({'record_id': self.original}, None)
                        self.assertEqual(local['source']['session_id'], self.session)
                        for record_id in record_ids:
                            if allowed:
                                page = await tool.execute({'record_id': record_id}, None)
                                self.assertEqual(page['source']['session_id'], other)
                            else:
                                with self.assertRaisesRegex(ValueError, 'Unknown session record'):
                                    await tool.execute({'record_id': record_id}, None)
                        for unknown in ('missing', 'facts:missing'):
                            with self.assertRaises(ValueError):
                                await tool.execute({'record_id': unknown}, None)
                    finally:
                        await controller.context_manager.aclose()
        asyncio.run(check_host_scope())

        controller = self.controller()
        controller.model = FakeModel([
            ModelReply(calls=(ToolCall('cross-page', 'context_page', {'record_id': call['id']}),)),
            ModelReply(text='已核对其他会话原文')])
        self.store.enqueue(self.session, '按已知ID核对其他会话原文')
        try:
            asyncio.run(controller.drain())
        finally:
            asyncio.run(controller.context_manager.aclose())
        recorded = self.store.calls(controller.last_run)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]['state'], 'succeeded')
        page = json.loads(recorded[0]['result_json'])
        self.assertEqual(page['source']['session_id'], other)
        self.assertEqual(json.loads(page['text'])['result'], {'text': '其他会话结果'})

    def test_paging_keeps_source_and_rejects_other_session(self):
        self.inject('维护提醒')
        injected = self.store.db.execute('SELECT id FROM messages ORDER BY seq DESC LIMIT 1').fetchone()[0]
        page = self.store.context_page(self.session, injected, limit=2)
        self.assertTrue(page['source']['runtime_injection'])
        self.assertEqual(page['source']['role'], 'user')
        tail = self.store.context_page(self.session, injected, offset=page['next_offset'])
        self.assertEqual(page['source'], tail['source'])
        other = self.store.create_session(str(self.root))
        with self.assertRaises(ValueError):
            self.store.context_page(other, injected)
