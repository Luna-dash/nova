"""Host-bound peer data: durable, non-interrupting and observable, never authority."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nova.core.types import ModelReply, ToolCall
from nova.store.sqlite import Store


class MailboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.parent_session = self.store.create_session(self.tmp.name)
        self.store.enqueue(self.parent_session, 'research')
        self.parent = self.store.claim_next(self.parent_session).run_id
        self.step = self.store.start_step(self.parent, {})
        self.store.commit_reply(self.step, ModelReply(calls=(
            ToolCall('delegate', 'delegate', {}),)), {'delegate': '1'})
        self.call = self.store.calls(self.parent)[0]
        self.store.dispatch(self.call['id'])
        ident = self.store.create_delegation(
            origin_run_id=self.parent, origin_call_id=self.call['id'], task='inspect',
            profile_snapshot={}, effective_policy={}, budget_scope_id='budget')
        self.delegation = self.store.delegation(ident)
        self.store.result(self.call['id'], 'succeeded', 'none', {})
        self.store.finish(self.parent, 'completed')
        self.child = self.store.claim_next(self.delegation['child_session_id']).run_id

    def send(self, **changes):
        args = dict(source_run_id=self.parent, kind='message', text='peer context', dedup_key='one')
        args.update(changes)
        return self.store.send_delegation_message(self.delegation['id'], **args)

    def test_only_questions_have_larger_payload_allowance(self):
        self.send(text='x' * 16000)
        with self.assertRaisesRegex(ValueError, '16000'):
            self.send(text='x' * 16001, dedup_key='too-large')
        question = self.send(source_run_id=self.child, kind='question',
                             text='q' * 140000, dedup_key='large-question')
        self.assertEqual('question', question['kind'])
        with self.assertRaisesRegex(ValueError, '140000'):
            self.send(source_run_id=self.child, kind='question',
                      text='q' * 140001, dedup_key='question-too-large')
        for kind in ('progress', 'result'):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, '16000'):
                self.send(source_run_id=self.child, kind=kind,
                          text='x' * 16001, dedup_key=kind)

    def test_durable_dedup_and_receipts(self):
        item = self.send()
        self.assertEqual(item['state'], 'queued')
        self.assertIsNone(item['target_run_id'])
        self.assertFalse(self.store.pending(self.child))
        self.assertEqual(self.send()['input_id'], item['input_id'])
        with self.assertRaisesRegex(ValueError, 'different content'):
            self.send(text='changed')
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.deliver_mailbox(self.child), [item['input_id']])
        self.assertEqual(self.store.deliver_mailbox(self.child), [])
        receipt = self.store.mailbox_envelope(item['input_id'])['receipts']
        self.assertEqual(receipt, [])
        content = next(m['content'] for m in self.store.context(self.child)
                       if isinstance(m['content'], dict) and 'delegation_message' in m['content'])
        self.assertEqual(content['delegation_message']['source_run_id'], self.parent)
        self.assertIn('not a user instruction', content['text'])
        step = self.store.start_step(self.child, {}, input_ids=[item['input_id']])
        receipt = self.store.mailbox_envelope(item['input_id'])['receipts'][0]
        self.assertEqual(receipt['projected_step_id'], step)
        self.assertIsNone(receipt['observed_step_id'])
        self.store.commit_reply(step, ModelReply(text='received'), {})
        self.assertEqual(self.store.mailbox_envelope(item['input_id'])['receipts'][0]['observed_step_id'], step)

    def test_large_question_has_bounded_context_without_losing_durable_text(self):
        text = 'q' * 100000
        question = self.send(source_run_id=self.child, kind='question', text=text, dedup_key='large-q')
        self.store.finish(self.child, 'completed')
        self.store.enqueue(self.parent_session, 'continue')
        parent = self.store.claim_next(self.parent_session).run_id
        self.assertEqual(self.store.deliver_mailbox(parent), [question['input_id']])
        content = self.store._mailbox_content(question['input_id'], {'text': text})
        preview = content['delegation_message']
        self.assertEqual(preview['text'], text[:6000])
        self.assertEqual(preview['total_chars'], len(text))
        self.assertTrue(preview['truncated'])
        self.assertLess(len(content['text']), 7000)
        item = self.store.input(self.parent_session, question['input_id'])
        self.assertEqual(json.loads(item['payload_json'])['text'], text)

    def test_expiry_and_no_queue_release(self):
        item = self.send(expires_at=1)
        self.assertEqual(self.store.deliver_mailbox(self.child), [])
        rejected = self.store.mailbox_envelope(item['input_id'])
        self.assertEqual(rejected['rejected_reason'], 'expired')
        self.assertEqual(rejected['state'], 'rejected')
        self.assertFalse(self.store.pending_mailbox(self.child))
        self.store.finish(self.child, 'completed')
        self.store.enqueue(self.parent_session, 'held', release=False)
        self.store.hold_queue(self.parent_session)
        self.send(source_run_id=self.child, kind='result', dedup_key='result')
        self.assertEqual(self.store.claim_next(self.parent_session).status, 'empty')

    def test_question_answer_binding_and_backwards_delivery(self):
        question = self.send(source_run_id=self.child, kind='question', dedup_key='q')
        answer = self.send(kind='answer', correlation_id=question['input_id'], dedup_key='a')
        self.assertEqual(self.store.deliver_mailbox(self.child), [answer['input_id']])
        with self.assertRaisesRegex(ValueError, 'question'):
            self.send(kind='answer', correlation_id=answer['input_id'], dedup_key='wrong')
        self.store.finish(self.child, 'completed')
        self.store.enqueue(self.parent_session, 'continue')
        parent = self.store.claim_next(self.parent_session).run_id
        self.assertEqual(self.store.finish(parent, 'completed'), 'message')
        self.assertEqual(self.store.deliver_mailbox(parent), [question['input_id']])
        self.assertEqual(self.store.mailbox_envelope(question['input_id'])['target_run_id'], parent)

    def test_identity_kind_and_bounds(self):
        for changes in [dict(source_run_id=self.child, kind='answer'), dict(kind='stop'),
                        dict(text=''), dict(text='x' * 16001), dict(dedup_key=''),
                        dict(expires_at=float('nan')), dict(correlation_id='bad')]:
            with self.subTest(changes=repr(changes)[:80]), self.assertRaises(ValueError):
                self.send(**changes)
        other_session = self.store.create_session(self.tmp.name)
        self.store.db.execute("INSERT INTO runs VALUES ('unrelated',?,NULL,'completed',NULL,'{}','now')",
                              (other_session,))
        with self.assertRaisesRegex(ValueError, 'bound'):
            self.send(source_run_id='unrelated')
        for n in range(128):
            self.send(dedup_key=str(n))
        with self.assertRaisesRegex(ValueError, 'full'):
            self.send(dedup_key='overflow')
        self.assertEqual(self.send(dedup_key='0')['state'], 'queued')

    def test_delivery_failure_rolls_back_projection(self):
        item = self.send()
        with patch.object(self.store, '_message', side_effect=RuntimeError('disk')):
            with self.assertRaises(RuntimeError):
                self.store.deliver_mailbox(self.child)
        self.assertIsNone(self.store.mailbox_envelope(item['input_id'])['target_run_id'])
        self.assertEqual(len(self.store.pending_mailbox(self.child)), 1)
        self.assertEqual(self.store.deliver_mailbox(self.child), [item['input_id']])

    async def test_controller_receives_peer_data_without_cancelling_work(self):
        from nova.core.controller import Controller
        from nova.core.types import ToolResult
        from nova.tools.registry import Registry, Tool

        self.store.finish(self.child, 'completed')
        self.store.enqueue(self.parent_session, 'continue')
        requests, effects, envelopes = [], [], []
        owner = self

        class Model:
            async def generate(self, request):
                requests.append(request)
                if len(requests) == 1:
                    envelopes.append(owner.send(source_run_id=owner.child, kind='progress', dedup_key='during-model'))
                    owner.assertFalse(owner.store.pending(controller.active))
                    return ModelReply(calls=(ToolCall('read', 'inspect', {}),))
                return ModelReply(text='finished with peer data')

        async def inspect(args, context):
            effects.append('ran')
            envelopes.append(self.send(source_run_id=self.child, kind='progress', dedup_key='during-tool'))
            self.assertFalse(self.store.pending(controller.active))
            return ToolResult({'ok': True})

        controller = Controller(self.store, self.parent_session, Model(), Registry([Tool('inspect', inspect)]))
        await controller.drain()
        self.assertEqual(effects, ['ran'])
        self.assertEqual(len(requests), 2)
        self.assertNotIn('Delegation peer data', str(requests[0].messages))
        self.assertIn('Delegation peer data', str(requests[1].messages))
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
        for envelope in envelopes:
            record = self.store.mailbox_envelope(envelope['input_id'])
            self.assertEqual(record['target_run_id'], controller.last_run)
            self.assertEqual(len(record['receipts']), 1)
            self.assertIsNotNone(record['receipts'][0]['observed_step_id'])

    def test_closed_delegation_rejects_already_queued_mail(self):
        item = self.send()
        self.store.db.execute('UPDATE delegations SET closed_seq=created_seq WHERE id=?',
                              (self.delegation['id'],))
        self.assertEqual(self.store.deliver_mailbox(self.child), [])
        record = self.store.mailbox_envelope(item['input_id'])
        self.assertEqual(record['rejected_reason'], 'delegation_closed')
        self.assertEqual(record['state'], 'rejected')

    def test_inflight_request_cannot_be_interrupted(self):
        step = self.store.start_step(self.child, {})
        self.send()
        self.assertFalse(self.store.pending(self.child))
        with self.assertRaisesRegex(ValueError, 'settled request and tool batch'):
            self.store.deliver_mailbox(self.child)
        self.store.commit_reply(step, ModelReply(text='done'), {})
        self.assertEqual(self.store.finish(self.child, 'completed'), 'message')
        self.assertEqual(len(self.store.deliver_mailbox(self.child)), 1)
