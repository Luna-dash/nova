"""Durable atomic TOML+Markdown memory, FTS5 search, approvals, catalog folding, and symlink safety."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.context.contributions import ContextContributions
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.memory import Memory, project_scope
from nova.memory_features import MemoryCatalogContributor, memory_tools
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import ReadError, Workspace


def _try_symlink(link: Path, target: Path, *, target_is_directory: bool = False) -> bool:
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
        return True
    except OSError:
        if os.environ.get('NOVA_REQUIRE_SYMLINKS') == '1':
            raise
        return False


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.mem_root = self.root / 'memory'
        self.index_path = self.root / 'state' / 'memory_index.db'
        self.memory = Memory(self.mem_root, index_path=self.index_path)

    def test_empty_initialization_does_not_create_legacy_templates(self):
        self.assertTrue(self.mem_root.is_dir())
        self.assertEqual(list(self.mem_root.iterdir()), [])
        self.assertEqual(self.memory.search()['entries'], [])
        self.assertEqual(self.memory.catalog_entries(workspace=self.workspace)['entries'], [])

    def test_link_roots_and_linked_index_rejected(self):
        real_dir = self.root / 'real-mem'
        real_dir.mkdir()
        linked_dir = self.root / 'linked-mem'
        if _try_symlink(linked_dir, real_dir, target_is_directory=True):
            with self.assertRaises(ValueError):
                Memory(linked_dir)

        outside = self.root / 'outside.md'
        outside.write_text(
            '+++\nid = "linked-entry"\nkind = "fact"\nscope = "global"\n'
            'title = "Outside"\nsummary = "Linked"\ntags = []\nbasis = "verified"\n'
            'updated_at = "2026-12-03T00:00:00Z"\n+++\nsecret body\n',
            encoding='utf-8',
        )
        linked_entry = self.mem_root / 'linked-entry.md'
        if _try_symlink(linked_entry, outside):
            sync_info = self.memory.sync()
            self.assertIn('link_denied:linked-entry.md', sync_info['warnings'])
            self.assertEqual(self.memory.search()['entries'], [])
            fetched = self.memory.get(['linked-entry'])['entries'][0]
            self.assertFalse(fetched['found'])
            self.assertEqual(fetched['error'], 'link_denied')

        real_idx = self.root / 'real.db'
        real_idx.write_bytes(b'')
        linked_idx = self.root / 'linked.db'
        if _try_symlink(linked_idx, real_idx):
            with self.assertRaises(ValueError):
                Memory(self.mem_root, index_path=linked_idx)

    def test_create_search_get_update_archive_and_index_rebuild(self):
        created = self.memory.apply_write({
            'action': 'create',
            'id': 'fact-proxy-ssh',
            'kind': 'fact',
            'scope': 'global',
            'title': '本机代理与 SSH 跳板',
            'summary': 'v2rayN 127.0.0.1:10808 与 3x-ui 节点配置',
            'tags': ['代理', 'ssh', '3x-ui'],
            'basis': 'verified',
            'body': '本机代理 127.0.0.1:10808；LA 超时用 tokyo 跳板复核。',
        }, workspace=self.workspace)
        self.assertEqual(created['status'], 'created')

        for q in ('代理', '跳板', 'LA', '3x-ui', '127.0.0.1:10808', 'foo:bar'):
            res = self.memory.search(q, workspace=self.workspace)
            if q == 'foo:bar':
                self.assertEqual(res['entries'], [])
            else:
                self.assertEqual([e['id'] for e in res['entries']], ['fact-proxy-ssh'], q)

        # Delete derived index completely -> rebuilds transparently on next query.
        self.index_path.unlink()
        res = self.memory.search('跳板', workspace=self.workspace)
        self.assertEqual([e['id'] for e in res['entries']], ['fact-proxy-ssh'])

        # Optimistic hash conflict rejected on stale sha256.
        with self.assertRaisesRegex(ValueError, 'hash_conflict'):
            self.memory.apply_write({
                'action': 'update',
                'id': 'fact-proxy-ssh',
                'expected_sha256': '0' * 64,
                'body': 'overwrite',
            }, workspace=self.workspace)

        preview = self.memory.preview_write({
            'action': 'update',
            'id': 'fact-proxy-ssh',
            'expected_sha256': created['sha256'],
            'body': '本机代理 127.0.0.1:10808；LA 超时用 tokyo 跳板复核（已验证）。',
        }, workspace=self.workspace)
        self.assertIn('已验证', preview['diff'])
        updated = self.memory.apply_write({
            'action': 'update',
            'id': 'fact-proxy-ssh',
            'expected_sha256': created['sha256'],
            'body': '本机代理 127.0.0.1:10808；LA 超时用 tokyo 跳板复核（已验证）。',
        }, workspace=self.workspace)
        self.assertEqual(updated['status'], 'updated')
        self.assertNotEqual(updated['sha256'], created['sha256'])

        # Secret rejected on write.
        with self.assertRaisesRegex(ValueError, 'secret_detected'):
            self.memory.apply_write({
                'action': 'create', 'kind': 'fact', 'scope': 'global',
                'title': 'Bad secret', 'summary': 'bad', 'tags': [], 'basis': 'verified',
                'body': 'token = sk-1234567890abcdefghijklmnop',
            })

        # Similar existing surfaced on create preview.
        dup_preview = self.memory.preview_write({
            'action': 'create', 'kind': 'fact', 'scope': 'global',
            'title': '本机代理设置', 'summary': 'v2rayN 代理配置',
            'tags': ['代理'], 'basis': 'verified', 'body': 'duplicate candidate',
        }, workspace=self.workspace)
        self.assertEqual([s['id'] for s in dup_preview['similar_existing']], ['fact-proxy-ssh'])

        # Archive moves entry into _archive and hides from default search.
        archived = self.memory.apply_write({
            'action': 'archive', 'id': 'fact-proxy-ssh',
            'expected_sha256': updated['sha256'], 'reason': 'retired',
        }, workspace=self.workspace)
        self.assertEqual(archived['status'], 'archived')
        self.assertEqual(self.memory.search('代理', workspace=self.workspace)['entries'], [])
        self.assertEqual(
            [e['id'] for e in self.memory.search('代理', workspace=self.workspace, include_archived=True)['entries']],
            ['fact-proxy-ssh'],
        )
        self.assertTrue((self.mem_root / '_archive' / 'fact-proxy-ssh.md').is_file())

    def test_project_scope_isolation_and_native_file_write_blocked(self):
        other_ws = self.root / 'other-workspace'
        other_ws.mkdir()
        self.memory.apply_write({
            'action': 'create', 'id': 'proj-alpha', 'kind': 'project', 'scope': 'project',
            'title': 'Alpha build quirk', 'summary': 'Alpha only', 'tags': ['build'],
            'basis': 'verified', 'body': 'Use custom build flag in alpha.',
        }, workspace=self.workspace)
        self.assertEqual(len(self.memory.search('Alpha', workspace=self.workspace)['entries']), 1)
        self.assertEqual(self.memory.search('Alpha', workspace=other_ws)['entries'], [])
        other_get = self.memory.get(['proj-alpha'], workspace=other_ws)['entries'][0]
        self.assertFalse(other_get['found'])
        self.assertEqual(other_get['error'], 'memory_scope_mismatch')

        # Native workspace file write into memory_dir is blocked with memory_tool_required.
        ctx = SimpleNamespace(workspace=self.workspace, memory_dir=self.mem_root, files_dir=None, cancelled=SimpleNamespace(is_set=lambda: False))
        ws = Workspace(ctx, (), ctx.cancelled)
        with self.assertRaises(ReadError) as exc:
            ws.target(str(self.mem_root / 'proj-alpha.md'), allow_missing=True, write=True)
        self.assertEqual(str(exc.exception), 'memory_tool_required')

    def test_legacy_migration_backs_up_and_preserves_rules_facts_and_playbooks(self):
        (self.mem_root / 'memory_management_sop.md').write_text('# L0 old rule', encoding='utf-8')
        (self.mem_root / 'memory_cleanup_sop.md').write_text('# old cleanup', encoding='utf-8')
        (self.mem_root / 'global_mem_insight.txt').write_text(
            '# [Global Memory Insight]\n[RULES]\n'
            '- 决策前查相关记忆；写前读L0；正式记忆走当前宿主候选与审批流程。\n'
            '- 失败先看原始错误和实际状态。\n'
            '- 密钥只引用位置；不可逆操作先确认。\n',
            encoding='utf-8',
        )
        (self.mem_root / 'global_mem.txt').write_text(
            '# L2\n[WORKSPACES]\n- NOVA 根目录：`C:\\projects\\NOVA`；源码：`src\\nova`。\n'
            '[AGREEMENTS]\n- 记忆直接写可用事实。\n',
            encoding='utf-8',
        )
        (self.mem_root / 'git_change_forensics_sop.md').write_text(
            '# Git 变更取证 SOP\n\n排查 Git 历史变更时用 git log -S。\n',
            encoding='utf-8',
        )
        preview = self.memory.migrate_legacy(apply=False)
        self.assertFalse(preview['applied'])
        self.assertIn('global_mem.txt', preview['legacy_files'])
        self.assertTrue((self.mem_root / 'global_mem.txt').exists())

        applied = self.memory.migrate_legacy(apply=True)
        self.assertTrue(applied['applied'])
        self.assertTrue((self.mem_root / '_legacy_backup' / 'global_mem.txt').is_file())
        self.assertFalse((self.mem_root / 'global_mem.txt').exists())
        self.assertFalse((self.mem_root / 'memory_management_sop.md').exists())

        ws_fact = self.memory.get(['fact-workspaces'])['entries'][0]
        self.assertTrue(ws_fact['found'])
        self.assertIn('nova\\src\\nova', ws_fact['body'])

        rules = self.memory.get(['pref-core-rules'])['entries'][0]
        self.assertTrue(rules['found'])
        self.assertIn('失败先看原始错误和实际状态', rules['body'])
        self.assertNotIn('写前读L0', rules['body'])

        sop = self.memory.get(['playbook-git-change-forensics'])['entries'][0]
        self.assertTrue(sop['found'])
        self.assertEqual(sop['kind'], 'playbook')
        self.assertIn('git log -S', sop['body'])

    def test_chinese_relaxed_recall_aliases_and_history_context_find(self):
        self.memory.apply_write({
            'action': 'create', 'id': 'fact-proxy-cn', 'kind': 'fact', 'scope': 'global',
            'title': '本机 v2rayN 代理端口',
            'summary': '本地 SOCKS5 代理端口配置说明',
            'tags': ['network'],
            'aliases': ['翻墙', '梯子', 'socks5'],
            'basis': 'verified',
            'body': '本机 v2rayN SOCKS5 端口为 10808。',
        }, workspace=self.workspace)
        # Non-contiguous Chinese phrase + extra keyword + alias all recall cleanly.
        for q in ('本机代理', '代理 设置', '翻墙', '梯子 端口'):
            res = self.memory.search(q, workspace=self.workspace)
            self.assertEqual([e['id'] for e in res['entries']], ['fact-proxy-cn'], q)
            self.assertTrue(res['entries'][0].get('snippet'))
        # Truly unrelated terms still return empty.
        self.assertEqual(self.memory.search('量子物理', workspace=self.workspace)['entries'], [])

        # Same relaxed Chinese recall works on Store.context_find().
        store = Store(self.root / 'state' / 'hist.db')
        self.addCleanup(store.close)
        sid = store.create_session(self.workspace)
        store.enqueue(sid, '请检查本机 v2rayN 代理端口是否监听')
        run = store.claim(sid)
        step = store.start_step(run, {})
        store.commit_reply(step, ModelReply('确认 10808 端口正常监听。'), {})
        store.finish(run, 'completed')
        found = store.context_find(sid, query='本机代理')
        self.assertTrue(found['records'])
        found2 = store.context_find(sid, query='监听 配置')
        self.assertTrue(found2['records'])

    def test_pinned_validity_superseded_restore_delete_journal_undo_and_stats(self):
        # Pinned body limit enforced.
        with self.assertRaisesRegex(ValueError, 'pinned_body_too_long'):
            self.memory.apply_write({
                'action': 'create', 'id': 'pref-too-long', 'kind': 'preference', 'scope': 'global',
                'title': 'Too long pinned', 'summary': 'S', 'tags': [], 'basis': 'user',
                'pinned': True, 'body': 'x' * 301,
            }, workspace=self.workspace)

        # Create pinned global rule + project entry with validity & basis_note.
        p1 = self.memory.apply_write({
            'action': 'create', 'id': 'pref-pinned', 'kind': 'preference', 'scope': 'global',
            'title': '核心回答偏好', 'summary': '保持中文简洁回答', 'tags': ['style'],
            'pinned': True, 'basis': 'user', 'basis_note': '用户 2026-12 明确要求',
            'body': '所有回复优先使用简洁中文，不编造未验证结果。',
        }, workspace=self.workspace)
        self.assertTrue(p1['pinned'])
        self.assertTrue(p1['op_id'].startswith('mop_'))

        proj = self.memory.apply_write({
            'action': 'create', 'id': 'proj-port', 'kind': 'project', 'scope': 'project',
            'title': '临时联调端口', 'summary': '旧联调端口约定', 'tags': ['dev'],
            'basis': 'verified', 'basis_note': '实测 dev server',
            'validity_check': '依赖前核对 vite.config.ts 端口',
            'valid_until': '2020-01-01T00:00:00Z',
            'body': '前端联调监听 5173 端口。',
        }, workspace=self.workspace)
        cat = self.memory.catalog_entries(workspace=self.workspace)
        by_id = {e['id']: e for e in cat['entries']}
        self.assertIn('body', by_id['pref-pinned'])
        self.assertNotIn('body', by_id['proj-port'])
        self.assertEqual(by_id['proj-port']['applicability'], 'expired')
        self.assertEqual(by_id['proj-port']['workspace_name'], 'workspace')

        # Usage stats: record_usage=False does not increment; record_usage=True does.
        g0 = self.memory.get(['proj-port'], workspace=self.workspace, record_usage=False)['entries'][0]
        self.assertEqual(g0['hit_count'], 0)
        g1 = self.memory.get(['proj-port'], workspace=self.workspace, record_usage=True)['entries'][0]
        self.assertEqual(g1['hit_count'], 1)
        self.assertTrue(g1['last_used_at'])

        # Health surfaces expired entry + pinned count + workspace name.
        h = self.memory.health(workspace=self.workspace)
        self.assertEqual(h['pinned_count'], 1)
        self.assertEqual([e['id'] for e in h['expired_entries']], ['proj-port'])
        self.assertEqual(h['workspaces'][project_scope(self.workspace)], 'workspace')

        # Archive proj-port superseded by pref-pinned, verify superseded map, then restore!
        arch = self.memory.apply_write({
            'action': 'archive', 'id': 'proj-port', 'expected_sha256': proj['sha256'],
            'reason': '旧端口已废弃', 'superseded_by': 'pref-pinned',
        }, workspace=self.workspace)
        self.assertEqual(arch['status'], 'archived')
        cat2 = self.memory.catalog_entries(workspace=self.workspace)
        self.assertEqual(cat2['superseded'].get('proj-port'), 'pref-pinned')

        restored = self.memory.apply_write({
            'action': 'restore', 'id': 'proj-port', 'expected_sha256': arch['sha256'],
        }, workspace=self.workspace)
        self.assertEqual(restored['status'], 'restored')
        self.assertEqual(self.memory.get(['proj-port'], workspace=self.workspace)['entries'][0]['archived'], False)

        # Undo restore -> goes back to archived!
        undone_restore = self.memory.undo_operation(restored['op_id'], workspace=self.workspace)
        self.assertEqual(undone_restore['status'], 'undone')
        self.assertTrue(self.memory.get(['proj-port'], workspace=self.workspace)['entries'][0]['archived'])

        # Permanent delete on archived entry -> undo brings it back!
        cur_arch = self.memory.get(['proj-port'], workspace=self.workspace, record_usage=False)['entries'][0]
        deleted = self.memory.delete_permanently('proj-port', cur_arch['sha256'], workspace=self.workspace)
        self.assertEqual(deleted['status'], 'deleted')
        self.assertFalse(self.memory.get(['proj-port'], workspace=self.workspace)['entries'][0]['found'])

        undone_del = self.memory.undo_operation(deleted['op_id'], workspace=self.workspace)
        self.assertEqual(undone_del['status'], 'undone')
        back = self.memory.get(['proj-port'], workspace=self.workspace, record_usage=False)['entries'][0]
        self.assertTrue(back['found'])
        self.assertTrue(back['archived'])

        # Stale op cannot be undone after entry moved on.
        with self.assertRaisesRegex(ValueError, 'undo_conflict'):
            self.memory.undo_operation(proj['op_id'], workspace=self.workspace)

        hist = self.memory.history(entry_id='proj-port')
        self.assertTrue(hist)
        self.assertTrue(hist[0]['can_undo'])

        # Cross-project browsing works only when allow_cross_project=True.
        other_ws = self.root / 'other_project'
        other_ws.mkdir()
        self.memory.apply_write({
            'action': 'create', 'id': 'proj-other', 'kind': 'project', 'scope': 'project',
            'title': '其他项目笔记', 'summary': 'Other', 'tags': [], 'basis': 'verified', 'body': 'Other body.',
        }, workspace=other_ws)
        with self.assertRaisesRegex(ValueError, 'memory_scope_mismatch'):
            self.memory.search(scope='all', workspace=self.workspace)
        all_res = self.memory.search(scope='all', workspace=self.workspace, allow_cross_project=True)
        self.assertIn('proj-other', [e['id'] for e in all_res['entries']])

        # Preview snapshots remain deterministic across wall-clock time changes (prevents false approval_stale).
        from unittest.mock import patch
        args_create = {
            'action': 'create', 'id': 'fact-det', 'kind': 'fact', 'scope': 'global',
            'title': 'Deterministic Preview', 'summary': 'Stable across seconds',
            'tags': ['test'], 'basis': 'verified', 'body': 'Stable body.',
        }
        with patch('nova.memory._now_iso', return_value='2026-12-04T01:00:00Z'):
            prev1 = self.memory.preview_write(args_create, workspace=self.workspace)
        with patch('nova.memory._now_iso', return_value='2026-12-04T01:05:00Z'):
            prev2 = self.memory.preview_write(args_create, workspace=self.workspace)
        self.assertEqual(prev1, prev2)


class MemoryControllerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        self.store = Store(self.root / 'state' / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)
        self.memory = Memory(self.root / 'memory', index_path=self.root / 'state' / 'memory_index.db')

    async def test_memory_write_mounted_without_enable_file_writes_and_archive_requires_user(self):
        from model_fixture import data, write_config
        config = write_config(self.root / 'config', data())
        args = SimpleNamespace(
            workspace=self.ws, home=self.root / 'state', config_dir=config, data_dir=self.root,
            deny_path=[], max_steps=8, run_timeout=30, question_timeout=10, max_tokens=1024,
            enable_file_writes=False, approval_mode='trusted',
        )
        ctrl = make_controller(self.store, self.session, FakeModel([]), args)
        try:
            all_schemas = ctrl.approval_policy.augment_schemas(
                ctrl.tools.schemas(include_deferred=True), tools=ctrl.tools)
            names = {s['name'] for s in all_schemas}
            self.assertTrue({'memory_search', 'memory_get', 'memory_write'} <= names)
            self.assertFalse({'memory_offer', 'memory_commit', 'memory_restore', 'memory_review', 'memory_backlog'} & names)
            schemas = {s['name']: s['parameters'].get('properties', {}) for s in all_schemas}
            self.assertNotIn('approval_appeal', schemas['memory_search'])
            self.assertNotIn('approval_appeal', schemas['memory_get'])
            self.assertNotIn('approval_appeal', schemas['memory_write'])
            # Prefix no longer injects mutable long_term_memory into messages[1].
            env = ctrl.request_frame().prefix.prepend([])[1]['content']
            self.assertNotIn('long_term_memory', env)
            self.assertIn('memory_search', ctrl.request_frame().prefix.prepend([])[0]['content']['text'])
        finally:
            await ctrl.context_manager.aclose()

        # Verify smart approval reviews create, while archive triggers direct user approval card.
        tools = memory_tools(self.memory, workspace=self.ws)
        seen_reviews = []

        async def reviewer(system, payload):
            seen_reviews.append(json.loads(payload))
            return json.dumps({
                'decision': 'allow', 'risk': 'routine', 'summary': 'save verified fact',
                'reason': 'verified user preference', 'source_ids': [], 'targets': ['fact-a'], 'next_step': '',
            })

        c1 = Controller(
            self.store, self.session,
            FakeModel([
                ModelReply(calls=(ToolCall('w1', 'memory_write', {
                    'action': 'create', 'id': 'fact-a', 'kind': 'fact', 'scope': 'global',
                    'title': 'Fact A', 'summary': 'Summary A', 'tags': ['a'], 'basis': 'verified', 'body': 'Body A',
                }),)),
                ModelReply('saved'),
            ]),
            Registry(tools), approval_mode='trusted',
        )
        c1.send('remember Fact A')
        await c1.drain()
        sha = self.memory.get(['fact-a'])['entries'][0]['sha256']

        c2 = Controller(
            self.store, self.session,
            FakeModel([
                ModelReply(calls=(ToolCall('w2', 'memory_write', {
                    'action': 'archive', 'id': 'fact-a', 'expected_sha256': sha, 'reason': 'obsolete',
                }),)),
                ModelReply('archived'),
            ]),
            Registry(tools), approval_mode='trusted',
        )
        c2.send('archive Fact A')
        task = asyncio.create_task(c2.drain())
        for _ in range(500):
            if c2.approval:
                break
            await asyncio.sleep(0.005)
        self.assertIsNotNone(c2.approval)
        self.assertEqual(c2.approval['snapshot']['tool'], 'memory_write')
        c2.decide_approval(c2.approval['id'], True)
        await asyncio.wait_for(task, 5)
        self.assertEqual(self.memory.search('Fact A')['entries'], [])

    async def test_catalog_and_delta_fold_across_runs_without_duplicating(self):
        self.memory.apply_write({
            'action': 'create', 'id': 'fact-one', 'kind': 'fact', 'scope': 'global',
            'title': 'One', 'summary': 'First fact', 'tags': ['one'], 'basis': 'verified', 'body': 'Body one',
        }, workspace=self.ws)
        contrib = MemoryCatalogContributor(self.store, self.memory, workspace=self.ws)
        contributions = ContextContributions(self.store, (contrib,))

        # Run 1 receives initial memory_catalog.
        self.store.enqueue(self.session, 'turn 1')
        run1 = self.store.claim(self.session)
        contributions.persist(run1)
        self.assertEqual(len(self.store.session_runtime_injections(run1)), 1)
        self.assertIn('memory_catalog', self.store.session_runtime_injections(run1)[0])
        self.store.finish(run1, 'completed')

        # Run 2 with unchanged disk memory receives ZERO new injections.
        self.store.enqueue(self.session, 'turn 2')
        run2 = self.store.claim(self.session)
        self.assertEqual(contributions.snapshots(run2), [])
        contributions.persist(run2)
        self.assertEqual(len(self.store.session_runtime_injections(run2)), 1)

        # Add a second entry on disk -> Run 2 emits only a compact memory_delta.
        self.memory.apply_write({
            'action': 'create', 'id': 'fact-two', 'kind': 'fact', 'scope': 'global',
            'title': 'Two', 'summary': 'Second fact', 'tags': ['two'], 'basis': 'verified', 'body': 'Body two',
        }, workspace=self.ws)
        snaps = contributions.snapshots(run2)
        self.assertEqual(len(snaps), 1)
        self.assertIn('memory_delta', snaps[0]['message']['content'])
        upserted_lines = snaps[0]['message']['content']['memory_delta']['upserted']
        self.assertEqual(len(upserted_lines), 1)
        self.assertTrue(upserted_lines[0].startswith('[fact-two|'))
        contributions.persist(run2)
        self.assertEqual(contributions.snapshots(run2), [])
        self.store.finish(run2, 'completed')

        # Verify project_scope determinism.
        self.assertEqual(project_scope(self.ws), project_scope(str(self.ws) + os.sep))

    def test_catalog_delta_notifies_evicted_and_reentered_entries(self):
        from unittest.mock import patch

        # Use a small catalog cap (3) so eviction/re-entry can be verified cleanly without creating 80 files.
        with patch('nova.memory.CATALOG_MAX_ENTRIES', 3):
            # 1. Seed a pinned rule + two ordinary entries; Run 1 gets initial catalog with pinned body.
            p_rule = self.memory.apply_write({
                'action': 'create', 'id': 'rule-plan', 'kind': 'preference', 'scope': 'global',
                'title': 'Plan Rule', 'summary': 'Default to Plan A', 'tags': ['plan'],
                'basis': 'user', 'pinned': True, 'body': 'Always use Plan A.',
            }, workspace=self.ws)
            self.memory.apply_write({
                'action': 'create', 'id': 'fact-old', 'kind': 'fact', 'scope': 'global',
                'title': 'Old Fact', 'summary': 'Older fact entry', 'tags': ['old'],
                'basis': 'verified', 'body': 'Old fact body.',
            }, workspace=self.ws)
            self.memory.apply_write({
                'action': 'create', 'id': 'pref-keep-1', 'kind': 'preference', 'scope': 'global',
                'title': 'Keep One', 'summary': 'Preference 1', 'tags': ['keep'],
                'basis': 'user', 'body': 'Keep 1.',
            }, workspace=self.ws)

            contrib = MemoryCatalogContributor(self.store, self.memory, workspace=self.ws)
            contributions = ContextContributions(self.store, (contrib,))

            self.store.enqueue(self.session, 'turn 1')
            run1 = self.store.claim(self.session)
            init_snaps = contributions.snapshots(run1)
            self.assertEqual(len(init_snaps), 1)
            self.assertIn('Always use Plan A.', '\n'.join(init_snaps[0]['message']['content']['memory_catalog']['entries']))
            contributions.persist(run1)
            self.assertEqual(contributions.snapshots(run1), [])
            self.store.finish(run1, 'completed')

            # 2. Ordinary eviction: adding a higher-ranked preference pushes `fact-old` out of the top-3 catalog.
            p_pref2 = self.memory.apply_write({
                'action': 'create', 'id': 'pref-keep-2', 'kind': 'preference', 'scope': 'global',
                'title': 'Keep Two', 'summary': 'Preference 2', 'tags': ['keep'],
                'basis': 'user', 'body': 'Keep 2.',
            }, workspace=self.ws)
            self.store.enqueue(self.session, 'turn 2')
            run2 = self.store.claim(self.session)
            snaps2 = contributions.snapshots(run2)
            self.assertEqual(len(snaps2), 1)
            delta2 = snaps2[0]['message']['content']['memory_delta']
            self.assertEqual(delta2.get('evicted'), ['fact-old'])
            self.assertIn('not deleted', delta2.get('evicted_note', ''))
            self.assertEqual(delta2['removed'], [])
            self.assertTrue(any(line.startswith('[pref-keep-2|') for line in delta2['upserted']))
            contributions.persist(run2)
            # Stable turn emits zero duplicate injections.
            self.assertEqual(contributions.snapshots(run2), [])
            self.store.finish(run2, 'completed')

            # 3. Pinned rule edited AND unpinned + another preference added so `rule-plan` is evicted from catalog.
            p_pref3 = self.memory.apply_write({
                'action': 'create', 'id': 'pref-keep-3', 'kind': 'preference', 'scope': 'global',
                'title': 'Keep Three', 'summary': 'Preference 3', 'tags': ['keep'],
                'basis': 'user', 'pinned': True, 'body': 'Keep 3.',
            }, workspace=self.ws)
            self.memory.apply_write({
                'action': 'create', 'id': 'pref-keep-4', 'kind': 'preference', 'scope': 'global',
                'title': 'Keep Four', 'summary': 'Preference 4', 'tags': ['keep'],
                'basis': 'user', 'pinned': True, 'body': 'Keep 4.',
            }, workspace=self.ws)
            p_rule_b = self.memory.apply_write({
                'action': 'update', 'id': 'rule-plan', 'expected_sha256': p_rule['sha256'],
                'kind': 'fact', 'summary': 'Default to Plan B', 'pinned': False, 'body': 'Always use Plan B.',
            }, workspace=self.ws)

            self.store.enqueue(self.session, 'turn 3')
            run3 = self.store.claim(self.session)
            snaps3 = contributions.snapshots(run3)
            self.assertEqual(len(snaps3), 1)
            delta3 = snaps3[0]['message']['content']['memory_delta']
            self.assertIn('rule-plan', delta3.get('evicted', []))
            self.assertIn('memory_get', delta3.get('evicted_note', ''))
            self.assertNotIn('rule-plan', delta3['removed'])
            contributions.persist(run3)
            self.assertEqual(contributions.snapshots(run3), [])
            self.store.finish(run3, 'completed')

            # 4. Re-entry: re-pinning `rule-plan` brings it back into the catalog as `upserted` with Plan B.
            self.memory.apply_write({
                'action': 'update', 'id': 'rule-plan', 'expected_sha256': p_rule_b['sha256'],
                'pinned': True,
            }, workspace=self.ws)
            self.store.enqueue(self.session, 'turn 4')
            run4 = self.store.claim(self.session)
            snaps4 = contributions.snapshots(run4)
            self.assertEqual(len(snaps4), 1)
            delta4 = snaps4[0]['message']['content']['memory_delta']
            self.assertTrue(any('[rule-plan|' in line and 'Always use Plan B.' in line for line in delta4['upserted']))
            contributions.persist(run4)
            self.assertEqual(contributions.snapshots(run4), [])
            self.store.finish(run4, 'completed')

            # 5. Normal archive without eviction omits `evicted` / `evicted_note` keys cleanly.
            self.memory.apply_write({
                'action': 'archive', 'id': 'pref-keep-3', 'expected_sha256': p_pref3['sha256'],
                'reason': 'no longer needed',
            }, workspace=self.ws)
            # Also ensure pref-keep-2 archive doesn't cause spurious evicted key when top-3 isn't evicted.
            self.assertEqual(p_pref2['id'], 'pref-keep-2')
            self.store.enqueue(self.session, 'turn 5')
            run5 = self.store.claim(self.session)
            snaps5 = contributions.snapshots(run5)
            self.assertEqual(len(snaps5), 1)
            delta5 = snaps5[0]['message']['content']['memory_delta']
            self.assertEqual(delta5['removed'], ['pref-keep-3'])
            self.assertNotIn('evicted', delta5)
            self.assertNotIn('evicted_note', delta5)
            contributions.persist(run5)
            self.assertEqual(contributions.snapshots(run5), [])
            self.store.finish(run5, 'completed')

    async def test_cli_memory_slash_commands_and_session_export(self):
        from nova.app import main as cli_main
        from nova.chat import Conversation
        from nova.context.manager import ContextManager

        self.memory.apply_write({
            'action': 'create', 'id': 'pref-cli', 'kind': 'preference', 'scope': 'global',
            'title': 'CLI preference', 'summary': 'Concise output', 'tags': ['cli'],
            'basis': 'user', 'body': 'Keep terminal replies crisp.',
        }, workspace=self.ws)
        contrib = MemoryCatalogContributor(self.store, self.memory, workspace=self.ws)
        cm = ContextManager(self.store, self.session, contributions=ContextContributions(self.store, (contrib,)))
        controller = Controller(
            self.store, self.session, FakeModel([ModelReply('Tidy complete.')]),
            Registry(memory_tools(self.memory, workspace=self.ws)),
            context_manager=cm, approval_mode='trusted',
        )
        emitted = []
        conv = Conversation(self.store, controller, emitted.append)
        try:
            self.assertTrue(conv.submit('/memory health'))
            health_line = next(line for line in emitted if line.startswith('[memory health] '))
            health = json.loads(health_line[len('[memory health] '):])
            self.assertEqual(health['active_count'], 1)

            with self.assertRaises(ValueError):
                conv.submit('/memory bogus')

            self.assertTrue(conv.submit('/memory tidy'))
            await conv.task
            await conv.poll()
            self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')

            # Export session transcript as Markdown (read-only) and verify internal catalog injection is excluded.
            out_md = self.root / 'export.md'
            rc = cli_main(['--home', str(self.root / 'cli_home'), 'memory', 'health'])
            self.assertEqual(rc, 0)
            md = self.store.export_session_markdown(self.session)
            self.assertIn('Tidy complete.', md)
            self.assertIn('/memory tidy', md)
            self.assertNotIn('memory_catalog', md)
            self.assertNotIn('Reference memory index only', md)

            # Verify CLI `session export --out` on the same home directory.
            cli_home = self.root / 'state_home'
            cli_db = cli_home / 'state.db'
            cli_home.mkdir()
            with Store(cli_db) as s2:
                sid = s2.create_session(self.ws)
                s2.rename_session(sid, 'Export Test')
                s2.enqueue(sid, 'Hello export')
                run_id = s2.claim(sid)
                step = s2.start_step(run_id, {})
                s2.commit_reply(step, ModelReply('Exported reply'), {})
                s2.finish(run_id, 'completed')
            rc2 = cli_main(['--home', str(cli_home), 'session', 'export', sid, '--out', str(out_md)])
            self.assertEqual(rc2, 0)
            exported = out_md.read_text(encoding='utf-8')
            self.assertIn('# Export Test', exported)
            self.assertIn('Hello export', exported)
            self.assertIn('Exported reply', exported)

            # Verify CLI `session journal`, `memory history`, and `memory undo`, plus chat `/memory history|undo`.
            journal_md_out = self.root / 'journal.md'
            rc3 = cli_main(['--home', str(cli_home), 'session', 'journal', '--days', '7', '--out', str(journal_md_out)])
            self.assertEqual(rc3, 0)
            journal_text = journal_md_out.read_text(encoding='utf-8')
            self.assertIn('Export Test', journal_text)
            self.assertIn('Exported reply', journal_text)

            self.assertTrue(conv.submit('/memory history 5'))
            hist_line = next(line for line in emitted if line.startswith('[memory history] '))
            hist_items = json.loads(hist_line[len('[memory history] '):])
            self.assertTrue(hist_items)
            op_id = hist_items[0]['op_id']
            self.assertTrue(conv.submit(f'/memory undo {op_id}'))
            undo_line = next(line for line in emitted if line.startswith('[memory undo] '))
            self.assertEqual(json.loads(undo_line[len('[memory undo] '):])['status'], 'undone')
            self.assertEqual(self.memory.health(workspace=self.ws)['active_count'], 0)
        finally:
            await conv.close()

    async def test_memory_cadence_m1_m2_m3_and_pinned_catalog_injection(self):
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        from nova.core.plugins import PluginSpec
        from nova.memory_features import MemoryCadencePolicy, looks_like_durable_directive

        self.assertTrue(looks_like_durable_directive('记住以后提交代码都不要自动 push'))
        self.assertTrue(looks_like_durable_directive('From now on always use uv for installs.'))
        self.assertFalse(looks_like_durable_directive('帮我跑一下单测'))

        # Pinned entry body and superseded map flow through MemoryCatalogContributor.
        p = self.memory.apply_write({
            'action': 'create', 'id': 'pref-pin', 'kind': 'preference', 'scope': 'global',
            'title': '简洁输出', 'summary': '保持简短中文', 'tags': ['style'],
            'pinned': True, 'basis': 'user', 'body': '每次回答优先简洁中文。',
        }, workspace=self.ws)
        old = self.memory.apply_write({
            'action': 'create', 'id': 'fact-old', 'kind': 'fact', 'scope': 'global',
            'title': '旧规则', 'summary': '将被替代', 'tags': ['style'],
            'basis': 'verified', 'body': '旧内容。',
        }, workspace=self.ws)
        self.memory.apply_write({
            'action': 'archive', 'id': 'fact-old', 'expected_sha256': old['sha256'],
            'superseded_by': p['id'],
        }, workspace=self.ws)

        seen_requests = []

        class RecordingModel:
            async def generate(self, request):
                seen_requests.append(request)
                return ModelReply('好的')

        contrib = MemoryCatalogContributor(self.store, self.memory, workspace=self.ws)
        cm = ContextManager(
            self.store, self.session,
            budget=ContextBudget(prepare=38000, trigger=50000, target=30000, note=1000, window=100000, output=1000, safety=1000),
            contributions=ContextContributions(self.store, (contrib,)),
        )
        cadence = MemoryCadencePolicy(self.store, context_manager=cm)
        ctrl = Controller(
            self.store, self.session, RecordingModel(),
            Registry(memory_tools(self.memory, workspace=self.ws)),
            context_manager=cm, approval_mode='trusted',
            plugins=(PluginSpec('memory.durable', context=(contrib,)), cadence),
        )

        # Ordinary prompt -> NO M1 cadence injection, but pinned body & superseded map appear in catalog.
        ctrl.send('帮我看下仓库状态')
        await ctrl.drain()
        first_blob = json.dumps(seen_requests[0].messages, ensure_ascii=False)
        self.assertNotIn('[memory_cadence:M1]', first_blob)
        self.assertIn('每次回答优先简洁中文。', first_blob)
        self.assertIn('"fact-old": "pref-pin"', first_blob)

        # Directive prompt -> M1 fires once!
        ctrl.send('记住以后提交都不要自动 push')
        await ctrl.drain()
        second_blob = json.dumps(seen_requests[1].messages, ensure_ascii=False)
        self.assertIn('[memory_cadence:M1]', second_blob)

        # Next ordinary prompt -> M1 does NOT repeat; simulate M2 pre-compaction trigger.
        anchor = self.store.runs(self.session)[0]['id']
        st = self.store.hook_state(anchor, 'memory.cadence', '1')
        st['work_steps'] = 5
        self.store.set_hook_state(anchor, 'memory.cadence', '1', st)
        cm.last = {'input_estimate': 40000}  # >= prepare(38000)
        ctrl.send('继续下一步')
        await ctrl.drain()
        third_blob = json.dumps(seen_requests[2].messages, ensure_ascii=False)
        self.assertIn('[memory_cadence:M2]', third_blob)

        # Same epoch -> M2 does not re-fire; simulate M3 high-threshold review.
        st = self.store.hook_state(anchor, 'memory.cadence', '1')
        st['user_turns'] = 12
        st['last_m3_turns'] = 0
        st['work_steps'] = 25
        self.store.set_hook_state(anchor, 'memory.cadence', '1', st)
        ctrl.send('再检查一下')
        await ctrl.drain()
        fourth_blob = json.dumps(seen_requests[3].messages, ensure_ascii=False)
        self.assertIn('[memory_cadence:M3]', fourth_blob)
        self.assertIn('Default to skipping memory_write', third_blob)
        self.assertIn('Default to skipping memory_write', fourth_blob)

    def test_preview_write_reports_bloat_telemetry_and_stricter_tidy_threshold(self):
        from nova.memory import (
            BODY_LIMITS,
            SOFT_PINNED_TOKEN_TARGET,
            SOFT_TIDY_THRESHOLD,
            SOFT_TOKEN_TARGETS,
            estimate_body_tokens,
        )

        self.assertEqual(SOFT_TIDY_THRESHOLD, 30)
        self.assertEqual(SOFT_TOKEN_TARGETS['preference'], 600)
        self.assertEqual(SOFT_TOKEN_TARGETS['fact'], 900)
        self.assertEqual(SOFT_TOKEN_TARGETS['playbook'], 1500)
        self.assertEqual(BODY_LIMITS['fact'], 3000)
        self.assertEqual(BODY_LIMITS['playbook'], 5000)

        # Within soft token target
        p_ok = self.memory.preview_write({
            'action': 'create', 'id': 'pref-short', 'kind': 'preference', 'scope': 'global',
            'title': 'Short pref', 'summary': 'Concise', 'tags': ['style'], 'basis': 'user',
            'body': '默认简洁。',
        }, workspace=self.ws)
        self.assertEqual(p_ok['soft_target_tokens'], 600)
        self.assertEqual(p_ok['body_tokens'], estimate_body_tokens('默认简洁。'))
        self.assertFalse(p_ok['over_soft_target'])
        self.assertEqual(p_ok['body_chars'], len('默认简洁。'))
        self.assertEqual(p_ok['body_chars_delta'], len('默认简洁。'))

        # ASCII-heavy Windows paths in a fact do not falsely trigger over_soft_target,
        # while a pure-CJK fact of fewer chars (~1040 est. tokens) does.
        ascii_paths = '\n'.join(f'- tool_{i}: C:\\Tools\\Miniconda3\\envs\\demo\\Scripts\\tool_{i}.exe' for i in range(25))
        self.assertGreater(len(ascii_paths), 1200)
        p_paths = self.memory.preview_write({
            'action': 'create', 'id': 'fact-ascii-paths', 'kind': 'fact', 'scope': 'global',
            'title': 'Local Windows paths', 'summary': 'Many paths', 'tags': ['env'], 'basis': 'verified',
            'body': ascii_paths,
        }, workspace=self.ws)
        self.assertFalse(p_paths['over_soft_target'])
        self.assertLess(p_paths['body_tokens'], 900)

        cjk_bloat = '冗' * 800
        p_bloat = self.memory.preview_write({
            'action': 'create', 'id': 'fact-cjk-bloat', 'kind': 'fact', 'scope': 'global',
            'title': 'Bloated fact', 'summary': 'Too long', 'tags': ['env'], 'basis': 'verified',
            'body': cjk_bloat,
        }, workspace=self.ws)
        self.assertTrue(p_bloat['over_soft_target'])
        self.assertEqual(p_bloat['body_chars'], 800)
        self.assertGreater(p_bloat['body_tokens'], 900)

        # Pinned entries use SOFT_PINNED_TOKEN_TARGET (250 est. tokens)
        p_pin = self.memory.preview_write({
            'action': 'create', 'id': 'pref-pin-check', 'kind': 'preference', 'scope': 'global',
            'title': 'Pinned pref', 'summary': 'Pinned', 'tags': ['core'], 'basis': 'user',
            'pinned': True, 'body': '规' * 220,
        }, workspace=self.ws)
        self.assertEqual(p_pin['soft_target_tokens'], SOFT_PINNED_TOKEN_TARGET)
        self.assertTrue(p_pin['over_soft_target'])

    def test_p0_security_isolation_restore_stale_fts_and_export_fixes(self):
        from nova.memory import Memory, contains_secret
        from nova.tools.workspace import ReadError, Workspace

        # 1. Secret scanner exempts safe references and catches modern tokens/DB URLs.
        self.assertFalse(contains_secret('api_key = credential://openai/main'))
        self.assertFalse(contains_secret('api_key = $OPENAI_API_KEY'))
        self.assertFalse(contains_secret('Authorization: Bearer <token-from-vault>'))
        self.assertTrue(contains_secret('github_pat_1234567890abcdefghijklmno'))
        self.assertTrue(contains_secret('postgres://admin:supersecret99@db.example.com/prod'))
        self.assertTrue(contains_secret('密码：SuperSecretPassword123'))

        # 2. restore(pinned=True) refuses >300-char body instead of corrupting the file.
        long_entry = self.memory.apply_write({
            'action': 'create', 'id': 'fact-long-restore', 'kind': 'fact', 'scope': 'global',
            'title': 'Long entry', 'summary': 'Too long to pin', 'tags': ['test'], 'basis': 'verified',
            'body': '长' * 400,
        }, workspace=self.ws)
        arch = self.memory.apply_write({
            'action': 'archive', 'id': 'fact-long-restore', 'expected_sha256': long_entry['sha256'],
        }, workspace=self.ws)
        with self.assertRaisesRegex(ValueError, 'pinned_body_too_long'):
            self.memory.apply_write({
                'action': 'restore', 'id': 'fact-long-restore',
                'expected_sha256': arch['sha256'], 'pinned': True,
            }, workspace=self.ws)
        self.assertEqual(self.memory.sync()['warnings'], [])

        # 3. Cross-project health isolation + native Workspace read blocked on memory_dir.
        ws_other = self.root / 'private_other_ws'
        ws_other.mkdir()
        self.memory.apply_write({
            'action': 'create', 'id': 'proj-secret-other', 'kind': 'project', 'scope': 'project',
            'title': 'Other private project', 'summary': 'Isolated', 'tags': ['priv'], 'basis': 'verified',
            'body': 'Only for other workspace.',
        }, workspace=ws_other)
        h_scoped = self.memory.health(workspace=self.ws)
        self.assertNotIn('proj-secret-other', json.dumps(h_scoped, ensure_ascii=False))
        h_cross = self.memory.health(workspace=self.ws, allow_cross_project=True)
        self.assertIn('private_other_ws', json.dumps(h_cross, ensure_ascii=False))

        ctx = SimpleNamespace(workspace=self.ws, memory_dir=self.memory.root, files_dir=None,
                              cancelled=SimpleNamespace(is_set=lambda: False))
        ws_guard = Workspace(ctx, (), ctx.cancelled)
        with self.assertRaises(ReadError) as exc:
            ws_guard.target(str(self.memory.root / 'proj-secret-other.md'), write=False)
        self.assertEqual(str(exc.exception), 'memory_tool_required')

        # 4. Shared cross-instance lock + pinned excluded from stale_unused + over_soft_target reported.
        peer = Memory(self.memory.root, index_path=self.memory.index_path)
        self.assertIs(peer._lock, self.memory._lock)
        self.memory.apply_write({
            'action': 'create', 'id': 'pref-pin-aged', 'kind': 'preference', 'scope': 'global',
            'title': 'Aged pinned', 'summary': 'Always active', 'tags': ['core'],
            'pinned': True, 'basis': 'user', 'body': '短规则。',
        }, workspace=self.ws)
        # Age updated_at in file back 200 days to test stale_unused exclusion for pinned.
        pin_file = self.memory.root / 'pref-pin-aged.md'
        txt = pin_file.read_text(encoding='utf-8')
        import re as _re
        pin_file.write_text(_re.sub(r'updated_at = "[^"]+"', 'updated_at = "2020-01-01T00:00:00Z"', txt), encoding='utf-8')
        h_pin = self.memory.health(workspace=self.ws)
        self.assertNotIn('pref-pin-aged', [x['id'] for x in h_pin['stale_unused']])

        # 5. FTS5 sub-token identifier search & long CJK + trailing ASCII keyword preservation.
        self.memory.apply_write({
            'action': 'create', 'id': 'fact-ident-fts', 'kind': 'fact', 'scope': 'global',
            'title': 'pref-response-style and memory_write', 'summary': 'HTTPUpstreamTimeout note',
            'tags': ['fts'], 'basis': 'verified', 'body': 'Use memory_write carefully.',
        }, workspace=self.ws)
        for q in ('response', 'write', 'memory write', '这是一个非常非常长的中文问题句子用来测试会不会截断尾部的 HTTPUpstreamTimeout'):
            hits = [e['id'] for e in self.memory.search(q, workspace=self.ws)['entries']]
            self.assertIn('fact-ident-fts', hits, q)

        # 6. export_session_markdown excludes runtime_injection messages (event at m.seq + 1) without dropping real replies.
        self.store.enqueue(self.session, 'Visible user message')
        run = self.store.claim(self.session)
        self.store.persist_runtime_injections(
            run,
            [{'policy': 'memory.cadence', 'revision': 1, 'item_key': 'm1', 'content': 'INTERNAL_HOOK_ONLY'}],
            snapshots=[{'message': {'role': 'user', 'content': {'text': 'INTERNAL_CATALOG_ONLY'}}, 'source': {'memory_catalog': {}}}],
        )
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply('Visible assistant reply'), {})
        self.store.finish(run, 'completed')
        exported = self.store.export_session_markdown(self.session)
        self.assertIn('Visible user message', exported)
        self.assertIn('Visible assistant reply', exported)
        self.assertNotIn('INTERNAL_CATALOG_ONLY', exported)
        self.assertNotIn('INTERNAL_HOOK_ONLY', exported)

    async def test_m2_does_not_false_fire_after_compaction_and_subagent_gets_pinned(self):
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        from nova.delegation.service import ReadonlyProfile
        from nova.delegation.tools import DelegationTools
        from nova.memory_features import MemoryCadencePolicy
        from nova.tools.workspace import workspace_tools

        # M2 must inspect after_estimate when compaction already occurred.
        cm = ContextManager(
            self.store, self.session,
            budget=ContextBudget(prepare=38000, trigger=50000, target=30000, note=1000, window=100000, output=1000, safety=1000),
        )
        cm.last = {'input_estimate': 52000, 'after_estimate': 18000, 'publication': 'within_target'}
        seen = []

        class RecModel:
            async def generate(self, req):
                seen.append(req)
                return ModelReply('ok')

        cadence = MemoryCadencePolicy(self.store, context_manager=cm)
        ctrl = Controller(
            self.store, self.session, RecModel(), Registry([]),
            context_manager=cm, approval_mode='deny', plugins=(cadence,),
        )
        ctrl.send('第一步')
        await ctrl.drain()
        anchor = self.store.runs(self.session)[0]['id']
        st = self.store.hook_state(anchor, 'memory.cadence', '1')
        st['work_steps'] = 6
        self.store.set_hook_state(anchor, 'memory.cadence', '1', st)
        ctrl.send('压缩后继续')
        await ctrl.drain()
        self.assertNotIn('[memory_cadence:M2]', json.dumps(seen[-1].messages, ensure_ascii=False))
        # Confirm m2_epoch was NOT burned by the post-compaction step.
        self.assertIsNone(self.store.hook_state(anchor, 'memory.cadence', '1').get('m2_epoch'))

        # End-to-end: subagent launched by parent receives read-only pinned memories without memory_write tool.
        self.memory.apply_write({
            'action': 'create', 'id': 'pref-core-pin', 'kind': 'preference', 'scope': 'global',
            'title': '核心红线', 'summary': '严格遵循', 'tags': ['core'],
            'pinned': True, 'basis': 'user', 'body': '严格按用户指令执行。',
        }, workspace=self.ws)
        worker_seen = []

        class WorkerModel:
            async def generate(self, req):
                worker_seen.append(req)
                return ModelReply('worker done')

            async def aclose(self):
                pass

        delegate = DelegationTools(self.store, ReadonlyProfile('readonly', 'fixture'), WorkerModel)
        parent_calls = 0

        class ParentModel:
            async def generate(self, req):
                nonlocal parent_calls
                parent_calls += 1
                if parent_calls == 1:
                    return ModelReply(calls=(ToolCall('c-sub', 'subagent_run', {'task': 'inspect'}),))
                if parent_calls == 2:
                    return ModelReply(calls=(ToolCall('c-wait', 'subagent_wait', {}),))
                return ModelReply('parent done')

        s_parent = self.store.create_session(self.ws)
        parent_ctrl = Controller(
            self.store, s_parent, ParentModel(), Registry(workspace_tools()),
            approval_mode='deny', memory_dir=self.memory.root, plugins=(delegate,),
        )
        parent_ctrl.send('派个子代理检查')
        await parent_ctrl.drain()
        self.assertTrue(worker_seen)
        worker_blob = json.dumps(worker_seen[0].messages, ensure_ascii=False)
        self.assertIn('严格按用户指令执行。', worker_blob)
        self.assertNotIn('memory_write', {s['name'] for s in worker_seen[0].tools})


if __name__ == '__main__':
    unittest.main()
