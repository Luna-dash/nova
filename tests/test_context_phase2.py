"""Phase 2 tests: fact-aware allowlisted note_input, 6-section template, and InProcessNoteBuilder."""
from dataclasses import asdict
import json
from model_fixture import resolved
import unittest
from unittest.mock import AsyncMock, patch

from nova.context.note_builder import InProcessNoteBuilder, note_prompt
from nova.context.note_input import project_note_job
from nova.core.types import ModelReply


class Phase2NoteTests(unittest.IsolatedAsyncioTestCase):
    def test_project_note_job_captures_allowlisted_tool_facts_and_ask_user_answers_without_bodies(self):
        job = {
            'id': 'j1', 'version': 1, 'old_note': '', 'note_budget': 1500, 'note_limit': 2500,
            'records': [
                {'id': 'u1', 'seq': 1, 'message': {'role': 'user', 'content': {
                    'text': '分析财务报表并修改配置',
                    'attachments': [{'artifact_id': 'att_1111', 'name': 'report.pdf', 'kind': 'document',
                                     'format': 'pdf', 'summary': '2025 Q4 财报', 'data': 'RAW_PDF_SECRET'}],
                }}},
                {'id': 'a1', 'seq': 2, 'message': {'role': 'assistant', 'content': {
                    'text': '',
                    'calls': [
                        {'id': 'c1', 'name': 'file_patch', 'args': {
                            'path': 'src/config.py', 'old_content': 'OLD_SECRET_BODY', 'new_content': 'NEW_SECRET_BODY'}},
                        {'id': 'c2', 'name': 'code_run', 'args': {
                            'summary': '运行单测验证', 'script': 'SCRIPT_SECRET_CMD'}},
                        {'id': 'c3', 'name': 'ask_user', 'args': {
                            'question': '是否保留旧兼容接口？'}},
                    ],
                }}},
                {'id': 't1', 'seq': 3, 'message': {'role': 'tool', 'content': {
                    'call_id': 'c1', 'state': 'succeeded', 'effect': 'confirmed',
                    'result': {'path': 'src/config.py', 'changed': True, 'diff': 'DIFF_SECRET'},
                }}},
                {'id': 't2', 'seq': 4, 'message': {'role': 'tool', 'content': {
                    'call_id': 'c2', 'state': 'failed', 'effect': 'unknown',
                    'result': {'exit_code': 1, 'error': 'AssertionError in test_x',
                               'stdout': 'BEGIN_LOG\n' + ('MIDDLE_NOISE_' * 500) + '\n24 passed, 1 failed',
                               'output_archive': {'output_id': 'out_999'}},
                }}},
                {'id': 't3', 'seq': 5, 'message': {'role': 'tool', 'content': {
                    'call_id': 'c3', 'state': 'succeeded', 'effect': 'none',
                    'result': {'question_id': 'c3', 'answer': '保留，至少兼容一个大版本'},
                }}},
            ],
        }
        projected = project_note_job(job)
        # Strictly idempotent and preserves role in ('user', 'assistant').
        self.assertEqual(project_note_job(projected), projected)
        self.assertTrue(all(r['message']['role'] in ('user', 'assistant') for r in projected['records']))

        # User record keeps allowlisted attachment metadata without raw data.
        u_rec = projected['records'][0]['message']['content']
        self.assertEqual(u_rec['attachments_meta'][0]['artifact_id'], 'att_1111')
        self.assertEqual(u_rec['attachments_meta'][0]['name'], 'report.pdf')

        # Assistant record keeps paired call facts even when assistant text is empty!
        calls = projected['records'][1]['message']['content']['calls']
        self.assertEqual([c['id'] for c in calls], ['c1', 'c2', 'c3'])
        self.assertEqual(calls[0]['args'], {'path': 'src/config.py'})
        self.assertEqual(calls[0]['state'], 'succeeded')
        self.assertEqual(calls[0]['effect'], 'confirmed')
        self.assertTrue(calls[0]['meta']['changed'])

        self.assertEqual(calls[1]['args']['summary'], '运行单测验证')
        self.assertEqual(calls[1]['args']['script_preview'], 'SCRIPT_SECRET_CMD')
        self.assertEqual(calls[1]['state'], 'failed')
        self.assertEqual(calls[1]['effect'], 'unknown')
        self.assertEqual(calls[1]['meta']['exit_code'], 1)
        self.assertEqual(calls[1]['meta']['output_id'], 'out_999')
        self.assertIn('AssertionError', calls[1]['meta']['error'])
        # Bounded stdout preview preserves head and pytest-style tail without admitting huge dumps.
        self.assertIn('BEGIN_LOG', calls[1]['meta']['stdout_preview'])
        self.assertIn('24 passed, 1 failed', calls[1]['meta']['stdout_preview'])
        self.assertLessEqual(len(calls[1]['meta']['stdout_preview']), 520)

        self.assertEqual(calls[2]['args'], {'question': '是否保留旧兼容接口？'})
        self.assertEqual(calls[2]['meta']['answer'], '保留，至少兼容一个大版本')

        # Raw file bodies, diffs, and attachment bytes never leak into note input.
        dumped = json.dumps(projected, ensure_ascii=False)
        for forbidden in ('RAW_PDF_SECRET', 'OLD_SECRET_BODY', 'NEW_SECRET_BODY', 'DIFF_SECRET'):
            self.assertNotIn(forbidden, dumped)

    def test_project_note_job_resolves_ask_user_candidates_and_authority_idempotently(self):
        job = {
            'id': 'j_ask', 'version': 1, 'old_note': '', 'note_budget': 1000, 'note_limit': 1600,
            'records': [
                {'id': 'a1', 'seq': 1, 'message': {'role': 'assistant', 'content': {
                    'text': '',
                    'calls': [
                        {'id': 'q1', 'name': 'ask_user', 'args': {
                            'question': '选择缓存淘汰策略',
                            'candidates': ['LRU 固定容量', 'TTL 滑动过期'],
                        }},
                        {'id': 'q2', 'name': 'ask_user', 'args': {
                            'question': '父代理补充上下文',
                        }},
                    ],
                }}},
                {'id': 't1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                    'call_id': 'q1', 'state': 'succeeded', 'effect': 'none',
                    'result': {'question_id': 'q1', 'answer': '2', 'selected_option_id': '2'},
                }}},
                {'id': 't2', 'seq': 3, 'message': {'role': 'tool', 'content': {
                    'call_id': 'q2', 'state': 'succeeded', 'effect': 'none',
                    'result': {
                        'question_id': 'q2',
                        'answer': '优先读只读副本',
                        'origin': 'delegator',
                        'authority': 'peer_data_not_user_permission',
                    },
                }}},
            ],
        }
        projected = project_note_job(job)
        self.assertEqual(project_note_job(projected), projected)
        calls = projected['records'][0]['message']['content']['calls']
        self.assertEqual(calls[0]['args']['candidates'], ['LRU 固定容量', 'TTL 滑动过期'])
        self.assertEqual(calls[0]['meta']['selected_option_id'], '2')
        self.assertEqual(calls[0]['meta']['selected_option'], 'TTL 滑动过期')
        self.assertEqual(calls[1]['meta']['origin'], 'delegator')
        self.assertEqual(calls[1]['meta']['authority'], 'peer_data_not_user_permission')

    def test_default_note_prompt_specifies_structured_headings_supersession_and_abstention(self):
        prompt = note_prompt()
        for heading in (
            '## 目标与约束',
            '## 已完成与已验证',
            '## 关键文件与坐标',
            '## 失败尝试与根因',
            '## 未决事项与下一步',
        ):
            self.assertIn(heading, prompt)
        for rule in (
            'omit empty sections and unsettled slots completely',
            'replace the superseded item directly with the latest active state instead of keeping both',
            'Only authentic user turns and non-delegator ask_user answers carry directive authority',
            'Do not force-fill sections or invent defaults',
        ):
            self.assertIn(rule, prompt)

    async def test_in_process_note_builder_runs_without_subprocess_and_closes_adapter(self):
        profile = {'resolved': {**asdict(resolved()), 'max_tokens': 4096, 'output_reserve': 4096},
                   'window': 128000, 'safety': 2048}
        builder = InProcessNoteBuilder(profile, timeout=30)
        model = AsyncMock()
        model.generate.return_value = ModelReply(
            text='## 目标与约束\n- 保留旧接口\n## 下一步与回查索引\n- 检查 out_999',
            usage={'prompt_tokens': 500, 'completion_tokens': 80},
        )
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            result = await builder.build({
                'id': 'inproc-1', 'version': 0, 'old_note': '',
                'note_budget': 1500, 'note_limit': 2500,
                'records': [{'id': 'm1', 'seq': 1, 'message': {'role': 'user', 'content': {'text': 'hello'}}}],
            })
        self.assertEqual(result['job_id'], 'inproc-1')
        self.assertIn('## 目标与约束', result['note'])
        self.assertEqual(result['usage']['prompt_tokens'], 500)
        # Strict tool-free isolation.
        sent_request = model.generate.call_args.args[0]
        self.assertEqual(sent_request.tools, ())
        model.aclose.assert_awaited_once()

    async def test_note_job_preserves_update_steps_and_active_steps_idempotently(self):
        from pathlib import Path
        import tempfile
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        from nova.store.sqlite import Store
        from nova.tools.steps import STEPS_POLICY, STEPS_REVISION
        from test_context_manager import Builder

        job = {
            'id': 'j_steps', 'version': 1, 'old_note': '', 'note_budget': 1500, 'note_limit': 2500,
            'active_steps': [
                {'title': '阅读设计文档', 'status': 'done'},
                {'title': '实现核心模块', 'status': 'in_progress'},
            ],
            'records': [
                {'id': 'a1', 'seq': 1, 'message': {'role': 'assistant', 'content': {
                    'text': '',
                    'calls': [{'id': 'cs1', 'name': 'update_steps', 'args': {'steps': [
                        {'title': '阅读设计文档', 'status': 'done'},
                        {'title': '实现核心模块', 'status': 'in_progress'},
                    ]}}],
                }}},
                {'id': 't1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                    'call_id': 'cs1', 'state': 'succeeded', 'effect': 'none', 'result': {'ok': True, 'count': 2},
                }}},
            ],
        }
        projected = project_note_job(job)
        self.assertEqual(project_note_job(projected), projected)
        self.assertEqual(projected['active_steps'], ['[done] 阅读设计文档', '[in_progress] 实现核心模块'])
        self.assertEqual(
            projected['records'][0]['message']['content']['calls'][0]['args']['steps'],
            ['[done] 阅读设计文档', '[in_progress] 实现核心模块'],
        )

        # End-to-end: ContextManager attaches persisted run.steps to compaction job.
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'state.db')
            try:
                session = store.create_session(tmp)
                store.enqueue(session, 'execute multi-stage plan')
                run = store.claim_next(session).run_id
                store.set_hook_state(run, STEPS_POLICY, STEPS_REVISION, {'steps': [
                    {'title': '完成调研', 'status': 'done'},
                    {'title': '落盘实施', 'status': 'in_progress'},
                ]})
                step1 = store.start_step(run, {'id': 's1'})
                store.commit_reply(step1, ModelReply(text='x' * 6000), {})
                step2 = store.start_step(run, {'id': 's2'})
                store.commit_reply(step2, ModelReply(text='ready for next step'), {})
                builder = Builder('## 目标与约束\n- follow plan.md')
                budget = ContextBudget(prepare=1200, trigger=1500, target=800, note=200,
                                       window=16000, output=512, safety=256)
                cm = ContextManager(store, session, builder, budget=budget)
                try:
                    await cm.prepare(run)
                    self.assertEqual(len(builder.jobs), 1)
                    self.assertEqual(builder.jobs[0]['active_steps'], [
                        {'title': '完成调研', 'status': 'done'},
                        {'title': '落盘实施', 'status': 'in_progress'},
                    ])
                finally:
                    await cm.aclose()
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
