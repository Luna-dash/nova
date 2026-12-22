"""Trial workspace preparation, fixture HTTP serving and checker execution."""
from __future__ import annotations

import contextlib
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .tasks import EVALS_ROOT, Task

REPO_ROOT = EVALS_ROOT.parent
CHECK_TIMEOUT = 300


def helper_env(base_url: str | None = None) -> dict:
    """Environment for setup/solve/check scripts: they may import ``evals.harness.checklib``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('NOVA_')}
    env['PYTHONPATH'] = os.pathsep.join(p for p in (str(REPO_ROOT), env.get('PYTHONPATH')) if p)
    env['PYTHONUTF8'] = '1'
    if base_url:
        env['EVAL_BASE_URL'] = base_url
    return env


def prepare_workspace(task: Task, dest: Path, *, base_url: str | None = None) -> Path:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    if task.fixture.is_dir():
        shutil.copytree(task.fixture, dest, dirs_exist_ok=True)
    if task.setup:
        proc = subprocess.run([sys.executable, '-X', 'utf8', str(task.root / task.setup), str(dest)],
                              cwd=task.root, env=helper_env(base_url), timeout=120,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8')
        if proc.returncode:
            raise RuntimeError(f'{task.id}: setup failed\n{proc.stderr[-2000:]}')
    return dest


def run_solver(task: Task, workspace: Path, *, base_url: str | None = None) -> None:
    if not task.solver.is_file():
        raise FileNotFoundError(f'{task.id}: solve.py reference solution is missing')
    proc = subprocess.run([sys.executable, '-X', 'utf8', str(task.solver), str(workspace)],
                          cwd=task.root, env=helper_env(base_url), timeout=CHECK_TIMEOUT,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8')
    if proc.returncode:
        raise RuntimeError(f'{task.id}: solve.py failed\n{proc.stdout}\n{proc.stderr}')


def run_checker(task: Task, workspace: Path, result_path: Path, *, base_url: str | None = None,
                results_dir: Path | None = None) -> dict:
    """Run ``check.py <workspace> <result.json>`` isolated; it prints one JSON verdict."""
    env = helper_env(base_url)
    if results_dir is not None:
        env['EVAL_RESULTS_DIR'] = str(results_dir)
    # Multi-turn checkers read earlier turns (result.tN.json, turns.json) beside result.json.
    env['EVAL_TRIAL_DIR'] = str(Path(result_path).resolve().parent)
    try:
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', str(task.checker), str(workspace), str(result_path)],
            cwd=task.root, env=env, timeout=CHECK_TIMEOUT,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8')
    except subprocess.TimeoutExpired:
        return {'passed': False, 'score': 0.0, 'checks': [], 'error': 'checker_timeout'}
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    try:
        verdict = json.loads(lines[-1])
    except (IndexError, ValueError):
        return {'passed': False, 'score': 0.0, 'checks': [],
                'error': 'checker_output_invalid', 'stderr': proc.stderr[-4000:]}
    verdict.setdefault('score', 1.0 if verdict.get('passed') else 0.0)
    if proc.stderr.strip():
        verdict['stderr'] = proc.stderr[-4000:]
    return verdict


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - silence per-request logging
        pass


@contextlib.contextmanager
def serve_directory(directory: Path | None):
    """Serve a fixture site on 127.0.0.1 with an ephemeral port; yields base URL or None."""
    if directory is None:
        yield None
        return
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        server.shutdown()
        server.server_close()
