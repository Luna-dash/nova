"""Phase 1 foundation regressions: FTS5 history recall, session injections, branching, and schema reduction."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nova.automation.tools import AutomationTools
from nova.context.contracts import ContextBudget
from nova.context.contributions import ContextContributions
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.credential_plugin import CredentialPlugin
from nova.credential_vault import CredentialVault
from nova.desktop import DesktopBridge
from nova.fts import centered_snippet, cjk_space, compile_fts_query
from nova.model.fake import FakeModel
from nova.store.migrations import MIGRATIONS
from nova.store.sqlite import Store
from nova.tools.context_history import context_tools
from nova.tools.execution import execution_tools
from nova.tools.files import file_tools
from nova.tools.output import output_tools
from nova.tools.registry import Registry, Tool
from nova.tools.workspace import workspace_tools


class FtsHelperTests(unittest.TestCase):
    def test_cjk_and_hazard_queries_compile_safely(self):
        self.assertEqual(cjk_space('v2rayN代理127.0.0.1:10808'), 'v2rayN 代 理 127.0.0.1:10808')
        for raw in (
            '代理', '取证', 'LA', 'foo:bar', 'NOT OR AND', '"unclosed',
            '3x-ui', '_MEI*', '127.0.0.1:10808', 'v2rayN代理',
        ):
            compiled = compile_fts_query(raw)
            self.assertIsNotNone(compiled, raw)
            self.assertNotIn('::', compiled)
        self.assertIsNone(compile_fts_query('::: --- !!!'))

    def test_centered_snippet_centers_match_and_respects_bound(self):
        text = ('A' * 300) + 'TARGET_TOKEN' + ('B' * 300)
        snippet = centered_snippet(text, 'TARGET_TOKEN', max_chars=80)
        self.assertLessEqual(len(snippet), 80)
        self.assertIn('TARGET_TOKEN', snippet)
        self.assertTrue(snippet.startswith('…') and snippet.endswith('…'))


class HistoryFtsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / 'state.db'
        self.store = Store(self.db_path)
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    def test_finds_assistant_text_past_large_provider_metadata_and_cjk_hazards(self):
        self.store.enqueue(self.session, '帮我查 v2rayN代理 和 127.0.0.1:10808 以及 3x-ui 配置')
        run = self.store.claim(self.session)
        step = self.store.start_step(run, {'id': 'req'})
        huge_metadata = {
            'provider_replay': 'X' * 5000,
            'reasoning_content': 'Y' * 5000,
        }
        self.store.commit_reply(
            step,
            ModelReply(text='结论：LA 节点走跳板机，代理端口 127.0.0.1:10808，3x-ui 正常，取证完成。', metadata=huge_metadata),
            {},
        )
        self.store.finish(run, 'completed')
        # Inject a runtime maintenance row via raw store helpers; must never be indexed.
        with self.store.transaction():
            self.store._message(self.session, run, 'user', {'text': 'MAINTENANCE_SECRET_SENTINEL'})
            self.store._event(self.session, run, 'runtime_injection', {'test': True})

        for query in ('代理', '取证', 'LA', '3x-ui', '127.0.0.1:10808', '跳板机'):
            with self.subTest(query=query):
                res = self.store.context_find(self.session, query=query, role='assistant')
                self.assertEqual(len(res['records']), 1, f'Expected assistant hit for {query}: {res}')
                self.assertIn('结论', res['records'][0]['summary'])
                self.assertNotIn('XXXXX', res['records'][0]['summary'])

        user_hit = self.store.context_find(self.session, query='v2rayN代理', role='user')
        self.assertEqual(len(user_hit['records']), 1)
        self.assertIn('v2rayN代理', user_hit['records'][0]['summary'])

        for hazard in ('foo:bar', 'NOT OR AND', '"unclosed', '_MEI*', '::: ---'):
            with self.subTest(hazard=hazard):
                res = self.store.context_find(self.session, query=hazard)
                self.assertEqual(res['records'], [])

        self.assertEqual(
            self.store.context_find(self.session, query='MAINTENANCE_SECRET_SENTINEL')['records'],
            [],
        )

    def test_fts_hit_does_not_merge_substring_fallback_and_tool_documents_contract(self):
        from nova.tools.context_history import context_tools

        # 1. Only compound token `planB` exists -> FTS5 misses `plan`, 0-hit substring fallback returns `planB`.
        self.store.enqueue(self.session, 'switch to planB immediately')
        r1 = self.store.claim(self.session)
        self.store.finish(r1, 'completed')
        only_compound = self.store.context_find(self.session, query='plan', role='user')
        self.assertEqual(len(only_compound['records']), 1)
        self.assertIn('planB', only_compound['records'][0]['summary'])

        # 2. Once exact token `plan` also exists, FTS5 hits `plan` directly without running a full-table substring merge.
        self.store.enqueue(self.session, 'draft plan overview')
        r2 = self.store.claim(self.session)
        self.store.finish(r2, 'completed')
        mixed = self.store.context_find(self.session, query='plan', role='user')
        self.assertEqual(len(mixed['records']), 1)
        self.assertIn('draft plan', mixed['records'][0]['summary'])

        # 3. Exact compound identifier and unfiltered role listing still locate `planB` cleanly.
        exact = self.store.context_find(self.session, query='planB', role='user')
        self.assertEqual(len(exact['records']), 1)
        self.assertIn('planB', exact['records'][0]['summary'])
        listed = self.store.context_find(self.session, role='user')
        self.assertEqual(len(listed['records']), 2)

        # 4. Tool description explicitly documents 0-hit substring fallback semantics.
        find_tool = next(t for t in context_tools(self.store, self.session) if t.name == 'context_find')
        self.assertIn('0 hits', find_tool.description)
        self.assertIn('not exhaustive', find_tool.description)

    def test_cross_session_scope_respects_authorization_and_soft_delete(self):
        self.store.enqueue(self.session, 'alpha current session')
        run1 = self.store.claim(self.session)
        self.store.finish(run1, 'completed')

        other = self.store.create_session(self.root)
        self.store.enqueue(other, 'beta other session keyword')
        run2 = self.store.claim(other)
        self.store.finish(run2, 'completed')

        deleted = self.store.create_session(self.root)
        self.store.enqueue(deleted, 'gamma deleted session keyword')
        run3 = self.store.claim(deleted)
        self.store.finish(run3, 'completed')
        self.store.delete_session(deleted)

        with self.assertRaisesRegex(ValueError, 'Cross-session'):
            self.store.context_find(self.session, query='beta', scope='all', cross_session=False)

        found = self.store.context_find(self.session, query='keyword', scope='all', cross_session=True)
        self.assertEqual(found['scope'], 'all_sessions')
        self.assertEqual([r['session_id'] for r in found['records']], [other])

    def test_v21_upgrade_backfills_existing_records_idempotently(self):
        import nova.store.migrations as migrations
        v21_path = self.root / 'v21.db'
        with patch.object(migrations, 'SCHEMA_VERSION', 21), patch.object(
            migrations, 'MIGRATIONS', tuple(m for m in MIGRATIONS if m[0] <= 21)
        ):
            with Store(v21_path) as old:
                sid = old.create_session(self.root)
                old.enqueue(sid, '历史任务排查')
                rid = old.claim(sid)
                step = old.start_step(rid, {})
                old.commit_reply(step, ModelReply(text='旧库中的关键结论', metadata={'reasoning_content': 'R' * 3000}), {})
                old.finish(rid, 'completed')

        with Store(v21_path) as upgraded:
            res = upgraded.context_find(sid, query='关键结论', role='assistant')
            self.assertEqual(len(res['records']), 1)
            self.assertIn('关键结论', res['records'][0]['summary'])
        # Reopen is idempotent.
        with Store(v21_path) as reopened:
            res = reopened.context_find(sid, query='关键结论', role='assistant')
            self.assertEqual(len(res['records']), 1)


class SessionInjectionAndCompactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    async def test_session_runtime_injections_fold_across_runs_and_selection_re_evaluates(self):
        catalog_text = 'C' * 1200

        class CatalogFeature:
            id = 'catalog'
            def snapshots(self, run, *, trimmed_seq=None):
                seen = self.store.session_runtime_injections(run, trimmed_seq=trimmed_seq)
                if any(p.get('catalog') == 'v1' for p in seen):
                    return []
                return [{
                    'message': {'role': 'user', 'content': {'memory_catalog': catalog_text}},
                    'source': {'catalog': 'v1'},
                }]
            def __init__(self, store):
                self.store = store

        feature = CatalogFeature(self.store)
        contributions = ContextContributions(self.store, (feature,))

        # Run 1 persists catalog once.
        self.store.enqueue(self.session, 'first question ' + ('x' * 600))
        run1 = self.store.claim(self.session)
        contributions.persist(run1)
        step1 = self.store.start_step(run1, {})
        self.store.commit_reply(step1, ModelReply(text='first answer ' + ('y' * 600)), {})
        self.store.finish(run1, 'completed')

        # Run 2 in the same session sees run1's unretired catalog -> zero new snapshot!
        self.store.enqueue(self.session, 'second question ' + ('z' * 600))
        run2 = self.store.claim(self.session)
        self.assertEqual(contributions.snapshots(run2), [])
        step2 = self.store.start_step(run2, {})
        self.store.commit_reply(step2, ModelReply(text='second answer ' + ('w' * 600)), {})
        self.store.finish(run2, 'completed')

        # Run 3 triggers compaction that retires run1 (including catalog); _selection must
        # account for re-injected catalog without failing monotonicity or pinning maintenance.
        self.store.enqueue(self.session, 'third question')
        run3 = self.store.claim(self.session)

        class StubBuilder:
            async def build(self, job):
                return {'job_id': job['id'], 'note': 'compact summary of run1 and run2'}

        budget = ContextBudget(note=60, target=700, prepare=800, trigger=900, window=4000, output=200, safety=100)
        manager = ContextManager(self.store, self.session, StubBuilder(), budget=budget, contributions=contributions)
        try:
            messages = await manager.prepare(run3, force=True)
            self.assertGreater(self.store.context_checkpoint(self.session)['trimmed_seq'], 0)
            # Re-injected catalog appears in projected messages after old catalog was trimmed.
            self.assertTrue(any(isinstance(m.get('content'), dict) and 'memory_catalog' in m['content']
                                for m in messages))
        finally:
            await manager.aclose()


class BranchAndDesktopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.bridge = DesktopBridge(self.store, SimpleNamespace(), demo=True)
        self.addAsyncCleanup(self.bridge.close)

    async def test_branch_hides_maintenance_and_cloned_facts_from_desktop_timeline(self):
        # Run 1: fails so it produces execution_facts; also has a runtime_injection.
        self.store.enqueue(self.session, 'first prompt')
        run1 = self.store.claim(self.session)
        with self.store.transaction():
            self.store._message(self.session, run1, 'user', {'memory_catalog': 'stale'}, index=False)
            self.store._event(self.session, run1, 'runtime_injection', {'catalog': 'v1'})
        self.store.finish(run1, 'failed', 'tool_failed')

        # Run 2: completed, then workspace invalidation, then Run 3 cut point.
        self.store.enqueue(self.session, 'second prompt')
        run2 = self.store.claim(self.session)
        step2 = self.store.start_step(run2, {})
        self.store.commit_reply(step2, ModelReply(text='second answer'), {})
        self.store.finish(run2, 'completed')
        self.store.invalidate_file_observations(self.session, {'reason': 'restore'})

        self.store.enqueue(self.session, 'cut prompt')
        run3 = self.store.claim(self.session)
        self.store.finish(run3, 'completed')

        branched = self.store.branch_session(self.session, run3, 'branch-clean')
        child = branched['session']

        def plain(content):
            return content['text'] if isinstance(content, dict) and 'text' in content else content

        # Desktop snapshot must contain ONLY real user/assistant bubbles, zero maintenance/facts/invalidation dicts.
        snap = self.bridge.snapshot(child)
        contents = [plain(m['content']) for m in snap['messages']]
        self.assertEqual(contents, ['first prompt', 'second prompt', 'second answer'])

        # Meanwhile model context on child still preserves cloned execution_facts and fresh invalidation.
        last_run = self.store.latest_run_id(child)
        ctx = self.store.context(last_run)
        self.assertTrue(any(isinstance(m.get('content'), dict) and 'execution_facts' in m['content'] for m in ctx))
        self.assertTrue(any(isinstance(m.get('content'), dict) and 'workspace_state_changed' in m['content'] for m in ctx))
        self.assertFalse(any(isinstance(m.get('content'), dict) and 'memory_catalog' in m['content'] for m in ctx))

        # Simulate legacy dirty row in an inherited run (no companion event); defensive filter hides it.
        inherited_run = self.store.db.execute(
            'SELECT id FROM runs WHERE session_id=? ORDER BY rowid ASC LIMIT 1', (child,)).fetchone()[0]
        with self.store.transaction():
            self.store._message(child, inherited_run, 'user', {'hook_context': [{'legacy': True}]}, index=False)
        snap2 = self.bridge.snapshot(child)
        self.assertEqual([plain(m['content']) for m in snap2['messages']], ['first prompt', 'second prompt', 'second answer'])


class ApprovalAppealReductionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    async def test_readonly_bookkeeping_and_direct_user_tools_omit_approval_appeal(self):
        vault = CredentialVault(self.root / 'credentials.vault')
        cred_plugin = CredentialPlugin(vault)
        auto_plugin = AutomationTools(self.store)
        direct_tool = Tool('direct_only', AsyncMock(return_value={'ok': True}), requires_user_approval=True)
        conditional_tool = Tool(
            'conditional_direct',
            AsyncMock(return_value={'ok': True}),
            requires_approval=True,
            user_approval_when=lambda args: bool(args.get('danger')),
            schema={'type': 'object', 'properties': {'danger': {'type': 'boolean'}}},
        )
        all_tools = [
            *workspace_tools(),
            *file_tools(),
            *execution_tools(),
            *context_tools(self.store, self.session, cross_session=True),
            *output_tools(self.store, self.session),
            *cred_plugin.tools(),
            *auto_plugin.tools(),
            direct_tool,
            conditional_tool,
        ]
        controller = Controller(self.store, self.session, FakeModel([]), Registry(all_tools), approval_mode='trusted')
        schemas = {s['name']: s['parameters'].get('properties', {}) for s in controller._schemas()}

        for name in schemas:
            with self.subTest(omitted=name):
                self.assertNotIn('approval_appeal', schemas[name])

    async def test_newly_bound_readonly_tools_stay_local_after_user_denial(self):
        vault = CredentialVault(self.root / 'credentials.vault')
        cred_plugin = CredentialPlugin(vault)
        auto_plugin = AutomationTools(self.store)
        all_tools = [
            *context_tools(self.store, self.session, cross_session=False),
            *output_tools(self.store, self.session),
            *cred_plugin.tools(),
            *auto_plugin.tools(),
        ]
        replies = [
            ModelReply(calls=(
                ToolCall('c1', 'context_find', {}),
                ToolCall('c2', 'credential_catalog', {}),
                ToolCall('c3', 'automation_tasks', {}),
            )),
            ModelReply('done'),
        ]
        controller = Controller(self.store, self.session, FakeModel(replies), Registry(all_tools), approval_mode='trusted')
        auto_plugin.bind(controller)
        controller.send('inspect state')
        await controller.drain()
        self.assertIsNone(controller.approval)
        calls = self.store.calls(controller.last_run)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(c['state'] == 'succeeded' for c in calls))
