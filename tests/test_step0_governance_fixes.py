"""Regression tests for Step 0 cross-component P0 governance fixes."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from nova.attachments import AttachmentService, read_attachment_tool
from nova.context.media import MediaProjector
from nova.context.microcompact import microcompact_prior_runs
from nova.core.types import ModelRequest, ToolContext
from nova.desktop import DesktopBridge
from nova.gui import adb
from nova.model.anthropic import AnthropicConfig, AnthropicModel
from nova.model.native import MAX_RESPONSE_BYTES
from nova.store.sqlite import Store
from nova.tools.gui import gui_plugin


def _write_config_dir(root: Path) -> Path:
    cfg = root / 'config'
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / 'channels.toml').write_text(
        '[channels.test]\nbase_url = "https://local.invalid/v1"\ndriver = "oai_models"\napi_key = "k"\n',
        encoding='utf-8',
    )
    (cfg / 'models.toml').write_text(
        '[models.main]\nchannel = "test"\nmodel_id = "claude-3-7-sonnet-20250219"\n'
        'protocol = "anthropic_messages"\ncontext_window = 128000\nmax_tokens = 8192\n'
        'parameters = { thinking_budget = 4096 }\n'
        '[models.fast]\nchannel = "test"\nmodel_id = "gpt-4o-mini"\n'
        'protocol = "oai_chat"\ncontext_window = 128000\nmax_tokens = 4096\n',
        encoding='utf-8',
    )
    (cfg / 'settings.toml').write_text(
        '[selection]\nmain = "main"\ncompaction = "fast"\n',
        encoding='utf-8',
    )
    return cfg


class Step0GovernanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_s01_desktop_settings_sync_all_limits_and_web_search_discard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _write_config_dir(root)
            store = Store(root / 'state.db')
            try:
                args = SimpleNamespace(
                    home=root, config_dir=cfg, deny_path=(),
                    max_steps=180, run_timeout=0, question_timeout=300,
                    model_retries=2, model_retry_timeout=1200,
                    tool_batch_chars=12000, file_read_chars=12000, code_run_chars=8000,
                    tool_result_view='compact', context_plugins=None,
                    context_profile=None, context_offset=None,
                    context_prepare=None, context_trigger=None, context_target=None, context_note=None,
                    no_context_notes=False, enable_file_writes=True, enable_code_run=True,
                    enable_web=False, enable_gui=False, approval_mode='trusted',
                    file_scope='workspace', trusted_paths=(),
                )
                bridge = DesktopBridge(store, args, demo=True)
                cfg_data = await bridge.handle({'op': 'model_config'})
                saved = await bridge.handle({
                    'op': 'save_model_config',
                    'revision': cfg_data['revision'],
                    'kind': 'settings',
                    'values': {
                        'tool_batch_chars': 16000,
                        'file_read_chars': 14000,
                        'model_retries': 4,
                        'max_steps': 120,
                    },
                })
                self.assertEqual(bridge.args.tool_batch_chars, 16000)
                self.assertEqual(bridge.args.file_read_chars, 14000)
                self.assertEqual(bridge.args.model_retries, 4)
                self.assertEqual(bridge.args.max_steps, 120)

                # Resetting max_steps to None restores RunLimits default (180), never None.
                await bridge.handle({
                    'op': 'save_model_config',
                    'revision': saved['revision'],
                    'kind': 'settings',
                    'values': {'max_steps': None, 'tool_batch_chars': None},
                })
                self.assertEqual(bridge.args.max_steps, 180)
                self.assertEqual(bridge.args.tool_batch_chars, 12000)

                # save_web_search_config discards idle controllers so new tools appear immediately.
                discarded = []

                async def fake_discard():
                    discarded.append(True)

                bridge._discard_idle_controllers = fake_discard
                await bridge.handle({'op': 'save_web_search_config', 'config': {'enabled': False}})
                self.assertEqual(discarded, [True])
            finally:
                store.close()

    async def test_s02_anthropic_sse_allows_over_1mb_wire_framing_but_caps_content(self):
        # Build SSE wire > 1.2 MB while actual text payload is modest (~80 KB).
        chunks = [
            'event: message_start\n'
            'data: {"type":"message_start","message":{"id":"m1","role":"assistant","usage":{"input_tokens":10}}}\n\n',
            'event: content_block_start\n'
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n',
        ]
        for _ in range(15000):
            chunks.append(
                'event: content_block_delta\n'
                'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"abcde"}}\n\n'
            )
        chunks.extend([
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n',
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":500}}\n\n',
            'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ])
        wire = ''.join(chunks).encode('utf-8')
        self.assertGreater(len(wire), MAX_RESPONSE_BYTES)

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=wire))
        async with httpx.AsyncClient(transport=transport) as client:
            model = AnthropicModel(
                AnthropicConfig(model='claude-test', base_url='https://fixture.invalid/v1', max_tokens=4096),
                client=client,
            )
            reply = await model.generate(ModelRequest('r1', ({'role': 'user', 'content': {'text': 'hi'}},), ()))
            self.assertEqual(len(reply.text), 15000 * 5)

        # Oversized actual content (> 1_000_000 chars) is still rejected.
        huge = (
            'event: message_start\n'
            'data: {"type":"message_start","message":{"id":"m2","role":"assistant","usage":{"input_tokens":1}}}\n\n'
            'event: content_block_start\n'
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
            'event: content_block_delta\n'
            f'data: {{"type":"content_block_delta","index":0,"delta":{{"type":"text_delta","text":"{"x" * 1000001}"}}}}\n\n'
            'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
            'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\n'
            'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        ).encode('utf-8')
        transport2 = httpx.MockTransport(lambda req: httpx.Response(200, content=huge))
        async with httpx.AsyncClient(transport=transport2) as client2:
            model2 = AnthropicModel(
                AnthropicConfig(model='claude-test', base_url='https://fixture.invalid/v1', max_tokens=4096),
                client=client2,
            )
            from nova.core.errors import ModelError
            with self.assertRaises(ModelError):
                await model2.generate(ModelRequest('r2', ({'role': 'user', 'content': {'text': 'hi'}},), ()))

    async def test_s03_attach_receipt_inspects_outside_sqlite_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'state'
            home.mkdir()
            ws = root / 'work'
            ws.mkdir()
            doc = ws / 'sample.txt'
            doc.write_text('hello world', encoding='utf-8')
            store = Store(home / 'state.db')
            try:
                args = SimpleNamespace(
                    home=home, config_dir=home, deny_path=(),
                    approval_mode='trusted', file_scope='workspace', trusted_paths=(),
                )
                bridge = DesktopBridge(store, args, demo=True)
                created = await bridge.handle({'op': 'create', 'workspace': str(ws)})
                sid = created['session']['id']

                in_tx_during_inspect = []
                orig_inspect = AttachmentService.inspect_source

                def spy_inspect(self_svc, raw_path):
                    in_tx_during_inspect.append(store.db.in_transaction)
                    return orig_inspect(self_svc, raw_path)

                with patch.object(AttachmentService, 'inspect_source', spy_inspect):
                    res = await bridge.handle({
                        'op': 'attach',
                        'session': sid,
                        'path': str(doc),
                        'submission_id': 'sub-attach-1',
                    })
                self.assertEqual(in_tx_during_inspect, [False])
                self.assertTrue(res['id'].startswith('ref_'))
                # Duplicate submission returns cached receipt without re-inspecting disk.
                with patch.object(AttachmentService, 'inspect_source', spy_inspect):
                    dup = await bridge.handle({
                        'op': 'attach',
                        'session': sid,
                        'path': str(doc),
                        'submission_id': 'sub-attach-1',
                    })
                self.assertEqual(dup['id'], res['id'])
                self.assertEqual(len(in_tx_during_inspect), 1)
            finally:
                store.close()

    async def test_s04_read_verified_skips_reparse_and_gui_ocr_accepts_ref_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'work'
            ws.mkdir()
            doc = ws / 'notes.md'
            doc.write_text('# Title\nhello attachment content\n', encoding='utf-8')
            store = Store(root / 'state.db')
            try:
                sid = store.create_session(str(ws))
                svc = AttachmentService(store, root / 'attachments')
                ref = svc.reference_file(sid, str(doc))

                with patch.object(AttachmentService, 'inspect_source', side_effect=AssertionError('must not reparse')):
                    record, data = svc.read_verified(sid, ref['id'])
                    self.assertEqual(record['id'], ref['id'])
                    self.assertIn(b'hello attachment content', data)

                    tool = read_attachment_tool(svc, sid)
                    ctx = ToolContext(ws, asyncio.Event())
                    out = await tool.execute({'artifact_id': ref['id']}, ctx)
                    self.assertIn('hello attachment content', out['text'])

                    projector = MediaProjector(svc)
                    plan = projector.plan(
                        [{'role': 'user', 'content': {'text': 'read', 'attachments': [{'artifact_id': ref['id']}]}}],
                        {'vision': False}, session=sid, budget=50000,
                    )
                    materialized = await projector.materialize_async(plan, session=sid)
                    att = materialized[0]['content']['attachments'][0]
                    self.assertEqual(att['projection'], 'document')
                    self.assertIn('hello attachment content', att['text'])
            finally:
                store.close()

        spec = gui_plugin().describe()
        ocr = next(t for t in spec.tools if t.name == 'gui_ocr')
        pattern = ocr.schema['properties']['artifact_id']['pattern']
        self.assertRegex('ref_' + 'a' * 32, pattern)
        self.assertRegex('att_' + 'b' * 32, pattern)

    async def test_s05_adb_quotes_shell(self):
        captured = []
        with patch('nova.gui.adb._run_adb', side_effect=lambda argv, serial=None: captured.append(argv)):
            adb.input_text('hello; rm -rf / $(id)')
        self.assertEqual(len(captured), 1)
        arg = captured[0][-1]
        self.assertTrue(arg.startswith("'") and arg.endswith("'"))
        self.assertIn('hello;%srm%s-rf%s/%s$(id)', arg)

    def test_s06_microcompact_web_scan_content_and_archived_fallback(self):
        rows = [
            {
                'run_id': 'r1',
                'message': {
                    'role': 'assistant',
                    'content': {
                        'text': '',
                        'calls': [
                            {'id': 'c1', 'name': 'web_scan'},
                            {'id': 'c2', 'name': 'read_attachment'},
                        ],
                    },
                },
            },
            {
                'run_id': 'r1',
                'message': {
                    'role': 'tool',
                    'content': {
                        'call_id': 'c1',
                        'state': 'succeeded',
                        'result': {'url': 'https://example.com', 'content': 'DOM ' * 1000},
                    },
                },
            },
            {
                'run_id': 'r1',
                'message': {
                    'role': 'tool',
                    'content': {
                        'call_id': 'c2',
                        'state': 'succeeded',
                        'result': {
                            'preview': 'ARCHIVED ' * 500,
                            'output_archive': {'output_id': 'out_123', 'complete': True},
                        },
                    },
                },
            },
        ]
        compacted, count = microcompact_prior_runs(rows, active_run='r2')
        self.assertEqual(count, 2)
        r1 = compacted[1]['message']['content']['result']
        r2 = compacted[2]['message']['content']['result']
        self.assertTrue(r1['microcompacted'])
        self.assertNotIn('content', r1)
        self.assertIn('content_preview', r1)
        self.assertTrue(r2['microcompacted'])
        self.assertNotIn('preview', r2)
        self.assertIn('preview_preview', r2)


if __name__ == '__main__':
    unittest.main()
