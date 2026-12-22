"""Cache usage accounting across supported wire protocols."""
import unittest
from nova.usage import normalize_usage, empty_usage, add_usage


class UsageTests(unittest.TestCase):
    def test_openai_chat_and_responses(self):
        for raw in (
            {'prompt_tokens': 100, 'completion_tokens': 10, 'total_tokens': 110,
             'prompt_tokens_details': {'cached_tokens': 80}},
            {'input_tokens': 100, 'output_tokens': 10, 'total_tokens': 110,
             'input_tokens_details': {'cached_tokens': 80}},
        ):
            self.assertEqual(normalize_usage(raw), dict(prompt_tokens=100, completion_tokens=10,
                total_tokens=110, cached_tokens=80, cache_input_tokens=100, cache_reported_steps=1))

    def test_anthropic_includes_reads_and_writes_once(self):
        raw = dict(input_tokens=20, prompt_tokens=20, output_tokens=10, completion_tokens=10,
                   total_tokens=30, cache_read_input_tokens=80, cache_creation_input_tokens=100)
        result = normalize_usage(raw)
        self.assertEqual(result['prompt_tokens'], 200)
        self.assertEqual(result['total_tokens'], 210)
        self.assertEqual(result['cached_tokens'], 80)
        self.assertEqual(result['cache_input_tokens'], 200)

    def test_missing_zero_invalid(self):
        for raw in (None, 'bad json', [], {'prompt_tokens': True}, {'completion_tokens': -1}):
            self.assertEqual(normalize_usage(raw), {})
        self.assertNotIn('cached_tokens', normalize_usage({'prompt_tokens': 10}))
        self.assertEqual(normalize_usage({'prompt_tokens': 10, 'prompt_tokens_details': {'cached_tokens': 0}})['cached_tokens'], 0)
        for cached in (True, -1, 11, '5'):
            self.assertNotIn('cached_tokens', normalize_usage({'prompt_tokens': 10, 'prompt_tokens_details': {'cached_tokens': cached}}))

    def test_partial_coverage_weighted_totals(self):
        totals = empty_usage()
        for raw in ({'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 80}},
                    {'prompt_tokens': 900, 'prompt_tokens_details': {'cached_tokens': 90}},
                    {'prompt_tokens': 1000}):
            add_usage(totals, normalize_usage(raw))
        self.assertEqual(totals['prompt_tokens'], 2000)
        self.assertEqual(totals['cached_tokens'] / totals['cache_input_tokens'], .17)
        self.assertEqual(totals['cache_reported_steps'], 2)

    def test_estimate_cost_rates_and_edge_cases(self):
        from nova.usage import estimate_cost
        pricing = {
            'input_per_1m': 2.0,
            'cached_input_per_1m': 0.5,
            'cache_write_per_1m': 2.5,
            'output_per_1m': 8.0,
            'currency': 'USD',
        }
        usage = {
            'prompt_tokens': 1_000_000,
            'cached_tokens': 400_000,
            'cache_creation_tokens': 100_000,
            'completion_tokens': 250_000,
        }
        # uncached = 500k * 2.0 = 1.0, cached = 400k * 0.5 = 0.2, write = 100k * 2.5 = 0.25, output = 250k * 8.0 = 2.0
        cost = estimate_cost(usage, pricing)
        self.assertEqual(cost['currency'], 'USD')
        self.assertAlmostEqual(cost['cost'], 3.45, places=6)
        self.assertIsNone(estimate_cost({}, pricing))
        self.assertIsNone(estimate_cost(usage, None))

    def test_session_usage_accounts_fallback_profiles_and_mixed_currencies(self):
        import json
        import tempfile
        from pathlib import Path
        from nova.store.sqlite import Store
        from nova.usage import session_usage

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'state.db')
            try:
                session = store.create_session(Path(tmp))
                store.enqueue(session, 'cost test')
                run = store.claim(session)
                s1 = store.start_step(run, {
                    'model': {'profile_id': 'main_usd', 'fallback': {'active': 'main_usd'}},
                })
                store.db.execute(
                    'UPDATE steps SET usage_json=? WHERE id=?',
                    (json.dumps({'prompt_tokens': 500_000, 'completion_tokens': 100_000}), s1),
                )
                s2 = store.start_step(run, {
                    'model': {'profile_id': 'main_usd', 'fallback': {'active': 'backup_usd'}},
                })
                store.db.execute(
                    'UPDATE steps SET usage_json=? WHERE id=?',
                    (json.dumps({'prompt_tokens': 1_000_000, 'completion_tokens': 0}), s2),
                )

                usd_pricing = {
                    'main_usd': {'input_per_1m': 1.0, 'output_per_1m': 2.0, 'currency': 'USD'},
                    'backup_usd': {'input_per_1m': 0.5, 'output_per_1m': 1.0, 'currency': 'USD'},
                }
                totals = session_usage(
                    store.db, session, pricing_by_profile=usd_pricing,
                    default_profile_id='main_usd', db_path=store.path,
                )
                # Step 1: 0.5 + 0.2 = 0.7; Step 2 (fallback backup_usd): 0.5 -> total 1.2 USD
                self.assertEqual(totals['cost_reported_steps'], 2)
                self.assertEqual(totals['cost_currency'], 'USD')
                self.assertAlmostEqual(totals['estimated_cost'], 1.2, places=6)

                mixed_pricing = {
                    'main_usd': {'input_per_1m': 1.0, 'output_per_1m': 2.0, 'currency': 'USD'},
                    'backup_usd': {'input_per_1m': 3.0, 'output_per_1m': 6.0, 'currency': 'CNY'},
                }
                mixed = session_usage(
                    store.db, session, pricing_by_profile=mixed_pricing,
                    default_profile_id='main_usd', db_path=store.path,
                )
                self.assertNotIn('estimated_cost', mixed)
                self.assertEqual(mixed['cost_by_currency'], {'CNY': 3.0, 'USD': 0.7})
            finally:
                store.close()
