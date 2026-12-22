"""Phase 4 tests: update_steps checklist, black-box summary arg, relaxed progress guidance, and task_memory default off."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from model_fixture import data, write_config
from nova.core.types import ModelReply, ToolCall
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.prompt import PROGRESS_GUIDANCE
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.steps import STEPS_POLICY, STEPS_REVISION, session_run_steps


class ContextPhase4Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'sample.txt').write_text('hello phase 4\n', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.ws))

    def _args(self, **overrides):
        base = dict(
            home=self.root / 'home',
            config_dir=self.root / 'config',
            workspace=self.ws,
            deny_path=[],
            max_steps=8,
            run_timeout=15,
            question_timeout=10,
            max_tokens=1024,
            enable_code_run=True,
            enable_file_writes=True,
            enable_web=True,
            approval_mode='auto',
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def _dummy_model(self, replies=()):
        model = FakeModel(list(replies))
        model.spec = SimpleNamespace(
            context_window=128000, context_safety=2048, output_reserve=4096,
            vision=True, protocol='oai_chat', max_tokens=4096,
        )
        return model

    async def test_update_steps_runs_in_parallel_persists_and_surfaces_in_desktop_bridge(self):
        replies = [
            ModelReply(text='', calls=(
                ToolCall('c1', 'update_steps', {'steps': [
                    {'title': '阅读目标文件', 'status': 'in_progress'},
                    {'title': '汇总结果', 'status': 'pending'},
                ]}),
                ToolCall('c2', 'file_read', {'path': 'sample.txt'}),
            )),
            ModelReply(text='', calls=(
                ToolCall('c3', 'update_steps', {'steps': [
                    {'title': '阅读目标文件', 'status': 'done'},
                    {'title': '汇总结果', 'status': 'done'},
                ]}),
            )),
            ModelReply(text='全部完成。', calls=()),
        ]
        ctrl = make_controller(self.store, self.session, self._dummy_model(replies), self._args())
        try:
            # Verify tool metadata: approval-free & concurrent-safe
            tool = ctrl.tools.get('update_steps')
            self.assertIsNotNone(tool)
            self.assertTrue(tool.concurrent_safe)
            self.assertFalse(tool.requires_approval)
            self.assertFalse(tool.may_have_effect)

            self.store.enqueue(self.session, '读取 sample.txt 并汇报')
            await ctrl.drain()
            run_id = self.store.latest_run_id(self.session)
            self.assertIsNotNone(run_id)

            # Hook state persisted the final checklist
            saved = self.store.hook_state(run_id, STEPS_POLICY, STEPS_REVISION)
            self.assertEqual(saved, {'steps': [
                {'title': '阅读目标文件', 'status': 'done'},
                {'title': '汇总结果', 'status': 'done'},
            ]})

            # Event emitted for incremental Desktop sync
            events = self.store.db.execute(
                "SELECT kind, payload_json FROM events WHERE session_id=? AND run_id=? AND kind='run_steps_updated'",
                (self.session, run_id),
            ).fetchall()
            self.assertEqual(len(events), 2)

            # session_run_steps helper returns the steps
            by_run = session_run_steps(self.store, self.session, [run_id])
            self.assertEqual(by_run[run_id], saved['steps'])

            # DesktopBridge snapshot & sync expose run_steps
            bridge = DesktopBridge(self.store, self._args())
            snap = bridge.snapshot(self.session)
            self.assertIn('run_steps', snap)
            self.assertEqual(snap['run_steps'][run_id], saved['steps'])

            synced = bridge.sync(self.session, 0)
            self.assertFalse(synced['reset'])
            self.assertEqual(synced['run_steps'][run_id], saved['steps'])
        finally:
            await ctrl.context_manager.aclose()

    async def test_update_steps_rejects_whitespace_only_titles(self):
        replies = [
            ModelReply(text='', calls=(
                ToolCall('c1', 'update_steps', {'steps': [
                    {'title': '   ', 'status': 'pending'},
                ]}),
            )),
            ModelReply(text='已处理', calls=()),
        ]
        ctrl = make_controller(self.store, self.session, self._dummy_model(replies), self._args())
        try:
            self.store.enqueue(self.session, '测试空步骤')
            await ctrl.drain()
            run_id = self.store.latest_run_id(self.session)
            self.assertEqual(self.store.hook_state(run_id, STEPS_POLICY, STEPS_REVISION), {})
            call = self.store.db.execute(
                "SELECT state, result_json FROM calls WHERE provider_call_id='c1'"
            ).fetchone()
            self.assertEqual(call['state'], 'failed')
            self.assertIn('empty_steps', call['result_json'])
        finally:
            await ctrl.context_manager.aclose()

    async def test_black_box_tools_accept_optional_summary_argument(self):
        cfg_dir = write_config(self.root / 'config', data())
        ctrl = make_controller(
            self.store, self.session, self._dummy_model(),
            self._args(config_dir=cfg_dir, subagent_mode='auto', subagent_model='main'),
        )
        try:
            for name in ('code_run', 'web_execute_js', 'subagent_run'):
                tool = ctrl.tools.get(name)
                self.assertIsNotNone(tool, f'missing tool {name}')
                props = tool.schema['properties']
                self.assertIn('summary', props, f'{name} missing summary schema property')
                self.assertEqual(props['summary']['type'], 'string')
                self.assertNotIn('summary', tool.schema.get('required', []))

            # Verify code_run executes cleanly when summary is passed
            self.store.set_approval_mode(self.session, 'auto')
            replies = [
                ModelReply(text='', calls=(
                    ToolCall('c1', 'code_run', {
                        'script': 'print(42)',
                        'type': 'python',
                        'summary': '打印测试数字',
                    }),
                )),
                ModelReply(text='完成', calls=()),
            ]
            ctrl2 = make_controller(self.store, self.session, self._dummy_model(replies), self._args())
            try:
                self.store.enqueue(self.session, '跑一个打印')
                await ctrl2.drain()
                call = self.store.db.execute(
                    "SELECT state, args_json, result_json FROM calls WHERE provider_call_id='c1'"
                ).fetchone()
                self.assertEqual(call['state'], 'succeeded')
                self.assertIn('打印测试数字', call['args_json'])
                self.assertIn('42', call['result_json'])
            finally:
                await ctrl2.context_manager.aclose()
        finally:
            await ctrl.context_manager.aclose()

    async def test_progress_guidance_relaxed_and_task_memory_defaults_off(self):
        self.assertNotIn('<summary>', PROGRESS_GUIDANCE)
        self.assertNotIn('update_steps', PROGRESS_GUIDANCE)
        self.assertIn('summary', PROGRESS_GUIDANCE)

        ctrl = make_controller(self.store, self.session, self._dummy_model(), self._args())
        try:
            self.assertIsNone(ctrl.tools.get('task_checkpoint'))
            sys_text = ctrl.request_frame().prefix.prepend([])[0]['content']['text']
            self.assertIn('update_steps', sys_text)
            self.assertNotIn('task_checkpoint', sys_text)
        finally:
            await ctrl.context_manager.aclose()

        ctrl_opt_in = make_controller(
            self.store, self.session, self._dummy_model(),
            self._args(enable_task_memory=True),
        )
        try:
            self.assertIsNotNone(ctrl_opt_in.tools.get('task_checkpoint'))
        finally:
            await ctrl_opt_in.context_manager.aclose()


if __name__ == '__main__':
    unittest.main()
