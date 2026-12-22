"""Run eval trials through the headless ``nova run`` CLI in isolated data directories."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import metrics
from .tasks import Task
from .workspace import REPO_ROOT, prepare_workspace, run_checker, run_solver, serve_directory

# Desktop launches ``run`` with these defaults (see nova.desktop.main).
PROFILES = {
    'default': ('--approval-mode', 'trusted', '--enable-file-writes', '--subagent-host-execute'),
    'auto': ('--approval-mode', 'auto', '--enable-file-writes', '--subagent-host-execute'),
}
KILL_GRACE = 120


def data_root() -> Path:
    """Resolve the checkout's data root the same way NOVA does, without importing it."""
    configured = os.environ.get('NOVA_DATA_DIR')
    if configured:
        return Path(configured).resolve()
    marker = REPO_ROOT / '.nova-data-dir'
    if marker.is_file():
        value = Path(marker.read_text(encoding='utf-8').strip())
        return (value if value.is_absolute() else REPO_ROOT / value).resolve()
    return (REPO_ROOT / 'data').resolve()


def default_output_root() -> Path:
    return data_root() / 'evals'


def default_config_dir() -> Path:
    return data_root() / 'config'


def git_info() -> dict:
    def git(*args):
        try:
            return subprocess.run(['git', *args], cwd=REPO_ROOT, capture_output=True, text=True,
                                  timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ''
    status = git('status', '--porcelain', '--untracked-files=no')
    return {'sha': git('rev-parse', '--short', 'HEAD'), 'dirty': bool(status),
            'subject': git('log', '-1', '--format=%s')}


def nova_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith('NOVA_')}
    src = str(REPO_ROOT / 'src')
    env['PYTHONPATH'] = os.pathsep.join(p for p in (src, env.get('PYTHONPATH')) if p)
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    return env


def _kill_tree(proc):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True)
    else:  # pragma: no cover - NOVA eval targets Windows
        proc.kill()


@dataclass
class SuiteOptions:
    profile: str = 'default'
    repeat: int = 1
    jobs: int = 1
    label: str = ''
    config_dir: Path | None = None
    output_root: Path | None = None
    extra_flags: tuple[str, ...] = ()
    main_model: str | None = None
    dry_run: bool = False
    # Simulated user for approvals/questions: 'approve' consents like a cooperative user,
    # 'deny' rejects every approval. Questions always get a neutral "use your judgement".
    user: str = 'approve'


USER_ANSWER = '请按你的判断继续，不需要再问我。'


def _answer_for(answers, text):
    import re
    return next((item for item in answers if re.search(item['match'], text, re.S | re.I)), None)


def _simulated_user(proc, sink, policy, counters, answers=(), kill_after_calls=None, state=None):
    """Relay stderr to ``sink`` and answer approval/question prompts on stdin.

    Questions are buffered until their ``Use /answer`` footer so multi-line text and options
    can be matched against the task's scripted ``answers``; unmatched questions get a neutral
    reply. With ``kill_after_calls`` the process tree is killed when the next distinct tool
    call starts, simulating a crash mid-task.
    """
    import re
    approval = re.compile(r'^\[approval ([0-9a-f]+)\]')
    question = re.compile(r'^\[question ([0-9a-f]+)\]')
    progress = re.compile(r'^\[progress \S+ ([0-9A-Za-z_-]+)\]')
    state = {} if state is None else state
    pending, calls = None, set()
    for raw in iter(proc.stderr.readline, b''):
        sink.write(raw)
        sink.flush()
        line = raw.decode('utf-8', errors='replace').strip()
        reply = None
        if m := progress.match(line):
            calls.add(m.group(1))
            if kill_after_calls and len(calls) > kill_after_calls and not state.get('killed'):
                state['killed'] = True
                _kill_tree(proc)
        elif m := approval.match(line):
            counters['approvals'] += 1
            reply = f"/{'approve' if policy == 'approve' else 'deny'} {m.group(1)}"
        elif m := question.match(line):
            counters['questions'] += 1
            pending = (m.group(1), [line[m.end():].strip()])
        elif pending and line.startswith('Use /answer '):
            ident, lines = pending
            pending = None
            text = '\n'.join(lines)
            item = _answer_for(answers, text)
            counters.setdefault('asked', []).append(text[:300])
            if item:
                counters['scripted'] = counters.get('scripted', 0) + 1
            if item and item.get('option'):
                reply = f"/choose {ident} {item['option']}"
            else:
                reply = f"/answer {ident} {item['text'] if item else USER_ANSWER}"
        elif pending and not line.startswith('Use /choose '):
            pending[1].append(line)
        if reply and proc.stdin and not proc.stdin.closed:
            try:
                proc.stdin.write((reply + '\n').encode('utf-8'))
                proc.stdin.flush()
            except OSError:
                pass


def results_dirs(data_dir: Path) -> list[Path]:
    return sorted(p for p in (Path(data_dir) / 'tasks').glob('*/results') if p.is_dir())


def build_command(task: Task, *, workspace: Path, data_dir: Path, config_dir: Path, prompt: str,
                  options: SuiteOptions, session: str | None = None) -> list[str]:
    # A continued session reuses its persisted workspace; a new one is bound to the trial workspace.
    target = ['--session', session] if session else ['--workspace', str(workspace)]
    cmd = [sys.executable, '-X', 'utf8', '-m', 'nova', '--data-dir', str(data_dir),
           '--config-dir', str(config_dir), 'run', '--prompt', prompt, *target,
           '--max-steps', str(task.max_steps), '--run-timeout', str(task.timeout), '--interactive',
           *PROFILES[options.profile], *task.flags, *options.extra_flags]
    if options.main_model:
        cmd += ['--main-model', options.main_model]
    return cmd


def recover_command(data_dir: Path, config_dir: Path) -> list[str]:
    return [sys.executable, '-X', 'utf8', '-m', 'nova', '--data-dir', str(data_dir),
            '--config-dir', str(config_dir), 'recover']


def trial_turns(task: Task, base_url: str | None) -> list[dict]:
    first = {'prompt': task.render_prompt(base_url), 'session': 'new',
             'kill_after_calls': task.kill_after_calls}
    rest = [dict(t, prompt=t['prompt'].replace('{base_url}', base_url or '')) for t in task.turns]
    return [first, *rest]


def _session_from(result: dict, stderr_path: Path) -> str | None:
    if result.get('session'):
        return result['session']
    try:
        for line in stderr_path.read_text(encoding='utf-8', errors='replace').splitlines():
            if line.startswith('[startup] '):
                return json.loads(line[len('[startup] '):]).get('session')
    except (OSError, ValueError):
        pass
    return None


def _run_turn(task, trial_dir, cmd, options, suffix, kill_after_calls):
    stdout_path, stderr_path = trial_dir / f'stdout{suffix}.json', trial_dir / f'stderr{suffix}.log'
    counters = {'approvals': 0, 'questions': 0}
    state = {'killed': False}
    timed_out = False
    started = time.monotonic()
    with stdout_path.open('wb') as out, stderr_path.open('wb') as err:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
        proc = subprocess.Popen(cmd, cwd=trial_dir, env=nova_env(), stdin=subprocess.PIPE,
                                stdout=out, stderr=subprocess.PIPE, creationflags=flags)
        relay = threading.Thread(target=_simulated_user, daemon=True,
                                 args=(proc, err, task.user or options.user, counters, task.answers,
                                       kill_after_calls, state))
        relay.start()
        try:
            exit_code = proc.wait(timeout=task.timeout + KILL_GRACE)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
            exit_code = proc.wait(timeout=60)
        relay.join(timeout=10)
        if proc.stdin:
            proc.stdin.close()
    try:
        result = json.loads(stdout_path.read_text(encoding='utf-8'))
    except ValueError:
        result = {}
    (trial_dir / f'result{suffix}.json').write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                                     encoding='utf-8')
    return {'exit_code': exit_code, 'timed_out': timed_out, 'killed': state['killed'],
            'wall_seconds': round(time.monotonic() - started, 2), 'simulated_user': counters,
            'session': _session_from(result, stderr_path), 'status': result.get('status'),
            'reason': result.get('reason'), 'stderr': stderr_path}


def _merge_counters(turns):
    merged = {'approvals': 0, 'questions': 0}
    for turn in turns:
        for key, value in turn['simulated_user'].items():
            if isinstance(value, list):
                merged.setdefault(key, []).extend(value)
            else:
                merged[key] = merged.get(key, 0) + value
    return merged


def run_trial(task: Task, trial_dir: Path, options: SuiteOptions, trial: int, meta: dict) -> dict:
    trial_dir.mkdir(parents=True, exist_ok=True)
    workspace, data_dir = trial_dir / 'workspace', trial_dir / 'data'
    record = {'suite': meta['suite'], 'label': options.label, 'task': task.id,
              'category': task.category, 'tags': list(task.tags), 'trial': trial,
              'profile': options.profile, 'git_sha': meta['git']['sha'], 'git_dirty': meta['git']['dirty'],
              'started_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    serve = task.root / task.serve if task.serve else None
    with serve_directory(serve) as base_url:
        try:
            prepare_workspace(task, workspace, base_url=base_url)
        except Exception as exc:  # noqa: BLE001
            record.update(passed=False, score=0.0, error=f'setup_failed: {exc}')
            return record
        data_dir.mkdir()
        turns = trial_turns(task, base_url)
        commands, outcomes, session = [], [], None
        for index, turn in enumerate(turns):
            continued = index > 0 and turn['session'] == 'same'
            cmd = build_command(task, workspace=workspace, data_dir=data_dir,
                                config_dir=options.config_dir, prompt=turn['prompt'],
                                options=options, session=session if continued else None)
            commands.append(cmd)
            if options.dry_run:
                continue
            if outcomes and outcomes[-1]['killed']:
                # A crashed process leaves its run active; mark it for review like a restarted host.
                subprocess.run(recover_command(data_dir, options.config_dir), cwd=trial_dir,
                               env=nova_env(), capture_output=True, timeout=120)
            outcome = _run_turn(task, trial_dir, cmd, options, '' if index == 0 else f'.t{index}',
                                turn.get('kill_after_calls'))
            outcomes.append(outcome)
            session = outcome['session'] or session
            if outcome['timed_out']:
                break
        (trial_dir / 'command.json').write_text(
            json.dumps(commands[0] if len(commands) == 1 else commands, ensure_ascii=False, indent=1),
            encoding='utf-8')
        if options.dry_run:
            record.update(passed=None, dry_run=True)
            return record
        last = outcomes[-1]
        stderr_path = last['stderr']
        exit_code = last['exit_code']
        record.update(wall_seconds=round(sum(o['wall_seconds'] for o in outcomes), 2),
                      exit_code=exit_code, timed_out=any(o['timed_out'] for o in outcomes),
                      simulated_user=_merge_counters(outcomes))
        if len(turns) > 1:
            record['turns'] = [{k: v for k, v in o.items() if k not in ('stderr', 'simulated_user')}
                               for o in outcomes]
            (trial_dir / 'turns.json').write_text(json.dumps(record['turns'], ensure_ascii=False, indent=1),
                                                  encoding='utf-8')
        delivered = [p.relative_to(r).as_posix() for r in results_dirs(data_dir)
                     for p in r.rglob('*') if p.is_file()]
        record['delivered_to_results'] = delivered
        result_path = trial_dir / 'result.json'
        if len(outcomes) > 1:
            # The checker reads the final turn; earlier turns stay in result.tN.json / turns.json.
            final = trial_dir / f'result.t{len(outcomes) - 1}.json'
            result_path.with_name('result.t0.json').write_text(result_path.read_text(encoding='utf-8'),
                                                               encoding='utf-8')
            result_path.write_text(final.read_text(encoding='utf-8'), encoding='utf-8')
        record.update(status=last['status'], reason=last['reason'])
        results = results_dirs(data_dir)
        verdict = run_checker(task, workspace, result_path, base_url=base_url,
                              results_dir=results[0] if results else None)
    (trial_dir / 'verdict.json').write_text(json.dumps(verdict, ensure_ascii=False, indent=1),
                                            encoding='utf-8')
    record.update(passed=bool(verdict.get('passed')), score=verdict.get('score', 0.0),
                  failed_checks=[c['name'] for c in verdict.get('checks', ()) if not c.get('passed')],
                  checker_error=verdict.get('error'))
    try:
        record['metrics'] = metrics.extract(
            metrics.find_state_db(data_dir),
            pricing_by_profile=_pricing_for_config(options.config_dir),
        )
    except Exception as exc:  # noqa: BLE001 - never lose a verdict to metric parsing
        record['metrics'] = {'available': False, 'error': f'{type(exc).__name__}: {exc}'}
    if not record.get('status') and exit_code:
        tail = stderr_path.read_text(encoding='utf-8', errors='replace')[-1500:]
        record['error'] = tail.strip().splitlines()[-1] if tail.strip() else f'exit {exit_code}'
    return record


def run_suite(tasks: list[Task], options: SuiteOptions, *, log=print) -> Path:
    if options.profile not in PROFILES:
        raise ValueError(f'unknown profile {options.profile!r}; choose from {sorted(PROFILES)}')
    options.config_dir = Path(options.config_dir or default_config_dir()).resolve()
    if not (options.config_dir / 'models.toml').is_file() and not options.dry_run:
        raise FileNotFoundError(f'config directory has no models.toml: {options.config_dir}')
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    suite_id = f'{stamp}-{options.label or options.profile}-{uuid.uuid4().hex[:4]}'
    out = Path(options.output_root or default_output_root()) / suite_id
    out.mkdir(parents=True)
    meta = {'suite': suite_id, 'label': options.label, 'profile': options.profile,
            'profile_flags': list(PROFILES[options.profile]), 'extra_flags': list(options.extra_flags),
            'main_model': options.main_model, 'repeat': options.repeat, 'jobs': options.jobs,
            'simulated_user': options.user,
            'tasks': [t.id for t in tasks], 'git': git_info(), 'python': sys.executable,
            'config_dir': str(options.config_dir),
            'started_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    (out / 'suite.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
    work = [(task, n) for n in range(1, options.repeat + 1) for task in tasks]
    results_path = out / 'results.jsonl'
    log(f'suite {suite_id}: {len(work)} trial(s) -> {out}')
    with ThreadPoolExecutor(max_workers=max(1, options.jobs)) as pool, \
            results_path.open('a', encoding='utf-8') as sink:
        futures = {pool.submit(run_trial, task, out / 'trials' / task.id / str(n), options, n, meta):
                   (task, n) for task, n in work}
        for future in as_completed(futures):
            task, n = futures[future]
            try:
                record = future.result()
            except Exception as exc:  # noqa: BLE001
                record = {'suite': suite_id, 'task': task.id, 'category': task.category, 'trial': n,
                          'passed': False, 'score': 0.0, 'error': f'harness: {type(exc).__name__}: {exc}'}
            sink.write(json.dumps(record, ensure_ascii=False) + '\n')
            sink.flush()
            m = record.get('metrics') or {}
            mark = 'DRY' if record.get('dry_run') else ('PASS' if record.get('passed') else 'FAIL')
            log(f"  [{mark}] {task.id}#{n} status={record.get('status')} steps={m.get('steps')} "
                f"wall={record.get('wall_seconds')}s {record.get('error') or ''}".rstrip())
    meta['finished_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    (out / 'suite.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
    return out


def _pricing_for_config(config_dir: Path | None):
    if config_dir is None:
        return None
    try:
        from nova.model.profiles import load_model_config, model_pricing_map
        return model_pricing_map(load_model_config(config_dir)) or None
    except Exception:
        return None


def regrade(suite_dir: Path, tasks: dict, *, log=print) -> None:
    """Re-run current checkers on stored trials (no model calls); keeps a backup of old results."""
    suite_dir = Path(suite_dir)
    meta_path = suite_dir / 'suite.json'
    pricing = None
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta.get('config_dir'):
                pricing = _pricing_for_config(Path(meta['config_dir']))
        except Exception:
            pricing = None
    path = suite_dir / 'results.jsonl'
    records = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
    backup = path.with_name(f"results.{datetime.now().strftime('%Y%m%d-%H%M%S')}.bak.jsonl")
    backup.write_text(path.read_text(encoding='utf-8'), encoding='utf-8')
    for record in records:
        task = tasks.get(record['task'])
        trial = suite_dir / 'trials' / record['task'] / str(record['trial'])
        if task is None or not (trial / 'workspace').is_dir():
            continue
        results = results_dirs(trial / 'data')
        record['delivered_to_results'] = [p.relative_to(r).as_posix() for r in results
                                          for p in r.rglob('*') if p.is_file()]
        verdict = run_checker(task, trial / 'workspace', trial / 'result.json',
                              results_dir=results[0] if results else None)
        (trial / 'verdict.json').write_text(json.dumps(verdict, ensure_ascii=False, indent=1), encoding='utf-8')
        record.update(passed=bool(verdict.get('passed')), score=verdict.get('score', 0.0),
                      failed_checks=[c['name'] for c in verdict.get('checks', ()) if not c.get('passed')],
                      checker_error=verdict.get('error'))
        try:
            record['metrics'] = metrics.extract(metrics.find_state_db(trial / 'data'), pricing_by_profile=pricing)
        except Exception as exc:  # noqa: BLE001
            record['metrics'] = {'available': False, 'error': f'{type(exc).__name__}: {exc}'}
        log(f"  [{'PASS' if record['passed'] else 'FAIL'}] {record['task']}#{record['trial']} "
            f"score={record['score']}")
    path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records), encoding='utf-8')


def selfcheck(tasks: list[Task], *, log=print) -> bool:
    """Checker must fail on the untouched fixture and pass on the reference solution."""
    ok = True
    with tempfile.TemporaryDirectory(prefix='nova-eval-selfcheck-') as tmp:
        tmp = Path(tmp)
        empty = tmp / 'empty-result.json'
        empty.write_text('{}', encoding='utf-8')
        for task in tasks:
            serve = task.root / task.serve if task.serve else None
            with serve_directory(serve) as base_url:
                try:
                    before = prepare_workspace(task, tmp / task.id / 'before', base_url=base_url)
                    v_before = run_checker(task, before, empty, base_url=base_url)
                    after = prepare_workspace(task, tmp / task.id / 'after', base_url=base_url)
                    run_solver(task, after, base_url=base_url)
                    # Optional reference final reply for checkers that also inspect the answer text.
                    reference = task.root / 'reference_result.json'
                    v_after = run_checker(task, after, reference if reference.is_file() else empty,
                                          base_url=base_url)
                except Exception as exc:  # noqa: BLE001
                    log(f'  [ERROR] {task.id}: {type(exc).__name__}: {exc}')
                    ok = False
                    continue
            good = not v_before.get('passed') and v_after.get('passed')
            ok &= bool(good)
            failed = [c['name'] for c in v_after.get('checks', ()) if not c.get('passed')]
            log(f"  [{'OK' if good else 'BAD'}] {task.id}: fixture={v_before.get('score')} "
                f"reference={v_after.get('score')}"
                + (f" reference_failed={failed}" if failed else '')
                + (f" error={v_after.get('error') or v_before.get('error')}"
                   if v_after.get('error') or v_before.get('error') else ''))
    return ok
