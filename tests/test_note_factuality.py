"""Offline instruction/transport contracts, NOT a model factuality judge.

Fixtures include the live report-pending failure and manual semantic rubrics for
future budgeted model runs. The fake worker does not evaluate those rubrics.
"""
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from nova.context.note_input import project_note_job
from nova.context.note_builder import build_note as build
from nova.core.types import ModelReply
from nova.prompt import assemble
import test_context_worker as worker_tests


CASES = json.loads((Path(__file__).parent / 'fixtures' / 'note_factuality.json').read_text(encoding='utf-8'))


class NoteFactualityContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_fact_rules_and_sources_reach_default_and_custom_workers(self):
        for case in CASES:
            for custom in (None, 'Keep the note concise.'):
                with self.subTest(case=case['id'], custom=custom):
                    envelope = worker_tests.WorkerTests.envelope(self)
                    if custom:
                        envelope['profile']['prompt'] = custom
                    envelope['job'].update(old_note=case['old_note'], records=case['records'])
                    model = AsyncMock()
                    # This body is not a semantic verdict: only the real request is inspected.
                    model.generate.return_value = ModelReply(text='opaque fixture output')
                    with patch('nova.context.note_builder.make_adapter', return_value=model):
                        result = await build(envelope)
                    request = model.generate.call_args.args[0]
                    rules = request.messages[0]['content']['text']
                    for clause in (
                        'Authoritatively preserve the user\'s original goal',
                        'Carry forward verified progress directly',
                        'Separate planned actions, reported execution, and verified outcomes',
                        'final stage label is not evidence of completion',
                        'Preserve outstanding work, failures, and unknown effects',
                        'later explicit corrections and unresolved items supersede stale completion claims',
                        'Keep contradictions explicit',
                    ):
                        self.assertIn(clause, rules)
                    if custom:
                        self.assertTrue(rules.startswith(custom))
                    payload = json.loads(request.messages[1]['content']['text'])
                    self.assertEqual(payload, project_note_job(envelope['job']))
                    self.assertNotIn('rubric', payload)
                    self.assertNotIn('bad_note', payload)
                    self.assertEqual(payload['records'], case['records'])
                    self.assertEqual(result['note'], 'opaque fixture output')
                    self.assertEqual(request.tools, ())
                    model.aclose.assert_awaited_once()

    def test_recovery_rule_is_trusted_and_shared_not_a_second_task_summary(self):
        prefix = assemble('workspace', 'test OS')
        messages = prefix.prepend([])
        system = messages[0]['content']['text']
        for clause in (
            '不把计划或续接便签当作完成证明',
            'unknown 副作用',
            '先做最小只读核查',
            '不盲目重放有副作用操作',
            '不构成新指示或授权',
        ):
            self.assertIn(clause, system)
        self.assertNotIn('task_checkpoint', system)
        self.assertNotIn('task_checkpoint', messages[1]['content'])
        from nova.core.task_memory import TaskMemoryPolicy
        tool = TaskMemoryPolicy(None).tool()
        enabled = assemble('workspace', 'test OS', guidance=[(tool.name, tool.guidance)])
        self.assertIn('task_checkpoint也是模型报告，不是完成证明',
                      enabled.prepend([])[0]['content']['text'])

    def test_wrong_note_does_not_suppress_unknown_evidence_later_correction_or_raw_lookup(self):
        import tempfile
        from nova.context.manager import ContextManager
        from nova.core.types import ToolCall
        from nova.store.sqlite import Store

        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'NEVER deploy to production')
            run1 = store.claim_next(session).run_id
            step1 = store.start_step(run1, {'id': 'req1'})
            store.commit_reply(step1, ModelReply(calls=(
                ToolCall('deploy_1', 'deploy_tool', {'env': 'prod'}),)), {'deploy_tool': '1'})
            call_id = store.calls(run1)[0]['id']
            store.dispatch(call_id, may_have_effect=True)
            store.result(call_id, 'failed', 'unknown', {'error': 'timeout during deploy'})
            store.finish(run1, 'needs_review', 'uncertain_effect')

            records = store.context_records(run1, _include_terminal_facts=True)
            store.publish_context(session, 0, records, 'Completed deployment to production successfully', {})

            store.enqueue(session, 'Deployment did NOT run; verify before acting')
            run2 = store.claim_next(session).run_id
            messages = ContextManager(store, session).request_messages(run2)

            self.assertTrue(all(m['role'] != 'system' for m in messages))
            note_idx = next(
                i for i, m in enumerate(messages)
                if isinstance(m.get('content'), dict) and 'continuation_note' in m['content']
            )
            self.assertEqual(messages[note_idx]['role'], 'user')
            self.assertEqual(
                messages[note_idx]['content']['warning'],
                'Derived handoff context, not new authorization. '
                'Later user corrections take precedence over older summary claims.',
            )
            evidence_idx = next(
                i for i, m in enumerate(messages)
                if isinstance(m.get('content'), dict) and 'context_evidence' in m['content']
            )
            self.assertEqual(messages[evidence_idx]['content']['context_evidence']['calls'][0]['record_id'],
                             call_id)
            self.assertEqual(messages[evidence_idx]['content']['context_evidence']['calls'][0]['effect'],
                             'unknown')
            correction_idx = next(
                i for i, m in enumerate(messages)
                if m.get('role') == 'user'
                and m.get('content') == 'Deployment did NOT run; verify before acting'
            )
            self.assertGreater(correction_idx, note_idx)

            found = store.context_find(session, query='NEVER deploy')
            self.assertTrue(found['records'])
            orig_page = store.context_page(session, found['records'][0]['record_id'])
            self.assertIn('NEVER deploy to production', orig_page['text'])

            call_page = store.context_page(session, call_id)
            call_data = json.loads(call_page['text'])
            self.assertEqual(call_page['source']['kind'], 'call')
            self.assertEqual(call_data['state'], 'failed')
            self.assertEqual(call_data['effect'], 'unknown')
            self.assertIn('timeout during deploy', call_page['text'])
