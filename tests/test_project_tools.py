"""Project plugin: real ledger tools and non-accepting prose."""
import asyncio, tempfile, unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.project.tools import ProjectTools
from nova.store.sqlite import Store
from nova.tools.outcome import outcome_tool
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools

class ProjectPluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.TemporaryDirectory(); self.root = Path(self.d.name)
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(str(self.root))
        self.project = self.store.create_project(str(self.root), 'ship a report', ['report.md exists'], source='user', reason='start')
        self.item = self.store.add_work_item(self.project['id'], 1, 'write report', ['content accurate'], source='user', reason='plan')
        self.store.bind_project(self.session, self.project['id'])
        self.script = []
        self.plugin = ProjectTools(self.store)
        self.controller = Controller(self.store, self.session, SimpleNamespace(generate=self.model), Registry([*workspace_tools(), outcome_tool()]), timeout=10, approval_mode='ask', plugins=(self.plugin,))
        self.controller.send('go'); self.task = asyncio.create_task(self.controller.drain())
    async def asyncTearDown(self):
        if self.task and not self.task.done(): self.task.cancel(); await asyncio.gather(self.task, return_exceptions=True)
        self.store.close(); self.d.cleanup()
    async def model(self, request):
        if not self.script: return ModelReply('done')
        call = self.script.pop(0)
        if callable(call):
            call = call()
        return ModelReply(calls=(ToolCall(f'c{len(self.script)}', call[0], call[1]),))
    async def test_project_revise_persists_scope_and_invalidates_old_attempt(self):
        self.script.extend([
            ('project_claim', {'item': self.item['id'], 'version': 1,
                               'project_version': 1, 'owner': 'main', 'reason': 'begin'}),
            ('project_revise', {'project_version': 1, 'criteria': ['new user requirement'],
                                'reason': 'user explicitly replaced the old requirement'}),
            ('project_revise', {'project_version': 1, 'criteria': ['stale rewrite'],
                                'reason': 'stale request must fail'})])
        async with asyncio.timeout(5):
            while self.controller.approval is None:
                await asyncio.sleep(.005)
        preview = self.controller.approval['snapshot']['preview']
        self.assertEqual(preview['current_version'], 1)
        self.assertEqual(preview['proposed_criteria'], ['new user requirement'])
        self.assertEqual(self.store.project(self.project['id'])['version'], 1)
        self.controller.decide_approval(self.controller.approval['id'], True)
        await asyncio.wait_for(self.task, 15)
        self.assertEqual(self.store.project(self.project['id'])['version'], 2)
        self.assertEqual(self.store.project(self.project['id'])['criteria'], ['new user requirement'])
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'planned')
        self.assertEqual(self.store.work_attempts(self.item['id'])[0]['state'], 'superseded')
        import json
        calls = [c for c in self.store.calls(self.controller.last_run)
                 if c['tool_name'] == 'project_revise']
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(calls[-1]['result_json'])['reason'], 'approval_preview_failed')
        self.assertIn('Stale project version', json.loads(calls[-1]['result_json'])['detail'])

    async def test_rejected_project_revision_has_no_effect(self):
        import json
        self.script.append(('project_revise', {
            'project_version': 1, 'criteria': ['unapproved requirement'],
            'reason': 'must be explicitly approved'}))
        async with asyncio.timeout(5):
            while self.controller.approval is None:
                await asyncio.sleep(.005)
        approval_id = self.controller.approval['id']
        self.assertEqual(self.controller.approval['snapshot']['preview']['proposed_criteria'],
                         ['unapproved requirement'])
        self.controller.decide_approval(approval_id, False)
        await asyncio.wait_for(self.task, 15)
        self.assertEqual(self.store.project(self.project['id'])['version'], 1)
        self.assertEqual(self.store.project(self.project['id'])['criteria'], ['report.md exists'])
        calls = [c for c in self.store.calls(self.controller.last_run)
                 if c['tool_name'] == 'project_revise']
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(calls[0]['result_json'])['reason'], 'approval_denied')

    def current_attempt_id(self):
        return self.store.current_work_attempts(self.item['id'])[0]['id']

    async def test_resumed_session_can_register_current_attempt_evidence(self):
        self.script.append(('project_claim', {'item': self.item['id'], 'version': 1,
                            'project_version': 1, 'owner': 'main', 'reason': 'begin'}))
        await asyncio.wait_for(self.task, 15)
        original_run = self.controller.last_run
        (self.root / 'report.md').write_text('verified result', encoding='utf-8')
        self.script.append(('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                            'path': 'report.md', 'reason': 'continued current assignment'}))
        self.controller.send('continue')
        await asyncio.wait_for(self.controller.drain(), 15)
        resumed_run = self.controller.last_run
        self.assertNotEqual(original_run, resumed_run)
        attempt = self.store.work_attempts(self.item['id'])[0]
        artifact = self.store.work_artifacts(attempt['id'])[0]
        self.assertEqual(attempt['run_id'], original_run)
        self.assertEqual(artifact['run_id'], resumed_run)
        from nova.core.types import ToolContext
        other_session = self.store.create_session(str(self.root))
        other = Controller(self.store, other_session, SimpleNamespace(generate=self.model), Registry([]))
        other.send('other')
        await asyncio.wait_for(other.drain(), 15)
        other_run = other.last_run
        for workspace, run in [(self.root, other_run), (self.root / 'outside', resumed_run)]:
            with self.assertRaisesRegex(ValueError, 'Evidence context differs'):
                self.store.register_work_artifact(attempt['id'], attempt['item_version'],
                    attempt['project_version'], 'report.md', source='main', reason='wrong context',
                    context=ToolContext(workspace, asyncio.Event(), run_id=run))

    async def test_new_bound_session_can_review_terminal_owner_evidence(self):
        from nova.project.entry import continuation_prompt
        self.script.append(('project_claim', {'item': self.item['id'], 'version': 1,
                            'project_version': 1, 'owner': 'main', 'reason': 'begin'}))
        await asyncio.wait_for(self.task, 15)
        attempt = self.store.current_work_attempts(self.item['id'])[0]
        from nova.project.tools import project_summary
        self.assertTrue(project_summary(self.store, self.session)['active_attempts'][0]['execution_settled'])
        self.assertTrue(self.store.work_attempt_execution_settled(attempt),
                        (attempt, self.store.run(self.controller.last_run)))
        second = self.store.create_session(str(self.root))
        self.store.bind_project(second, self.project['id'])
        # Reading the continuation must not settle, replace, or replay the attempt.
        self.assertIn(self.project['id'], continuation_prompt(self.store, second))
        self.assertEqual(self.store.work_attempt(attempt['id'])['state'], 'active')
        (self.root / 'report.md').write_text('independently verified', encoding='utf8')
        self.script.append(('project_artifact', {'item': self.item['id'], 'attempt': attempt['id'],
                            'path': 'report.md', 'reason': 'review terminal owner results'}))
        plugin = ProjectTools(self.store)
        controller = Controller(self.store, second, SimpleNamespace(generate=self.model),
                                Registry([*workspace_tools(), outcome_tool()]), timeout=10,
                                plugins=(plugin,))
        controller.send('continue project')
        await asyncio.wait_for(controller.drain(), 15)
        call = next(c for c in self.store.calls(controller.last_run)
                    if c['tool_name'] == 'project_artifact')
        self.assertEqual(call['state'], 'succeeded', call['result_json'])
        artifact = self.store.work_artifacts(attempt['id'])[0]
        self.assertEqual(artifact['run_id'], controller.last_run)
        from nova.core.types import ToolContext
        ctx = ToolContext(self.root, asyncio.Event(), run_id=controller.last_run)
        other = self.store.create_project(self.root, 'other', ['other'], source='user', reason='test')
        self.store.bind_project(second, other['id'])
        with self.assertRaisesRegex(ValueError, 'Evidence context'):
            self.store.register_work_artifact(attempt['id'], 2, 1, 'report.md',
                source='main', reason='wrong project', context=ctx)
        self.store.bind_project(second, self.project['id'])
        wrong = self.root / 'wrong'; wrong.mkdir()
        with self.assertRaisesRegex(ValueError, 'Evidence context'):
            self.store.register_work_artifact(attempt['id'], 2, 1, 'report.md',
                source='main', reason='wrong workspace',
                context=ToolContext(wrong, asyncio.Event(), run_id=controller.last_run))
        with patch.object(self.store, 'work_attempt_execution_settled', return_value=False):
            self.assertFalse(project_summary(self.store, second)['active_attempts'][0]['execution_settled'])
            with self.assertRaisesRegex(ValueError, 'Evidence context'):
                self.store.register_work_artifact(attempt['id'], 2, 1, 'report.md',
                    source='main', reason='live owner', context=ctx)
            with self.assertRaisesRegex(ValueError, 'active attempts'):
                continuation_prompt(self.store, second)
        self.assertEqual(len(self.store.work_artifacts(attempt['id'])), 1)

    async def test_claim_receipt_exposes_current_versions(self):
        self.script.append(('project_claim', {'item': self.item['id'], 'version': 1,
                            'project_version': 1, 'owner': 'main', 'reason': 'begin'}))
        await asyncio.wait_for(self.task, 15)
        import json
        call = next(c for c in self.store.calls(self.controller.last_run)
                    if c['tool_name'] == 'project_claim')
        result = json.loads(call['result_json'])
        current = self.store.work_item(self.item['id'])
        self.assertEqual(result['version'], current['version'])
        self.assertEqual(result['project_version'], current['project_version'])
        self.assertEqual(result['version'], 2)

    async def test_rework_receipt_exposes_current_versions(self):
        self.script.extend([
            ('project_claim', {'item': self.item['id'], 'version': 1, 'project_version': 1,
                               'owner': 'main', 'reason': 'begin'}),
            lambda: ('project_settle', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                        'outcome': 'awaiting_review', 'reason': 'needs another pass'}),
            ('project_rework', {'item': self.item['id'], 'version': 3, 'project_version': 1,
                                'owner': 'main', 'next_step': 'correct evidence', 'reason': 'retry'})])
        await asyncio.wait_for(self.task, 15)
        import json
        call = next(c for c in self.store.calls(self.controller.last_run)
                    if c['tool_name'] == 'project_rework')
        result = json.loads(call['result_json'])
        current = self.store.work_item(self.item['id'])
        self.assertEqual(result['version'], current['version'])
        self.assertEqual(result['project_version'], current['project_version'])
        self.assertEqual(result['version'], 5)
        attempt = self.store.work_attempt(result['attempt'])
        self.assertEqual(attempt['item_id'], self.item['id'])
        self.assertEqual(attempt['state'], 'active')

    async def test_prose_completion_cannot_accept(self):
        self.script.extend([('project_claim', {'item': self.item['id'], 'version': 1, 'project_version': 1, 'owner': 'main', 'reason': 'begin'}),
                            lambda: ('project_settle', {'item': self.item['id'], 'attempt': self.current_attempt_id(), 'outcome': 'awaiting_review', 'reason': 'wrote it'})])
        await asyncio.wait_for(self.task, 15)
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'awaiting_review')
        self.assertEqual(self.store.work_item(self.item['id'])['state'] != 'done', True)

    async def test_rework_registers_evidence_on_new_attempt(self):
        (self.root / 'report.md').write_text('new report', encoding='utf8')
        self.script.extend([
            ('project_claim', {'item': self.item['id'], 'version': 1, 'project_version': 1,
                               'owner': 'main', 'reason': 'begin'}),
            lambda: ('project_settle', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                        'outcome': 'awaiting_review', 'reason': 'first pass'}),
            ('project_rework', {'item': self.item['id'], 'version': 3, 'project_version': 1,
                                'owner': 'main', 'next_step': 'fix report', 'reason': 'scope changed'}),
            lambda: ('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                          'path': 'report.md', 'reason': 'new evidence'}),
            lambda: ('project_settle', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                        'outcome': 'blocked', 'reason': 'external input needed'})])
        await asyncio.wait_for(self.task, 15)
        attempts = self.store.work_attempts(self.item['id'])
        self.assertEqual([a['state'] for a in attempts], ['superseded', 'blocked'])
        self.assertEqual(self.store.work_artifacts(attempts[0]['id']), [])
        self.assertEqual(len(self.store.work_artifacts(attempts[1]['id'])), 1)
        self.assertFalse(self.controller.paused)

    async def test_denied_artifact_can_be_corrected_in_same_run(self):
        import json
        (self.root / 'report.md').write_text('real report', encoding='utf8')
        self.script.extend([
            ('project_claim', {'item': self.item['id'], 'version': 1, 'project_version': 1,
                               'owner': 'main', 'reason': 'begin'}),
            lambda: ('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                          'path': '../outside.md', 'reason': 'wrong path'}),
            lambda: ('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                          'path': 'report.md', 'reason': 'correct path'}),
            lambda: ('project_settle', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                        'outcome': 'blocked', 'reason': 'awaiting external input'})])
        await asyncio.wait_for(self.task, 15)
        calls = [c for c in self.store.calls(self.controller.last_run) if c['tool_name'] == 'project_artifact']
        self.assertEqual(len(calls), 2)
        self.assertEqual((calls[0]['state'], calls[0]['effect']), ('failed', 'none'))
        self.assertTrue(json.loads(calls[0]['result_json'])['recoverable'])
        self.assertEqual(calls[1]['state'], 'succeeded')
        attempts = self.store.work_attempts(self.item['id'])
        self.assertEqual(len(self.store.work_artifacts(attempts[0]['id'])), 1)
        self.assertFalse(self.controller.paused)

    async def test_legacy_stale_attempt_is_not_selected_or_shown(self):
        from nova.project.tools import project_summary
        first = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
            session_id=self.session, source='test', reason='begin')
        self.store.settle_work_attempt(first['id'], 2, 1, outcome='awaiting_review',
            source='test', reason='submit')
        revised = self.store.revise_work_item(self.item['id'], 3, 1, state='ready',
            source='test', reason='new requirements')
        second = self.store.claim_work_item(self.item['id'], revised['version'], 1,
            owner='main', session_id=self.session, source='test', reason='restart')
        # Simulate a persisted database written before pending attempts were invalidated.
        with self.store.transaction():
            self.store.db.execute("UPDATE work_attempts SET state='awaiting_review' WHERE id=?", (first['id'],))
        self.assertEqual(self.plugin._claimed(self.item['id'], second['id'])[1]['id'], second['id'])
        with self.assertRaises(ValueError):
            self.plugin._claimed(self.item['id'], first['id'])
        self.assertEqual([a['id'] for a in project_summary(self.store, self.session)['active_attempts']], [second['id']])
        self.store.settle_work_attempt(second['id'], 5, 1, outcome='blocked', source='test', reason='wait')
        with self.assertRaises(ValueError):
            self.plugin._claimed(self.item['id'], second['id'])

    async def test_cancelled_summary_does_not_run_validation_or_claim_delivery(self):
        from nova.project.tools import project_summary
        self.store.revise_work_item(self.item['id'], 1, 1, state='cancelled',
                                    source='test', reason='no deliverable')
        with patch('nova.project.evidence.ProjectEvidence.validation_current') as validation:
            summary = project_summary(self.store, self.session)
        validation.assert_not_called()
        self.assertNotIn('delivery', summary)
        self.assertEqual(summary['completed'], [])
        self.assertEqual(summary['unfinished'], [])

    async def test_review_prepare_reports_current_evidence_without_accepting(self):
        from nova.core.types import ToolContext
        first = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
            session_id=self.session, source='test', reason='begin')
        (self.root / 'report.md').write_text('review me', encoding='utf8')
        artifact = self.store.register_work_artifact(first['id'], 2, 1, 'report.md',
                                                     source='test', reason='evidence')
        self.store.settle_work_attempt(first['id'], 2, 1, outcome='awaiting_review',
                                      source='test', reason='submit')
        ctx = ToolContext(self.root, asyncio.Event())
        result = await self.plugin.review_prepare({'item': self.item['id']}, ctx)
        self.assertEqual(result['criteria'], ['content accurate'])
        self.assertEqual(result['artifacts'][0]['id'], artifact['id'])
        self.assertTrue(result['artifacts'][0]['current'])
        self.assertTrue(result['validation_current'])
        self.assertTrue(result['dependencies_current'])
        self.assertEqual(result['acceptance_blockers'], [])
        self.assertEqual(result['version'], 3)
        self.assertIn('does not prove the script meaningfully tested', result['instructions'])
        self.assertIn('Inspect the actual validation script', result['instructions'])
        self.assertIn('assess whether it adequately tests the criteria', result['instructions'])
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'awaiting_review')
        (self.root / 'report.md').write_text('changed', encoding='utf8')
        result = await self.plugin.review_prepare({'item': self.item['id']}, ctx)
        self.assertFalse(result['artifacts'][0]['current'])
        self.assertIn('Register current file evidence with project_artifact', result['acceptance_blockers'])
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'awaiting_review')
        with patch('nova.project.evidence.ProjectEvidence.validation_current', return_value=False):
            result = await self.plugin.review_prepare({'item': self.item['id']}, ctx)
        self.assertFalse(result['validation_current'])
        self.assertTrue(any('project_validation' in blocker for blocker in result['acceptance_blockers']))
        self.assertEqual(self.store.work_reviews(self.item['id']), [])
        validation_tool = next(t for t in self.plugin.tools()
                               if t.name == 'project_validation')
        self.assertIn('not that the script meaningfully tests', validation_tool.description)
        prepare_tool = next(t for t in self.plugin.tools()
                            if t.name == 'project_review_prepare')
        self.assertIn('not test adequacy', prepare_tool.description)

    async def test_awaiting_review_can_still_register_evidence(self):
        from nova.core.types import ToolContext
        first = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
            session_id=self.session, source='test', reason='begin')
        self.store.settle_work_attempt(first['id'], 2, 1, outcome='awaiting_review',
            source='test', reason='submit')
        (self.root / 'report.md').write_text('review me', encoding='utf8')
        result = await self.plugin.artifact({'item': self.item['id'], 'attempt': first['id'],
                                             'path': 'report.md', 'reason': 'evidence'},
            ToolContext(self.root, asyncio.Event()))
        self.assertEqual(result['attempt_id'], first['id'])

    async def test_rework_failure_rolls_back_revision(self):
        from unittest.mock import patch
        from nova.core.types import ToolContext, ToolResult
        first = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
            session_id=self.session, source='test', reason='begin')
        self.store.settle_work_attempt(first['id'], 2, 1, outcome='awaiting_review',
            source='test', reason='submit')
        before = self.store.work_item(self.item['id'])
        with patch.object(self.store, 'claim_work_item', side_effect=ValueError('cannot claim')):
            result = await self.plugin.rework({'item': self.item['id'], 'version': 3, 'project_version': 1,
                'owner': 'main', 'next_step': 'retry', 'reason': 'rework'}, ToolContext(self.root, asyncio.Event()))
        self.assertIsInstance(result, ToolResult)
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'none')
        self.assertEqual(self.store.work_item(self.item['id']), before)
        self.assertEqual(self.store.work_attempt(first['id'])['state'], 'awaiting_review')

    async def test_unknown_artifact_exception_still_pauses(self):
        from unittest.mock import patch
        self.script.extend([
            ('project_claim', {'item': self.item['id'], 'version': 1, 'project_version': 1,
                               'owner': 'main', 'reason': 'begin'}),
            lambda: ('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                          'path': 'report.md', 'reason': 'evidence'})])
        with patch.object(self.store, 'register_work_artifact', side_effect=RuntimeError('unknown failure')):
            await asyncio.wait_for(self.task, 15)
        call = self.store.calls(self.controller.last_run)[-1]
        self.assertEqual((call['state'], call['effect']), ('failed', 'unknown'))
        self.assertTrue(self.controller.paused)

    async def test_refresh_completes_through_controller_with_no_stale_items(self):
        self.script.append(('project_refresh', {}))
        await asyncio.wait_for(self.task, 15)
        run = self.controller.last_run
        self.assertEqual(self.store.run(run)['status'], 'completed')
        call = self.store.calls(run)[0]
        self.assertEqual(call['state'], 'succeeded')
        import json
        self.assertEqual(json.loads(call['result_json'])['items'], self.store.work_items(self.project['id']))
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'planned')
        self.assertEqual(self.store.work_item(self.item['id'])['version'], 1)

    async def test_refresh_invalidates_stale_acceptance_through_controller(self):
        attempt = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
            session_id=self.session, source='test', reason='begin')
        (self.root / 'report.md').write_text('accepted content', encoding='utf8')
        artifact = self.store.register_work_artifact(attempt['id'], 2, 1, 'report.md',
                                                    source='test', reason='evidence')
        self.store.settle_work_attempt(attempt['id'], 2, 1, outcome='awaiting_review',
                                      source='test', reason='submit')
        self.store.review_work_attempt(attempt['id'], 3, 1, decision='accept', reviewer='main',
            criteria=[{'criterion': 'content accurate', 'passed': True,
                       'evidence': [artifact['id']], 'reason': 'checked'}], reason='accept')
        (self.root / 'report.md').write_text('changed content', encoding='utf8')
        self.script.append(('project_refresh', {}))
        await asyncio.wait_for(self.task, 15)
        run = self.controller.last_run
        self.assertEqual(self.store.run(run)['status'], 'completed')
        call = self.store.calls(run)[0]
        self.assertEqual(call['state'], 'succeeded')
        import json
        self.assertEqual(json.loads(call['result_json'])['items'], self.store.work_items(self.project['id']))
        item = self.store.work_item(self.item['id'])
        self.assertEqual(item['state'], 'done')
        self.assertEqual(item['version'], 4)
        self.assertFalse(self.store.work_item_accepted(item['id']))
        self.assertEqual(self.store.work_reviews(item['id'])[-1]['decision'], 'accept')

    async def test_denied_request_status_correction_and_review_in_one_run(self):
        import json
        (self.root / 'report.md').write_text('verified report', encoding='utf8')

        def review_request():
            attempt = self.store.current_work_attempts(self.item['id'])[0]
            evidence = self.store.work_artifacts(attempt['id'])[0]
            return ('project_review', {'item': self.item['id'], 'attempt': attempt['id'],
                'version': 3, 'project_version': 1, 'decision': 'accept',
                'criteria': [{'criterion': 'content accurate', 'passed': True,
                              'evidence': [evidence['id']], 'reason': 'read and verified'}],
                'reason': 'independent main review of worker evidence'})

        self.script.extend([
            ('project_claim', {'item': self.item['id'], 'version': 1, 'project_version': 1,
                               'owner': 'worker', 'reason': 'begin'}),
            lambda: ('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                          'path': '../outside.md', 'reason': 'wrong'}),
            ('project_status', {}),
            lambda: ('project_artifact', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                          'path': 'report.md', 'reason': 'correct'}),
            lambda: ('project_settle', {'item': self.item['id'], 'attempt': self.current_attempt_id(),
                                        'outcome': 'awaiting_review', 'reason': 'ready'}),
            review_request,
        ])
        await asyncio.wait_for(self.task, 15)
        calls = self.store.calls(self.controller.last_run)
        self.assertEqual([c['state'] for c in calls],
                         ['succeeded', 'failed', 'succeeded', 'succeeded', 'succeeded', 'succeeded'])
        self.assertEqual(json.loads(calls[1]['result_json'])['code'], 'project_request_rejected')
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'done')
        self.assertEqual(len(self.store.work_reviews(self.item['id'])), 1)
        self.assertFalse(self.controller.paused)

    async def test_ambiguous_current_attempt_is_rejected_without_evidence(self):
        from unittest.mock import patch
        from nova.core.types import ToolContext, ToolResult
        first = self.store.claim_work_item(self.item['id'], 1, 1, owner='worker',
            session_id=self.session, source='test', reason='begin')
        # SQLite forbids two active attempts; exercise the defensive read boundary.
        with patch.object(self.store, 'current_work_attempts', return_value=[first, dict(first)]):
            result = await self.plugin.artifact(
                {'item': self.item['id'], 'attempt': first['id'], 'path': 'report.md', 'reason': 'test'},
                ToolContext(self.root, asyncio.Event()))
        self.assertIsInstance(result, ToolResult)
        self.assertEqual(result.effect, 'none')
        self.assertIn('ambiguous', result.content['error'])
        self.assertEqual(self.store.work_artifacts(first['id']), [])

    async def test_post_commit_value_error_is_not_reported_as_rolled_back(self):
        from unittest.mock import patch
        from nova.core.types import ToolContext
        original = self.store.add_work_item

        def notification_failure():
            raise ValueError('notification failed after commit')

        def add_with_notification(*args, **kwargs):
            item = original(*args, **kwargs)
            self.store.after_commit(notification_failure)
            return item

        with patch.object(self.store, 'add_work_item', side_effect=add_with_notification):
            with self.assertRaisesRegex(ValueError, 'notification failed after commit'):
                await self.plugin.plan({'project_version': 1, 'goal': 'extra',
                    'criteria': ['exists'], 'reason': 'plan'}, ToolContext(self.root, asyncio.Event()))
        self.assertEqual(len(self.store.work_items(self.project['id'])), 2)

    async def test_summary_is_ledger_only_and_completion_needs_no_review(self):
        from nova.project.tools import project_summary
        from nova.core.types import ToolContext
        first = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
            session_id=self.session, source='test', reason='begin')
        with patch('nova.project.evidence.ProjectEvidence.validation_current') as validation:
            before = project_summary(self.store, self.session)
        validation.assert_not_called()
        self.assertNotIn('delivery', before)
        self.assertEqual(before['unfinished'], [self.item['id']])
        ctx = ToolContext(self.root, asyncio.Event())
        result = await self.plugin.settle({'item': self.item['id'], 'attempt': first['id'],
                                           'outcome': 'done', 'reason': 'finished'}, ctx)
        self.assertEqual(result['id'], self.item['id'])
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'done')
        self.assertEqual(self.store.work_reviews(self.item['id']), [])
        self.assertEqual(project_summary(self.store, self.session)['completed'], [self.item['id']])

    async def test_stale_attempt_cannot_settle_or_attach_artifact_to_reclaimed_item(self):
        from nova.core.types import ToolContext, ToolResult
        await asyncio.wait_for(self.task, 15)
        downstream = self.store.add_work_item(
            self.project['id'], 1, 'publish downstream', ['depends on report'],
            dependencies=[self.item['id']], source='user', reason='downstream')
        ctx = ToolContext(self.root, asyncio.Event(), run_id=self.controller.last_run)

        # Round 1: deliver v1 and complete with attempt_v1.
        (self.root / 'report.md').write_text('v1', encoding='utf-8')
        claim1 = await self.plugin.claim({'item': self.item['id'], 'version': 1, 'project_version': 1,
                                          'owner': 'main', 'reason': 'round 1'}, ctx)
        attempt_v1 = claim1['attempt']
        done1 = await self.plugin.settle({'item': self.item['id'], 'attempt': attempt_v1,
                                          'outcome': 'done', 'reason': 'v1 delivered'}, ctx)
        self.assertEqual(done1['state'], 'done')

        # Revise acceptance criteria to v2 and re-claim as attempt_v2 while disk still has v1.
        revised = await self.plugin.adjust({'item': self.item['id'], 'version': done1['version'],
                                            'project_version': 1, 'criteria': ['report.md contains v2'],
                                            'state': 'ready', 'reason': 'upgrade requirement to v2'}, ctx)
        claim2 = await self.plugin.claim({'item': self.item['id'], 'version': revised['version'],
                                          'project_version': 1, 'owner': 'main', 'reason': 'round 2'}, ctx)
        attempt_v2 = claim2['attempt']
        self.assertNotEqual(attempt_v1, attempt_v2)
        self.assertEqual((self.root / 'report.md').read_text(encoding='utf-8'), 'v1')
        self.assertNotIn(downstream['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])

        # Replaying old attempt_v1 (new call) MUST be rejected for both settle and artifact!
        stale_settle = await self.plugin.settle({'item': self.item['id'], 'attempt': attempt_v1,
                                                 'outcome': 'done', 'reason': 'replayed v1'}, ctx)
        self.assertIsInstance(stale_settle, ToolResult)
        self.assertFalse(stale_settle.success)
        self.assertEqual(stale_settle.effect, 'none')
        self.assertIn('no longer current', stale_settle.content['error'])
        self.assertEqual(self.store.work_item(self.item['id'])['state'], 'in_progress')
        self.assertEqual(self.store.work_attempt(attempt_v2)['state'], 'active')
        self.assertNotIn(downstream['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])

        stale_art = await self.plugin.artifact({'item': self.item['id'], 'attempt': attempt_v1,
                                                'path': 'report.md', 'reason': 'stale v1 evidence'}, ctx)
        self.assertIsInstance(stale_art, ToolResult)
        self.assertFalse(stale_art.success)
        self.assertEqual(stale_art.effect, 'none')
        self.assertEqual(self.store.work_artifacts(attempt_v2), [])

        # Deliver v2 and settle with the current attempt_v2 -> succeeds and unlocks downstream!
        (self.root / 'report.md').write_text('v2', encoding='utf-8')
        art2 = await self.plugin.artifact({'item': self.item['id'], 'attempt': attempt_v2,
                                           'path': 'report.md', 'reason': 'v2 evidence'}, ctx)
        self.assertEqual(art2['attempt_id'], attempt_v2)
        done2 = await self.plugin.settle({'item': self.item['id'], 'attempt': attempt_v2,
                                          'outcome': 'done', 'reason': 'v2 delivered'}, ctx)
        self.assertEqual(done2['state'], 'done')
        self.assertEqual((self.root / 'report.md').read_text(encoding='utf-8'), 'v2')
        self.assertIn(downstream['id'], [i['id'] for i in self.store.ready_work_items(self.project['id'])])
        down_claim = await self.plugin.claim({'item': downstream['id'], 'version': 1, 'project_version': 1,
                                              'owner': 'main', 'reason': 'start downstream'}, ctx)
        self.assertEqual(down_claim['item'], downstream['id'])

    async def test_project_summary_uses_constant_batched_sql_queries(self):
        from nova.project.tools import project_summary
        prev_id = self.item['id']
        for idx in range(40):
            added = self.store.add_work_item(
                self.project['id'], 1, f'task {idx}', [f'criterion {idx}'],
                dependencies=[prev_id] if idx % 3 == 0 else [], source='test', reason='batch scale')
            prev_id = added['id']
        att = self.store.claim_work_item(self.item['id'], 1, 1, owner='main',
                                         session_id=self.session, source='test', reason='begin')
        (self.root / 'report.md').write_text('ok', encoding='utf-8')
        art = self.store.register_work_artifact(att['id'], 2, 1, 'report.md', source='test', reason='ev')
        self.store.settle_work_attempt(att['id'], 2, 1, outcome='awaiting_review', source='test', reason='rev')
        self.store.review_work_attempt(
            att['id'], 3, 1, decision='accept', reviewer='main',
            criteria=[{'criterion': 'content accurate', 'passed': True, 'evidence': [art['id']], 'reason': 'ok'}],
            reason='accepted')
        # Also leave one ready item actively claimed so active_attempts is non-empty.
        second_item = self.store.ready_work_items(self.project['id'])[0]
        self.store.claim_work_item(second_item['id'], second_item['version'], 1, owner='main',
                                   session_id=self.session, source='test', reason='active')

        sql_count = 0

        def trace(_sql):
            nonlocal sql_count
            sql_count += 1

        self.store.db.set_trace_callback(trace)
        try:
            summary = project_summary(self.store, self.session)
        finally:
            self.store.db.set_trace_callback(None)

        self.assertEqual(len(summary['items']), 41)
        self.assertEqual(len(summary['completed']), 1)
        self.assertEqual(len(summary['active_attempts']), 1)
        self.assertEqual(len(summary['reviews']), 1)
        # Constant batched queries (~7-10) instead of O(N) (~360+ for 41 items).
        self.assertLessEqual(sql_count, 15, f'Expected batched O(1) SQL queries, got {sql_count}')
