"""Continuation keeps answers without reviving failed tool dialogue."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class ContinuationTests(unittest.IsolatedAsyncioTestCase):
    async def test_answer_survives_completed_failed_and_cancelled_controller_turns(self):
        for mode in ('completed', 'failed', 'cancelled'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                with Store(Path(directory) / 'state.db') as store:
                    session = store.create_session(directory)
                    async def cancelled(request):
                        raise asyncio.CancelledError()
                    ending = (ModelReply(text='done') if mode == 'completed' else
                              RuntimeError('provider failure') if mode == 'failed' else cancelled)
                    model = FakeModel([
                        ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'Format?'}),)), ending])
                    controller = Controller(store, session, model, Registry())
                    controller.send('Export data')
                    task = asyncio.create_task(controller.drain())
                    try:
                        async with asyncio.timeout(5):
                            while controller.question is None:
                                await asyncio.sleep(.001)
                        controller.answer(controller.question['id'], 'ANSWER_MARKER_739')
                        try:
                            await task
                        except asyncio.CancelledError:
                            if mode != 'cancelled':
                                raise
                    finally:
                        if not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
                    self.assertEqual(store.run(controller.last_run)['status'], mode)
                    self.assertEqual(json.dumps(model.requests[1].messages).count('ANSWER_MARKER_739'), 1)
                    follow_model = FakeModel([ModelReply(text='acknowledged')])
                    follow = Controller(store, session, follow_model, Registry())
                    follow.send('Continue with that format')
                    await follow.drain()
                    messages = follow_model.requests[0].messages
                    if mode == 'completed':
                        self.assertEqual(json.dumps(messages).count('ANSWER_MARKER_739'), 1)
                    else:
                        self.assertEqual([m['content'] for m in messages if m['role'] == 'user' and isinstance(m['content'], str)],
                                         ['Export data', 'ANSWER_MARKER_739', 'Continue with that format'])
                        self.assertFalse(any(m['role'] == 'tool' for m in messages))
                        facts = next(m['content']['execution_facts'] for m in messages
                                     if isinstance(m['content'], dict) and 'execution_facts' in m['content'])
                        self.assertEqual(facts['calls'][0]['result']['answer'], 'ANSWER_MARKER_739')


class StoreContinuationTests(unittest.TestCase):
    def test_terminal_answers_reopen_compact_and_keep_original_audit(self):
        for status in ('failed', 'cancelled', 'interrupted', 'needs_review'):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'state.db'
                with Store(path) as store:
                    session = store.create_session(directory)
                    store.enqueue(session, 'original task')
                    old = store.claim(session)
                    for answer in ('FIRST_ANSWER_91', 'SECOND_ANSWER_92'):
                        store.accept(session, old, 'answer', {'question_id': 'fixture', 'text': answer})
                        store.apply_inputs(old, 'answer')
                    store.accept(session, old, 'answer', {'question_id': 'fixture', 'text': 'NOT_APPLIED_93'})
                    store.finish(old, status, 'RAW_ENDPOINT_SECRET_94')
                    terminal = store.context_records(old, _include_terminal_facts=True)
                    self.assertEqual(str(terminal).count('FIRST_ANSWER_91'), 1)
                    self.assertEqual(str(terminal).count('SECOND_ANSWER_92'), 1)
                    self.assertNotIn('NOT_APPLIED_93', str(terminal))
                    self.assertNotIn('RAW_ENDPOINT_SECRET_94', str(terminal))
                    facts = terminal[-1]['message']['content']['execution_facts']
                    self.assertEqual(facts['status'], status)
                    self.assertEqual(facts['reason'], 'execution_failed' if status == 'failed' else status)
                    self.assertEqual(facts['calls'], [])
                    self.assertEqual(facts['effect_counts'], {'unknown': 0, 'confirmed': 0, 'none': 0})
                    self.assertIn('RAW_ENDPOINT_SECRET_94', store.context_page(session, old)['text'])
                    if status == 'needs_review':
                        store.resolve_review(session, old, 'Inspected; no external effects')
                    store.enqueue(session, 'new direction')
                    current = store.claim(session)
                    rows = store.context_records(current)
                    self.assertEqual(str(rows).count('FIRST_ANSWER_91'), 1)
                    cp = store.publish_context(session, 0, rows[:-1], 'Historical answers retained in note', {},
                                               trimmed_seq=rows[-2]['seq'])
                    self.assertEqual(store.context_records(current, after_seq=cp['trimmed_seq']), rows[-1:])
                with Store(path) as reopened:
                    self.assertEqual(reopened.context_records(current, after_seq=cp['trimmed_seq']), rows[-1:])
                    self.assertEqual(str(reopened.context_records(current)).count('SECOND_ANSWER_92'), 1)

    def test_identical_answers_keep_distinct_durable_links(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'original goal')
            old = store.claim(session)
            for _ in range(2):
                store.accept(session, old, 'answer', {'question_id': 'fixture', 'text': 'SAME_ANSWER'})
                store.apply_inputs(old, 'answer')
            store.finish(old, 'failed', 'private failure')
            store.enqueue(session, 'SAME_ANSWER')
            current = store.claim(session)
            rows = store.context_records(current)
            answers = [r for r in rows if r['message']['content'] == 'SAME_ANSWER']
            self.assertEqual(len(answers), 3)
            self.assertEqual(len({r['id'] for r in answers}), 3)
            self.assertEqual(store.context_records(current, after_seq=answers[0]['seq']),
                             [r for r in rows if r['seq'] > answers[0]['seq']])
            store.publish_context(session, 0, rows[:-1], 'Two historical answers, same text', {},
                                  trimmed_seq=rows[-2]['seq'])
            cp = store.context_checkpoint(session)
            self.assertEqual(store.context_records(current, after_seq=cp['trimmed_seq']), rows[-1:])

    def test_only_selected_call_bodies_are_loaded(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'large read batch')
            run = store.claim(session)
            step = store.start_step(run, {})
            store.commit_reply(step, ModelReply(calls=tuple(
                ToolCall(str(i), 'read', {'ordinal': i}) for i in range(70))), {'read': '1'})
            calls = store.calls(run)
            for call in calls:
                store.dispatch(call['id'], may_have_effect=False)
                store.result(call['id'], 'succeeded', 'none', {'text': 'read'})
            store.finish(run, 'failed', 'private error')
            # Invalid omitted payloads prove omitted bodies are not parsed; forbidding
            # calls() also catches accidental loading of every original JSON field.
            for call in calls[64:]:
                store.db.execute('UPDATE calls SET args_json=?,result_json=? WHERE id=?',
                                 ('not json', 'not json', call['id']))
            with patch.object(store, 'calls', side_effect=AssertionError('full call loading')):
                facts = store._execution_facts(store.run(run))[0]['content']['execution_facts']
            self.assertEqual([c['id'] for c in facts['calls']], [c['id'] for c in calls[:64]])
            self.assertEqual(facts['effect_counts']['none'], 70)
            self.assertEqual(facts['omitted_effect_counts']['none'], 6)
            self.assertEqual(facts['omitted_call_count'], 6)

    def test_message_page_matches_original_unicode_text(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'fixture')
            run = store.claim(session)
            record = store.context_records(run)[0]['id']
            # Preserve valid JSON verbatim, including legacy spacing, Unicode,
            # escaped controls and large messages; raw NUL is not valid JSON.
            for text in ('"中文🙂\\n\\\"quoted\\\""', '{ "legacy": "格式" }', '"a\\u0000b"',
                         json.dumps('甲😀e\u0301' * 10000, ensure_ascii=False)):
                store.db.execute('UPDATE messages SET content_json=? WHERE id=?', (text, record))
                for offset in (0, 1, 3, len(text), len(text) + 5):
                    for limit in (1, 7, 16000):
                        page = store.context_page(session, record, offset=offset, limit=limit)
                        end = min(len(text), offset + limit)
                        source = page.pop('source')
                        self.assertEqual(source['role'], 'user')
                        self.assertEqual(source['run_id'], run)
                        self.assertEqual(page, {'record_id': record, 'text': text[offset:end],
                                               'total_chars': len(text), 'next_offset': end,
                                               'has_more': end < len(text)})
