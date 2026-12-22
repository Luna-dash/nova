"""Phase 1 tests: CJK-aware + ciphertext-exempt metering, usage calibration, profiles, and reactive overflow recovery."""
import json
from pathlib import Path
import tempfile
import unittest

from nova.context.contracts import CONTEXT_PROFILES, ContextBudget
from nova.context.manager import ContextManager
from nova.context.metering import (
    OPAQUE_REASONING_TOKENS, estimate_json_tokens, estimate_text_tokens, is_context_limit_error,
)
from nova.context.offset import adjusted_budget
from nova.core.controller import Controller
from nova.core.errors import ModelError
from nova.core.types import ModelReply
from nova.model.anthropic import AnthropicMeter
from nova.model.chat_meter import SmartChatMeter
from nova.model.oai_responses import OAIResponsesMeter
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from test_context_manager import Builder


class MeteringAndProfileTests(unittest.TestCase):
    def test_cjk_aware_estimator_weights_non_ascii_higher_and_stays_monotonic(self):
        en = estimate_text_tokens('a' * 400)
        zh = estimate_text_tokens('中' * 400)
        self.assertEqual(en, 100)
        self.assertEqual(zh, 400)
        self.assertGreater(zh, en * 3)
        # Strict monotonicity when appending ASCII or CJK chars.
        prev = 0
        text = ''
        for ch in ('a', 'b', 'c', 'd', '中', '文', 'e', '测'):
            text += ch
            cur = estimate_text_tokens(text)
            self.assertGreaterEqual(cur, prev)
            prev = cur
        # SmartChatMeter counts Chinese significantly higher than ASCII of equal length.
        meter = SmartChatMeter()
        self.assertGreater(
            meter.count([{'role': 'user', 'content': '中' * 300}]),
            meter.count([{'role': 'user', 'content': 'a' * 300}]) * 2,
        )

    def test_opaque_reasoning_blobs_and_thinking_signatures_do_not_inflate_estimate(self):
        from nova.model.replay import replay_metadata

        # OAI Responses encrypted_content 40KB blob counts as fixed allowance, not 10k+ tokens.
        source = {'protocol': 'oai_responses', 'model': 'o4-mini', 'endpoint': 'https://api.openai.com:443/v1'}
        base_msg = {'role': 'assistant', 'content': {
            'text': 'ok',
            'metadata': replay_metadata(source, [
                {'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'A' * 40000},
            ]),
        }}
        plain_msg = {'role': 'assistant', 'content': {'text': 'ok'}}
        rm = OAIResponsesMeter(source=source)
        diff = rm.count([base_msg]) - rm.count([plain_msg])
        self.assertLess(diff, OPAQUE_REASONING_TOKENS + 80)
        self.assertGreaterEqual(diff, OPAQUE_REASONING_TOKENS)

        # Anthropic thinking signature 8KB blob is excluded while thinking text itself is still counted.
        asrc = {'protocol': 'anthropic_messages', 'model': 'claude-sonnet', 'endpoint': 'https://api.anthropic.com:443/v1'}
        short_sig = {'role': 'assistant', 'content': {
            'text': 'ok',
            'metadata': replay_metadata(asrc, [
                {'type': 'thinking', 'thinking': 'step 1', 'signature': 'sig'},
                {'type': 'text', 'text': 'ok'},
            ]),
        }}
        huge_sig = {'role': 'assistant', 'content': {
            'text': 'ok',
            'metadata': replay_metadata(asrc, [
                {'type': 'thinking', 'thinking': 'step 1', 'signature': 'S' * 8000},
                {'type': 'text', 'text': 'ok'},
            ]),
        }}
        am = AnthropicMeter(source=asrc)
        self.assertEqual(am.count([short_sig]), am.count([huge_sig]))
        self.assertGreater(estimate_json_tokens({'text': '中文'}), 0)

    def test_context_profiles_and_explicit_overrides(self):
        for name, expected in CONTEXT_PROFILES.items():
            budget, diag = adjusted_budget(profile=name)
            self.assertEqual(diag['profile'], name)
            self.assertEqual(budget.target, expected['target'])
            self.assertEqual(budget.prepare, expected['prepare'])
            self.assertEqual(budget.trigger, expected['trigger'])
            self.assertEqual(budget.note, expected['note'])
            self.assertEqual(budget.note_limit, (expected['note'] * 5 + 2) // 3)
        # Explicit override beats profile default.
        custom, _ = adjusted_budget(profile='compact', trigger=46000)
        self.assertEqual(custom.target, 14000)
        self.assertEqual(custom.trigger, 46000)
        with self.assertRaises(ValueError):
            adjusted_budget(profile='nonexistent')

    def test_context_limit_error_classification(self):
        self.assertTrue(is_context_limit_error(400, {'error': {'code': 'context_length_exceeded'}}))
        self.assertTrue(is_context_limit_error(400, "This model's maximum context length is 128000 tokens"))
        self.assertTrue(is_context_limit_error(413, 'Prompt is too long: 210000 tokens'))
        self.assertFalse(is_context_limit_error(400, 'invalid json schema'))
        self.assertFalse(is_context_limit_error(500, 'maximum context length'))


class CalibrationAndOverflowRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.tmp.name)

    def _seed_history(self, turns=3, size=2400):
        for i in range(turns):
            self.store.enqueue(self.session, f'turn {i}: ' + 'x' * size)
            run = self.store.claim_next(self.session).run_id
            step = self.store.start_step(run, {'id': f'req-{i}'})
            self.store.commit_reply(step, ModelReply(text=f'reply {i}: ' + 'y' * size), {})
            self.store.finish(run, 'completed')

    async def test_usage_calibration_tracks_provider_prompt_tokens_and_stays_monotonic(self):
        budget = ContextBudget(prepare=4000, trigger=6000, target=2000, note=400,
                               window=32000, output=1000, safety=500)
        manager = ContextManager(self.store, self.session, Builder(), budget=budget, meter=SmartChatMeter())
        try:
            # First real usage sample reports 1.8x actual tokens vs raw estimate -> scale adapts cleanly.
            manager.observe_usage({'prompt_tokens': 1800, 'prompt_tokens_details': {'cached_tokens': 900}},
                                  estimated_tokens=1000, checkpoint_version=0)
            self.assertAlmostEqual(manager._meter_scale, 1.8, places=3)
            self.assertTrue(manager._cache_observed)
            self.assertEqual(manager._last_cached_tokens, 900)
            # Anchored growth on same checkpoint adds scaled delta on top of exact anchor_actual.
            self.assertEqual(manager.calibrated_estimate(1200, checkpoint_version=0, allow_anchor=True), 2160)
            # Monotonic prefix search (allow_anchor=False) scales linearly.
            self.assertEqual(manager.calibrated_estimate(500, allow_anchor=False), 900)
            self.assertLessEqual(
                manager.calibrated_estimate(400, allow_anchor=False),
                manager.calibrated_estimate(500, allow_anchor=False),
            )
            # Second sample smooths via EMA (0.6*1.8 + 0.4*1.0 = 1.48).
            manager.observe_usage({'prompt_tokens': 1000}, estimated_tokens=1000, checkpoint_version=0)
            self.assertAlmostEqual(manager._meter_scale, 1.48, places=3)
        finally:
            await manager.aclose()

    async def test_reactive_overflow_recovery_compacts_and_retries_once(self):
        self._seed_history(turns=3, size=3000)
        budget = ContextBudget(prepare=44000, trigger=54000, target=3000, note=400,
                               window=128000, output=4096, safety=2048)
        builder = Builder()
        manager = ContextManager(self.store, self.session, builder, budget=budget, meter=SmartChatMeter())
        attempts = []

        class OverflowOnceModel:
            async def generate(self, request):
                attempts.append(request)
                if len(attempts) == 1:
                    raise ModelError('Prompt exceeds provider limit', category='context_limit', retryable=False)
                return ModelReply(text='recovered cleanly', usage={'prompt_tokens': 1200, 'completion_tokens': 20})

        controller = Controller(self.store, self.session, OverflowOnceModel(), Registry(),
                                context_manager=manager)
        try:
            controller.send('final question after long history')
            await controller.drain()
            self.assertEqual(len(attempts), 2)
            self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
            # Compaction actually published before the retry and reduced message count.
            self.assertEqual(self.store.context_checkpoint(self.session)['version'], 1)
            self.assertLess(len(attempts[1].messages), len(attempts[0].messages))
            # Audit event recorded.
            ev = self.store.db.execute(
                "SELECT payload_json FROM events WHERE session_id=? AND kind='context_overflow_recovery'",
                (self.session,),
            ).fetchone()
            self.assertIsNotNone(ev)
            self.assertEqual(json.loads(ev[0])['category'], 'context_limit')
        finally:
            await manager.aclose()

    async def test_reactive_overflow_fails_cleanly_on_second_overflow_without_infinite_loop(self):
        self._seed_history(turns=2, size=3000)
        budget = ContextBudget(prepare=44000, trigger=54000, target=3000, note=400,
                               window=128000, output=4096, safety=2048)
        manager = ContextManager(self.store, self.session, Builder(), budget=budget, meter=SmartChatMeter())
        attempts = 0

        class AlwaysOverflowModel:
            async def generate(self, request):
                nonlocal attempts
                attempts += 1
                raise ModelError('Still too long', category='context_limit', retryable=False)

        controller = Controller(self.store, self.session, AlwaysOverflowModel(), Registry(),
                                context_manager=manager)
        try:
            controller.send('still fails')
            await controller.drain()
            self.assertEqual(attempts, 2)
            self.assertEqual(self.store.run(controller.last_run)['status'], 'failed')
            self.assertIn('context_limit', self.store.run(controller.last_run)['end_reason'])
        finally:
            await manager.aclose()


if __name__ == '__main__':
    unittest.main()
