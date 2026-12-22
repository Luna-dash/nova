import asyncio
from dataclasses import asdict, replace
import tempfile
import unittest
from unittest.mock import patch

from model_fixture import data, resolved, write_config
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ModelRequest
from nova.model.adapters import transport_config
from nova.model.fallback import FallbackModel
from nova.model.profiles import ModelConfigError, parse_model_config
from nova.model.retry import recover_request


def unavailable():
    return ModelError('offline', category='connection', retryable=True, retry_after=0)


class Candidate:
    def __init__(self, name, outcomes=(), **spec):
        self.spec = replace(resolved(), profile_id=name, **spec)
        self.config = transport_config(self.spec)
        self.outcomes = list(outcomes)
        self.requests = []
        self.closed = False

    def snapshot(self):
        return {'profile_id': self.spec.profile_id}

    async def generate(self, request):
        self.requests.append(request)
        value = self.outcomes.pop(0) if self.outcomes else ModelReply(text=self.spec.profile_id)
        if isinstance(value, BaseException):
            request.messages[0]['content']['text'] = 'mutated'
            raise value
        if callable(value):
            return await value()
        return value

    async def aclose(self):
        self.closed = True


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    async def recover(self, model, retries=0, timeout=1):
        self.events = []
        request = ModelRequest('test', ({'role': 'user', 'content': {'text': 'original'}},), ())
        return await recover_request(model, request, retries=retries, timeout=timeout,
                                     emit=lambda kind, fields: self.events.append((kind, fields)))

    async def test_order_sticky_cooldown_and_clean_request(self):
        clock = [0]
        a, b, c = Candidate('a', [unavailable()]), Candidate('b', [unavailable()]), Candidate('c')
        model = FallbackModel([a, b, c], cooldown=10, clock=lambda: clock[0])
        self.assertEqual((await self.recover(model)).text, 'c')
        self.assertEqual(c.requests[0].messages[0]['content']['text'], 'original')
        self.assertEqual([e[1]['to_profile'] for e in self.events if e[0] == 'fallback'], ['b', 'c'])
        self.assertEqual((await self.recover(model)).text, 'c')
        self.assertEqual(len(a.requests), 1)
        clock[0] = 10
        self.assertEqual((await self.recover(model)).text, 'a')
        self.assertEqual(model.snapshot()['fallback']['active'], 'a')
        await model.aclose()
        self.assertTrue(all(m.closed for m in (a, b, c)))

    async def test_last_candidate_uses_one_shared_retry_budget(self):
        a = Candidate('a', [unavailable(), unavailable()])
        b = Candidate('b', [unavailable(), unavailable()])
        with patch('nova.model.retry.random.uniform', return_value=0):
            with self.assertRaises(ModelError) as caught:
                await self.recover(FallbackModel([a, b]), retries=2)
        self.assertEqual((len(a.requests), len(b.requests)), (2, 2))
        self.assertEqual(caught.exception.diagnostics['retry_exhausted'], 'attempt_limit')
        self.assertEqual(caught.exception.diagnostics['retries_used'], 2)

    async def test_transient_primary_error_does_one_fast_retry_before_fallback(self):
        a = Candidate('a', [unavailable()])
        b = Candidate('b')
        with patch('nova.model.retry.random.uniform', return_value=0):
            reply = await self.recover(FallbackModel([a, b]), retries=2)
        self.assertEqual(reply.text, 'a')
        self.assertEqual((len(a.requests), len(b.requests)), (2, 0))
        self.assertEqual([kind for kind, _ in self.events], ['scheduled', 'started', 'succeeded'])

    async def test_immediate_fallback_skips_primary_retry_on_non_transient_or_long_wait(self):
        cases = [
            ('auth', ModelError('denied', category='authentication', retryable=False)),
            ('capability', ModelError('no vision', category='capability', retryable=False)),
            ('context_window', ModelError('too big', category='context_window', retryable=False)),
            ('long_retry_after', ModelError('busy', category='rate_limit', retryable=True, retry_after=30.0)),
        ]
        for label, err in cases:
            with self.subTest(label=label):
                a = Candidate('a', [err])
                b = Candidate('b')
                with patch('nova.model.retry.random.uniform', return_value=0):
                    reply = await self.recover(FallbackModel([a, b]), retries=3, timeout=60)
                self.assertEqual(reply.text, 'b')
                self.assertEqual((len(a.requests), len(b.requests)), (1, 1))
                self.assertEqual([kind for kind, _ in self.events], ['fallback', 'started', 'succeeded'])

    async def test_wrap_around_fallback_tries_primary_when_sticky_backup_fails(self):
        clock = [0]
        a = Candidate('a', [unavailable()])
        b = Candidate('b', [ModelReply(text='b-ok'), unavailable()])
        model = FallbackModel([a, b], cooldown=300, clock=lambda: clock[0])
        # Turn 1: primary fails -> sticky on b
        self.assertEqual((await self.recover(model)).text, 'b-ok')
        self.assertEqual(model.snapshot()['fallback']['active'], 'b')
        # Turn 2 (within cooldown): b fails -> wraps around to untried primary a and recovers
        clock[0] = 10
        self.assertEqual((await self.recover(model)).text, 'a')
        self.assertEqual(model.snapshot()['fallback']['active'], 'a')
        self.assertIsNone(model.failed_at)

    async def test_request_local_mismatch_routes_turn_without_sticky_cooldown(self):
        clock = [0]
        a = Candidate('a', vision=False)
        b = Candidate('b', vision=True)
        model = FallbackModel([a, b], cooldown=300, clock=lambda: clock[0])
        img_req = ModelRequest('img', ({'role': 'user', 'content': {
            'text': 'look',
            'attachments': [{'projection': 'image', 'media_type': 'image/png', 'data': 'AA=='}],
        }},), ())
        reply1 = await recover_request(model, img_req, retries=0, timeout=1, emit=lambda *_: None)
        self.assertEqual(reply1.text, 'b')
        self.assertIsNone(model.failed_at)
        # Next turn (text-only, t=1 < cooldown) must immediately return to primary a.
        clock[0] = 1
        reply2 = await self.recover(model)
        self.assertEqual(reply2.text, 'a')
        self.assertEqual(len(a.requests), 1)

    async def test_tool_returned_image_triggers_capability_check_and_safe_metering(self):
        big_b64 = 'A' * 800_000  # ~600KB screenshot; must not inflate to ~200k tokens
        a = Candidate('a', vision=False, context_window=32000)
        b = Candidate('b', vision=True, context_window=32000)
        model = FallbackModel([a, b])
        req = ModelRequest('tool-img', (
            {'role': 'assistant', 'content': {'text': '', 'calls': [{'id': 'c1', 'name': 'read_image', 'args': {}}]}},
            {'role': 'tool', 'content': {
                'call_id': 'c1', 'state': 'succeeded',
                'result': {'ok': True, 'attachments': [
                    {'projection': 'image', 'media_type': 'image/png', 'data': big_b64, 'artifact_id': 'img1'},
                ]},
            }},
        ), ())
        reply = await recover_request(model, req, retries=0, timeout=1, emit=lambda *_: None)
        self.assertEqual(reply.text, 'b')
        self.assertEqual(len(a.requests), 0)
        self.assertEqual(len(b.requests), 1)

    async def test_non_availability_errors_and_cancellation_do_not_switch(self):
        for error in (ValueError('bug'), asyncio.CancelledError(),
                      ModelError('refused', category='refusal'),
                      ModelError('bad', category='invalid_request')):
            with self.subTest(error=type(error).__name__):
                a, b = Candidate('a', [error]), Candidate('b')
                with self.assertRaises(type(error)):
                    await self.recover(FallbackModel([a, b]))
                self.assertEqual(b.requests, [])

    async def test_recovery_deadline_cancels_candidate(self):
        cancelled = []
        async def blocked():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)
        a, b = Candidate('a', [unavailable()]), Candidate('b', [blocked])
        with self.assertRaises(ModelError) as caught:
            await self.recover(FallbackModel([a, b]), timeout=0.02)
        self.assertEqual(caught.exception.diagnostics['retry_exhausted'], 'recovery_timeout')
        self.assertEqual(cancelled, [True])

    async def test_capacity_is_checked_per_protocol_and_reserve(self):
        a = Candidate('a', context_window=2049, context_safety=1024, output_reserve=1024, max_tokens=1)
        b = Candidate('b', protocol='oai_responses')
        self.assertEqual((await self.recover(FallbackModel([a, b]))).text, 'b')
        self.assertEqual(a.requests, [])
        self.assertEqual(b.requests[0].messages[0]['content']['text'], 'original')

    async def test_authentication_failure_switches(self):
        a = Candidate('a', [ModelError('denied', category='authentication')])
        self.assertEqual((await self.recover(FallbackModel([a, Candidate('b')]))).text, 'b')

    async def test_worker_fallback_preserves_request_and_candidate_settings(self):
        from nova.context.note_builder import build_note as build
        primary = replace(resolved(), profile_id='first')
        secondary = replace(primary, profile_id='second', model_id='second-model',
                            protocol='oai_responses', max_tokens=512)
        envelope = {'profile': {'resolved': asdict(primary), 'window': primary.context_window,
                               'safety': primary.context_safety, 'fallback': [asdict(secondary)]},
                    'job': {'id': 'job', 'note_budget': 600, 'old_note': '', 'records': []}}
        seen = []
        class Adapter:
            def __init__(self, spec):
                self.spec = spec
                self.closed = False
                seen.append(self)
            async def generate(self, request):
                self.request = request
                if self.spec.profile_id == 'first':
                    raise unavailable()
                return ModelReply(text='note')
            async def aclose(self):
                self.closed = True
        with patch('nova.context.note_builder.make_adapter', Adapter):
            result = await build(envelope)
        self.assertEqual(result['note'], 'note')
        self.assertEqual(result['model'], 'second-model')
        self.assertEqual(seen[0].request, seen[1].request)
        self.assertEqual(seen[1].spec.max_tokens, 512)
        self.assertTrue(all(m.closed for m in seen))


class FallbackResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_tiered_cooldown_and_mark_success_resets_streak(self):
        from nova.core.errors import ModelError
        from nova.model.fallback import FallbackModel
        from nova.model.resolve import ResolvedModel

        now = [0.0]

        def make_cand(profile_id):
            spec = ResolvedModel(
                purpose='main', profile_id=profile_id, channel_id='c',
                model_id=profile_id, base_url='https://example.invalid/v1',
                driver='oai_chat', protocol='oai_chat', vision=True,
                timeout=15.0, read_timeout=60.0, context_window=32000,
                output_reserve=2000, context_safety=1000, generation_limit=8000,
                max_tokens=None, parameters={}, source='test',
            )

            class _Cand:
                def __init__(self, sp):
                    self.spec = sp
                    self.config = sp
                    self.client = None

                async def generate(self, req):
                    raise AssertionError('unexpected generate')

                async def aclose(self):
                    return None

                def snapshot(self):
                    return {'profile_id': self.spec.profile_id, 'model_id': self.spec.model_id}

            return _Cand(spec)

        fb = FallbackModel([make_cand('primary'), make_cand('backup')], cooldown=300, clock=lambda: now[0])
        fb.begin_recovery()
        first = fb.advance(ModelError('timeout', category='timeout', retryable=True))
        self.assertEqual(first, {'from_profile': 'primary', 'to_profile': 'backup', 'category': 'timeout'})
        self.assertEqual(fb._cooldown_until[0], 60.0)

        now[0] = 59.0
        fb.begin_recovery()
        self.assertEqual(fb.active, 1)

        now[0] = 60.0
        fb.begin_recovery()
        self.assertEqual(fb.active, 0)
        # Second consecutive failure escalates cooldown to the full 300s duration.
        fb.advance(ModelError('timeout', category='timeout', retryable=True))
        self.assertEqual(fb._cooldown_until[0], 360.0)

        now[0] = 360.0
        fb.begin_recovery()
        self.assertEqual(fb.active, 0)
        fb.mark_success()
        self.assertEqual(fb._streaks, {})

        now[0] = 400.0
        fb.begin_recovery()
        fb.advance(ModelError('timeout', category='timeout', retryable=True))
        self.assertEqual(fb._cooldown_until[0], 460.0)

        # Persistent auth outages use full cooldown even on streak == 1.
        fb2 = FallbackModel([make_cand('primary'), make_cand('backup')], cooldown=300, clock=lambda: now[0])
        now[0] = 100.0
        fb2.begin_recovery()
        fb2.advance(ModelError('denied', category='authentication', retryable=False))
        self.assertEqual(fb2._cooldown_until[0], 400.0)

    async def test_multi_round_wrap_skips_auth_blocked_primary(self):
        from unittest.mock import patch
        from nova.core.errors import ModelError
        from nova.model.fallback import FallbackModel
        from nova.model.resolve import ResolvedModel
        from nova.model.retry import recover_request
        from nova.core.types import ModelReply, ModelRequest

        def make_cand(profile_id, outcomes):
            spec = ResolvedModel(
                purpose='main', profile_id=profile_id, channel_id='c',
                model_id=profile_id, base_url='https://example.invalid/v1',
                driver='oai_chat', protocol='oai_chat', vision=True,
                timeout=15.0, read_timeout=60.0, context_window=32000,
                output_reserve=2000, context_safety=1000, generation_limit=8000,
                max_tokens=None, parameters={}, source='test',
            )

            class _Cand:
                def __init__(self):
                    self.spec = spec
                    self.config = spec
                    self.requests = []
                    self._outcomes = list(outcomes)

                async def generate(self, req):
                    self.requests.append(req)
                    item = self._outcomes.pop(0)
                    if isinstance(item, Exception):
                        raise item
                    return item

                async def aclose(self):
                    return None

                def snapshot(self):
                    return {'profile_id': self.spec.profile_id, 'model_id': self.spec.model_id}

            return _Cand()

        a = make_cand('a', [ModelError('bad key', category='authentication', retryable=False)])
        b = make_cand('b', [
            ModelError('blip', category='timeout', retryable=True),
            ModelReply(text='from-b'),
        ])
        c = make_cand('c', [
            ModelError('blip-1', category='timeout', retryable=True),
            ModelError('blip-2', category='timeout', retryable=True),
        ])
        fb = FallbackModel([a, b, c])
        events = []

        async def _no_sleep(_):
            return None

        req = ModelRequest(id='req-wrap', messages=({'role': 'user', 'content': {'text': 'hello'}},), tools=())
        with patch('nova.model.retry.asyncio.sleep', _no_sleep):
            reply = await recover_request(fb, req, retries=3, timeout=30.0, emit=lambda k, d: events.append((k, d)))
        self.assertEqual(reply.text, 'from-b')
        self.assertEqual(len(a.requests), 1)
        self.assertEqual(len(b.requests), 2)
        self.assertEqual(len(c.requests), 2)
        transitions = [(d['from_profile'], d['to_profile']) for k, d in events if k == 'fallback']
        self.assertEqual(transitions, [('a', 'b'), ('b', 'c'), ('c', 'b')])

    async def test_heterogeneous_window_preflight_and_effective_budget_preserve_meter(self):
        import tempfile
        from pathlib import Path
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        from nova.core.errors import ModelError
        from nova.model.fallback import FallbackModel
        from nova.model.resolve import ResolvedModel
        from nova.core.types import ModelRequest
        from nova.store.sqlite import Store

        def make_cand(profile_id, window, output, safety):
            spec = ResolvedModel(
                purpose='main', profile_id=profile_id, channel_id='c',
                model_id=profile_id, base_url='https://example.invalid/v1',
                driver='oai_chat', protocol='oai_chat', vision=True,
                timeout=15.0, read_timeout=60.0, context_window=window,
                output_reserve=output, context_safety=safety, generation_limit=output,
                max_tokens=None, parameters={}, source='test',
            )

            class _Cand:
                def __init__(self):
                    self.spec = spec
                    self.config = spec

                async def generate(self, req):
                    raise AssertionError('preflight should have rejected')

                async def aclose(self):
                    return None

                def snapshot(self):
                    return {'profile_id': self.spec.profile_id, 'model_id': self.spec.model_id}

            return _Cand()

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'state.db')
            try:
                session = store.create_session(Path(tmp))
                primary_budget = ContextBudget(
                    prepare=12000, trigger=40000, target=8000, note=500,
                    window=64000, output=4000, safety=2000,
                )
                cm = ContextManager(store, session, budget=primary_budget)
                cm._meter_scale = 1.4
                eff = cm.effective_budget(window=2000, output=200, safety=100)
                self.assertEqual(cm.budget.window, 64000)
                self.assertEqual(cm._meter_scale, 1.4)
                self.assertEqual(eff.window, 2000)
                self.assertLess(eff.trigger, 1700)
                self.assertLess(eff.note, eff.target)
                self.assertLess(eff.target, eff.prepare)
                self.assertLess(eff.prepare, eff.trigger)
            finally:
                store.close()

        fb = FallbackModel([
            make_cand('primary', 64000, 4000, 2000),
            make_cand('backup', 2000, 200, 100),
        ])
        fb.begin_recovery()
        fb.advance(ModelError('down', category='connection', retryable=True))
        big_req = ModelRequest(id='big', messages=({'role': 'user', 'content': {'text': 'x' * 12000}},), tools=())
        with self.assertRaises(ModelError) as ctx:
            await fb.generate(big_req)
        self.assertEqual(ctx.exception.category, 'context_window')
        self.assertEqual(ctx.exception.diagnostics, {
            'profile_id': 'backup',
            'candidate_window': 2000,
            'candidate_output_reserve': 200,
            'candidate_safety': 100,
            'candidate_capacity': 1700,
        })


class ConfigurationTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        self.assertEqual(parse_model_config(data()).fallback,
                         {'main': [], 'compaction': [], 'cooldown': 300})
        from nova.model.fallback import can_fallback
        self.assertTrue(can_fallback(ModelError('ctx', category='context_limit')))
        self.assertTrue(can_fallback(ModelError('ctx', category='context_window')))
        for fallback in ({'main': 'note'}, {'main': ['missing']},
                         {'main': ['note', 'note']}, {'cooldown': -1},
                         {'cooldown': True}, {'cooldown': float('inf')}, {'unknown': []}):
            with self.subTest(fallback=fallback), self.assertRaises(ModelConfigError):
                parse_model_config({**data(), 'fallback': fallback})

    def test_runtime_keeps_fallback_profile_settings_separate_from_cli(self):
        from nova.app import build_parser
        from nova.config import parse_args
        from nova.runtime import make_model
        cfg = data()
        cfg['models']['main'].update(max_tokens=16384, reasoning={
            'options': ['low', 'high'], 'default': 'low'})
        cfg['models']['note'].update(max_tokens=4096, timeout=7, read_timeout=45,
            reasoning={'options': ['low'], 'default': 'low'},
            parameters={'stream_usage': False})
        cfg['fallback'] = {'main': ['note'], 'cooldown': 12}
        with tempfile.TemporaryDirectory() as directory:
            path = write_config(directory, cfg)
            parser, model_parsers = build_parser()
            args = parse_args(parser, model_parsers, [
                '--home', directory, 'run', '--config-dir', str(path),
                '--max-tokens', '8192', '--reasoning-effort', 'high',
                '--timeout', '20', '--read-timeout', '90', '--context-safety', '100',
                '--usage', '--prompt', 'test'])
            model = make_model(args)
            main, fallback = [entry.spec for entry in model.models]
            self.assertEqual((main.max_tokens, main.reasoning_effort, main.timeout,
                              main.read_timeout, main.context_safety), (8192, 'high', 20, 90, 100))
            self.assertEqual((fallback.max_tokens, fallback.reasoning_effort, fallback.timeout,
                              fallback.read_timeout), (4096, 'low', 7, 45))
            self.assertNotEqual(fallback.context_safety, main.context_safety)
            self.assertTrue(main.parameters['stream_usage'])
            self.assertFalse(fallback.parameters['stream_usage'])

    def test_settings_directory_and_lazy_runtime(self):
        from nova.model.config_directory import load_config_directory
        from nova.runtime import make_model
        from types import SimpleNamespace
        config = {**data(), 'fallback': {'main': ['main', 'note'], 'compaction': ['note'], 'cooldown': 12}}
        with tempfile.TemporaryDirectory() as folder:
            root = write_config(folder, config)
            load_config_directory(root)
            args = SimpleNamespace(config_dir=str(root), cli_options=set(), main_model=None,
                                   tool_result_view='off')
            with patch('nova.model.adapters.make_adapter') as adapter:
                model = make_model(args)
                adapter.assert_not_called()
            self.assertEqual([m.spec.profile_id for m in model.models], ['main', 'note'])
            self.assertEqual(model.cooldown, 12)
            self.assertEqual(model.models[1].spec.max_tokens, 4096)
