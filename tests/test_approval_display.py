import asyncio
from pathlib import Path
import tempfile
import unittest

from nova.core.approval import format_approval
from nova.core.approval_display import describe_approval
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.execution import execution_tools
from nova.tools.registry import Registry


class ApprovalDisplayTests(unittest.IsolatedAsyncioTestCase):
    def test_code_run_redline_produces_plain_language_summary_and_clean_script(self):
        snap = {
            'tool': 'code_run',
            'arguments': {
                'type': 'powershell',
                'script': 'git push --force origin main\nWrite-Host done',
                'summary': '强制推送到主分支',
                'cwd': 'site',
                'timeout': 30,
            },
            'preview': {
                'type': 'powershell',
                'script': 'git push --force origin main\nWrite-Host done',
                'cwd': 'site',
                'timeout': 30,
            },
        }
        assess = {
            'decision': 'ask',
            'risk': 'high',
            'route': 'guardrail',
            'summary': 'code_run 触发高危红线保护',
            'reason': '护栏拦截：破坏性Git操作',
        }
        disp = describe_approval(snap, assess)
        self.assertEqual(disp['title'], '执行脚本：强制推送到主分支')
        self.assertEqual(disp['risk_level'], 'high')
        self.assertEqual(disp['risk_label'], '高风险')
        self.assertEqual(disp['route_label'], '红线护栏')
        self.assertEqual(disp['why'], '破坏性Git操作')
        self.assertIn('覆盖仓库历史', disp['consequence'])
        self.assertEqual(disp['detail_kind'], 'script')
        self.assertIn('2 行', disp['detail_label'])
        self.assertEqual(disp['detail_text'], 'git push --force origin main\nWrite-Host done')

        cli_text = format_approval({'id': 'ap1', 'snapshot': snap, 'assessment': assess, 'display': disp})
        self.assertIn('[approval ap1] [高风险 · 红线护栏] 执行脚本：强制推送到主分支 (code_run)', cli_text)
        self.assertIn('原因：破坏性Git操作', cli_text)
        self.assertIn('git push --force origin main', cli_text)
        self.assertNotIn('\\n', cli_text)
        self.assertIn('Use /approve ap1 or /deny ap1', cli_text)

    def test_file_patch_uses_diff_stats_and_clean_diff_detail(self):
        diff = '--- before/.git/config\n+++ after/.git/config\n@@ -1,2 +1,2 @@\n-[core]\n+[core]\n+autocrlf = false\n'
        snap = {
            'tool': 'file_patch',
            'arguments': {'path': '.git/config'},
            'preview': {'path': '.git/config', 'diff': diff, 'bytes': 42},
        }
        assess = {
            'risk': 'high',
            'route': 'guardrail',
            'reason': '护栏拦截：目标路径属于系统密钥或 Git 钩子保护范围 (.git/config)',
        }
        disp = describe_approval(snap, assess)
        self.assertEqual(disp['title'], '局部修改文件：.git/config')
        self.assertEqual(disp['detail_kind'], 'diff')
        self.assertIn('+2 / -1', disp['detail_label'])
        self.assertEqual(disp['detail_text'], diff)
        self.assertIn('Git 自动执行配置', disp['consequence'])

    def test_infers_script_intent_when_summary_omitted(self):
        snap = {
            'tool': 'code_run',
            'arguments': {'type': 'python', 'script': 'import shutil\nshutil.rmtree("build")'},
            'preview': {'type': 'python', 'script': 'import shutil\nshutil.rmtree("build")', 'cwd': '.'},
        }
        assess = {'risk': 'high', 'route': 'guardrail', 'reason': '护栏拦截：递归删除文件'}
        disp = describe_approval(snap, assess)
        self.assertEqual(disp['title'], '执行脚本：删除文件或目录')
        self.assertIn('永久删除', disp['consequence'])

    async def test_controller_attaches_display_to_pending_approval(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            base = Path(root)
            sid = store.create_session(base)
            model = FakeModel([
                ModelReply(calls=(ToolCall('d1', 'code_run', {
                    'type': 'python',
                    'script': 'import shutil; shutil.rmtree("tmp_dir")',
                    'summary': '清理临时目录 tmp_dir',
                }),)),
                ModelReply(text='stopped'),
            ])
            ctrl = Controller(store, sid, model, Registry(execution_tools()), approval_mode='trusted')
            seen = []

            def on_approval(pending):
                if pending is not None:
                    seen.append(pending)
                    ctrl.decide_approval(pending['id'], False)

            ctrl.on_approval = on_approval
            ctrl.send('clean tmp_dir')
            await asyncio.wait_for(ctrl.drain(), 15)
            self.assertEqual(len(seen), 1)
            disp = seen[0].get('display')
            self.assertIsNotNone(disp)
            self.assertEqual(disp['title'], '执行脚本：清理临时目录 tmp_dir')
            self.assertEqual(disp['risk_label'], '高风险')
            self.assertEqual(disp['route_label'], '红线护栏')
            self.assertEqual(disp['detail_kind'], 'script')


if __name__ == '__main__':
    unittest.main()
