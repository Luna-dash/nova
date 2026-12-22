import json
import unittest
from copy import deepcopy
from dataclasses import asdict
from model_fixture import resolved
from unittest.mock import AsyncMock, patch

from nova.context.note_builder import build_note as build
from nova.context.note_input import project_note_job
from nova.core.types import ModelReply


def sample_job():
    return {'id': 'body-job', 'version': 2, 'old_note': 'old note',
            'note_budget': 600, 'note_limit': 1000,
            'revision_feedback': {'attempt': 1},
            'records': [
                {'id': 'u', 'seq': 1, 'message': {'role': 'user', 'content': {
                    'text': 'Keep my requirement', 'attachments': [{'data': 'ATTACHMENT_SECRET'}]}}},
                {'id': 'a', 'seq': 2, 'message': {'role': 'assistant', 'content': {
                    'text': '<summary>Inspecting</summary>Plan to verify; not done yet.'},
                    'tool_calls': [{'id': 'c', 'arguments': 'ARGS_SECRET'}],
                    'reasoning_content': 'REASONING_SECRET'}},
                {'id': 't', 'seq': 3, 'message': {'role': 'tool', 'content': {'text': 'OUTPUT_SECRET' * 200000}}},
                {'id': 'empty', 'seq': 4, 'message': {'role': 'assistant', 'content': {'text': ''},
                    'tool_calls': [{'arguments': 'ARGS_SECRET'}]}},
                {'id': 'end', 'seq': 5, 'message': {'role': 'assistant', 'content': 'Verified failure'}},
                {'id': 'f', 'seq': 6, 'message': {'role': 'user', 'content': {'execution_facts': {
                    'run_id': 'run', 'status': 'interrupted', 'reason': 'user_stop',
                    'interrupted_assistant_text': ['Partial result'],
                    'unapplied_user_corrections': [{'payload': 'Pending correction'}],
                    'calls': [{'id': 'c', 'name': 'write', 'state': 'finished', 'effect': 'unknown',
                               'args': 'ARGS_SECRET', 'result': 'OUTPUT_SECRET'}]}}}}]}


class NoteInputTests(unittest.IsolatedAsyncioTestCase):
    def test_projection_preserves_bodies_ids_and_uncertainty_without_mutation(self):
        job = sample_job()
        original = deepcopy(job)
        projected = project_note_job(job)
        self.assertEqual(job, original)
        self.assertEqual(project_note_job(projected), projected)
        self.assertEqual([r['id'] for r in projected['records']], ['u', 'a', 'end', 'f'])
        self.assertEqual(projected['old_note'], 'old note')
        self.assertEqual(projected['revision_feedback'], {'attempt': 1})
        self.assertEqual(projected['records'][1]['message']['content']['text'],
                         job['records'][1]['message']['content']['text'])
        facts = projected['records'][-1]['message']['content']['execution_facts']
        self.assertEqual(facts['calls'], [{'id': 'c', 'name': 'write', 'state': 'finished', 'effect': 'unknown'}])
        self.assertEqual(facts['unapplied_user_corrections'], [{'payload': 'Pending correction'}])
        for marker in ['ARGS_SECRET', 'OUTPUT_SECRET', 'ATTACHMENT_SECRET', 'REASONING_SECRET']:
            self.assertNotIn(marker, json.dumps(projected))

    async def test_direct_worker_preflights_and_sends_only_projected_input(self):
        job = sample_job()
        model = AsyncMock()
        model.generate.return_value = ModelReply(text='{"note":"note"}')
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            result = await build({'job': job, 'profile': {
                'resolved': asdict(resolved()), 'window': 16000, 'safety': 1024}})
        request = model.generate.call_args.args[0]
        self.assertEqual(json.loads(request.messages[1]['content']['text']), project_note_job(job))
        self.assertIn('never infer success', request.messages[0]['content']['text'])
        self.assertEqual(result['job_id'], job['id'])
