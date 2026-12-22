import asyncio
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from dataclasses import asdict
from model_fixture import resolved

from nova.context.contracts import CharacterMeter, ContextBudget, PrefixPolicy
from nova.context.manager import ContextManager
from nova.context.note_builder import InProcessNoteBuilder, build_note as build
from nova.core.controller import Controller
from nova.core.types import BudgetExceeded, ModelReply
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class Builder:
    def __init__(self, note='verified outcome; consult source records', gate=None):
        self.note, self.gate = note, gate
        self.jobs = []
        self.cancelled = False

    async def build(self, job):
        self.jobs.append(job)
        try:
            if self.gate:
                await self.gate.wait()
            return {'job_id': job['id'], 'note': self.note, 'usage': {'total_tokens': 17}}
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.directory.name) / 'state.db')
        self.session = self.store.create_session(self.directory.name)
        self.budget = ContextBudget(prepare=4000, trigger=5000, target=3000,
                                    note=700, window=12000, output=1000, safety=1000)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def history(self, size=8400, count=2):
        for i in range(count):
            self.store.enqueue(self.session, f'old {i} ' + 'x' * size)
            run = self.store.claim_next(self.session).run_id
            step = self.store.start_step(run, {'id': f'request-{i}'})
            self.store.commit_reply(step, ModelReply(text='answer ' + 'y' * size), {})
            self.store.finish(run, 'completed')
        self.store.enqueue(self.session, 'current task must remain verbatim')
        return self.store.claim_next(self.session).run_id

    async def test_synchronous_compaction_covers_latest_completed_tail_in_one_shot(self):
        run = self.history()
        builder = Builder('short verified note')
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        self.addAsyncCleanup(manager.aclose)
        for i in range(3):
            step = self.store.start_step(run, {'id': f'new-tail-{i}'})
            self.store.commit_reply(step, ModelReply(text='tail' * 3500), {})
        original = self.store.context_page(self.session, run)
        messages = await manager.prepare(run, force=True)
        # Synchronous compaction covers up to the latest completed batch in a single call (no catchup).
        self.assertEqual(len(builder.jobs), 1)
        self.assertLess(manager.meter.count(messages), self.budget.limit)
        self.assertIn('current task must remain verbatim', str(messages))
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
        self.assertEqual(self.store.context_page(self.session, run), original)

    async def test_unretirable_tail_does_not_loop_or_publish(self):
        run = self.history()
        builder = Builder('short note')
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        self.addAsyncCleanup(manager.aclose)
        checkpoint = self.store.context_checkpoint(self.session)
        step = self.store.start_step(run, {'id': 'huge-live-suffix'})
        self.store.commit_reply(step, ModelReply(text='tail' * 20000), {})
        with self.assertRaises(BudgetExceeded):
            await manager.prepare(run, force=True)
        self.assertEqual(len(builder.jobs), 1)
        self.assertEqual(self.store.context_checkpoint(self.session), checkpoint)

    async def test_fixed_prompt_overflow_reports_cost_without_publication(self):
        from nova.context.manager import ContextBudgetExceeded
        manager = ContextManager(self.store, self.session, budget=self.budget, builder=Builder())
        run = self.history(size=10, count=1)
        before = self.store.context_checkpoint(self.session)
        class LargePrefix:
            def compose(self, messages):
                return [{'role': 'system', 'content': 'x' * 100000}, *messages]
        prefix = LargePrefix()
        try:
            with self.assertRaisesRegex(ContextBudgetExceeded, 'Fixed prompt'):
                await manager.prepare(run, prefix=prefix)
            self.assertGreaterEqual(manager.last['fixed_estimate'], self.budget.limit)
            self.assertEqual(manager.last['meter'], manager.meter.name)
            self.assertEqual(manager.last['publication'], 'waiting_for_recovery')
            self.assertEqual(self.store.context_checkpoint(self.session), before)
        finally:
            await manager.aclose()

    async def test_in_process_builder_preserves_published_note_in_next_job(self):
        class Model:
            async def generate(self, request):
                job = json.loads(request.messages[1]['content']['text'])
                assert 'old_note' in job
                assert 'previous_note' not in job
                assert all(r['message']['role'] in ('user', 'assistant') for r in job['records'])
                if job['version'] == 0:
                    assert not job['old_note']
                    note = 'FIRST_FACT'
                else:
                    assert job['old_note'] == 'FIRST_FACT'
                    assert 'SECOND_FACT' in json.dumps(job['records'])
                    note = job['old_note'] + '; SECOND_FACT'
                return ModelReply(text=note)

            async def aclose(self):
                pass

        builder = InProcessNoteBuilder({'resolved': asdict(resolved()), 'window': 128000})
        manager = ContextManager(self.store, self.session, budget=self.budget, builder=builder)
        run = self.history(size=8400)
        try:
            with patch('nova.context.note_builder.make_adapter', return_value=Model()):
                await manager.prepare(run, force=True)
                first = self.store.context_checkpoint(self.session)
                self.assertEqual(first['version'], 1)
                self.assertEqual(first['note'], 'FIRST_FACT')
                step = self.store.start_step(run, {'id': 'second-fact-request'})
                self.store.commit_reply(step, ModelReply(text='SECOND_FACT ' + 'z' * 18000), {})
                self.store.finish(run, 'completed')
                self.store.enqueue(self.session, 'continue with cumulative facts')
                next_run = self.store.claim_next(self.session).run_id
                await manager.prepare(next_run, force=True)
            second = self.store.context_checkpoint(self.session)
            self.assertEqual(second['version'], 2)
            self.assertEqual(second['note'], 'FIRST_FACT; SECOND_FACT')
            self.assertGreater(second['through_seq'], first['through_seq'])
        finally:
            await manager.aclose()

    async def test_tolerant_note_boundary_and_revision(self):
        from dataclasses import replace
        budget = replace(self.budget, note=600)
        self.assertEqual(budget.note_limit, 1000)

        class ExactMeter:
            name = 'exact-test'
            exact = True

            def count(inner, messages, tools=()):
                if len(messages) == 1 and isinstance(messages[0].get('content'), dict):
                    return len(messages[0]['content']['text'])
                return CharacterMeter().count(messages, tools)

        run = self.history(size=2400)
        for size, calls in ((600, 1), (601, 1), (1000, 1), (1001, 2)):
            class Sized(Builder):
                async def build(inner, job):
                    result = await super().build(job)
                    result['note'] = 'n' * (size if len(inner.jobs) == 1 else 900)
                    return result

            builder = Sized()
            manager = ContextManager(self.store, self.session, budget=budget,
                                     meter=ExactMeter(), builder=builder)
            try:
                result = await manager.prepare(run, force=True, dry_run=True)
                self.assertEqual(len(builder.jobs), calls)
                if calls == 2:
                    self.assertEqual(builder.jobs[1]['revision_feedback']['estimate'], 1001)
                    self.assertEqual(builder.jobs[1]['records'], builder.jobs[0]['records'])
                    self.assertEqual(len(result['note']), 900)
                else:
                    self.assertEqual(len(result['note']), size)
            finally:
                await manager.aclose()

    async def test_exhausted_revision_pauses_immediately_without_publication(self):
        from nova.core.types import ContextBudgetExceeded
        class Oversize(Builder):
            async def build(inner, job):
                result = await super().build(job)
                result['note'] = 'n' * 40000
                return result
        run = self.history(size=4200)
        builder = Oversize()
        manager = ContextManager(self.store, self.session, budget=self.budget, builder=builder)
        checkpoint = self.store.context_checkpoint(self.session)
        rows = manager._rows(run)
        try:
            with self.assertRaises(ContextBudgetExceeded):
                await manager.prepare(run)
            self.assertEqual(len(builder.jobs), 3)
            self.assertEqual(manager._rows(run), rows)
            self.assertEqual(self.store.context_checkpoint(self.session), checkpoint)
            self.assertEqual(manager.status()['publication'], 'waiting_for_recovery')
        finally:
            await manager.aclose()

    async def test_note_attempts_share_deadline(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from nova.core.types import ContextBudgetExceeded
        clock = SimpleNamespace(now=100.0)
        class Slow(Builder):
            async def build(inner, job):
                inner.jobs.append(job)
                clock.now = 102.0  # Exhaust the shared deadline without wall-clock races.
                raise TimeoutError
        run = self.history(size=2400)
        builder = Slow()
        manager = ContextManager(self.store, self.session, budget=self.budget, builder=builder)
        manager.deadline = 101.0
        try:
            # Replace only the manager's module binding, not the event loop's clock.
            with patch('nova.context.manager.time',
                       SimpleNamespace(monotonic=lambda: clock.now)), patch(
                    'nova.context.manager.asyncio.timeout', wraps=asyncio.timeout) as timeout:
                with self.assertRaises(ContextBudgetExceeded):
                    await manager.prepare(run, force=True)
                self.assertEqual(timeout.call_args_list[0].args, (1.0,))
                self.assertEqual(manager.deadline, 101.0)
            self.assertEqual(len(builder.jobs), 1)
            self.assertIn('timeout', manager.error)
        finally:
            await manager.aclose()

    async def test_retryable_note_failure_retries_once_and_publishes(self):
        from nova.context.diagnostics import NoteBuildError
        class Flaky(Builder):
            async def build(inner, job):
                if not inner.jobs:
                    inner.jobs.append(job)
                    raise NoteBuildError('connection', retryable=True)
                return await super().build(job)
        run = self.history(size=2400)
        builder = Flaky()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        self.addAsyncCleanup(manager.aclose)
        await manager.prepare(run, force=True)
        self.assertEqual(len(builder.jobs), 2)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)

    async def test_note_retry_exhaustion_and_permanent_failure(self):
        from nova.context.diagnostics import NoteBuildError
        from nova.core.types import ContextBudgetExceeded
        run = self.history(size=2400)
        for retryable, expected in ((True, 3), (False, 1)):
            class Broken(Builder):
                async def build(inner, job):
                    inner.jobs.append(job)
                    raise NoteBuildError('connection', retryable=retryable)
            builder = Broken()
            manager = ContextManager(self.store, self.session, builder, budget=self.budget)
            self.addAsyncCleanup(manager.aclose)
            with self.assertRaises(ContextBudgetExceeded):
                await manager.prepare(run, force=True)
            self.assertEqual(len(builder.jobs), expected)
            self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)

    async def test_invalid_worker_output_recovers(self):
        await self._invalid_worker_output(recovers=True)

    async def test_invalid_worker_output_exhausts_retries(self):
        await self._invalid_worker_output(recovers=False)

    async def _invalid_worker_output(self, recovers):
        from unittest.mock import AsyncMock
        run = self.history(size=2400)
        before = self.store.context_checkpoint(self.session)
        class WorkerBuilder(Builder):
            async def build(inner, job):
                inner.jobs.append(job)
                return await build({'job': job, 'profile': {
                    'resolved': asdict(resolved()), 'window': 128000, 'safety': 2048}})
        builder = WorkerBuilder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        self.addAsyncCleanup(manager.aclose)
        rows = manager._rows(run)
        model = AsyncMock()
        model.generate.side_effect = [ModelReply(text=''),
            ModelReply(text='verified outcome' if recovers else ''),
            ModelReply(text='')]
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            if recovers:
                await manager.prepare(run, force=True)
                self.assertEqual(self.store.context_checkpoint(self.session)['version'],
                                 before['version'] + 1)
            else:
                from nova.core.types import ContextBudgetExceeded
                with self.assertRaises(ContextBudgetExceeded):
                    await manager.prepare(run, force=True)
                self.assertEqual(self.store.context_checkpoint(self.session), before)
                self.assertEqual(manager._rows(run), rows)
        self.assertEqual(len(builder.jobs), 2 if recovers else 3)
        self.assertEqual(model.aclose.await_count, len(builder.jobs))

    async def test_below_trigger_never_spawns_background_note_build(self):
        run = self.history(size=800)
        builder = Builder()
        budget = ContextBudget(prepare=1000, trigger=50000, target=800,
                               note=200, window=64000, output=1000, safety=1000)
        manager = ContextManager(self.store, self.session, builder, budget=budget)
        before = self.store.context_checkpoint(self.session)
        await manager.prepare(run)
        self.assertEqual(manager.status()['job_state'], 'idle')
        self.assertFalse(manager.status()['waiting_for_publication'])
        self.assertIsNone(manager.task)
        self.assertEqual(len(builder.jobs), 0)
        preview = manager.preview(run)
        self.assertEqual(preview['target'], budget.target)
        self.assertEqual(preview['target_overshoot'],
                         max(0, preview['input_estimate'] - budget.target))
        self.assertEqual(before, self.store.context_checkpoint(self.session))
        await manager.aclose()

    async def test_planning_counts_schema_and_preserves_current_user(self):
        run = self.history(size=2400)
        tools = [{'name': 'fixture', 'description': 't' * 1800,
                  'parameters': {'type': 'object', 'properties': {}}}]
        manager = ContextManager(self.store, self.session, Builder(note='n' * 2000), budget=self.budget)
        preview = manager.preview(run, tools)
        result = await manager.prepare(run, tools, force=True)
        self.assertLessEqual(manager.meter.count(result, tools), self.budget.target)
        self.assertEqual(preview['source_ids'], [r['id'] for r in manager.store.context_records(run)
            if r['seq'] <= manager.store.context_checkpoint(self.session)['through_seq']])
        await manager.aclose()

    async def test_current_run_tool_batches_publish_a_contiguous_prefix(self):
        from nova.core.types import ToolCall
        self.store.enqueue(self.session, 'current task must remain verbatim')
        run = self.store.claim_next(self.session).run_id
        for i in range(5):
            step = self.store.start_step(run, {'id': f'active-{i}'})
            call = ToolCall(f'call-{i}', 'fixture', {}, '{}')
            self.store.commit_reply(step, ModelReply(calls=(call,)), {})
            stored = self.store.calls(run)[-1]
            self.store.dispatch(stored['id'], may_have_effect=False)
            self.store.result(stored['id'], 'succeeded', 'none', {'text': 'x' * 6000})
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        result = await manager.prepare(run, force=True)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
        self.assertEqual(builder.jobs[0]['records'][0]['message']['role'], 'user')
        self.assertEqual(sum(m['role'] == 'user' and m['content'] == 'current task must remain verbatim'
                             for m in result), 1)
        self.assertTrue(any(m['role'] == 'tool' for m in result))
        self.assertLessEqual(manager.meter.count(result), self.budget.target)
        await manager.aclose()

    async def test_compaction_waits_for_trigger_and_runs_synchronously_on_demand(self):
        run = self.history(size=3300)
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        original = await manager.prepare(run)
        self.assertEqual(await manager.prepare(run), original)
        self.assertEqual(manager.status()['job_state'], 'idle')
        self.assertEqual(len(builder.jobs), 0)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        result = await manager.prepare(run, force=True)
        self.assertEqual(len(builder.jobs), 1)
        self.assertLess(manager.meter.count(result), self.budget.target)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
        await manager.aclose()

    async def test_soft_target_reports_overshoot_and_hard_limit_still_blocks(self):
        run = self.history(size=3300)
        manager = ContextManager(self.store, self.session, Builder(), budget=self.budget)
        await manager.prepare(run)
        self.store.accept(self.session, run, 'steer', {'text': 'g' * 10000})
        self.store.apply_inputs(run, 'steer')
        result = await manager.prepare(run)
        size = manager.meter.count(result)
        self.assertGreater(size, self.budget.target)
        self.assertLess(size, self.budget.limit)
        self.assertFalse(manager.status()['target_reached'])
        self.assertEqual(manager.status()['target_overshoot'], size - self.budget.target)
        self.assertEqual(manager.status()['publication'], 'above_target')
        await manager.aclose()

    async def test_publish_reduces_view_not_original_and_keeps_current_user(self):
        run = self.history()
        original = self.store.context_records(run)
        manager = ContextManager(self.store, self.session, Builder(), budget=self.budget)
        result = await manager.prepare(run)
        self.assertLess(manager.meter.count(result), self.budget.limit)
        self.assertIn(original[-1]['message'], result)
        self.assertEqual(original, self.store.context_records(run))
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
        self.assertEqual(manager.status()['usage']['total_tokens'], 17)
        await manager.aclose()

    async def test_cancelled_run_compaction_uses_terminal_execution_facts(self):
        from nova.core.types import ToolCall
        run = self.history()
        step = self.store.start_step(run, {'id': 'before-stop'})
        call = ToolCall('effect', 'fixture', {}, '{}')
        self.store.commit_reply(step, ModelReply(calls=(call,)), {})
        stored = self.store.calls(run)[-1]
        self.store.dispatch(stored['id'], may_have_effect=True)
        self.store.result(stored['id'], 'succeeded', 'confirmed', {'text': 'verified effect'})
        self.store.finish(run, 'cancelled')
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        self.addAsyncCleanup(manager.aclose)
        expected = self.store.context_records(run, _include_terminal_facts=True)
        self.assertEqual(manager._rows(run), expected)
        self.assertTrue(any(r['id'] == 'facts:' + run for r in expected))
        self.assertFalse(any(r['run_id'] == run and r['message']['role'] in
                             ('assistant', 'tool') for r in expected))
        messages = await manager.prepare(run, force=True)
        checkpoint = self.store.context_checkpoint(self.session)
        self.assertEqual(checkpoint['version'], 1)
        self.assertIn('verified effect', json.dumps(builder.jobs[0]['records']))
        self.assertLess(manager.meter.count(messages), self.budget.limit)
        self.assertEqual(self.store.calls(run)[-1]['effect'], 'confirmed')

    async def test_explicit_compact_below_target_retires_terminal_facts(self):
        self.store.enqueue(self.session, 'task and correction must remain verbatim')
        run = self.store.claim_next(self.session).run_id
        step = self.store.start_step(run, {'id': 'small-terminal'})
        self.store.commit_reply(step, ModelReply(text='done ' + 'x' * 1000), {})
        self.store.finish(run, 'cancelled', 'user_stop')
        original = self.store.context_page(self.session, run)
        manager = ContextManager(self.store, self.session, Builder('short note'), budget=self.budget)
        try:
            before = manager.preview(run)['input_estimate']
            self.assertLess(before, self.budget.target)
            await manager.compact(run)
            checkpoint = self.store.context_checkpoint(self.session)
            self.assertEqual(checkpoint['version'], 1)
            self.assertGreater(checkpoint['trimmed_seq'], 0)
            self.assertLess(manager.preview(run)['input_estimate'], before)
            view = str(manager.request_messages(run))
            self.assertIn('task and correction must remain verbatim', view)
            self.assertNotIn('execution_facts', view)
            self.assertEqual(self.store.context_page(self.session, run), original)
        finally:
            await manager.aclose()

    async def test_automatic_compact_retires_large_terminal_facts(self):
        self.store.enqueue(self.session, 'keep user correction')
        run = self.store.claim_next(self.session).run_id
        for i in range(8):
            step = self.store.start_step(run, {'id': f'large-terminal-{i}'})
            self.store.commit_reply(step, ModelReply(text='x' * 2000), {})
        self.store.finish(run, 'cancelled', 'user_stop')
        manager = ContextManager(self.store, self.session, Builder('short note'), budget=self.budget)
        try:
            await manager.prepare(run)
            self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
            self.assertNotIn('execution_facts', str(manager.request_messages(run)))
            self.assertIn('keep user correction', str(manager.request_messages(run)))
        finally:
            await manager.aclose()

    async def test_preview_has_no_side_effects_or_model_call(self):
        run = self.history()
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        preview = manager.preview(run)
        self.assertTrue(preview['source_ids'])
        self.assertEqual(preview['checkpoint_version'], 0)
        self.assertFalse(builder.jobs)
        self.assertIsNone(manager.task)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        await manager.aclose()

    async def test_dry_run_does_not_publish(self):
        run = self.history()
        manager = ContextManager(self.store, self.session, Builder(), budget=self.budget)
        preview = await manager.prepare(run, force=True, dry_run=True)
        self.assertIn('note', preview)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        await manager.prepare(run, force=True)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
        await manager.aclose()

    async def test_oversized_candidate_fails_closed(self):
        run = self.history()
        manager = ContextManager(self.store, self.session, Builder('n' * 4500), budget=self.budget)
        with self.assertRaises(BudgetExceeded):
            await manager.prepare(run)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        self.assertIn('code=note_too_large', manager.error)
        row = self.store.db.execute(
            "SELECT payload_json FROM events WHERE session_id=? AND kind='context_note_failed'",
            (self.session,)).fetchone()
        failure = json.loads(row[0])
        self.assertEqual(failure['diagnostic']['code'], 'note_too_large')
        self.assertEqual(failure['diagnostic']['stage'], 'candidate')
        self.assertNotIn('n' * 100, row[0])
        await manager.aclose()

    async def test_request_estimate_and_provider_usage_are_durable_without_calibration(self):
        for usage in ({'prompt_tokens': 123, 'completion_tokens': 7}, {}):
            with self.subTest(usage=usage):
                model = FakeModel([ModelReply(text='done', usage=usage)])
                manager = ContextManager(self.store, self.session, budget=self.budget)
                controller = Controller(self.store, self.session, model, Registry(),
                                        context_manager=manager)
                controller.send('test 中文')
                await controller.drain()
                run = controller.last_run
                row = self.store.db.execute(
                    'SELECT request_json,usage_json FROM steps WHERE run_id=?',
                    (run,)).fetchone()
                request = model.requests[0]
                estimate = json.loads(row['request_json'])['context_estimate']
                self.assertEqual(estimate, {
                    'meter': 'json-chars-div3.2-estimate', 'exact': False,
                    'input_tokens': CharacterMeter().count(request.messages, request.tools)})
                self.assertEqual(json.loads(row['usage_json']), usage)
                self.assertEqual(manager.meter.count(request.messages, request.tools),
                                 estimate['input_tokens'])
                await manager.aclose()

    async def test_smaller_model_compacts_history_and_larger_model_keeps_checkpoint(self):
        run = self.history(size=9000, count=3)
        small = ContextBudget.for_model(window=16000)
        manager = ContextManager(self.store, self.session, Builder(), budget=small)
        messages = await manager.prepare(run)
        self.assertLess(manager.meter.count(messages), small.limit)
        self.assertIn('current task must remain verbatim', [m['content'] for m in messages])
        checkpoint = self.store.context_checkpoint(self.session)
        self.assertGreater(checkpoint['trimmed_seq'], 0)
        await manager.aclose()
        larger = ContextManager(self.store, self.session, budget=ContextBudget.for_model())
        self.assertEqual(await larger.prepare(run), messages)
        self.assertEqual(self.store.context_checkpoint(self.session), checkpoint)
        await larger.aclose()

    async def test_small_model_blocks_oversized_new_instruction_before_generate(self):
        model = FakeModel([ModelReply(text='must not run')])
        manager = ContextManager(self.store, self.session, Builder(),
                                 budget=ContextBudget.for_model(window=16000))
        controller = Controller(self.store, self.session, model, Registry(), context_manager=manager)
        controller.send('New direction ' + 'x' * 50000)
        await controller.drain()
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.run(controller.last_run)['status'], 'interrupted')
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        await manager.aclose()

    async def test_no_builder_and_single_oversized_input_stop_before_model(self):
        model = FakeModel([ModelReply(text='must not run')])
        manager = ContextManager(self.store, self.session, budget=self.budget)
        controller = Controller(self.store, self.session, model, Registry(), context_manager=manager)
        controller.send('z' * 40000)
        await controller.drain()
        self.assertEqual(self.store.run(controller.last_run)['status'], 'interrupted')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM steps').fetchone()[0], 0)
        await manager.aclose()

    async def test_cancel_wait_reaps_builder_and_never_publishes(self):
        run = self.history()
        builder = Builder(gate=asyncio.Event())
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        task = asyncio.create_task(manager.prepare(run))
        while not builder.jobs:
            await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await manager.invalidate()
        self.assertTrue(builder.cancelled)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        self.assertIsNone(manager.task)

    async def test_overlap_persists_and_next_job_uses_only_new_completed_sources(self):
        run = self.history(size=1200, count=8)
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        before = manager._rows(run)
        result = await manager.prepare(run, force=True)
        cp = self.store.context_checkpoint(self.session)
        self.assertEqual(cp['through_seq'], before[-2]['seq'])
        self.assertLess(cp['trimmed_seq'], cp['through_seq'])
        overlap = [r for r in before if cp['trimmed_seq'] < r['seq'] <= cp['through_seq']]
        self.assertTrue(overlap)
        self.assertTrue(all(r['message'] in result for r in overlap))
        self.assertEqual(len(builder.jobs[0]['records']), 16)
        self.assertIn('take precedence', result[0]['content']['warning'])
        await manager.aclose()
        self.store.close()
        self.store = Store(Path(self.directory.name) / 'state.db')
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        self.assertEqual(cp, self.store.context_checkpoint(self.session))
        self.assertEqual(result, manager._view(manager._rows(run), cp, run))
        step = self.store.start_step(run, {'id': 'new-reply'})
        self.store.commit_reply(step, ModelReply(text='new completed reply'), {})
        rows = manager._rows(run)
        selected = manager._sources(rows, cp)
        candidate, _ = await manager._build_candidate_sync(selected, cp)
        self.assertIsNotNone(candidate)
        self.assertEqual(builder.jobs[-1]['old_note'], cp['note'])
        self.assertTrue(all(r['seq'] > cp['through_seq'] for r in builder.jobs[-1]['records']))
        self.assertEqual([r['message']['role'] for r in builder.jobs[-1]['records']],
                         ['user', 'assistant'])
        await manager.aclose()

    async def test_reuse_note_retires_overlap_without_builder_call(self):
        run = self.history(size=1200, count=8)
        rows = self.store.context_records(run)
        # A durable note covers all historical replies, but originals still overlap.
        cp = self.store.publish_context(self.session, 0, rows[:-1], 'already summarized', {},
                                        trimmed_seq=rows[1]['seq'])
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        result = await manager.prepare(run)
        new = self.store.context_checkpoint(self.session)
        self.assertEqual(builder.jobs, [])
        self.assertEqual(new['note'], cp['note'])
        self.assertEqual(new['through_seq'], cp['through_seq'])
        self.assertGreater(new['trimmed_seq'], cp['trimmed_seq'])
        self.assertLessEqual(manager.meter.count(result), self.budget.target)
        self.assertEqual(manager.status()['publication'], 'reused_note')
        await manager.aclose()

    async def test_no_completed_increment_does_not_latch_failure(self):
        self.store.enqueue(self.session, 'x' * 8000)
        run = self.store.claim_next(self.session).run_id
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        await manager.prepare(run)
        self.assertIsNone(manager.error)
        step1 = self.store.start_step(run, {'id': 'r1'})
        self.store.commit_reply(step1, ModelReply(text='first ' + 'y' * 12000), {})
        step2 = self.store.start_step(run, {'id': 'r2'})
        self.store.commit_reply(step2, ModelReply(text='second short reply'), {})
        await manager.prepare(run)
        self.assertEqual(len(builder.jobs), 1)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
        await manager.aclose()

    async def test_reuse_above_soft_target_without_new_completed_sources(self):
        run = self.history(size=500, count=8)
        rows = self.store.context_records(run)
        completed = rows[:-1]
        self.store.publish_context(self.session, 0, completed, 'covered', {}, trimmed_seq=0)
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        tools = [{'name': 'large', 'description': 't' * 9600,
                  'parameters': {'type': 'object', 'properties': {}}}]
        result = await manager.prepare(run, tools, force=True)
        self.assertGreater(manager.meter.count(result, tools), self.budget.target)
        self.assertLess(manager.meter.count(result, tools), self.budget.limit)
        self.assertEqual(builder.jobs, [])
        self.assertEqual(manager.status()['publication'], 'reused_note')
        self.assertGreater(manager.status()['target_overshoot'], 0)
        await manager.aclose()

    async def test_source_selection_never_calls_retirement_policy(self):
        class NeverPolicy:
            def select(self, *args):
                raise AssertionError('source selection must not call retirement policy')
        run = self.history(size=100, count=8)
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=self.budget,
                                 policy=NeverPolicy())
        preview = manager.preview(run)
        self.assertEqual(len(preview['source_ids']), 16)
        selected = manager._sources(manager._rows(run), self.store.context_checkpoint(self.session))
        self.assertEqual(len(selected), 16)
        await manager.aclose()

    async def test_sources_exclude_inflight_tool_batch(self):
        from nova.core.types import ToolCall
        run = self.history(size=100, count=2)
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('pending', 'read', {}),)),
                                {'read': '1'})
        manager = ContextManager(self.store, self.session, Builder(), budget=self.budget)
        rows = manager._rows(run)
        selected = manager._sources(rows, self.store.context_checkpoint(self.session))
        self.assertEqual(len(selected), 4)
        call = self.store.calls(run)[0]['id']
        self.store.dispatch(call)
        self.store.result(call, 'succeeded', 'none', {'text': 'ok'})
        selected = manager._sources(manager._rows(run), self.store.context_checkpoint(self.session))
        self.assertEqual(len(selected), 7)
        self.assertEqual(selected[-1]['message']['role'], 'tool')
        await manager.aclose()

    async def test_policy_cannot_select_entire_view(self):
        class BadPolicy:
            def select(self, records, budget, meter):
                return records
        manager = ContextManager(self.store, self.session, Builder(), budget=self.budget, policy=BadPolicy())
        with self.assertRaises(BudgetExceeded):
            await manager.prepare(self.history())
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        await manager.aclose()


    async def test_steer_appended_before_compaction_is_preserved_verbatim(self):
        builder = Builder()
        run = self.history(size=3300)
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        await manager.prepare(run)
        self.assertEqual(len(builder.jobs), 0)
        self.store.accept(self.session, run, 'steer', {'text': 'new priority'})
        self.store.apply_inputs(run, 'steer')
        result = await manager.prepare(run, force=True)
        self.assertEqual(len(builder.jobs), 1)
        self.assertTrue(any('new priority' in str(m) for m in result))
        await manager.aclose()

    async def test_publication_failure_never_calls_foreground_model(self):
        self.history()
        # Hand the already claimed run back to a controller through its run loop.
        run = self.store.db.execute("SELECT id FROM runs WHERE status='running'").fetchone()[0]
        manager = ContextManager(self.store, self.session, Builder(), budget=self.budget)
        model = FakeModel([ModelReply(text='must not run')])
        controller = Controller(self.store, self.session, model, Registry([]), context_manager=manager)
        from unittest.mock import patch
        with patch.object(self.store, 'publish_context', side_effect=OSError('injected')):
            with self.assertRaises(OSError):
                await controller._run(run)
        self.assertEqual(model.requests, [])
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)
        await manager.aclose()

    async def test_stale_checkpoint_rejects_candidate(self):
        run = self.history()
        gate = asyncio.Event()
        builder = Builder(gate=gate)
        manager = ContextManager(self.store, self.session, builder, budget=self.budget)
        task = asyncio.create_task(manager.prepare(run, force=True))
        while not builder.jobs:
            await asyncio.sleep(0)
        # Concurrent publication advances checkpoint version while builder is running.
        self.store.publish_context(self.session, 0, builder.jobs[0]['records'], 'other publication', {})
        gate.set()
        with self.assertRaises(BudgetExceeded):
            await task
        self.assertEqual(self.store.context_checkpoint(self.session)['note'], 'other publication')
        await manager.aclose()

    def test_policy_binary_search_matches_linear_and_limits_meter_work(self):
        # Exercise search above the local budget without a stress-sized history.
        rows = [{'message': {'role': 'user', 'content': 'x' * 600}} for _ in range(64)]
        meter = CharacterMeter()
        original_count = meter.count
        visits = []
        def count(messages, tools=()):
            visits.append(len(messages))
            return original_count(messages, tools)
        meter.count = count
        budget = self.budget
        selected = PrefixPolicy().select(rows, budget, meter)
        # Independent linear reference: first prefix leaving a fitting tail.
        linear = next(i for i in range(1, len(rows))
                      if original_count([row['message'] for row in rows[i:]])
                      <= budget.target - budget.note_limit)
        self.assertEqual(len(selected), linear)
        self.assertLessEqual(len(visits), 7)
        self.assertLess(sum(visits), len(rows) * 7)

    def test_fast_policy_matches_linear_across_complete_tool_batches(self):
        import random
        rng = random.Random(20261022)
        for case in range(40):
            rows = []
            for i in range(rng.randrange(1, 30)):
                if rng.choice([True, False]):
                    calls = [{'id': f'c-{i}-{j}', 'name': 'fixture', 'args': {}}
                             for j in range(rng.randrange(1, 4))]
                    messages = [{'role': 'assistant', 'content': {'text': '', 'calls': calls}}]
                    messages += [{'role': 'tool', 'content': {'call_id': c['id'],
                                  'text': 'x' * rng.randrange(1000)}} for c in reversed(calls)]
                else:
                    messages = [{'role': 'user', 'content': 'x' * rng.randrange(1000)}]
                rows.extend({'message': m} for m in messages)
            fast, slow = CharacterMeter(), CharacterMeter()
            slow.monotonic_messages = False
            with self.subTest(case=case):
                self.assertEqual(PrefixPolicy().select(rows, self.budget, fast),
                                 PrefixPolicy().select(rows, self.budget, slow))

    def test_policy_preserves_linear_behavior_for_nonmonotonic_plugins(self):
        rows = [{'message': {'role': 'user', 'content': str(i)}} for i in range(6)]
        class Meter:
            def count(self, messages):
                return 100 if len(messages) == 4 else 100000
        self.assertEqual(PrefixPolicy().select(rows, self.budget, Meter()), rows[:2])

    async def test_request_meter_uses_fast_path_with_protected_users_and_schema(self):
        from unittest.mock import patch
        run = self.history(size=600, count=24)
        meter = CharacterMeter()
        manager = ContextManager(self.store, self.session, budget=self.budget, meter=meter)
        tools = [{'name': 'fixture', 'parameters': {'type': 'object'}, 'description': 'z' * 500}]
        with patch.object(meter, 'count', wraps=meter.count) as counted:
            fast = manager.preview(run, tools)
            self.assertLess(counted.call_count, 9)
        # Opt out to compare against the old linear algorithm on the same source.
        meter.monotonic_messages = False
        slow = manager.preview(run, tools)
        self.assertEqual(fast, slow)
        await manager.aclose()

    def test_policy_keeps_tool_batch_together(self):
        messages = [
            {'role': 'user', 'content': {'text': 'x' * 4000}},
            {'role': 'assistant', 'content': {'calls': [{'id': 'a'}, {'id': 'b'}]}},
            {'role': 'tool', 'content': {'call_id': 'a'}},
            {'role': 'tool', 'content': {'call_id': 'b'}},
            {'role': 'user', 'content': {'text': 'current'}}]
        rows = [{'message': m} for m in messages]
        class Meter:
            def count(self, messages):
                return 10000 if any(m['role'] == 'tool' for m in messages) else 100
        selected = PrefixPolicy().select(rows, self.budget, Meter())
        self.assertEqual(selected, rows[:4])

    async def test_controller_uses_calibrated_estimate_consistently_with_context_manager(self):
        # Raw estimate exceeds budget.limit, while calibrated estimate (scale=0.6) is well below trigger.
        budget = ContextBudget(prepare=3500, trigger=4500, target=1500,
                               note=400, window=12000, output=1000, safety=500)
        manager = ContextManager(self.store, self.session, Builder(), budget=budget)
        # Calibrate meter_scale to 0.6 via real provider usage.
        manager.observe_usage({'prompt_tokens': 600}, estimated_tokens=1000, checkpoint_version=0)
        self.assertAlmostEqual(manager._meter_scale, 0.6, places=3)
        model = FakeModel([ModelReply(text='ok', usage={'prompt_tokens': 3200, 'completion_tokens': 10})])
        controller = Controller(self.store, self.session, model, Registry(), context_manager=manager)
        try:
            # ~5400 raw tokens (> limit 5167), but ~3240 calibrated tokens (< trigger 4500).
            controller.send('a' * 21600)
            await controller.drain()
            self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
            self.assertEqual(len(model.requests), 1)
        finally:
            await manager.aclose()
