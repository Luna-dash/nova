"""Audit references close the loop from bounded facts to original evidence."""
import json
import tempfile
import unittest
from pathlib import Path

from nova.core.types import ModelReply, ToolCall
from nova.store.sqlite import Store


class AuditPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(self.tmp.name)
        self.other = self.store.create_session(self.tmp.name)

    def history(self, count=1, *, unknown=False):
        self.store.enqueue(self.session, 'work')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=tuple(
            ToolCall(f'provider-{i}', 'write', {'text': '参数' * 2000, 'i': i})
            for i in range(count))), {'write': '1'})
        calls = self.store.calls(run)
        for call in calls:
            self.store.dispatch(call['id'])
            self.store.result(call['id'], 'failed' if unknown else 'succeeded',
                              'unknown' if unknown else 'confirmed', {'text': '结果' * 5000})
        self.store.finish(run, 'needs_review' if unknown else 'failed')
        if unknown:
            self.store.resolve_review(self.session, run, 'Manually checked; not proof of success')
        return run, calls

    def read_all(self, record_id, limit=317):
        offset, chunks = 0, []
        while True:
            page = self.store.context_page(self.session, record_id, offset=offset, limit=limit)
            self.assertEqual(page['record_id'], record_id)
            self.assertLessEqual(len(page['text']), limit)
            chunks.append(page['text'])
            if not page['has_more']:
                self.assertEqual(page['next_offset'], page['total_chars'])
                break
            self.assertGreater(page['next_offset'], offset)
            offset = page['next_offset']
        return json.loads(''.join(chunks))

    def test_terminal_and_past_end_pages_for_all_record_types(self):
        run, calls = self.history()
        message_id = self.store.db.execute(
            'SELECT id FROM messages WHERE session_id=? ORDER BY seq LIMIT 1',
            (self.session,)).fetchone()['id']
        for record_id in (message_id, calls[0]['id'], run, f'facts:{run}'):
            with self.subTest(record_id=record_id):
                first = self.store.context_page(self.session, record_id, limit=1)
                total = first['total_chars']
                tail = self.store.context_page(self.session, record_id,
                                               offset=total - 1, limit=1)
                self.assertEqual(len(tail['text']), 1)
                self.assertFalse(tail['has_more'])
                self.assertEqual(tail['next_offset'], total)
                for offset in (total, total + 100):
                    page = self.store.context_page(self.session, record_id,
                                                   offset=offset, limit=1)
                    self.assertEqual(page['text'], '')
                    self.assertFalse(page['has_more'])
                    self.assertEqual(page['next_offset'], total)

    def test_facts_run_index_enumerates_omitted_calls_and_reads_original(self):
        run, calls = self.history(66)
        self.store.enqueue(self.session, 'continue')
        current = self.store.claim(self.session)
        record = next(r for r in self.store.context_records(current) if r['id'] == f'facts:{run}')
        facts = record['message']['content']['execution_facts']
        self.assertEqual(facts['omitted_call_count'], 2)
        self.assertTrue(facts['calls'][0]['result']['truncated'])
        before = self.store.db.total_changes
        index = self.read_all(record['id'])
        self.assertEqual(index, self.read_all(run))
        self.assertEqual(index['kind'], 'run')
        self.assertEqual([c['call_id'] for c in index['calls']], [c['id'] for c in calls])
        omitted = self.read_all(index['calls'][-1]['call_id'])
        self.assertEqual(omitted['kind'], 'call')
        self.assertEqual(omitted['run_id'], run)
        self.assertEqual(omitted['provider_call_id'], 'provider-65')
        self.assertEqual(omitted['args'], json.loads(calls[-1]['args_json']))
        self.assertEqual(omitted['result'], json.loads(self.store.calls(run)[-1]['result_json']))
        self.assertEqual(omitted['effect'], 'confirmed')
        self.assertEqual(self.store.db.total_changes, before)

    def test_unknown_remains_unknown_after_review_and_reopen(self):
        run, calls = self.history(unknown=True)
        self.store.close()
        self.store = Store(self.path)
        index = self.read_all(run)
        self.assertEqual(index['review_note'], 'Manually checked; not proof of success')
        call = self.read_all(calls[0]['id'])
        self.assertEqual(call['effect'], 'unknown')
        self.assertEqual(call['state'], 'failed')
        self.assertEqual(index['calls'][0]['effect'], 'unknown')

    def test_session_scope_and_page_validation_for_every_reference(self):
        run, calls = self.history()
        message = self.store.db.execute('SELECT id FROM messages WHERE run_id=?', (run,)).fetchone()[0]
        for ref in (message, run, f'facts:{run}', calls[0]['id']):
            with self.subTest(ref=ref):
                self.assertTrue(self.store.context_page(self.session, ref)['text'])
                with self.assertRaisesRegex(ValueError, 'Unknown session record'):
                    self.store.context_page(self.other, ref)
                for offset, limit in ((-1, 1), (True, 1), (0, False), (0, 0), (0, 16001)):
                    with self.assertRaisesRegex(ValueError, 'Invalid page bounds'):
                        self.store.context_page(self.session, ref, offset=offset, limit=limit)
                end = self.store.context_page(self.session, ref, offset=10**9)
                self.assertEqual(end['text'], '')
                self.assertFalse(end['has_more'])
        alias = self.store.context_page(self.session, 'provider-0')
        canonical = self.store.context_page(self.session, calls[0]['id'])
        self.assertEqual(alias, canonical)
        with self.assertRaisesRegex(ValueError, 'Unknown session record'):
            self.store.context_page(self.other, 'provider-0')
        for ref in ('missing', f'facts:{calls[0]["id"]}'):
            with self.assertRaisesRegex(ValueError, 'Unknown session record'):
                self.store.context_page(self.session, ref)

    def test_runtime_reads_facts_index_then_original_without_reexecution(self):
        import asyncio
        from types import SimpleNamespace
        from nova.model.fake import FakeModel
        from nova.runtime import make_controller

        run, original = self.history()
        args = SimpleNamespace(home=Path(self.tmp.name) / 'home', deny_path=[],
                               max_tokens=1000, no_context_notes=True,
                               max_steps=8, run_timeout=30, question_timeout=30,
                               memory_review_enabled=False)

        async def choose_index(request):
            facts = next(m['content']['execution_facts'] for m in request.messages
                         if isinstance(m.get('content'), dict) and 'execution_facts' in m['content'])
            self.assertEqual(facts['run_id'], run)
            self.assertIn('context_page', facts['guidance'])
            return ModelReply(calls=(ToolCall('index', 'context_page',
                                            {'record_id': facts['run_id']}),))

        async def choose_call(request):
            rows = self.store.calls(controller.last_run)
            result = json.loads(rows[-1]['result_json'])
            index = json.loads(result['text'])
            self.assertEqual(index['calls'][0]['call_id'], original[0]['id'])
            return ModelReply(calls=(ToolCall('original', 'context_page',
                {'record_id': index['calls'][0]['call_id'], 'limit': 16000}),))

        pieces = []
        async def consume_page(request):
            page = json.loads(self.store.calls(controller.last_run)[-1]['result_json'])
            pieces.append(page['text'])
            if page['has_more']:
                model.replies.appendleft(consume_page)
                return ModelReply(calls=(ToolCall('next', 'context_page', {
                    'record_id': original[0]['id'], 'offset': page['next_offset'], 'limit': 16000}),))
            return ModelReply(text='Evidence retrieved')

        model = FakeModel([choose_index, choose_call, consume_page])
        controller = make_controller(self.store, self.session, model, args)
        controller.send('continue; inspect evidence only')
        asyncio.run(controller.drain())
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
        calls = self.store.calls(controller.last_run)
        self.assertGreaterEqual(len(calls), 3)
        self.assertTrue(all(c['tool_name'] == 'context_page' for c in calls))
        self.assertTrue(all(c['effect'] == 'none' for c in calls))
        page = json.loads(calls[-1]['result_json'])
        audit = json.loads(''.join(pieces))
        self.assertFalse(page['has_more'])
        self.assertEqual(audit['args'], json.loads(original[0]['args_json']))
        self.assertEqual(audit['result'], json.loads(self.store.calls(run)[0]['result_json']))
        self.assertEqual(len(model.requests), len(calls) + 1)

    def test_empty_run_and_pending_call_are_not_invented_results(self):
        self.store.enqueue(self.session, 'new')
        run = self.store.claim(self.session)
        self.assertEqual(self.read_all(run)['calls'], [])
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('p', 'read', {}),)), {'read': '1'})
        call = self.read_all(self.store.calls(run)[0]['id'])
        self.assertEqual(call['state'], 'planned')
        self.assertEqual(call['effect'], 'none')
        self.assertIsNone(call['result'])
