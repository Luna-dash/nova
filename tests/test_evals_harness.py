"""Offline end-to-end check of the eval harness: scripted OAI server, real ``nova run``."""
import json
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from model_fixture import data, write_config

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evals.harness import metrics, report, runner, tasks as task_mod  # noqa: E402

TASK_TOML = '''id = "harness-write"
category = "harness"
prompt = "Write hello eval into answer.txt"
max_steps = 6
timeout = 120
'''
CHECK = '''from evals.harness.checklib import Checker, main_guard

@main_guard
def main():
    c = Checker()
    path = c.ws / "answer.txt"
    c.check("answer exists", path.is_file())
    c.check("answer content", path.is_file() and path.read_text(encoding="utf-8") == "hello eval")
    c.check("final text", "done" in c.final_text, c.final_text)
    c.finish()

main()
'''
SOLVE = '''import sys
from pathlib import Path
(Path(sys.argv[1]) / "answer.txt").write_text("hello eval", encoding="utf-8")
'''
MULTI_CHECK = '''from evals.harness.checklib import Checker, main_guard

@main_guard
def main():
    c = Checker()
    c.check("a written", (c.ws / "a.txt").is_file())
    c.check("two turns visible", len(c.turns) == 2, c.turns)
    c.check("final text", "done" in c.final_text, c.final_text)
    c.finish()

main()
'''


class EvalHarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        task_dir = self.root / 'tasks' / 'harness-write'
        (task_dir / 'fixture').mkdir(parents=True)
        (task_dir / 'fixture' / 'README.txt').write_text('fixture', encoding='utf-8')
        (task_dir / 'task.toml').write_text(TASK_TOML, encoding='utf-8')
        (task_dir / 'check.py').write_text(CHECK, encoding='utf-8')
        (task_dir / 'solve.py').write_text(SOLVE, encoding='utf-8')
        (task_dir / 'reference_result.json').write_text(
            json.dumps({'messages': [{'role': 'assistant', 'content': 'done'}]}), encoding='utf-8')
        self.tasks = task_mod.discover(root=self.root / 'tasks', include_harness=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_discover_and_selfcheck(self):
        self.assertEqual([t.id for t in self.tasks], ['harness-write'])
        self.assertEqual(task_mod.discover(root=self.root / 'tasks'), [])  # harness hidden by default
        self.assertTrue(runner.selfcheck(self.tasks, log=lambda *_: None))

    def test_repository_tasks_load(self):
        if not task_mod.TASKS_ROOT.is_dir():
            self.skipTest('no repository tasks yet')
        for task in task_mod.discover(include_harness=True):
            self.assertTrue(task.checker.is_file(), task.id)
            self.assertTrue(task.solver.is_file(), task.id)

    def test_trial_end_to_end_with_scripted_model(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                first = len(requests) == 1
                delta = ({'tool_calls': [{'index': 0, 'id': 'c1', 'type': 'function', 'function': {
                    'name': 'file_write',
                    'arguments': json.dumps({'path': 'answer.txt', 'content': 'hello eval'})}}]}
                         if first else {'content': 'done'})
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for value, finish in ((delta, None), ({}, 'tool_calls' if first else 'stop')):
                    event = {'id': 'eval-fixture', 'object': 'chat.completion.chunk', 'created': 0,
                             'model': 'fixture', 'choices': [{'index': 0, 'delta': value,
                                                              'finish_reason': finish}]}
                    self.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            cfg = data()
            cfg['channels']['gateway']['base_url'] = f'http://127.0.0.1:{server.server_port}/v1'
            config_dir = write_config(self.root / 'config', cfg)
            options = runner.SuiteOptions(profile='auto', config_dir=config_dir,
                                          output_root=self.root / 'out', label='offline')
            out = runner.run_suite(self.tasks, options, log=lambda *_: None)
        finally:
            server.shutdown()
            server.server_close()
        records = [json.loads(line) for line in (out / 'results.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertTrue(record['passed'], record)
        self.assertEqual(record['status'], 'completed')
        m = record['metrics']
        self.assertTrue(m['available'])
        self.assertEqual(m['steps'], 2)
        self.assertEqual(m['tools'], {'file_write': 1})
        self.assertGreaterEqual(m['timing']['run_wall'], m['timing']['model'])
        self.assertEqual(len(requests), 2)
        text = report.markdown(out)
        self.assertIn('harness-write', text)
        self.assertIn('100%', text)
        self.assertIn('实际模型（步数）：', text)
        self.assertIn('通过率', report.compare(out, out))

    def test_union_of_overlapping_tool_spans(self):
        self.assertEqual(metrics._union([(0, 2), (1, 3), (5, 6)]), 4)

    def test_task_answers_turns_and_kill_parse_and_validate(self):
        task_dir = self.root / 'tasks' / 'harness-turns'
        task_dir.mkdir()
        (task_dir / 'check.py').write_text(CHECK, encoding='utf-8')
        base = 'id = "harness-turns"\ncategory = "harness"\nprompt = "p"\n'
        (task_dir / 'task.toml').write_text(base + (
            'kill_after_calls = 2\nuser = "deny"\n'
            '[[answers]]\nmatch = "输出格式"\ntext = "CSV"\n'
            '[[answers]]\nmatch = "哪个"\noption = "b"\n'
            '[[turns]]\nprompt = "继续"\n'
            '[[turns]]\nprompt = "新任务"\nsession = "new"\n'), encoding='utf-8')
        task = task_mod.load(task_dir)
        self.assertEqual(task.kill_after_calls, 2)
        self.assertEqual(task.user, 'deny')
        self.assertEqual(task.answers, ({'match': '输出格式', 'text': 'CSV'}, {'match': '哪个', 'option': 'b'}))
        self.assertEqual([(t['prompt'], t['session']) for t in task.turns], [('继续', 'same'), ('新任务', 'new')])
        self.assertEqual(len(runner.trial_turns(task, None)), 3)
        for bad in ('kill_after_calls = 0\n', '[[answers]]\nmatch = "x"\n', 'user = "maybe"\n',
                    '[[answers]]\nmatch = "("\ntext = "t"\n', '[[turns]]\nprompt = "x"\nsession = "other"\n'):
            (task_dir / 'task.toml').write_text(base + bad, encoding='utf-8')
            with self.assertRaises((ValueError, __import__('re').error), msg=bad):
                task_mod.load(task_dir)

    def test_simulated_user_scripts_answers_and_kills_after_calls(self):
        import io
        from unittest import mock

        class Proc:
            def __init__(self, lines):
                self.stderr = io.BytesIO(''.join(line + '\n' for line in lines).encode('utf-8'))
                self.stdin = io.BytesIO()
                self.stdin.closed  # noqa: B018 - attribute exists on BytesIO

        lines = ['[question ab12] 你要什么输出格式？', '  a. JSON', '  b. CSV',
                 'Use /choose ab12 OPTION_ID to select one option.',
                 'Use /answer ab12 TEXT for free text, /steer TEXT, or /stop.',
                 '[question cd34] 还有别的要求吗', 'Use /answer cd34 TEXT for free text, /steer TEXT, or /stop.',
                 '[approval ef56] code_run', '[progress code_run c1] "Starting python"',
                 '[progress code_run c1] "stdout: x"', '[progress file_write c2] "Writing file"']
        proc, sink, counters, state = Proc(lines), io.BytesIO(), {'approvals': 0, 'questions': 0}, {}
        answers = ({'match': '输出格式', 'option': 'b'},)
        with mock.patch.object(runner, '_kill_tree') as kill:
            runner._simulated_user(proc, sink, 'approve', counters, answers, 1, state)
        replies = proc.stdin.getvalue().decode('utf-8').splitlines()
        self.assertEqual(replies, ['/choose ab12 b', f'/answer cd34 {runner.USER_ANSWER}', '/approve ef56'])
        self.assertEqual(counters['questions'], 2)
        self.assertEqual(counters['scripted'], 1)
        self.assertIn('a. JSON', counters['asked'][0])
        kill.assert_called_once_with(proc)
        self.assertTrue(state['killed'])
        self.assertEqual(sink.getvalue().decode('utf-8').count('\n'), len(lines))

    def test_multi_turn_trial_with_crash_and_continue(self):
        task_dir = self.root / 'tasks' / 'harness-crash'
        (task_dir / 'fixture').mkdir(parents=True)
        (task_dir / 'fixture' / 'README.txt').write_text('fixture', encoding='utf-8')
        (task_dir / 'task.toml').write_text(
            'id = "harness-crash"\ncategory = "harness"\nprompt = "Write two files"\n'
            'max_steps = 6\ntimeout = 120\nkill_after_calls = 1\n'
            '[[turns]]\nprompt = "CONTINUE-TURN"\n', encoding='utf-8')
        (task_dir / 'check.py').write_text(MULTI_CHECK, encoding='utf-8')
        requests = []

        def reply(body):
            text = json.dumps(body, ensure_ascii=False)
            if 'CONTINUE-TURN' in text:
                return {'content': 'done'}, 'stop'
            written = text.count('"role": "tool"')
            if written < 2:
                name = 'a.txt' if written == 0 else 'b.txt'
                return {'tool_calls': [{'index': 0, 'id': f'c{written}', 'type': 'function', 'function': {
                    'name': 'file_write', 'arguments': json.dumps({'path': name, 'content': name})}}]}, 'tool_calls'
            return {'content': 'first turn finished'}, 'stop'

        out = self._serve(requests, reply, task_mod.discover(['harness-crash'], root=self.root / 'tasks'))
        record = json.loads((out / 'results.jsonl').read_text(encoding='utf-8').splitlines()[0])
        self.assertEqual(len(record['turns']), 2, record)
        first, second = record['turns']
        self.assertTrue(first['killed'], record)
        self.assertEqual(second['session'], first['session'])
        self.assertEqual(second['status'], 'completed', record)
        trial = out / 'trials' / 'harness-crash' / '1'
        self.assertTrue((trial / 'result.t0.json').is_file())
        self.assertTrue((trial / 'turns.json').is_file())
        self.assertTrue(record['passed'], record)

    def _serve(self, requests, reply, tasks):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                delta, finish = reply(requests[-1])
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for value, end in ((delta, None), ({}, finish)):
                    event = {'id': 'eval-fixture', 'object': 'chat.completion.chunk', 'created': 0,
                             'model': 'fixture', 'choices': [{'index': 0, 'delta': value,
                                                              'finish_reason': end}]}
                    self.wfile.write(('data: ' + json.dumps(event) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            cfg = data()
            cfg['channels']['gateway']['base_url'] = f'http://127.0.0.1:{server.server_port}/v1'
            config_dir = write_config(self.root / 'config', cfg)
            options = runner.SuiteOptions(profile='auto', config_dir=config_dir,
                                          output_root=self.root / 'out', label='offline')
            return runner.run_suite(tasks, options, log=lambda *_: None)
        finally:
            server.shutdown()
            server.server_close()


class OfflineCostAndReportTests(unittest.TestCase):
    def test_pricing_config_metrics_markdown_and_compare_output(self):
        import json
        import tempfile
        from pathlib import Path
        from evals.harness.metrics import extract
        from evals.harness.report import compare, markdown
        from evals.harness.runner import _pricing_for_config
        from nova.store.sqlite import Store

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / 'config'
            cfg.mkdir()
            (cfg / 'channels.toml').write_text(
                '[channels.c]\nbase_url = "https://example.invalid/v1"\napi_key = "TEST"\n',
                encoding='utf-8',
            )
            (cfg / 'models.toml').write_text(
                '[models.main]\nchannel = "c"\nmodel_id = "m-main"\nprotocol = "oai_chat"\ncontext_window = 16000\n'
                '[models.main.pricing]\ninput_per_1m = 1.0\ncached_input_per_1m = 0.2\n'
                'output_per_1m = 2.0\ncurrency = "USD"\n',
                encoding='utf-8',
            )
            (cfg / 'settings.toml').write_text('[selection]\nmain = "main"\n', encoding='utf-8')
            pricing = _pricing_for_config(cfg)
            self.assertIsNotNone(pricing)

            db_path = root / 'state.db'
            store = Store(db_path)
            try:
                session = store.create_session(root)
                store.enqueue(session, 'eval pricing task')
                run = store.claim(session)
                step = store.start_step(run, {'model': {'profile_id': 'main'}})
                store.db.execute(
                    'UPDATE steps SET usage_json=? WHERE id=?',
                    (json.dumps({
                        'prompt_tokens': 1_000_000,
                        'completion_tokens': 500_000,
                        'prompt_tokens_details': {'cached_tokens': 500_000},
                    }), step),
                )
                store.finish(run, 'completed')
            finally:
                store.close()

            metrics = extract(db_path, pricing_by_profile=pricing)
            # uncached = 500k*1.0=0.5, cached = 500k*0.2=0.1, output = 500k*2.0=1.0 -> 1.6 USD
            self.assertEqual(metrics['cost']['currency'], 'USD')
            self.assertAlmostEqual(metrics['cost']['estimated'], 1.6, places=6)

            base_dir = root / 'suite_base'
            head_dir = root / 'suite_head'
            base_dir.mkdir()
            head_dir.mkdir()
            (base_dir / 'suite.json').write_text(
                json.dumps({'suite': 'base', 'profile': 'p', 'repeat': 1, 'git': {'sha': 'aaa'}}),
                encoding='utf-8',
            )
            (head_dir / 'suite.json').write_text(
                json.dumps({'suite': 'head', 'profile': 'p', 'repeat': 1, 'git': {'sha': 'bbb'}}),
                encoding='utf-8',
            )
            (base_dir / 'results.jsonl').write_text(
                json.dumps({'task': 't1', 'category': 'coding', 'passed': True, 'score': 1.0,
                            'wall_seconds': 2.0, 'metrics': {'steps': 1, 'calls': 0,
                            'tokens': metrics['tokens'], 'timing': {'model': 1.0, 'gate': 0.0, 'tool': 0.0, 'other': 1.0}}}) + '\n',
                encoding='utf-8',
            )
            (head_dir / 'results.jsonl').write_text(
                json.dumps({'task': 't1', 'category': 'coding', 'passed': True, 'score': 1.0,
                            'wall_seconds': 2.0, 'metrics': metrics}) + '\n',
                encoding='utf-8',
            )
            md = markdown(head_dir)
            self.assertIn('估算费用', md)
            self.assertIn('1.6000', md)
            cmp_md = compare(base_dir, head_dir)
            self.assertIn('估算费用', cmp_md)
            self.assertIn('1.6000', cmp_md)

    def test_full_tree_compaction_attempts_cache_ratio_and_cost_per_passed(self):
        from dataclasses import asdict, replace
        from evals.harness.metrics import extract
        from evals.harness.report import compare, markdown, summarize
        from model_fixture import resolved
        from nova.context.contracts import ContextBudget
        from nova.context.manager import ContextManager
        from nova.context.note_builder import build_note
        from nova.core.errors import ModelError
        from nova.core.types import ModelReply
        from nova.store.sqlite import Store
        from nova.usage import session_usage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / 'state.db'
            store = Store(db_path)
            try:
                session = store.create_session(root)
                # Build completed history large enough to compact.
                for idx in range(2):
                    store.enqueue(session, f'task {idx} ' + 'x' * 4000)
                    old_run = store.claim_next(session).run_id
                    old_step = store.start_step(old_run, {'model': {'profile_id': 'main'}})
                    store.commit_reply(
                        old_step,
                        ModelReply(
                            text='done ' + 'y' * 4000,
                            usage={
                                'prompt_tokens': 500_000,
                                'completion_tokens': 250_000,
                                'prompt_tokens_details': {'cached_tokens': 250_000},
                            },
                        ),
                        {},
                    )
                    store.finish(old_run, 'completed')

                # Add a delegated child run linked via parent_run_id.
                store.enqueue(session, 'active task')
                main_run = store.claim_next(session).run_id
                child_session = store.create_session(root)
                child_run = 'run-child-1'
                store.db.execute(
                    "INSERT INTO runs(id, session_id, parent_run_id, status, config_json, created_at) "
                    "VALUES (?, ?, ?, 'running', '{}', '2026-12-16T00:00:00Z')",
                    (child_run, child_session, main_run),
                )
                child_step = store.start_step(child_run, {'model': {'profile_id': 'worker'}})
                store.commit_reply(
                    child_step,
                    ModelReply(
                        text='worker output',
                        usage={
                            'prompt_tokens': 200_000,
                            'completion_tokens': 50_000,
                            'prompt_tokens_details': {'cached_tokens': 100_000},
                        },
                    ),
                    {},
                )
                store.finish(child_run, 'completed')

                # Scripted compaction adapter:
                # 1) output_limit truncation WITH provider usage
                # 2) transient connection error WITHOUT usage (unknown usage) -> falls back to backup
                # 3) backup candidate succeeds and publishes
                base_spec = resolved()
                comp_primary = replace(base_spec, profile_id='compactor', model_id='m-comp', context_window=64000)
                comp_backup = replace(base_spec, profile_id='compactor_fb', model_id='m-comp-fb', context_window=64000)
                scripted = [
                    ModelError(
                        'hit output limit',
                        category='output_limit',
                        usage={'prompt_tokens': 100_000, 'completion_tokens': 10_000},
                    ),
                    ModelError('network reset', category='connection', retryable=True),
                    ModelReply(
                        text='## 目标与约束\n- 保持兼容且不泄密 SECRET_NOTE_BODY',
                        usage={'prompt_tokens': 100_000, 'completion_tokens': 20_000},
                    ),
                ]

                class ScriptedAdapter:
                    def __init__(self, _spec):
                        pass

                    async def generate(self, _req):
                        item = scripted.pop(0)
                        if isinstance(item, Exception):
                            raise item
                        return item

                    async def aclose(self):
                        pass

                profile = {
                    'resolved': asdict(comp_primary),
                    'fallback': [asdict(comp_backup)],
                    'timeout': 30,
                    'window': 64000,
                    'safety': 1000,
                }

                class RealLoopBuilder:
                    async def build(self, job, *, on_attempt=None):
                        return await build_note(
                            {'job': job, 'profile': profile},
                            adapter_factory=ScriptedAdapter,
                            on_attempt=on_attempt,
                        )

                budget = ContextBudget(
                    prepare=2000, trigger=3000, target=1500,
                    note=500, window=16000, output=1000, safety=1000,
                )
                manager = ContextManager(store, session, RealLoopBuilder(), budget=budget)
                import asyncio
                asyncio.run(manager.prepare(main_run))

                # Preflight input_window failure must emit ZERO model attempts.
                from nova.context.diagnostics import NoteBuildError

                tiny_attempts = []
                tiny_profile = {
                    'resolved': asdict(replace(base_spec, profile_id='tiny', context_window=3000, max_tokens=1000, output_reserve=1000)),
                    'window': 3000,
                    'safety': 2500,
                }
                with self.assertRaises(NoteBuildError):
                    asyncio.run(build_note(
                        {'job': {'id': 'preflight-skip', 'records': []}, 'profile': tiny_profile},
                        adapter_factory=lambda _s: (_ for _ in ()).throw(AssertionError('must not construct adapter')),
                        on_attempt=tiny_attempts.append,
                    ))
                self.assertEqual(tiny_attempts, [])

                # Verify event payloads contain NO raw prompt or note text.
                raw_events = store.db.execute(
                    "SELECT payload_json FROM events WHERE kind='context_note_attempt' ORDER BY seq",
                ).fetchall()
                self.assertEqual(len(raw_events), 3)
                for (raw_json,) in raw_events:
                    self.assertNotIn('SECRET_NOTE_BODY', raw_json)

                # User-facing session_usage must exclude auxiliary compaction attempts.
                user_usage = session_usage(store.db, session)
                self.assertEqual(user_usage['steps'], 2)
                self.assertEqual(user_usage['prompt_tokens'], 1_000_000)
                store.finish(main_run, 'completed')
            finally:
                store.close()

            pricing = {
                'main': {'input_per_1m': 1.0, 'cached_input_per_1m': 0.2, 'output_per_1m': 2.0, 'currency': 'USD'},
                'worker': {'input_per_1m': 0.5, 'cached_input_per_1m': 0.1, 'output_per_1m': 1.0, 'currency': 'USD'},
                'compactor': {'input_per_1m': 0.4, 'cached_input_per_1m': 0.1, 'output_per_1m': 0.8, 'currency': 'USD'},
                'compactor_fb': {'input_per_1m': 0.4, 'cached_input_per_1m': 0.1, 'output_per_1m': 0.8, 'currency': 'USD'},
            }
            m = extract(db_path, pricing_by_profile=pricing)
            # Main: 2 steps = 1.0M prompt (500k cached), 500k output -> 1.6 USD
            # Delegated: 200k prompt (100k cached), 50k output -> 100k*0.5 + 100k*0.1 + 50k*1.0 = 0.11 USD
            # Auxiliary: attempt 1 truncated (100k*0.4 + 10k*0.8 = 0.048)
            #          + attempt 2 connection unknown (0 known tokens, 1 unknown attempt)
            #          + attempt 3 published fb (100k*0.4 + 20k*0.8 = 0.056) -> 0.104 USD
            self.assertEqual(m['compaction']['attempts'], 3)
            self.assertEqual(m['compaction']['published'], 1)
            self.assertEqual(m['compaction']['failed_attempts'], 2)
            self.assertEqual(m['compaction']['unpublished_attempts'], 2)
            self.assertEqual(m['compaction']['unknown_usage_attempts'], 1)
            self.assertEqual(m['unknown_usage_attempts'], 1)
            self.assertEqual(m['token_breakdown']['main']['prompt_tokens'], 1_000_000)
            self.assertEqual(m['token_breakdown']['delegated']['prompt_tokens'], 200_000)
            self.assertEqual(m['token_breakdown']['auxiliary']['prompt_tokens'], 200_000)
            self.assertEqual(m['tokens']['prompt_tokens'], 1_400_000)
            self.assertEqual(m['tokens']['cached_tokens'], 600_000)
            self.assertAlmostEqual(m['tokens']['cached_input_ratio'], 600_000 / 1_400_000, places=4)
            self.assertAlmostEqual(m['cost']['main'], 1.6, places=6)
            self.assertAlmostEqual(m['cost']['delegated'], 0.11, places=6)
            self.assertAlmostEqual(m['cost']['auxiliary'], 0.104, places=6)
            self.assertAlmostEqual(m['cost']['estimated'], 1.814, places=6)

            # Suite aggregation: verify volume-weighted cache ratio and Cost per successful task.
            suite_dir = root / 'suite_full'
            suite_dir.mkdir()
            (suite_dir / 'suite.json').write_text(
                json.dumps({'suite': 'full', 'profile': 'default', 'repeat': 1, 'git': {'sha': 'ccc'}}),
                encoding='utf-8',
            )
            failed_metrics = {
                **m,
                'tokens': {**m['tokens'], 'prompt_tokens': 600_000, 'cached_tokens': 0},
                'cost': {**m['cost'], 'estimated': 0.500},
            }
            (suite_dir / 'results.jsonl').write_text(
                json.dumps({'task': 't-pass', 'category': 'long', 'passed': True, 'score': 1.0,
                            'wall_seconds': 5.0, 'metrics': m}) + '\n'
                + json.dumps({'task': 't-fail', 'category': 'long', 'passed': False, 'score': 0.0,
                              'wall_seconds': 3.0, 'metrics': failed_metrics}) + '\n',
                encoding='utf-8',
            )
            summary = summarize([
                json.loads(line)
                for line in (suite_dir / 'results.jsonl').read_text(encoding='utf-8').splitlines()
            ])['overall']
            # Volume-weighted cache ratio: 600k / (1400k + 600k) = 0.30 (NOT mean of 0.4286 and 0.0).
            self.assertAlmostEqual(summary['cached_input_ratio'], 0.30, places=6)
            # Cost per passed task: (1.814 + 0.500) / 1 passed trial = 2.314 USD.
            self.assertAlmostEqual(summary['cost_per_passed'], 2.314, places=6)
            self.assertEqual(summary['unknown_usage_attempts'], 2)

            md = markdown(suite_dir)
            self.assertIn('单成功任务费用', md)
            self.assertIn('2.3140', md)
            self.assertIn('30.0%', md)
            self.assertIn('上下文压缩：调用尝试', md)
            cmp_md = compare(suite_dir, suite_dir)
            self.assertIn('输入缓存覆盖率', cmp_md)
            self.assertIn('压缩辅助费用', cmp_md)
            self.assertIn('单成功任务费用', cmp_md)
            self.assertIn('未知用量调用', cmp_md)

    def test_adapters_preserve_usage_on_terminal_model_errors(self):
        from types import SimpleNamespace
        from nova.core.errors import ModelError
        from nova.model.anthropic import AnthropicConfig, AnthropicModel
        from nova.model.oai_chat import OAIChatConfig, OAIChatModel
        from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
        import asyncio

        dummy_client = SimpleNamespace()

        # 1) Anthropic stop_reason=max_tokens preserves usage
        anth = AnthropicModel(
            AnthropicConfig(model='claude-test', base_url='https://example.invalid'),
            client=dummy_client,
        )
        with self.assertRaises(ModelError) as anth_cm:
            anth._reply(
                {'stop_reason': 'max_tokens', 'content': [], 'usage': {'input_tokens': 80, 'output_tokens': 32}},
                source={},
            )
        self.assertEqual(anth_cm.exception.category, 'output_limit')
        self.assertEqual(anth_cm.exception.usage['prompt_tokens'], 80)
        self.assertEqual(anth_cm.exception.usage['completion_tokens'], 32)

        # 2) OAI Responses status=incomplete max_output_tokens preserves usage
        resp = OAIResponsesModel(
            OAIResponsesConfig(model='gpt-test', base_url='https://example.invalid'),
            client=dummy_client,
        )
        with self.assertRaises(ModelError) as resp_cm:
            resp._reply(
                {
                    'status': 'incomplete',
                    'incomplete_details': {'reason': 'max_output_tokens'},
                    'output': [],
                    'usage': {'input_tokens': 120, 'output_tokens': 64, 'total_tokens': 184},
                },
                terminal_kind='incomplete',
            )
        self.assertEqual(resp_cm.exception.category, 'output_limit')
        self.assertEqual(resp_cm.exception.usage['prompt_tokens'], 120)
        self.assertEqual(resp_cm.exception.usage['completion_tokens'], 64)

        # 3) OAI Chat finish_reason=length preserves streamed usage
        chat = OAIChatModel(
            OAIChatConfig(model='chat-test', base_url='https://example.invalid'),
            client=dummy_client,
        )

        async def _chunks():
            yield SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(
                    index=0,
                    finish_reason='length',
                    delta=SimpleNamespace(content='partial', reasoning_content=None, tool_calls=None,
                                          function_call=None, refusal=None),
                )],
            )
            yield SimpleNamespace(usage={'prompt_tokens': 95, 'completion_tokens': 50}, choices=[])

        with self.assertRaises(ModelError) as chat_cm:
            asyncio.run(chat._collect(_chunks(), streaming=True))
        self.assertEqual(chat_cm.exception.category, 'output_limit')
        self.assertEqual(chat_cm.exception.usage, {'prompt_tokens': 95, 'completion_tokens': 50})

    def test_tier0_deterministic_replay_benchmark_passes(self):
        import io
        from contextlib import redirect_stdout
        from evals import __main__ as evals_cli
        from evals.harness import tier0

        res = tier0.run_tier0()
        self.assertTrue(res['passed'], res)
        self.assertEqual(res['passed_checks'], res['total_checks'])
        self.assertGreaterEqual(res['total_checks'], 20)
        self.assertIn('cross_instance_prefix_stability', res['diagnostics'])
        self.assertIn('file_observation_freshness', res['diagnostics'])
        md = tier0.format_markdown(res)
        self.assertIn('[PASS]', md)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = evals_cli.main(['tier0', '--json'])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed['passed'])

    def test_tier2_long_horizon_tasks_discover_and_selfcheck(self):
        tier2_tasks = task_mod.discover(['tier2'])
        self.assertEqual(
            [t.id for t in tier2_tasks],
            ['long-compact-constraints', 'long-repo-refactor', 'long-subagent-evidence'],
        )
        for task in tier2_tasks:
            self.assertTrue(
                any(f.startswith('--context-trigger=') for f in task.flags),
                f'{task.id} missing --context-trigger flag: {task.flags}',
            )
        self.assertTrue(runner.selfcheck(tier2_tasks, log=lambda *_: None))


if __name__ == '__main__':
    unittest.main()
