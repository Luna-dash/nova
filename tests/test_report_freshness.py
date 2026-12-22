"""Task declarations must describe the latest applied user input."""
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.store.sqlite import Store
from nova.tools.outcome import outcome_tool
from nova.tools.registry import Registry


def declaration(summary='A completed', status='completed'):
    return dict(status=status, summary=summary, artifacts=[], evidence=[], remaining=[])


def report(store, run, step=None, summary='A completed', status='completed'):
    step = step or store.start_step(run, {})
    value = declaration(summary, status)
    store.commit_reply(step, ModelReply(calls=(ToolCall('report', 'report_task', value),)),
                       {'report_task': '1'})
    call = store.calls(run)[-1]
    store.dispatch(call['id'], may_have_effect=False)
    store.result(call['id'], 'succeeded', 'none', value)


class DeclarationFreshnessTests(unittest.TestCase):
    def test_declaration_freshness_and_reopen(self):
        for kind in ('steer', 'answer'):
            for timing in ('after_report', 'during_request'):
                for renewed in (False, True):
                    with self.subTest(kind=kind, timing=timing, renewed=renewed), tempfile.TemporaryDirectory() as tmp:
                        database = Path(tmp) / 'state.db'
                        with Store(database) as store:
                            session = store.create_session(tmp)
                            store.enqueue(session, 'Complete A')
                            run = store.claim(session)
                            if timing == 'after_report':
                                report(store, run)
                            else:
                                step = store.start_step(run, {})
                            store.accept(session, run, kind, {'text': 'Also complete B'})
                            store.apply_inputs(run, kind)
                            if timing == 'during_request':
                                # A late result is still based on the old request.
                                report(store, run, step)
                            if renewed:
                                report(store, run, summary='B unfinished', status='partial')
                            self.assertEqual(store.finish(run, 'completed'), 'completed')
                            outcome = store.task_outcome(run)
                            self.assertEqual(outcome['status'], 'partial' if renewed else 'unspecified')
                            self.assertEqual(outcome['source'], 'model_declaration' if renewed else 'runtime')
                            self.assertFalse(outcome['verified'])
                            if renewed:
                                self.assertEqual(outcome['summary'], 'B unfinished')
                            else:
                                self.assertNotEqual(outcome['summary'], 'A completed')
                            # The old report remains audit evidence, not the current outcome.
                            self.assertEqual(json.loads(store.calls(run)[0]['result_json'])['summary'], 'A completed')
                        with Store(database) as reopened:
                            self.assertEqual(reopened.task_outcome(run), outcome)

    def test_unrelated_inputs_do_not_invalidate_report(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            other_workspace = Path(tmp) / 'other'
            other_workspace.mkdir()
            other = store.create_session(str(other_workspace))
            store.enqueue(other, 'Other task')
            other_run = store.claim(other)
            store.accept(other, other_run, 'steer', {'text': 'Other correction'})
            store.apply_inputs(other_run, 'steer')
            store.finish(other_run, 'completed')
            session = store.create_session(tmp)
            store.enqueue(session, 'Complete A')
            run = store.claim(session)
            report(store, run)
            store.enqueue(session, 'Next independent task')
            store.accept(session, run, 'answer', {'text': 'Rejected', 'question_id': 'closed'})
            store.reject_answers(run, 'closed')
            self.assertEqual(store.finish(run, 'completed'), 'completed')
            self.assertEqual(store.task_outcome(run)['summary'], 'A completed')

    def test_interruption_remains_blocked(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            session = store.create_session(tmp)
            store.enqueue(session, 'Complete A')
            run = store.claim(session)
            report(store, run)
            store.accept(session, run, 'steer', {'text': 'Also B'})
            store.apply_inputs(run, 'steer')
            store.finish(run, 'failed', 'unavailable')
            outcome = store.task_outcome(run)
            self.assertEqual(outcome['status'], 'blocked')
            self.assertEqual(outcome['source'], 'runtime')
            self.assertNotEqual(outcome['summary'], 'A completed')


class ControllerFreshnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_applied_steer_does_not_reuse_old_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            class BoundaryStore(Store):
                injected = False

                def result(self, call_id, *args, **kwargs):
                    super().result(call_id, *args, **kwargs)
                    call = self.db.execute('SELECT * FROM calls WHERE id=?', (call_id,)).fetchone()
                    if call['tool_name'] == 'report_task' and not self.injected:
                        self.injected = True
                        run = self.db.execute('SELECT run_id FROM steps WHERE id=?', (call['step_id'],)).fetchone()[0]
                        self.accept(self.run(run)['session_id'], run, 'steer', {'text': 'Also complete B'})

            requests = []

            class Model:
                async def generate(self, request):
                    requests.append(request)
                    if len(requests) == 1:
                        return ModelReply(calls=(ToolCall('report', 'report_task', declaration()),))
                    return ModelReply('B is unfinished.')

            with BoundaryStore(Path(tmp) / 'state.db') as store:
                session = store.create_session(tmp)
                controller = Controller(store, session, Model(), Registry([outcome_tool()]))
                controller.send('Complete A')
                await controller.drain()
                self.assertEqual(len(requests), 2)
                self.assertIn('Also complete B', str(requests[-1].messages))
                self.assertEqual(store.pending(controller.last_run, 'steer'), [])
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                self.assertEqual(store.task_outcome(controller.last_run)['status'], 'unspecified')
