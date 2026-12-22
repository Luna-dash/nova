"""Phase 0 tests: deferred tool group activation, fixed-base slimming, and compact memory catalog."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

from nova.core.types import ModelReply, ToolCall
from nova.memory import Memory
from nova.memory_features import MemoryCatalogContributor
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.activation import GROUP_MAP


class ToolActivationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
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
            enable_gui=True,
            enable_codegraph=True,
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

    async def test_core_tools_are_lean_and_extensions_are_deferred(self):
        ctrl = make_controller(self.store, self.session, self._dummy_model(), self._args())
        try:
            frame = ctrl.request_frame()
            active_names = {t['name'] for t in frame.tools}
            all_names = {t['name'] for t in ctrl.tools.schemas(include_deferred=True)}

            # Always-loaded core includes web_search, web_fetch, activate_tools, and update_steps.
            for core_tool in ('list_files', 'file_read', 'search_text', 'file_write',
                              'file_patch', 'code_run', 'web_search', 'web_fetch',
                              'activate_tools', 'update_steps', 'ask_user'):
                self.assertIn(core_tool, active_names)

            # Extension suites are deferred out of initial schema list.
            win_gui_tools = ('gui_list_windows', 'gui_capture_window', 'gui_uia_snapshot')
            deferred_tools = [
                'read_attachment', 'export_attachment', 'read_image',
                'memory_search', 'memory_write', 'memory_get',
                'web_scan', 'web_execute_js', 'web_map',
                'gui_ocr',
                'context_find', 'context_page', 'output_read',
                'credential_catalog', 'credential_request',
                'request_read_access', 'code_navigate', 'report_task',
            ]
            if sys.platform == 'win32':
                deferred_tools.extend(win_gui_tools)
            for deferred_tool in deferred_tools:
                self.assertNotIn(deferred_tool, active_names)
                self.assertIn(deferred_tool, all_names)
            if sys.platform != 'win32':
                for win_only in win_gui_tools:
                    self.assertNotIn(win_only, active_names)
                    self.assertNotIn(win_only, all_names)

            # Uninitialized vault hides credentials even from the deferred catalog text.
            sys_text = frame.prefix.prepend([])[0]['content']['text']
            self.assertIn('activate_tools', sys_text)
            self.assertIn('- gui:', sys_text)
            self.assertIn('- browser:', sys_text)
            self.assertNotIn('- credentials:', sys_text)
        finally:
            await ctrl.context_manager.aclose()

    async def test_activate_tools_updates_frame_mid_run_and_persists_monotonically(self):
        from nova.tools.history import HISTORY_DATABASE_GUIDANCE

        model = self._dummy_model([
            ModelReply(calls=(ToolCall('a1', 'activate_tools', {'groups': ['history']}),)),
            ModelReply(calls=(ToolCall('c1', 'context_find', {'limit': 5}),)),
            ModelReply(text='History checked.'),
        ])
        ctrl = make_controller(self.store, self.session, model, self._args())
        try:
            ctrl.send('检查历史')
            await ctrl.drain()
            self.assertEqual(len(model.requests), 3)

            # Step 1 did not expose history tools or HISTORY_DATABASE_GUIDANCE.
            step1_tools = {t['name'] for t in model.requests[0].tools}
            self.assertNotIn('context_find', step1_tools)
            self.assertNotIn(HISTORY_DATABASE_GUIDANCE, model.requests[0].messages[0]['content']['text'])

            # Step 2 (same run!) immediately exposes history group + HISTORY_DATABASE_GUIDANCE.
            step2_tools = {t['name'] for t in model.requests[1].tools}
            self.assertTrue({'context_find', 'context_page', 'output_read'} <= step2_tools)
            self.assertIn(HISTORY_DATABASE_GUIDANCE, model.requests[1].messages[0]['content']['text'])

            # New controller instance on the same session preserves monotonic activation from SQLite.
            ctrl2 = make_controller(self.store, self.session, self._dummy_model(), self._args())
            try:
                reloaded_tools = {t['name'] for t in ctrl2.request_frame().tools}
                self.assertTrue({'context_find', 'context_page', 'output_read'} <= reloaded_tools)
            finally:
                await ctrl2.context_manager.aclose()
        finally:
            await ctrl.context_manager.aclose()

    async def test_host_auto_activates_memory_on_directive_and_memory_get_when_nonempty(self):
        from nova.capability_prompts import MEMORY_GUIDANCE

        # Seed one memory entry -> memory_get becomes core immediately.
        args = self._args()
        mem = Memory.for_runtime(args, self.store)
        mem.apply_write({
            'action': 'create', 'id': 'pref-pkg', 'kind': 'preference', 'scope': 'global',
            'title': '包管理器', 'summary': '默认使用 pnpm', 'tags': ['node'],
            'basis': 'user', 'body': '优先使用 pnpm。',
        }, workspace=self.ws)

        model = self._dummy_model([ModelReply(text='已记住。')])
        ctrl = make_controller(self.store, self.session, model, args)
        try:
            idle_tools = {t['name'] for t in ctrl.request_frame().tools}
            self.assertIn('memory_get', idle_tools)
            self.assertNotIn('memory_write', idle_tools)

            # User sends a durable directive -> memory group auto-activates before step 1 LLM call!
            ctrl.send('请记住以后一律使用英文 commit message')
            await ctrl.drain()
            step1_tools = {t['name'] for t in model.requests[0].tools}
            self.assertTrue({'memory_get', 'memory_search', 'memory_write'} <= step1_tools)
            self.assertIn(MEMORY_GUIDANCE, model.requests[0].messages[0]['content']['text'])
        finally:
            await ctrl.context_manager.aclose()

    async def test_host_auto_activates_attachments_when_session_has_artifact(self):
        doc_path = self.ws / 'notes.txt'
        doc_path.write_text('hello document', encoding='utf-8')
        ctrl = make_controller(self.store, self.session, self._dummy_model([ModelReply(text='ok')]), self._args())
        try:
            self.assertNotIn('read_attachment', {t['name'] for t in ctrl.request_frame().tools})
            ctrl.media.attachments.import_file(self.session, str(doc_path), workspace=self.ws)
            names = {t['name'] for t in ctrl.request_frame().tools}
            self.assertTrue({'read_attachment', 'export_attachment', 'read_image'} <= names)
        finally:
            await ctrl.context_manager.aclose()

    async def test_direct_call_to_deferred_tool_still_validates_schema_and_cannot_bypass_disabled(self):
        # 1) Calling deferred tool directly with invalid args fails schema validation and activates its group.
        model = self._dummy_model([
            ModelReply(calls=(ToolCall('bad1', 'context_page', {}),)),  # missing required record_id
            ModelReply(text='Corrected.'),
        ])
        ctrl = make_controller(self.store, self.session, model, self._args(enable_gui=False))
        try:
            ctrl.send('测试直接调用')
            await ctrl.drain()
            calls = self.store.calls(ctrl.last_run)
            self.assertEqual(calls[0]['state'], 'not_started')
            self.assertEqual(json.loads(calls[0]['result_json'])['reason'], 'invalid_arguments')
            # Group was activated for the retry step.
            self.assertIn('context_page', {t['name'] for t in model.requests[1].tools})

            # 2) Disabled feature (enable_gui=False) cannot be activated or called.
            model2 = self._dummy_model([
                ModelReply(calls=(ToolCall('act_gui', 'activate_tools', {'groups': ['gui']}),)),
                ModelReply(calls=(ToolCall('call_gui', 'gui_list_windows', {}),)),
                ModelReply(text='GUI unavailable.'),
            ])
            ctrl.model = model2
            ctrl.send('列出窗口')
            await ctrl.drain()
            run2_calls = self.store.calls(ctrl.last_run)
            act_res = json.loads(run2_calls[0]['result_json'])
            self.assertEqual(act_res.get('unavailable'), ['gui'])
            self.assertEqual(json.loads(run2_calls[1]['result_json'])['reason'], 'unknown_tool')
        finally:
            await ctrl.context_manager.aclose()

    def test_compact_memory_catalog_line_format_preserves_metadata_and_shrinks_payload(self):
        mem = Memory(self.root / 'mem', index_path=self.root / 'mem_idx.db')
        for i in range(10):
            mem.apply_write({
                'action': 'create',
                'id': f'fact-item-{i}',
                'kind': 'fact',
                'scope': 'global',
                'title': f'环境条目 {i}',
                'summary': f'端口 {10000 + i} 服务说明',
                'tags': ['env', f's{i}'],
                'aliases': [f'svc-{i}'],
                'pinned': i == 0,
                'basis': 'verified',
                'body': f'详细坐标 {i}',
            }, workspace=self.ws)
        self.store.enqueue(self.session, 'hello')
        run = self.store.claim(self.session)
        contrib = MemoryCatalogContributor(self.store, mem, workspace=self.ws)
        snaps = contrib.snapshots(run)
        self.assertEqual(len(snaps), 1)
        entries = snaps[0]['message']['content']['memory_catalog']['entries']
        self.assertEqual(len(entries), 10)
        self.assertTrue(all(isinstance(line, str) for line in entries))
        pinned_line = next(line for line in entries if '[fact-item-0|' in line)
        self.assertIn('pinned', pinned_line)
        self.assertIn('详细坐标 0', pinned_line)
        self.assertIn('tags=env,s0', pinned_line)
        self.assertIn('aliases=svc-0', pinned_line)
        # Compact single-line representation stays well under legacy JSON object encoding size.
        encoded_compact = json.dumps(entries, ensure_ascii=False)
        raw_dicts = mem.catalog_entries(workspace=self.ws)['entries']
        encoded_dicts = json.dumps(raw_dicts, ensure_ascii=False)
        self.assertLess(len(encoded_compact), int(len(encoded_dicts) * 0.65))
        self.assertIn('history', GROUP_MAP)


if __name__ == '__main__':
    unittest.main()
