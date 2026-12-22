"""Real SDK fault matrix: synthetic keys, mocked HTTP and loopback only."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from nova.core.controller import Controller
from nova.core.types import ModelRequest
from nova.model.oai_chat import ModelError, OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool
from test_oai_chat import BytesStream, chunk, tc
from test_oai_responses import terminal, message, call


class TransportFaultTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()

    def model(self, protocol, outcomes, timeout=2):
        requests = []
        async def handle(request):
            requests.append(json.loads(request.content))
            outcome = outcomes[len(requests) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            if isinstance(outcome, int):
                return httpx.Response(outcome, request=request, headers={'Retry-After': '1'},
                    json={'error': {'message': 'SECRET_SENTINEL do not persist'}})
            return httpx.Response(200, request=request,
                headers={'content-type': 'text/event-stream'}, stream=outcome)
        client = AsyncOpenAI(api_key='synthetic-only', base_url='https://local.invalid/v1',
            max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        self.clients.append(client)
        config, adapter = ((OAIChatConfig, OAIChatModel) if protocol == 'chat'
                           else (OAIResponsesConfig, OAIResponsesModel))
        return adapter(config('fixture', timeout=timeout), client=client), requests

    def events(self, protocol, kind):
        if protocol == 'chat':
            if kind == 'text': return [chunk({'content': 'PARTIAL_SENTINEL'})]
            if kind == 'partial_call': return [chunk({'tool_calls': [tc(0, 'c1', 'effect', '{"n":')]})]
            if kind == 'call': return [chunk({'tool_calls': [tc(0, 'c1', 'effect', '{"n":1}')]}), chunk(finish='tool_calls')]
            return [chunk({'content': 'done'}, 'stop')]
        if kind == 'text': return [{'type': 'response.output_text.delta', 'delta': 'PARTIAL_SENTINEL'}]
        if kind == 'partial_call': return [{'type': 'response.function_call_arguments.delta', 'item_id': 'i1', 'delta': '{"n":'}]
        if kind == 'call': return [terminal(output=[call('i1', 'c1', arguments='{"n":1}')])]
        return [terminal(output=[message('done')])]

    async def test_http_matrix_classification_redaction_no_retry(self):
        for protocol in ('chat', 'responses'):
            for code, category, retryable in [(400,'request',False),(401,'authentication',False),
                    (403,'authentication',False),(429,'rate_limit',True),(500,'server',True),(503,'server',True)]:
                with self.subTest(protocol=protocol, status=code):
                    model, requests = self.model(protocol, [code])
                    with self.assertRaises(ModelError) as caught:
                        await model.generate(ModelRequest('r', (), ()))
                    self.assertEqual((caught.exception.category, caught.exception.retryable), (category,retryable))
                    self.assertNotIn('SECRET_SENTINEL', str(caught.exception))
                    self.assertEqual(len(requests), 1)

    async def test_connect_and_stream_errors_classified(self):
        for protocol in ('chat', 'responses'):
            for error_type, category in [(httpx.ConnectError,'connection'),(httpx.ConnectTimeout,'timeout'),
                    (httpx.ReadError,'connection'),(httpx.RemoteProtocolError,'connection'),(httpx.ReadTimeout,'timeout')]:
                for phase in ('connect', 'stream'):
                    with self.subTest(protocol=protocol, error=error_type.__name__, phase=phase):
                        error = error_type('SECRET_SENTINEL')
                        stream = BytesStream(self.events(protocol, 'text'), error=error)
                        model, requests = self.model(protocol, [error if phase == 'connect' else stream])
                        with self.assertRaises(ModelError) as caught:
                            await model.generate(ModelRequest('r', (), ()))
                        self.assertEqual((caught.exception.category, caught.exception.retryable), (category,True))
                        self.assertNotIn('SECRET_SENTINEL', str(caught.exception))
                        self.assertEqual(len(requests), 1)
                        if phase == 'stream': self.assertTrue(stream.closed)

    async def test_timeout_and_cancel_close_partial_stream(self):
        for protocol in ('chat', 'responses'):
            for mode in ('timeout', 'cancel'):
                with self.subTest(protocol=protocol, mode=mode):
                    stream = BytesStream(self.events(protocol, 'partial_call'), wait=mode == 'cancel',
                                         error=httpx.ReadTimeout('idle') if mode == 'timeout' else None)
                    model, requests = self.model(protocol, [stream], timeout=.15 if mode == 'timeout' else 2)
                    task = asyncio.create_task(model.generate(ModelRequest('r', (), ())))
                    if mode == 'cancel':
                        await asyncio.wait_for(stream.waiting.wait(), 2)
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError): await task
                    else:
                        with self.assertRaises(ModelError) as caught: await task
                        self.assertEqual(caught.exception.category, 'timeout')
                    self.assertTrue(stream.closed)
                    self.assertEqual(len(requests), 1)

    async def test_incomplete_stream_never_executes_or_publishes(self):
        for protocol in ('chat', 'responses'):
            for kind in ('text', 'partial_call'):
                with self.subTest(protocol=protocol, kind=kind), tempfile.TemporaryDirectory() as tmp:
                    effects = []
                    async def effect(args, ctx): effects.append(args); return {'ok': True}
                    stream = BytesStream(self.events(protocol, kind))
                    model, requests = self.model(protocol, [stream])
                    with Store(Path(tmp)/'state.db') as store:
                        c = Controller(store, store.create_session(tmp), model, Registry([Tool('effect', effect)]), model_retries=0)
                        c.send('go'); await c.drain()
                        self.assertEqual(store.run(c.last_run)['status'], 'failed')
                        self.assertTrue(c.paused)
                        self.assertEqual(effects, [])
                        self.assertNotIn('PARTIAL_SENTINEL', str(store.messages(c.last_run)))
                    self.assertTrue(stream.closed)
                    self.assertEqual(len(requests), 1)

    async def test_successful_tool_then_failure_reopen_does_not_dispatch_again(self):
        for protocol in ('chat', 'responses'):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as tmp:
                effects = []
                async def effect(args, ctx): effects.append(args); return {'token': 'DURABLE_EFFECT_91'}
                tools = Registry([Tool('effect', effect, schema={'type':'object', 'properties':{'n':{'type':'integer'}}, 'required':['n']})])
                first = BytesStream(self.events(protocol, 'call'))
                last = BytesStream(self.events(protocol, 'done'))
                model, requests = self.model(protocol, [first, 503, last])
                database = Path(tmp)/'state.db'
                with Store(database) as store:
                    session = store.create_session(tmp)
                    c = Controller(store, session, model, tools, model_retries=0)
                    c.send('perform once'); await c.drain()
                    failed = c.last_run
                    self.assertEqual(store.run(failed)['status'], 'failed')
                    self.assertTrue(c.paused)
                    self.assertEqual(len(effects), 1)
                    self.assertNotIn('SECRET_SENTINEL', str(store.run(failed)))
                    self.assertIn('DURABLE_EFFECT_91', str(store.messages(failed)))
                    await c.drain()
                    self.assertEqual(len(requests), 2)
                with Store(database) as store:
                    c = Controller(store, session, model, tools, model_retries=0)
                    c.send('continue without repeating effect'); await c.drain()
                    self.assertEqual(store.run(c.last_run)['status'], 'completed')
                    self.assertIn('DURABLE_EFFECT_91', json.dumps(requests[-1]))
                    self.assertEqual(store.run(failed)['status'], 'failed')
                    self.assertEqual(len(effects), 1)
                    self.assertEqual(len(requests), 3)
                self.assertTrue(first.closed and last.closed)

    async def test_controller_stop_closes_stream_without_tool_dispatch(self):
        for protocol in ('chat', 'responses'):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as tmp:
                effects = []
                async def effect(args, ctx): effects.append(args); return {'ok': True}
                stream = BytesStream(self.events(protocol, 'partial_call'), wait=True)
                model, requests = self.model(protocol, [stream])
                with Store(Path(tmp)/'state.db') as store:
                    c = Controller(store, store.create_session(tmp), model, Registry([Tool('effect', effect)]), model_retries=0)
                    c.send('go')
                    task = asyncio.create_task(c.drain())
                    try:
                        await asyncio.wait_for(stream.waiting.wait(), 2)
                        c.stop()
                        await asyncio.wait_for(task, 2)
                        self.assertEqual(store.run(c.last_run)['status'], 'cancelled')
                        self.assertEqual(effects, [])
                        self.assertTrue(c.paused)
                        self.assertTrue(stream.closed)
                        self.assertEqual(len(requests), 1)
                    finally:
                        if not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)

    async def test_real_loopback_truncated_http_body(self):
        for protocol in ('chat', 'responses'):
            with self.subTest(protocol=protocol):
                hits = []
                async def serve(reader, writer):
                    try:
                        header = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 2)
                        hits.append(header.split(b'\r\n', 1)[0])
                        body = ('data: ' + json.dumps(self.events(protocol, 'text')[0]) + '\n\n').encode()
                        writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n'
                            + f'Content-Length: {len(body)+100}\r\nConnection: close\r\n\r\n'.encode() + body)
                        await writer.drain()
                    finally:
                        writer.close()
                        await writer.wait_closed()
                server = await asyncio.start_server(serve, '127.0.0.1', 0)
                async with server:
                    port = server.sockets[0].getsockname()[1]
                    client = AsyncOpenAI(api_key='synthetic-only', base_url=f'http://127.0.0.1:{port}/v1',
                        max_retries=0, http_client=httpx.AsyncClient(trust_env=False))
                    self.clients.append(client)
                    config, adapter = ((OAIChatConfig, OAIChatModel) if protocol == 'chat'
                                       else (OAIResponsesConfig, OAIResponsesModel))
                    model = adapter(config('fixture', timeout=2), client=client)
                    with self.assertRaises(ModelError) as caught:
                        await model.generate(ModelRequest('r', (), ()))
                    self.assertEqual((caught.exception.category, caught.exception.retryable), ('connection', True))
                    self.assertEqual(len(hits), 1)
