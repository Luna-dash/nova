"""Loopback tests distinguish idle network reads from whole-generation deadlines."""
import asyncio
import json
import unittest

import httpx
from openai import AsyncOpenAI

from nova.core.types import ModelRequest
from nova.core.errors import ModelError
from nova.model.oai_chat import OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
from nova.model.anthropic import AnthropicConfig, AnthropicModel
from test_oai_chat import chunk
from test_oai_responses import terminal, message


class NetworkTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, protocol, idle):
        handlers = set()
        async def handle(reader, writer):
            task = asyncio.current_task()
            handlers.add(task)
            try:
                header = await reader.readuntil(b'\r\n\r\n')
                length = next(int(line.split(b':', 1)[1]) for line in header.split(b'\r\n')
                              if line.lower().startswith(b'content-length:'))
                await reader.readexactly(length)
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n')
                await writer.drain()
                if idle:
                    await asyncio.sleep(1)
                else:
                    # Each read arrives well within .3s, but generation exceeds .3s.
                    for _ in range(8):
                        writer.write(b': heartbeat\n\n')
                        await writer.drain()
                        await asyncio.sleep(.08)
                if protocol == 'chat':
                    events = [chunk({'content': 'ok'}), chunk(finish='stop')]
                elif protocol == 'responses':
                    events = [terminal(output=[message('ok')])]
                else:
                    events = [
                        {'type': 'message_start', 'message': {'id': 'm', 'type': 'message', 'role': 'assistant', 'model': 'fixture', 'content': [], 'usage': {'input_tokens': 1, 'output_tokens': 0}}},
                        {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
                        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'ok'}},
                        {'type': 'content_block_stop', 'index': 0},
                        {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 1}},
                        {'type': 'message_stop'},
                    ]
                for event in events:
                    writer.write(('data: ' + json.dumps(event) + '\n\n').encode())
                if protocol != 'anthropic':
                    writer.write(b'data: [DONE]\n\n')
                await writer.drain()
            except (ConnectionError, asyncio.CancelledError):
                pass
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except ConnectionError:
                    pass
                handlers.discard(task)
        server = await asyncio.start_server(handle, '127.0.0.1', 0)
        url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1'
        http = httpx.AsyncClient(trust_env=False)
        if protocol == 'anthropic':
            model = AnthropicModel(AnthropicConfig('fixture', base_url=url, timeout=.2, read_timeout=.3), client=http)
            client = http
        else:
            client = AsyncOpenAI(api_key='synthetic', base_url=url, http_client=http, max_retries=0)
            cls, cfg = (OAIChatModel, OAIChatConfig) if protocol == 'chat' else (OAIResponsesModel, OAIResponsesConfig)
            model = cls(cfg('fixture', base_url=url, timeout=.2, read_timeout=.3), client=client)
        try:
            request = ModelRequest('timeout-test', ({'role': 'user', 'content': {'text': 'hello'}},), ())
            if idle:
                with self.assertRaises(ModelError) as caught:
                    await asyncio.wait_for(model.generate(request), 3)
                self.assertEqual(caught.exception.category, 'timeout')
            else:
                start = asyncio.get_running_loop().time()
                reply = await asyncio.wait_for(model.generate(request), 3)
                self.assertEqual(reply.text, 'ok')
                self.assertGreater(asyncio.get_running_loop().time() - start, .3)
        finally:
            if protocol == 'anthropic':
                await client.aclose()
            else:
                await client.close()
            server.close()
            await server.wait_closed()
            tasks = list(handlers)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_continuous_data_can_exceed_read_timeout(self):
        for protocol in ('chat', 'responses', 'anthropic'):
            with self.subTest(protocol=protocol):
                await self.exercise(protocol, False)

    async def test_idle_read_times_out_in_all_protocols(self):
        for protocol in ('chat', 'responses', 'anthropic'):
            with self.subTest(protocol=protocol):
                await self.exercise(protocol, True)
