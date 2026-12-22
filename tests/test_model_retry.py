"""Recovery tests use deterministic local models and HTTP fixtures only."""
import asyncio
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI
from nova.core.controller import Controller
from nova.core.types import ModelReply, ModelRequest, ToolCall
from nova.model.oai_chat import ModelError, OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
from nova.model.anthropic import AnthropicConfig, AnthropicModel
from nova.model.retry import recover_request, retry_after
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_events_preserve_terminal_provider_error(self):
        for category in ('rate_limit', 'authentication', 'timeout'):
            with self.subTest(category=category), tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
                class Model:
                    switched = False
                    async def generate(self, req):
                        raise ModelError('provider unavailable', category=category, retryable=False)
                    def advance(self, error):
                        if not self.switched:
                            self.switched = True
                            return {'from_profile': 'primary', 'to_profile': 'backup'}
                c = Controller(store, store.create_session(tmp), Model(), Registry([]))
                c.send('go'); await c.drain()
                reason = json.loads(store.run(c.last_run)['end_reason'])
                self.assertEqual(reason['category'], category)
                kinds = [r[0] for r in store.db.execute("SELECT kind FROM events WHERE kind LIKE 'model_retry_%' ORDER BY seq")]
                self.assertEqual(kinds, ['model_retry_fallback', 'model_retry_started', 'model_retry_failed'])

    async def test_event_failure_preserves_provider_category_and_stops(self):
        calls = []
        class Model:
            async def generate(self, req):
                calls.append(req)
                raise ModelError('provider unavailable', category='rate_limit', retryable=True)
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            c = Controller(store, store.create_session(tmp), Model(), Registry([]))
            with patch.object(store, 'model_retry_event', side_effect=ValueError('private event detail')):
                c.send('go'); await c.drain()
            reason = json.loads(store.run(c.last_run)['end_reason'])
            self.assertEqual(reason['category'], 'rate_limit')
            self.assertFalse(reason['retryable'])
            self.assertEqual(reason['recovery_event_failure'], 'ValueError')
            self.assertNotIn('private event detail', str(reason))
            self.assertEqual(len(calls), 1)
            self.assertEqual(store.run(c.last_run)['status'], 'failed')

    async def test_snapshot_retry_and_success(self):
        requests, events = [], []
        class Model:
            async def generate(self, req):
                requests.append(deepcopy(req))
                req.messages[0]['content'] = 'mutated by adapter'
                if len(requests) < 3:
                    raise ModelError('offline', category='transport', retryable=True)
                return ModelReply('done')
        request = ModelRequest('step', ({'role': 'user', 'content': 'original'},), ())
        with patch('nova.model.retry.random.uniform', return_value=0):
            reply = await recover_request(Model(), request, retries=3, timeout=1,
                                          emit=lambda state, kw: events.append((state, kw)))
        self.assertEqual(reply.text, 'done')
        self.assertEqual(requests, [request] * 3)
        self.assertEqual([s for s, _ in events], ['scheduled', 'started', 'scheduled', 'started', 'succeeded'])

    async def test_limits_and_nonretryable(self):
        for retryable, retries, expected in [(True, 3, 4), (True, 0, 1), (False, 3, 1)]:
            calls, events = [], []
            class Model:
                async def generate(self, req):
                    calls.append(req)
                    raise ModelError('failed', category='transport', retryable=retryable)
            with patch('nova.model.retry.random.uniform', return_value=0):
                with self.assertRaises(ModelError):
                    await recover_request(Model(), ModelRequest('s', (), ()), retries=retries,
                                          timeout=1, emit=lambda s, kw: events.append(s))
            self.assertEqual(len(calls), expected)
            self.assertEqual(events[-1:] if retryable and retries else events,
                             ['exhausted'] if retryable and retries else [])

    async def test_retry_after_exceeds_budget_without_waiting(self):
        events = []
        class Model:
            async def generate(self, req):
                raise ModelError('busy', retryable=True, retry_after=120)
        with self.assertRaises(ModelError):
            await recover_request(Model(), ModelRequest('s', (), ()), retries=3, timeout=1,
                                  emit=lambda s, kw: events.append((s, kw)))
        self.assertEqual(events[0][0], 'exhausted')
        self.assertEqual(events[0][1]['retry_after'], 120.0)
        self.assertEqual(retry_after({'retry-after': '3'}), 3)
        for value in ('nan', 'inf', 'bad'):
            self.assertIsNone(retry_after({'retry-after': value}))
        self.assertEqual(retry_after({'retry-after': 'Thu, 01 Jan 1970 00:00:00 GMT'}), 0)

    async def test_retry_deadline_cancels_inflight(self):
        calls, events, closed = [], [], []
        class Model:
            async def generate(self, req):
                calls.append(req)
                if len(calls) == 1:
                    raise ModelError('offline', retryable=True)
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.append(True)
        with patch('nova.model.retry.random.uniform', return_value=0):
            with self.assertRaises(ModelError):
                await recover_request(Model(), ModelRequest('s', (), ()), retries=3, timeout=.02,
                                      emit=lambda s, kw: events.append((s, kw)))
        self.assertEqual(len(calls), 2)
        self.assertEqual(closed, [True])
        self.assertEqual(events[-1][1]['reason'], 'recovery_timeout')

    async def test_controller_tools_not_replayed_and_events_persist(self):
        effects, requests, progress = [], [], []
        class Model:
            async def generate(self, req):
                requests.append(req)
                if len(requests) == 1:
                    return ModelReply(calls=(ToolCall('call1', 'effect', {}),))
                if len(requests) == 2:
                    raise ModelError('offline', category='transport', retryable=True)
                return ModelReply('done')
        async def effect(args, ctx):
            effects.append(True)
            return {'result': 'durable_result'}
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            c = Controller(store, store.create_session(tmp), Model(),
                           Registry([Tool('effect', effect)]), on_progress=progress.append)
            with patch('nova.model.retry.random.uniform', return_value=0):
                c.send('go'); await c.drain()
            self.assertEqual(store.run(c.last_run)['status'], 'completed')
            self.assertEqual(effects, [True])
            self.assertEqual(requests[1], requests[2])
            self.assertIn('durable_result', str(requests[2]))
            rows = store.db.execute("SELECT kind FROM events WHERE kind LIKE 'model_retry_%' ORDER BY seq").fetchall()
            self.assertEqual([row[0].removeprefix('model_retry_') for row in rows], ['scheduled', 'started', 'succeeded'])
            self.assertEqual(len(progress), 3)

    async def test_stop_and_steer_cancel_wait(self):
        for mode in ('stop', 'steer'):
            calls, ready = [], asyncio.Event()
            class Model:
                async def generate(self, req):
                    calls.append(req)
                    if len(calls) == 1:
                        raise ModelError('offline', category='transport', retryable=True, retry_after=30)
                    return ModelReply('corrected')
            with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
                c = Controller(store, store.create_session(tmp), Model(), Registry([]),
                               on_progress=lambda e: ready.set())
                c.send('original')
                task = asyncio.create_task(c.drain())
                await asyncio.wait_for(ready.wait(), 1)
                if mode == 'stop':
                    c.stop()
                else:
                    c.send('new direction', steer=True)
                await asyncio.wait_for(task, 1)
                self.assertEqual(len(calls), 1 if mode == 'stop' else 2)
                if mode == 'steer':
                    self.assertIn('new direction', str(calls[-1]))
                states = [row[0].removeprefix('model_retry_') for row in store.db.execute(
                    "SELECT kind FROM events WHERE kind LIKE 'model_retry_%' ORDER BY seq")]
                self.assertEqual(states, ['scheduled', 'cancelled'])

    async def test_three_protocol_http_and_clean_eof_recovery(self):
        for protocol in ('chat', 'responses', 'anthropic'):
            for failure in ('http', 'eof'):
                calls = []
                def handler(request):
                    calls.append(json.loads(request.content))
                    if len(calls) == 1:
                        if failure == 'http':
                            return httpx.Response(503, json={'error': {'message': 'private'}},
                                                  headers={'retry-after': '0'})
                        return httpx.Response(200, content=b'', headers={'content-type':'text/event-stream'})
                    if protocol == 'chat':
                        events = [{'id':'x','object':'chat.completion.chunk','created':1,'model':'fixture',
                                   'choices':[{'index':0,'delta':{'content':'done'},'finish_reason':'stop'}]}]
                    elif protocol == 'responses':
                        events = [{'type':'response.completed', 'response':{'id':'r','status':'completed',
                                   'output':[{'id':'m','type':'message','role':'assistant','status':'completed',
                                              'content':[{'type':'output_text','text':'done'}]}]}}]
                    else:
                        events = [{'type':'message_start','message':{'content':[]}},
                                  {'type':'content_block_start','index':0,'content_block':{'type':'text','text':'done'}},
                                  {'type':'content_block_stop','index':0},
                                  {'type':'message_delta','delta':{'stop_reason':'end_turn'}},
                                  {'type':'message_stop'}]
                    return httpx.Response(200, text=''.join('data: '+json.dumps(e)+'\n\n' for e in events),
                                          headers={'content-type':'text/event-stream'})
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    if protocol == 'anthropic':
                        model = AnthropicModel(AnthropicConfig(model='fixture', base_url='https://fixture.invalid/v1',
                                                              parameters={'stream':True}), client=client)
                    else:
                        sdk = AsyncOpenAI(api_key='fixture', base_url='https://fixture.invalid/v1',
                                          max_retries=0, http_client=client)
                        config, cls = ((OAIChatConfig, OAIChatModel) if protocol == 'chat'
                                       else (OAIResponsesConfig, OAIResponsesModel))
                        model = cls(config('fixture', 'https://fixture.invalid/v1', parameters={'stream':True}), client=sdk)
                    with patch('nova.model.retry.random.uniform', return_value=0):
                        reply = await recover_request(model, ModelRequest('s', ({'role':'user','content':'hi'},), ()),
                                                      retries=3, timeout=2, emit=lambda *a, **k: None)
                    self.assertEqual(reply.text, 'done', (protocol, failure))
                    self.assertEqual(calls[0], calls[1], (protocol, failure))



class FallbackControllerResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_controller_emits_fallback_progress_and_recovers_heterogeneous_window(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        from nova.core.controller import Controller
        from nova.core.errors import ModelError
        from nova.model.fallback import FallbackModel
        from nova.model.resolve import ResolvedModel
        from nova.core.types import ModelReply
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry

        def make_cand(profile_id, window, output, safety, outcomes):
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
                    self.outcomes = list(outcomes)

                async def generate(self, req):
                    item = self.outcomes.pop(0)
                    if isinstance(item, Exception):
                        raise item
                    return item

                async def aclose(self):
                    return None

                def snapshot(self):
                    return {'profile_id': self.spec.profile_id, 'model_id': self.spec.model_id}

            return _Cand()

        class _FakeBuilder:
            def __init__(self):
                self.calls = []

            async def build(self, job):
                self.calls.append(job)
                return {'job_id': job['id'], 'note': 'Prior context summarized cleanly.'}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / 'state.db')
            try:
                session = store.create_session(root)
                primary = make_cand('primary', 64000, 4000, 2000, [
                    ModelReply(text='turn-1 ' + ('a' * 8000)),
                    ModelError('reset-1', category='connection', retryable=True),
                    ModelError('reset-2', category='connection', retryable=True),
                ])
                backup = make_cand('backup', 2000, 200, 100, [
                    ModelReply(text='recovered-small-window'),
                ])
                fb = FallbackModel([primary, backup])
                budget = ContextBudget(
                    prepare=12000, trigger=40000, target=8000, note=500,
                    window=64000, output=4000, safety=2000,
                )
                builder = _FakeBuilder()
                cm = ContextManager(store, session, builder=builder, budget=budget)
                cm._meter_scale = 1.25
                progress = []
                live_states = []
                ctrl = Controller(
                    store, session, fb, Registry(), approval_mode='auto',
                    context_manager=cm, on_progress=progress.append, model_retries=3,
                )
                orig_live = ctrl._live

                def record_live(value):
                    live_states.append(value)
                    orig_live(value)

                ctrl._live = record_live

                async def _no_sleep(_):
                    return None

                with patch('nova.model.retry.asyncio.sleep', _no_sleep):
                    ctrl.send('first large turn')
                    await ctrl.drain()
                    self.assertEqual(
                        store.db.execute(
                            'SELECT status FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                            (session,),
                        ).fetchone()['status'],
                        'completed',
                    )

                    ctrl.send('second turn triggers fallback and compact')
                    await ctrl.drain()
                    self.assertEqual(
                        store.db.execute(
                            'SELECT status FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                            (session,),
                        ).fetchone()['status'],
                        'completed',
                    )

                self.assertIn('Model fallback (connection): primary -> backup', [p.text for p in progress])
                self.assertTrue(any(
                    isinstance(v, dict) and v.get('phase') == 'retry'
                    and v.get('category') == 'connection'
                    and v.get('from_profile') == 'primary' and v.get('to_profile') == 'backup'
                    for v in live_states
                ))
                self.assertTrue(builder.calls)
                self.assertEqual(cm.budget.window, 64000)
                self.assertEqual(cm._meter_scale, 1.25)
                last_msg = store.messages(ctrl.last_run)[-1]['content']['text']
                self.assertEqual(last_msg, 'recovered-small-window')
            finally:
                store.close()
