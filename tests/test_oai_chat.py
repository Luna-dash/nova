"""Exercise the real OpenAI SDK against local HTTP fixtures; never contact a provider."""
import asyncio
from dataclasses import asdict
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from nova.core.controller import Controller
from nova.core.types import ModelRequest, ToolResult
from nova.model.oai_chat import OAIChatModel, OAIChatConfig, ModelError, messages_for_chat
from nova.model.context_optimizer import ContextOptimizer, prepare_model_request
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


def chunk(delta=None, finish=None):
    return {'id': 'chat-test', 'object': 'chat.completion.chunk', 'created': 0,
            'model': 'local-test', 'choices': [{'index': 0, 'delta': delta or {},
                                              'finish_reason': finish}]}


def tc(index, id, name, arguments):
    return {'index': index, 'id': id, 'type': 'function',
            'function': {'name': name, 'arguments': arguments}}


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, events, *, error=None, wait=False):
        self.events, self.error, self.wait = events, error, wait
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        for event in self.events:
            yield ('data: ' + json.dumps(event) + '\n\n').encode()
        if self.error:
            raise self.error
        if self.wait:
            self.waiting.set()
            await asyncio.Event().wait()
        else:
            yield b'data: [DONE]\n\n'

    async def aclose(self):
        self.closed = True


class OAIChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []
        self.requests = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()

    def model(self, *streams):
        pending = iter(streams)
        async def handle(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, stream=next(pending))
        client = AsyncOpenAI(api_key='local-test-not-a-key', base_url='https://local.invalid/v1',
                             max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        self.clients.append(client)
        return OAIChatModel(OAIChatConfig(model='local-test'), client=client)

    async def test_text_stream_and_usage(self):
        stream = BytesStream([chunk({'content': 'hel'}), chunk({'content': 'lo'}, 'stop'),
                              {'id': 'chat-test', 'choices': [], 'usage': {'prompt_tokens': 3,
                               'completion_tokens': 2, 'total_tokens': 5}}])
        model = self.model(stream)
        reply = await model.generate(ModelRequest('r', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.text, 'hello')
        self.assertEqual(reply.usage['total_tokens'], 5)
        self.assertTrue(stream.closed)
        self.assertNotIn('tools', self.requests[0])
        self.assertEqual(self.requests[0]['messages'], [{'role': 'user', 'content': 'hi'}])

    async def test_prepared_request_is_sent_without_a_second_projection(self):
        class CountingOptimizer(ContextOptimizer):
            def __init__(self):
                super().__init__(tool_result_view='compact')
                self.calls = 0

            def prepare(self, messages):
                self.calls += 1
                return super().prepare(messages)

        optimizer = CountingOptimizer()
        model = self.model(BytesStream([chunk({'content': 'ok'}, 'stop')]))
        history = (
            {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'call-1', 'name': 'effect', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'call-1', 'state': 'succeeded',
                                         'result': {'text': 'hello', 'n': 2}}},
            {'role': 'user', 'content': 'next'},
        )
        prepared = prepare_model_request(ModelRequest('r', history, ()), optimizer=optimizer)
        await model.generate(prepared)
        self.assertEqual(optimizer.calls, 1)
        self.assertEqual(self.requests[0]['messages'],
                         messages_for_chat(prepared.messages, 'off'))
        self.assertEqual(prepared.context_projection['phase'], 'final_request')

    async def test_deepseek_thinking_stream_and_tool_replay(self):
        first = BytesStream([
            chunk({'reasoning_content': 'chain', 'tool_calls': [
                tc(0, 'call-deepseek', 'echo', '{"text":"hello"}')]}),
            chunk(finish='tool_calls')])
        second = BytesStream([chunk({'content': 'done'}, 'stop')])

        async def handle(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, stream=first if len(self.requests) == 1 else second)

        client = AsyncOpenAI(api_key='local-test-not-a-key', base_url='https://local.invalid/v1',
            max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        self.clients.append(client)
        model = OAIChatModel(OAIChatConfig(model='deepseek-flash', parameters={
            'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'}), client=client)
        reply = await model.generate(ModelRequest('one', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.metadata['reasoning_content'], 'chain')
        self.assertEqual(reply.calls[0].args, {'text': 'hello'})

        history = ({'role': 'assistant', 'content': asdict(reply)},
                   {'role': 'tool', 'content': {'call_id': 'call-deepseek', 'result': 'hello'}})
        await model.generate(ModelRequest('two', history, ()))
        self.assertEqual([body['thinking'] for body in self.requests],
                         [{'type': 'enabled'}, {'type': 'enabled'}])
        self.assertEqual([body['reasoning_effort'] for body in self.requests], ['high', 'high'])
        assistant = self.requests[1]['messages'][0]
        self.assertEqual(assistant['reasoning_content'], 'chain')
        self.assertEqual(assistant['tool_calls'][0]['id'], 'call-deepseek')

    async def test_bad_json_is_single_item_error_and_raw_history_is_replayed(self):
        raw = '{"n":'
        first = BytesStream([chunk({'reasoning_content': 'local thinking', 'tool_calls': [
            tc(0, 'a', 'effect', '{"n":1}'), tc(1, 'b', 'effect', raw),
            tc(2, 'c', 'effect', '{"n":3}')]}), chunk(finish='tool_calls')])
        second = BytesStream([chunk({'tool_calls': [tc(0, 'd', 'effect', '{"n":2}')]}),
                              chunk(finish='tool_calls')])
        third = BytesStream([chunk({'content': 'done'}, 'stop')])
        model = self.model(first, second, third)
        effects = []
        async def effect(args, ctx):
            effects.append(args['n'])
            return {'n': args['n']}
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            tools = Registry([Tool('effect', effect, schema={'type': 'object',
                'properties': {'n': {'type': 'integer'}}, 'required': ['n']})])
            session = store.create_session(tmp)
            controller = Controller(store, session, model, tools)
            controller.send('go')
            await controller.drain()
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            self.assertEqual(effects, [1, 3, 2])
            self.assertEqual([c['state'] for c in store.calls(controller.last_run)],
                             ['succeeded', 'not_started', 'succeeded', 'succeeded'])
            assistant = next(m for m in self.requests[1]['messages'] if m['role'] == 'assistant')
            self.assertEqual(assistant['tool_calls'][1]['function']['arguments'], raw)
            self.assertEqual(assistant['reasoning_content'], 'local thinking')
            failed = next(m for m in self.requests[1]['messages'] if m.get('tool_call_id') == 'b')
            self.assertIn('invalid_arguments', failed['content'])
            self.assertTrue(all(s.closed for s in [first, second, third]))

    async def test_repeated_tool_identity_is_not_concatenated(self):
        first = BytesStream([
            chunk({'tool_calls': [tc(0, 'call_a', 'effect', '')]}),
            chunk({'tool_calls': [tc(0, 'call_a', 'effect', '{"n":1}')]}),
            chunk({'tool_calls': [tc(1, 'call_b', 'effect', '')]}),
            chunk({'tool_calls': [tc(1, 'call_b', 'effect', '{"n":2}')]}),
            chunk(finish='tool_calls')])
        second = BytesStream([chunk({'content': 'done'}, 'stop')])
        model = self.model(first, second)
        effects = []
        async def effect(args, ctx):
            effects.append(args['n'])
            return {'n': args['n']}
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            tools = Registry([Tool('effect', effect, schema={'type': 'object',
                'properties': {'n': {'type': 'integer'}}, 'required': ['n']})])
            controller = Controller(store, store.create_session(tmp), model, tools)
            controller.send('go')
            await controller.drain()
            self.assertEqual(effects, [1, 2])
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            messages = self.requests[1]['messages']
            assistant = next(m for m in messages if m['role'] == 'assistant')
            self.assertEqual([c['id'] for c in assistant['tool_calls']], ['call_a', 'call_b'])
            self.assertEqual([m['tool_call_id'] for m in messages if m['role'] == 'tool'],
                             ['call_a', 'call_b'])
        self.assertTrue(first.closed and second.closed)

    async def test_identity_fragments_and_repeated_argument_fragments(self):
        stream = BytesStream([
            chunk({'tool_calls': [tc(0, 'call_', 'ef', '{"s":"')]}),
            chunk({'tool_calls': [tc(0, 'a', 'fect', 'x')]}),
            chunk({'tool_calls': [tc(0, None, None, 'x')]}),
            chunk({'tool_calls': [tc(0, None, None, '"}')]}),
            chunk(finish='tool_calls')])
        reply = await self.model(stream).generate(ModelRequest('r', (), ()))
        self.assertEqual(reply.calls[0].id, 'call_a')
        self.assertEqual(reply.calls[0].name, 'effect')
        self.assertEqual(reply.calls[0].args, {'s': 'xx'})

    async def test_partial_or_unsafe_terminal_never_returns_calls(self):
        for finish in [None, 'length', 'content_filter', 'stop', 'unexpected']:
            with self.subTest(finish=finish):
                events = [chunk({'tool_calls': [tc(0, 'a', 'effect', '{}')]})]
                if finish is not None:
                    events.append(chunk(finish=finish))
                stream = BytesStream(events)
                model = self.model(stream)
                with self.assertRaises(ModelError):
                    await model.generate(ModelRequest('r', (), ()))
                self.assertTrue(stream.closed)

    async def test_terminal_failure_diagnostics_stream_and_nonstream(self):
        cases = [('length', 'output_limit', 'length', 'max_tokens'),
                 ('content_filter', 'content_filter', 'content_filter', 'filtered'),
                 (None, 'protocol', None, 'terminal'),
                 ('PRIVATE_REASON\nSECRET', 'protocol', 'unrecognized', 'unrecognized')]
        for streaming in (True, False):
            for finish, category, safe_reason, hint in cases:
                with self.subTest(streaming=streaming, finish=finish):
                    if streaming:
                        stream = BytesStream([chunk({'content': 'PRIVATE_PARTIAL', 'tool_calls': [
                            tc(0, 'a', 'effect', '{}')]}), chunk(finish=finish)])
                        model = self.model(stream)
                    else:
                        async def handle(request):
                            return httpx.Response(200, json={
                                'id': 'local', 'object': 'chat.completion', 'created': 0, 'model': 'fixture',
                                'choices': [{'index': 0, 'finish_reason': finish, 'message': {
                                    'role': 'assistant', 'content': 'PRIVATE_PARTIAL', 'tool_calls': [{
                                        'id': 'a', 'type': 'function',
                                        'function': {'name': 'effect', 'arguments': '{}'}}]}}]})
                        client = AsyncOpenAI(api_key='fixture', max_retries=0,
                            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
                        self.clients.append(client)
                        model = OAIChatModel(OAIChatConfig('fixture', parameters={'stream': False}), client=client)
                    with self.assertRaises(ModelError) as caught:
                        await model.generate(ModelRequest('r', (), ()))
                    error = caught.exception
                    incomplete = streaming and finish is None
                    self.assertEqual((error.category, error.retryable),
                                     ("stream_incomplete" if incomplete else category, incomplete))
                    self.assertEqual(error.diagnostics['finish_reason'], safe_reason)
                    self.assertIn(hint, str(error))
                    self.assertNotIn('SECRET', str(error))
                    self.assertNotIn('PRIVATE_PARTIAL', str(error))
                    if streaming:
                        self.assertTrue(stream.closed)

    async def test_failure_is_durable_visible_and_does_not_replay_prior_tool(self):
        from nova.chat import Display
        for prior_tool in (False, True):
            with self.subTest(prior_tool=prior_tool):
                streams = ([BytesStream([chunk({'tool_calls': [tc(0, 'ok', 'effect', '{}')]}),
                                        chunk(finish='tool_calls')])] if prior_tool else [])
                streams += [BytesStream([chunk({'tool_calls': [tc(0, 'partial', 'effect', '{}')]}),
                                         chunk(finish='length')]),
                            BytesStream([chunk({'tool_calls': [tc(0, 'partial2', 'effect', '{}')]}),
                                         chunk(finish='length')]),
                            BytesStream([chunk({'content': 'continued'}, 'stop')])]
                requests = []
                async def handle(request):
                    requests.append(json.loads(request.content))
                    return httpx.Response(200, stream=streams[len(requests) - 1])
                client = AsyncOpenAI(api_key='fixture', max_retries=0,
                    http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
                self.clients.append(client)
                model = OAIChatModel(OAIChatConfig('fixture'), client=client)
                with tempfile.TemporaryDirectory() as directory:
                    store = Store(Path(directory) / 'state.db')
                    try:
                        session = store.create_session(directory)
                        effects = []
                        async def effect(args, context):
                            effects.append('executed')
                            return ToolResult({'ok': True}, effect='confirmed')
                        tool = Tool('effect', effect, schema={'type': 'object', 'properties': {},
                                    'additionalProperties': False})
                        controller = Controller(store, session, model, Registry([tool]))
                        controller.send('work')
                        await controller.drain()
                        failed = controller.last_run
                        self.assertEqual(store.run(failed)['status'], 'failed')
                        reason = json.loads(store.run(failed)['end_reason'])
                        self.assertEqual(reason['category'], 'output_limit')
                        self.assertEqual(reason['finish_reason'], 'length')
                        self.assertEqual(reason['response_tools_dispatched'], 0)
                        self.assertEqual(reason['run_tool_dispatch_intents'], int(prior_tool))
                        self.assertTrue(controller.paused)
                        self.assertEqual(len(requests), 2 + int(prior_tool))
                        self.assertEqual(len(store.calls(failed)), int(prior_tool))
                        output = []
                        display = Display(store, session, output.append)
                        display.seq = 0
                        display.flush()
                        self.assertIn('max_tokens', '\n'.join(output))
                        self.assertIn('response_tools_dispatched', '\n'.join(output))
                        # Reopen persistence, then explicitly send a new instruction.
                        store.close()
                        store = Store(Path(directory) / 'state.db')
                        self.assertEqual(json.loads(store.run(failed)['end_reason']), reason)
                        controller = Controller(store, session, model, Registry([tool]))
                        controller.send('continue')
                        await controller.drain()
                        self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                        self.assertEqual(len(effects), int(prior_tool))
                        self.assertEqual(len(requests), 3 + int(prior_tool))
                    finally:
                        store.close()

    async def test_output_limit_recovers_once_with_transient_notice(self):
        streams = [
            BytesStream([chunk({'tool_calls': [tc(0, 'partial', 'effect', '{}')]}), chunk(finish='length')]),
            BytesStream([chunk({'content': 'concise final answer'}, 'stop')]),
        ]
        requests = []
        async def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, stream=streams[len(requests) - 1])
        client = AsyncOpenAI(api_key='fixture', max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        self.clients.append(client)
        model = OAIChatModel(OAIChatConfig('fixture'), client=client)
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            effects = []
            async def effect(args, context):
                effects.append('executed')
                return ToolResult({'ok': True}, effect='confirmed')
            tool = Tool('effect', effect, schema={'type': 'object', 'properties': {}, 'additionalProperties': False})
            controller = Controller(store, session, model, Registry([tool]))
            controller.send('work')
            await controller.drain()
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            self.assertEqual(effects, [])
            self.assertEqual(len(requests), 2)
            # Retry request carries transient concise-output notice without persisting it into messages table.
            self.assertIn('单次输出上限', json.dumps(requests[1]['messages'], ensure_ascii=False))
            self.assertNotIn('单次输出上限', json.dumps(store.messages(controller.last_run), ensure_ascii=False))
            ev_kinds = [row[0] for row in store.db.execute(
                'SELECT kind FROM events WHERE run_id=?', (controller.last_run,)).fetchall()]
            self.assertIn('output_limit_recovery', ev_kinds)

    async def test_duplicate_ids_rejected_and_connection_closed(self):
        stream = BytesStream([chunk({'tool_calls': [tc(0, 'same', 'x', '{}'),
                                                   tc(1, 'same', 'y', '{}')]}), chunk(finish='tool_calls')])
        with self.assertRaises(ModelError):
            await self.model(stream).generate(ModelRequest('r', (), ()))
        self.assertTrue(stream.closed)

    async def test_cancel_closes_stream_without_exposing_partial_calls(self):
        stream = BytesStream([chunk({'tool_calls': [tc(0, 'a', 'x', '{}')]})], wait=True)
        task = asyncio.create_task(self.model(stream).generate(ModelRequest('r', (), ())))
        await asyncio.wait_for(stream.waiting.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)

    async def test_strict_argument_parser(self):
        from nova.model.oai_chat import parse_arguments
        for raw in ['', '[]', 'null', '{"a":1,"a":2}', '{"n":NaN}',
                    '{"n":Infinity}', '{"n":1e999}', '{"nested":{"x":-Infinity}}']:
            with self.subTest(raw=raw):
                args, error = parse_arguments(raw)
                self.assertEqual(args, {})
                self.assertTrue(error)
        self.assertEqual(parse_arguments('{"n":1,"s":"中文"}'), ({'n': 1, 's': '中文'}, None))

    async def test_read_timeout_closes_stream(self):
        from dataclasses import replace
        stream = BytesStream([], error=httpx.ReadTimeout("idle"))
        model = self.model(stream)
        model.config = replace(model.config, read_timeout=0.5)
        with self.assertRaises(ModelError):
            await model.generate(ModelRequest('r', (), ()))
        self.assertTrue(stream.closed)

    async def test_malformed_protocol_envelopes_rejected(self):
        batches = [
            [chunk({'tool_calls': [tc(1, 'a', 'x', '{}')]}), chunk(finish='tool_calls')],
            [chunk({'tool_calls': [tc(0, '', 'x', '{}')]}), chunk(finish='tool_calls')],
            [chunk({'tool_calls': [tc(0, 'a', 'bad name', '{}')]}), chunk(finish='tool_calls')],
            [chunk(finish='stop'), chunk({'content': 'late'})],
            [chunk(finish='tool_calls')],
            [chunk({'tool_calls': [tc(0, 'a', 'x', 'a' * 100001)]})],
        ]
        for events in batches:
            with self.subTest(events=str(events)[:150]):
                stream = BytesStream(events)
                with self.assertRaises(ModelError):
                    await self.model(stream).generate(ModelRequest('r', (), ()))
                self.assertTrue(stream.closed)

    async def test_transport_error_closes_stream(self):
        stream = BytesStream([chunk({'tool_calls': [tc(0, 'a', 'x', '{}')]})],
                             error=httpx.ReadError('fixture disconnect'))
        with self.assertRaises(ModelError):
            await self.model(stream).generate(ModelRequest('r', (), ()))
        self.assertTrue(stream.closed)


    async def test_http_errors_are_classified_without_provider_body(self):
        for status, category, retryable in [(401, 'authentication', False), (429, 'rate_limit', True),
                                           (503, 'server', True), (400, 'request', False)]:
            async def handle(request):
                return httpx.Response(status, json={'error': {'message': 'DO_NOT_PERSIST'}})
            client = AsyncOpenAI(api_key='fixture', max_retries=0,
                                 http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
            self.clients.append(client)
            model = OAIChatModel(OAIChatConfig('fixture'), client=client)
            with self.assertRaises(ModelError) as caught:
                await model.generate(ModelRequest('r', (), ()))
            self.assertEqual(caught.exception.category, category)
            self.assertEqual(caught.exception.retryable, retryable)
            self.assertNotIn('DO_NOT_PERSIST', str(caught.exception))

    async def test_optional_generation_cap_and_reasoning_separation(self):
        for cap in (None, 8192):
            with self.subTest(cap=cap):
                stream = BytesStream([chunk({'reasoning_content': 'internal reasoning'}),
                                      chunk({'content': 'note only'}), chunk(finish='stop')])
                model = self.model(stream)
                model.config = OAIChatConfig('fixture', max_tokens=cap)
                reply = await model.generate(ModelRequest('r', (), ()))
                body = self.requests[-1]
                if cap is None:
                    self.assertNotIn('max_tokens', body)
                    self.assertNotIn('max_completion_tokens', body)
                else:
                    self.assertEqual(body['max_tokens'], cap)
                self.assertEqual(reply.text, 'note only')
                self.assertEqual(reply.metadata['reasoning_content'], 'internal reasoning')

    async def test_configuration_snapshot_excludes_credentials(self):
        model = self.model(BytesStream([chunk({'content': 'ok'}), chunk(finish='stop')]))
        model.config = OAIChatConfig('fixture', base_url='https://user:SECRET@example.com/v1?key=SECRET')
        model.client.base_url = 'https://user:SECRET@example.com/v1?key=SECRET'
        snapshot = model.snapshot()
        self.assertNotIn('SECRET', json.dumps(snapshot))
        self.assertEqual(snapshot['model'], 'fixture')
        self.assertEqual(snapshot['adapter'], 'oai_chat')
        self.assertEqual(snapshot['endpoint_origin'], 'https://example.com:443')
