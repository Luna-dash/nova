"""Handoff/report contracts; no network."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
import test_delegation_tools as bridge_tests
from nova.core.types import ModelReply, ToolCall
from nova.prompt import assemble
from nova.delegation.report import report_page
import test_store_delegations as store_tests

class HandoffTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = bridge_tests.ProductBridgeTests.asyncSetUp
    asyncTearDown = bridge_tests.ProductBridgeTests.asyncTearDown
    setup_parent = bridge_tests.ProductBridgeTests.setup_parent
    barrier = bridge_tests.ProductBridgeTests.barrier
    worker_reply = bridge_tests.ProductBridgeTests.worker_reply

    async def test_rules_snapshot_and_report_paging(self):
        text = '结论与证据\n' + '调查数据' * 6000 + 'TAIL-EVIDENCE'
        self.worker = SimpleNamespace(generate=AsyncMock(return_value=ModelReply(text)), aclose=AsyncMock())
        observed = {}
        async def script(request):
            n = self.parent.model.generate.await_count
            if n == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run', {'task': 'Inspect source'}),))
            ident = next(iter(self.bridge.host.tasks))
            await self.bridge.host.wait(ident)
            ctx = SimpleNamespace(run_id=self.parent.active)
            page = await self.bridge.report({'delegation_id': ident, 'offset': len(text)-13, 'limit': 100}, ctx)
            observed['page'] = page
            observed['parent'] = json.dumps(request.messages, ensure_ascii=False)
            self.assertIn('TAIL-EVIDENCE', page['text'])
            self.assertEqual(page['total_chars'], len(text))
            self.assertIsNone(page['next_offset'])
            self.assertEqual(page['status'], 'completed')
            with self.assertRaises(ValueError):
                await self.bridge.report({'delegation_id': ident, 'offset': -1}, ctx)
            with self.assertRaises(ValueError):
                await self.bridge.report({'delegation_id': 'foreign'}, ctx)
            child_request = self.worker.generate.call_args.args[0]
            body = json.dumps(child_request.messages, ensure_ascii=False)
            self.assertIn('RULE-SNAPSHOT', body)
            observed['child'] = body
            self.assertNotIn('"content": "research"', body)
            self.assertIn('partial', body)
            return ModelReply('done')
        self.setup_parent(script, mode='auto')
        self.parent.prompt_environment = lambda _schemas, _guidance: assemble(str(self.root), 'test', project_rules={
            'text': '## 项目约束\n- RULE-SNAPSHOT', 'source_path': 'rules.md'})
        await self.task
        self.assertEqual(self.store.run(self.parent.last_run)["status"], "completed", self.store.run(self.parent.last_run))
        self.assertIn('"content": "research"', observed['parent'])
        self.assertNotIn('"content": "research"', observed['child'])
        self.assertIn('RULE-SNAPSHOT', observed['child'])
        self.assertEqual(observed['page']['status'], 'completed')


class ReportPageTests(unittest.TestCase):
    setUp = store_tests.DelegationStoreTests.setUp
    create = store_tests.DelegationStoreTests.create
    end_parent = store_tests.DelegationStoreTests.end_parent

    def test_queued_and_cancelled_before_attempt(self):
        ident = self.create()
        self.assertEqual(report_page(self.store, ident)['completion'], 'in_progress')
        row = self.store.db.execute(
            'SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (ident,)).fetchone()
        link = self.store.delegation(ident)
        self.store.cancel_input(link['child_session_id'], row['input_id'])
        page = report_page(self.store, ident)
        self.assertEqual(page['status'], 'cancelled')
        self.assertEqual(page['completion'], 'partial')
        self.assertEqual(page['text'], '')

    def test_host_failure_overrides_worker_claim_and_paging_is_bounded(self):
        ident = self.create()
        self.end_parent()
        link = self.store.delegation(ident)
        run = self.store.claim(link['child_session_id'])
        self.store._message(link['child_session_id'], run, 'assistant',
                            {'text': 'ALL DONE ' + '证据' * 4000})
        self.store.finish(run, 'failed', 'max_steps')
        page = report_page(self.store, ident)
        self.assertEqual(page['status'], 'failed')
        self.assertEqual(page['reason'], 'max_steps')
        self.assertEqual(page['completion'], 'partial')
        self.assertEqual(len(page['text']), 6000)
        self.assertEqual(page['next_offset'], 6000)
        tail = report_page(self.store, ident, offset=page['next_offset'])
        self.assertIsNone(tail['next_offset'])
        self.assertEqual(page['text'] + tail['text'], 'ALL DONE ' + '证据' * 4000)
        self.assertEqual(report_page(self.store, ident, offset=99999)['text'], '')
        for args in ({'offset': -1}, {'offset': True}, {'offset': 1.5},
                     {'limit': 0}, {'limit': 6001}, {'limit': True}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                report_page(self.store, ident, **args)
        with self.assertRaises(ValueError):
            report_page(self.store, 'unknown')


class HistoricalReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_run_and_reopened_store_read_without_control_or_replay(self):
        import tempfile
        from pathlib import Path
        from nova.store.sqlite import Store
        from nova.delegation.service import ReadonlyProfile
        from nova.delegation.tools import DelegationTools
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.db'
            store = Store(path)
            try:
                session = store.create_session(tmp)
                store.enqueue(session, 'original task')
                origin = store.claim(session)
                step = store.start_step(origin, {})
                store.commit_reply(step, ModelReply(calls=(ToolCall('launch', 'subagent_run', {}),)),
                                   {'subagent_run': '1'})
                call = store.calls(origin)[0]['id']
                ident = store.create_delegation(origin_run_id=origin, origin_call_id=call,
                    task='historical investigation', profile_snapshot={'name': 'research'},
                    effective_policy={'write': False}, budget_scope_id='root')
                child_session = store.delegation(ident)['child_session_id']
                store.db.execute("UPDATE calls SET state='not_started' WHERE id=?", (call,))
                store.finish(origin, 'completed')
                child = store.claim(child_session)
                self.assertIsNotNone(child)
                step = store.start_step(child, {})
                store.commit_reply(step, ModelReply('durable report tail'), {})
                store.finish(child, 'completed')
                store.enqueue(session, 'follow up')
                current = store.claim(session)
                store.finish(current, 'completed')
                foreign_session = store.create_session(tmp)
                store.enqueue(foreign_session, 'unrelated')
                foreign = store.claim(foreign_session)
                before = store.db.execute('SELECT count(*) FROM calls').fetchone()[0]
                store.close()
                store = Store(path)
                bridge = DelegationTools(store, ReadonlyProfile('readonly', 'fixture'),
                                         lambda: None)
                ctx = SimpleNamespace(run_id=current)
                result = await bridge.inspect({}, ctx)
                self.assertEqual(len(result['workers']), 1)
                record = result['workers'][0]
                self.assertEqual(record['delegation_id'], ident)
                self.assertEqual(record['parent_run_id'], origin)
                self.assertTrue(record['historical'])
                self.assertTrue(record['execution_done'])
                self.assertEqual(record['status'], 'completed')
                page = await bridge.report({'delegation_id': ident}, ctx)
                self.assertIn('durable report tail', page['text'])
                for method in (bridge.inspect, bridge.report, bridge.wait, bridge.stop):
                    with self.subTest(method=method.__name__), self.assertRaises(ValueError):
                        await method({'delegation_id': ident}, SimpleNamespace(run_id=foreign))
                for method in (bridge.wait, bridge.stop):
                    with self.subTest(control=method.__name__), self.assertRaises(ValueError):
                        await method({'delegation_id': ident}, ctx)
                self.assertEqual(store.db.execute('SELECT count(*) FROM calls').fetchone()[0], before)
                self.assertIsNone(bridge.host)
            finally:
                store.close()
