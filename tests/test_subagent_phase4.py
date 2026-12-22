"""Phase 4 regressions: automation cleanup, workspace CodeGraph decoupling, and project ledger fixes."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nova.automation.repository import Repository
from nova.automation.service import AutomationHost
from nova.automation.tools import AutomationTools
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import WorkerProfile
from nova.delegation.tools import DelegationTools
from nova.project.codegraph import ProjectCodeGraph
from nova.project.tools import ProjectTools
from nova.store import migrations
from nova.store.sqlite import Store
from nova.tools.activation import ToolActivationPlugin
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class Phase4GovernanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'app.py').write_text('def greet():\n    return "hi"\n', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    async def test_automation_tools_deferred_draft_hidden_approval_inherited_and_deletable(self):
        # Activation hides automation tools by default until activated, driven by AutomationTools' own ToolGroupSpec.
        auto_plugin = AutomationTools(self.store)
        groups = auto_plugin.describe().tool_groups
        self.assertEqual([(g.id, g.tools) for g in groups], [
            ('automation', ('automation_draft', 'automation_tasks')),
        ])
        activation = ToolActivationPlugin(self.store, self.session)
        seen_tools = []
        async def capture_gen(request):
            seen_tools.append({t['name'] for t in request.tools})
            return ModelReply('ok')
        ctrl = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=capture_gen)),
            Registry(workspace_tools()),
            plugins=(auto_plugin, activation),
        )
        ctrl.send('normal chat')
        await ctrl.drain()
        visible = seen_tools[0]
        self.assertNotIn('automation_draft', visible)
        self.assertNotIn('automation_tasks', visible)
        self.assertIn('activate_tools', visible)

        # Inherit source approval mode and hide unstarted disabled draft from sidebar.
        self.store.set_approval_mode(self.session, 'trusted')
        repo = Repository(self.store)
        spec = {
            'name': 'Daily check', 'prompt': 'Check status', 'kind': 'interval',
            'interval': 120, 'mode': 'remind', 'enabled': False, 'max_steps': 5, 'time_budget': 60,
        }
        task = repo.save(self.session, spec)
        self.assertEqual(self.store.approval_mode(task['session']), 'trusted')

        sidebar_ids = [s['id'] for s in self.store.desktop_sessions()]
        self.assertIn(self.session, sidebar_ids)
        self.assertNotIn(task['session'], sidebar_ids)
        # Direct lookup still works.
        self.assertEqual(len(self.store.session_summaries(session=task['session'])), 1)

        # Enabling makes the automation session visible in sidebar.
        enabled = repo.enable(task['id'], True, task['revision'])
        self.assertIn(enabled['session'], [s['id'] for s in self.store.desktop_sessions()])

        # Deleting removes task + soft-deletes idle dedicated session; revision guard rejects stale revision.
        with self.assertRaises(ValueError):
            repo.delete(enabled['id'], enabled['revision'] - 1)
        repo.delete(enabled['id'], enabled['revision'])
        self.assertEqual(repo.tasks(), [])
        self.assertIsNotNone(self.store.session_info(enabled['session'])['deleted_at'])
        self.assertNotIn(enabled['session'], [s['id'] for s in self.store.desktop_sessions()])

    async def test_automation_delete_service_op_works(self):
        bridge = SimpleNamespace(store=self.store, demo=True)
        host = AutomationHost(bridge)
        saved = await host.handle({
            'op': 'automation_save',
            'session': self.session,
            'spec': {
                'name': 'Watch', 'prompt': 'Ping', 'kind': 'interval',
                'interval': 60, 'mode': 'remind', 'enabled': False, 'max_steps': 4, 'time_budget': 30,
            },
        })
        task = saved['task']
        res = await host.handle({'op': 'automation_delete', 'task': task['id'], 'revision': task['revision']})
        self.assertEqual(res, {'deleted': True})
        self.assertEqual(host.repo.tasks(), [])

    async def test_migration_v24_backfills_workspace_codegraph_and_subagent_uses_code_navigate(self):
        # Create a v23 DB with project_codegraph enabled, then upgrade to v24.
        v23_path = self.root / 'v23.db'
        with (patch.object(migrations, 'SCHEMA_VERSION', 23),
              patch.object(migrations, 'MIGRATIONS', tuple(m for m in migrations.MIGRATIONS if m[0] <= 23))):
            s23 = Store(v23_path)
            proj = s23.create_project(self.ws, 'Legacy', ['done'], source='user', reason='init')['id']
            s23.db.execute('INSERT INTO project_codegraph(project_id) VALUES (?)', (proj,))
            s23.close()

        upgraded = Store(v23_path)
        self.addCleanup(upgraded.close)
        self.assertEqual(upgraded.db.execute('PRAGMA user_version').fetchone()[0], migrations.SCHEMA_VERSION)
        self.assertTrue(upgraded.workspace_codegraph_enabled(self.ws))
        self.assertTrue(upgraded.codegraph_enabled(proj))

        # Unbound directory session enables CodeGraph and its subagent can call code_navigate.
        graph = ProjectCodeGraph(self.store, SimpleNamespace(), min_source_files=0)
        self.addAsyncCleanup(graph.close)
        db_file = self.ws / '.codegraph' / 'codegraph.db'

        async def fake_writer(command, root, *args):
            if args == ('--version',):
                return '1.6.3'
            db_file.parent.mkdir(exist_ok=True)
            with closing(sqlite3.connect(db_file)) as db, db:
                db.executescript('''CREATE TABLE IF NOT EXISTS schema_versions(version);
                    DELETE FROM schema_versions; INSERT INTO schema_versions VALUES(16);
                    CREATE TABLE IF NOT EXISTS files(path TEXT);
                    CREATE TABLE IF NOT EXISTS nodes(id TEXT, name TEXT, kind TEXT, file_path TEXT,
                        start_line INTEGER, end_line INTEGER, signature TEXT, docstring TEXT);
                    CREATE TABLE IF NOT EXISTS edges(source TEXT, target TEXT, kind TEXT);
                    DELETE FROM files; INSERT INTO files VALUES('app.py');
                    DELETE FROM nodes;
                    INSERT INTO nodes VALUES('n1','greet','function','app.py',1,2,'def greet()','');''')
            return ''

        with (patch('nova.project.codegraph._writer', return_value=('codegraph',)),
              patch('nova.project.codegraph._command', new=AsyncMock(side_effect=fake_writer))):
            graph.configure(self.session, True)
            await graph.jobs[self.ws]

        self.assertTrue(graph.ready(self.session))

        seen_worker_tools = []
        def make_worker():
            async def gen(request):
                seen_worker_tools.append({t['name'] for t in request.tools})
                return ModelReply('checked symbols')
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        delegate = DelegationTools(
            self.store, WorkerProfile('readonly', 'fast'), make_worker, mode='auto', codegraph=graph,
        )
        replies = [
            ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'Find greet symbol', 'role': 'research'}),)),
            ModelReply('parent done'),
        ]
        idx = 0
        async def parent_gen(request):
            nonlocal idx
            r = replies[idx]
            idx += 1
            return r

        from nova.tools.codegraph import codegraph_plugin
        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()),
            plugins=(delegate, codegraph_plugin(available=lambda: graph.ready(self.session))),
        )
        parent.send('inspect greet')
        await parent.drain()
        self.assertTrue(seen_worker_tools)
        self.assertIn('code_navigate', seen_worker_tools[0])

    def test_register_project_worktree_runs_git_outside_transaction_and_refresh_description_is_accurate(self):
        # Set up a real tiny git repo + worktree to exercise register_project_worktree.
        repo_dir = self.root / 'repo'
        repo_dir.mkdir()
        (repo_dir / 'f.txt').write_text('v1\n', encoding='utf-8')
        def run_git(cwd, *args):
            subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True)
        run_git(repo_dir, 'init')
        run_git(repo_dir, 'config', 'user.email', 'test@example.com')
        run_git(repo_dir, 'config', 'user.name', 'Test')
        run_git(repo_dir, 'add', 'f.txt')
        run_git(repo_dir, 'commit', '-m', 'init')
        head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo_dir, check=True, capture_output=True, text=True).stdout.strip()
        wt_dir = self.root / 'wt1'
        run_git(repo_dir, 'worktree', 'add', str(wt_dir), 'HEAD')

        sess = self.store.create_session(repo_dir)
        proj = self.store.create_project(repo_dir, 'Ship', ['Pass'], source='user', reason='init')
        self.store.bind_project(sess, proj['id'])
        item = self.store.add_work_item(proj['id'], proj['version'], 'Task 1', ['ok'], source='user', reason='plan')
        attempt = self.store.claim_work_item(
            item['id'], item['version'], proj['version'], owner='main', session_id=sess, source='user', reason='claim'
        )
        self.assertEqual(attempt['state'], 'active')

        import nova.project.git as pgit
        tx_states = []
        orig_snapshot = pgit.snapshot
        def spy_snapshot(path):
            tx_states.append(self.store.db.in_transaction)
            return orig_snapshot(path)

        with patch.object(pgit, 'snapshot', side_effect=spy_snapshot):
            record = self.store.register_project_worktree(
                sess, proj['id'], item['id'], item['version'] + 1, proj['version'],
                str(wt_dir), head, workspace=repo_dir,
            )
        self.assertEqual(record['baseline'], head)
        self.assertEqual(tx_states, [False, False])

        # Verify project_refresh tool metadata is accurate and read-only.
        tools = {t.name: t for t in ProjectTools(self.store).tools()}
        refresh = tools['project_refresh']
        self.assertFalse(refresh.may_have_effect)
        self.assertNotIn('reopen', refresh.description.lower())
