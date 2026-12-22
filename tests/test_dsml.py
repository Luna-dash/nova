"""DSML leak detection and bounded regeneration; never interpret markup as tools."""
import json
import tempfile
import unittest
from pathlib import Path

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


BROKEN = '<summary>继续查证。</｜｜DSML｜｜ parameter>'


class DSMLDetectionTests(unittest.TestCase):
    def test_reply_policy_never_replays_structured_calls(self):
        from nova.model.dsml import reply_rejection
        rejection = reply_rejection(ModelReply(BROKEN))
        self.assertEqual(rejection.reason, 'dsml_protocol_leak')
        self.assertEqual(rejection.max_rejections, 3)
        self.assertIsNone(reply_rejection(ModelReply(BROKEN, calls=[{'id': 'structured'}])))
        self.assertIsNone(reply_rejection(ModelReply('ordinary reply')))

    def test_leaked_variants(self):
        from nova.model.dsml import has_dsml_leak
        for text in [BROKEN, '<summary>继续</｜DSML｜parameter>',
                     '正在查证\n</|DSML| parameter>\n尾部多余说明',
                     '<｜DSML｜function_calls><｜DSML｜invoke name="read">x</｜DSML｜invoke>',
                     '<|DSML| invoke name="read">', '<｜DSML｜invoke name="read"',
                     '<summary>继续</｜｜DSML｜｜ param',
                     '<summary>继续</ ｜ DSML ｜ parameter >   ',
                     '<｜DSML｜function_calls>\n<｜DSML｜invoke name="read">',
                     '<summary>继续</｜DSML｜ parameter>\n[done]']:
            with self.subTest(text=text):
                self.assertTrue(has_dsml_leak(text))

    def test_discussion_and_quoted_examples_are_not_leaks(self):
        from nova.model.dsml import has_dsml_leak
        for text in ['', 'DSML错误已分析', '<summary>正常</summary>',
                     'The literal </｜DSML｜invoke> tag is described in prose.',
                     '使用 `</｜｜DSML｜｜ parameter>` 作为示例。',
                     '```xml\n<｜DSML｜invoke name="read">\n</｜DSML｜invoke>\n```',
                     '> </｜DSML｜parameter>',
                     '示例："</｜DSML｜parameter>"',
                     'The closing tag is </｜DSML｜parameter>',
                     '结束标签是 </｜DSML｜parameter>',
                     '<ordinary>hello</ordinary>', '&lt;｜DSML｜invoke&gt;']:
            with self.subTest(text=text):
                self.assertFalse(has_dsml_leak(text))


class DSMLRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_regenerate_before_commit_even_at_one_step_budget(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory)/'state.db') as store:
            model = FakeModel([ModelReply(text=BROKEN, usage={'output_tokens': 8}), ModelReply(text='完成')])
            c = Controller(store, store.create_session(directory), model, Registry(), max_steps=1)
            c.send('继续任务'); await c.drain()
            self.assertEqual(len(model.requests), 2)
            self.assertEqual(store.run(c.last_run)['status'], 'completed')
            self.assertNotIn(BROKEN, str(store.messages(c.last_run)))
            self.assertIn('No tools were executed', str(model.requests[1].messages))
            self.assertNotIn(BROKEN, str(model.requests[1].messages))
            steps = list(store.db.execute('SELECT * FROM steps ORDER BY rowid'))
            self.assertEqual([s['state'] for s in steps], ['failed', 'completed'])
            self.assertEqual(json.loads(steps[0]['usage_json']), {'output_tokens': 8})
            events = store.db.execute("SELECT * FROM events WHERE kind='model_reply_rejected'").fetchall()
            self.assertEqual(len(events), 1)

    async def test_exhaustion_is_explicit_failure_not_success(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory)/'state.db') as store:
            model = FakeModel([ModelReply(text=BROKEN)] * 4)
            c = Controller(store, store.create_session(directory), model, Registry())
            c.send('继续任务'); await c.drain()
            self.assertEqual(len(model.requests), 3)
            self.assertEqual(store.run(c.last_run)['status'], 'failed')
            self.assertEqual(store.run(c.last_run)['end_reason'], 'model_error:dsml_retry_exhausted')
            self.assertTrue(c.paused)
            self.assertEqual(store.calls(c.last_run), [])
            self.assertFalse(any(m['role'] == 'assistant' for m in store.messages(c.last_run)))

    async def test_structured_calls_not_replayed_or_parsed_from_text(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory)/'state.db') as store:
            effects = []
            async def execute(args, context):
                effects.append('executed'); return {'ok': True}
            model = FakeModel([ModelReply(text=BROKEN, calls=(ToolCall('real', 'echo', {}),)),
                               ModelReply(text=BROKEN), ModelReply(text='完成')])
            c = Controller(store, store.create_session(directory), model, Registry([Tool('echo', execute)]))
            c.send('执行任务'); await c.drain()
            self.assertEqual(effects, ['executed'])
            self.assertEqual(len(model.requests), 3)
            self.assertEqual(len(store.calls(c.last_run)), 1)
            self.assertEqual(store.run(c.last_run)['status'], 'completed')

    async def test_ordinary_quoted_dsml_does_not_retry(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory)/'state.db') as store:
            model = FakeModel([ModelReply(text='标签示例：`</｜DSML｜invoke>`')])
            c = Controller(store, store.create_session(directory), model, Registry())
            c.send('解释DSML'); await c.drain()
            self.assertEqual(len(model.requests), 1)
            self.assertEqual(store.run(c.last_run)['status'], 'completed')

    async def test_sdk_chat_and_responses_regenerate(self):
        import httpx
        from openai import AsyncOpenAI
        from nova.model.oai_chat import OAIChatConfig, OAIChatModel
        from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
        from test_oai_chat import BytesStream, chunk
        from test_oai_responses import message, terminal
        for protocol in ('chat', 'responses'):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as directory, Store(Path(directory)/'state.db') as store:
                requests = []
                async def handle(request):
                    requests.append(json.loads(request.content))
                    text = BROKEN if len(requests) == 1 else '完成'
                    events = ([chunk({'content': text}), chunk(finish='stop')] if protocol == 'chat'
                              else [terminal(output=[message(text)])])
                    return httpx.Response(200, stream=BytesStream(events),
                                          headers={'content-type': 'text/event-stream'})
                client = AsyncOpenAI(api_key='local-test', base_url='https://local.invalid/v1', max_retries=0,
                                     http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
                try:
                    model = (OAIChatModel(OAIChatConfig(model='local-test'), client=client) if protocol == 'chat'
                             else OAIResponsesModel(OAIResponsesConfig(model='local-test'), client=client))
                    c = Controller(store, store.create_session(directory), model, Registry())
                    c.send('继续'); await c.drain()
                    self.assertEqual(len(requests), 2)
                    self.assertNotIn(BROKEN, json.dumps(requests[1], ensure_ascii=False))
                    self.assertEqual(store.run(c.last_run)['status'], 'completed')
                finally:
                    await client.close()

    async def test_stop_after_rejection_prevents_regeneration(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory)/'state.db') as store:
            model = FakeModel([ModelReply(text=BROKEN), ModelReply(text='不应发生')])
            c = Controller(store, store.create_session(directory), model, Registry())
            original = store.reject_dsml_reply
            def reject(step, reply, *, retry):
                original(step, reply, retry=retry)
                c.stop()
            store.reject_dsml_reply = reject
            c.send('继续'); await c.drain()
            self.assertEqual(len(model.requests), 1)
            self.assertEqual(store.run(c.last_run)['status'], 'cancelled')

    async def test_reopened_store_preserves_per_run_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'state.db'
            with Store(path) as store:
                session = store.create_session(directory)
                store.enqueue(session, '继续'); run = store.claim(session)
                for _ in range(2):
                    store.reject_dsml_reply(store.start_step(run, {}), ModelReply(text=BROKEN), retry=True)
            with Store(path) as store:
                model = FakeModel([ModelReply(text=BROKEN), ModelReply(text='不应发生')])
                c = Controller(store, session, model, Registry())
                await c._run(run)
                self.assertEqual(len(model.requests), 1)
                self.assertEqual(store.run(run)['end_reason'], 'model_error:dsml_retry_exhausted')
                self.assertEqual(store.dsml_rejections(run), 3)
