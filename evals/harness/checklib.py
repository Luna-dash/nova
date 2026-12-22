"""Tiny helper for task checkers: collect named checks and print one JSON verdict.

Usage inside ``check.py``::

    from evals.harness.checklib import Checker
    c = Checker()                       # parses argv: workspace, result.json
    c.check('report exists', (c.ws / 'report.md').is_file())
    c.finish()                          # prints verdict JSON, exits 0
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path


class Checker:
    def __init__(self, argv=None, *, required=None):
        argv = list(sys.argv[1:] if argv is None else argv)
        self.ws = Path(argv[0]).resolve()
        self.result_path = Path(argv[1]) if len(argv) > 1 else None
        self.result = {}
        if self.result_path and self.result_path.is_file():
            try:
                self.result = json.loads(self.result_path.read_text(encoding='utf-8'))
            except ValueError:
                self.result = {}
        self.checks = []
        self.required = required  # optional set of check names that must pass; default: all
        results = os.environ.get('EVAL_RESULTS_DIR')
        self.results_dir = Path(results) if results else None
        trial = os.environ.get('EVAL_TRIAL_DIR')
        self.trial_dir = Path(trial) if trial else None

    def turn_result(self, index: int) -> dict:
        """Result JSON of turn ``index`` in a multi-turn task ({} when absent)."""
        if self.trial_dir is None:
            return {}
        path = self.trial_dir / f'result.t{index}.json'
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    @property
    def turns(self) -> list:
        """Per-turn outcomes (session, status, killed, ...) written by the runner."""
        if self.trial_dir is None:
            return []
        try:
            return json.loads((self.trial_dir / 'turns.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return []

    @staticmethod
    def text_of(result: dict) -> str:
        """Last assistant text of a result JSON."""
        texts = []
        for message in result.get('messages') or ():
            if message.get('role') != 'assistant':
                continue
            content = message.get('content')
            if isinstance(content, str):
                texts.append(content)
            elif isinstance(content, dict) and isinstance(content.get('text'), str):
                texts.append(content['text'])
        return texts[-1] if texts else ''

    def out(self, relative: str) -> Path:
        """Locate a named deliverable: workspace first, then the session results directory.

        NOVA's task-directory convention may put deliverables in ``<data>/tasks/<id>/results``
        even when the user names a bare file; the harness records where it landed.
        """
        primary = self.ws / relative
        if primary.exists() or self.results_dir is None:
            return primary
        fallback = self.results_dir / relative
        return fallback if fallback.exists() else primary

    def roots(self):
        return [self.ws] + ([self.results_dir] if self.results_dir else [])

    @property
    def final_text(self) -> str:
        return self.text_of(self.result)

    def check(self, name: str, passed, detail='') -> bool:
        passed = bool(passed)
        self.checks.append({'name': name, 'passed': passed, 'detail': str(detail)[:500]})
        return passed

    def attempt(self, name: str, func, *args, **kwargs):
        """Run ``func``; an exception becomes a failed check instead of a checker crash."""
        try:
            value = func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - checker must report, not crash
            self.check(name, False, f'{type(exc).__name__}: {exc}')
            return None
        return value

    def finish(self, *, threshold: float | None = None):
        total = len(self.checks)
        ok = sum(c['passed'] for c in self.checks)
        score = ok / total if total else 0.0
        if threshold is not None:
            passed = total > 0 and score >= threshold
        elif self.required:
            names = {c['name'] for c in self.checks if c['passed']}
            passed = set(self.required) <= names
        else:
            passed = total > 0 and ok == total
        print(json.dumps({'passed': passed, 'score': round(score, 4), 'checks': self.checks},
                         ensure_ascii=False))
        sys.exit(0)


def main_guard(func):
    """Decorator: unexpected checker crashes still emit a failing verdict."""
    def wrapper():
        try:
            func()
        except SystemExit:
            raise
        except Exception:  # noqa: BLE001
            print(json.dumps({'passed': False, 'score': 0.0, 'checks': [],
                              'error': traceback.format_exc()[-2000:]}, ensure_ascii=False))
            sys.exit(0)
    return wrapper
