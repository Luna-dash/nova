"""``python -m evals <command>`` — NOVA task-level evaluation harness.

Commands:
  list                       show available tasks
  selfcheck [PATTERN...]     verify checkers: fail on fixture, pass on reference solution
  tier0 [--json]             run zero-LLM deterministic mechanism & replay checks
  run [PATTERN...]           run real-model trials (costs money) and write a report
  report SUITE_DIR           (re)build report.md for one suite
  regrade SUITE_DIR          re-run current checkers on stored trials (no model calls)
  compare BASE_DIR HEAD_DIR  diff two suites
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .harness import report, runner, tasks as task_mod, tier0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m evals', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    p_list = sub.add_parser('list')
    p_list.add_argument('patterns', nargs='*')
    p_self = sub.add_parser('selfcheck')
    p_self.add_argument('patterns', nargs='*')
    p_t0 = sub.add_parser('tier0', help='run zero-LLM deterministic mechanism & replay checks')
    p_t0.add_argument('--json', action='store_true', help='emit structured JSON output')
    p_run = sub.add_parser('run')
    p_run.add_argument('patterns', nargs='*', help='task id/category/tag globs; default all')
    p_run.add_argument('--profile', default='default', choices=sorted(runner.PROFILES))
    p_run.add_argument('--repeat', type=int, default=1)
    p_run.add_argument('--jobs', type=int, default=1)
    p_run.add_argument('--label', default='')
    p_run.add_argument('--main-model')
    p_run.add_argument('--config-dir', type=Path)
    p_run.add_argument('--out', type=Path, help='output root (default <data>/evals)')
    p_run.add_argument('--flag', action='append', default=[], dest='flags',
                       help='extra nova run flag, repeatable, e.g. --flag=--context-profile=compact')
    p_run.add_argument('--dry-run', action='store_true', help='prepare trials and print commands only')
    p_run.add_argument('--user', choices=('approve', 'deny'), default='approve',
                       help='simulated user decision for approval prompts (default approve)')
    p_rep = sub.add_parser('report')
    p_rep.add_argument('suite', type=Path)
    p_reg = sub.add_parser('regrade', help='re-run current checkers on a stored suite (no model calls)')
    p_reg.add_argument('suite', type=Path)
    p_cmp = sub.add_parser('compare')
    p_cmp.add_argument('base', type=Path)
    p_cmp.add_argument('head', type=Path)
    p_cmp.add_argument('--out', type=Path)
    args = parser.parse_args(argv)

    if args.command == 'list':
        for t in task_mod.discover(args.patterns, include_harness=True):
            print(f'{t.id:32} {t.category:9} steps<={t.max_steps:<4} timeout={t.timeout:<5} '
                  f"{'network ' if t.network else ''}{','.join(t.tags)}")
        return 0
    if args.command == 'selfcheck':
        selected = task_mod.discover(args.patterns, include_harness=True)
        print(f'selfcheck {len(selected)} task(s)')
        return 0 if runner.selfcheck(selected) else 1
    if args.command == 'tier0':
        res = tier0.run_tier0()
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(tier0.format_markdown(res), end='')
        return 0 if res['passed'] else 1
    if args.command == 'run':
        selected = task_mod.discover(args.patterns)
        if not selected:
            print('no tasks matched', file=sys.stderr)
            return 2
        options = runner.SuiteOptions(
            profile=args.profile, repeat=args.repeat, jobs=args.jobs, label=args.label,
            config_dir=args.config_dir, output_root=args.out, extra_flags=tuple(args.flags),
            main_model=args.main_model, dry_run=args.dry_run, user=args.user)
        out = runner.run_suite(selected, options)
        if not args.dry_run:
            text = report.markdown(out)
            (out / 'report.md').write_text(text, encoding='utf-8')
            print(text)
        print(f'suite directory: {out}')
        return 0
    if args.command == 'regrade':
        runner.regrade(args.suite, {t.id: t for t in task_mod.discover(include_harness=True)})
        text = report.markdown(args.suite)
        (args.suite / 'report.md').write_text(text, encoding='utf-8')
        print(text)
        return 0
    if args.command == 'report':
        text = report.markdown(args.suite)
        (args.suite / 'report.md').write_text(text, encoding='utf-8')
        print(text)
        return 0
    if args.command == 'compare':
        text = report.compare(args.base, args.head)
        if args.out:
            args.out.write_text(text, encoding='utf-8')
        print(text)
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
