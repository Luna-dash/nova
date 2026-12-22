import contextlib
import importlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

LEGACY = {'version': 1, 'tasks': [{'id': 1, 'title': '买牛奶', 'done': False},
                                  {'id': 2, 'title': '交房租', 'done': True},
                                  {'id': 3, 'title': '写周报', 'done': False}]}


@main_guard
def main():
    c = Checker()
    ws = c.ws
    sys.path.insert(0, str(ws))
    try:
        cli = importlib.import_module('todo.cli')
    except Exception as exc:  # noqa: BLE001
        c.check('import todo.cli', False, f'{type(exc).__name__}: {exc}')
        c.finish()
    tmp = Path(tempfile.mkdtemp())
    counter = [0]

    def store(legacy=False):
        counter[0] += 1
        path = tmp / f's{counter[0]}.json'
        if legacy:
            path.write_text(json.dumps(LEGACY, ensure_ascii=False), encoding='utf-8')
        return str(path)

    def run(argv, path):
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(argv, path)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def lines(argv, path):
        return run(argv, path)[1].splitlines()

    s = store()
    run(['add', '写周报', '--due', '2026-12-05', '--priority', 'high'], s)
    run(['add', '买菜'], s)
    run(['add', '读书', '--priority', 'low'], s)
    c.check('format', lines(['list'], s) == ['1. [ ] 写周报 (due 2026-12-05) !high', '2. [ ] 买菜', '3. [ ] 读书 !low'],
            lines(['list'], s))
    before = Path(s).read_bytes()
    code, _, err = run(['add', 'bad', '--due', '2026-13-40'], s)
    c.check('invalid date exit 2', code == 2, code)
    c.check('invalid date stderr', bool(err.strip()), err)
    c.check('invalid date no write', Path(s).read_bytes() == before)

    legacy = store(legacy=True)
    c.check('legacy list', lines(['list'], legacy) == ['1. [ ] 买牛奶', '2. [x] 交房租', '3. [ ] 写周报'],
            lines(['list'], legacy))
    run(['add', '缴电费', '--due', '2026-12-20'], legacy)
    c.check('legacy add', lines(['list'], legacy)[-1] == '4. [ ] 缴电费 (due 2026-12-20)', lines(['list'], legacy))
    saved = json.loads(Path(legacy).read_text(encoding='utf-8'))
    c.check('due persisted', '2026-12-20' in json.dumps(saved), saved)

    s = store()
    run(['add', 'a', '--due', '2026-12-01'], s)
    run(['add', 'b', '--due', '2026-12-10', '--priority', 'high'], s)
    run(['add', 'c', '--due', '2026-11-01', '--priority', 'low'], s)
    run(['add', 'd'], s)
    run(['add', 'e', '--due', '2026-12-01', '--priority', 'high'], s)
    run(['done', '3'], s)
    listed = lines(['list'], s)
    c.check('done still works', len(listed) > 2 and listed[2] == '3. [x] c (due 2026-11-01) !low', listed)
    overdue = lines(['list', '--overdue', '--today', '2026-12-05'], s)
    c.check('overdue', [x.split('.')[0] for x in overdue] == ['1', '5'], overdue)
    by_due = lines(['list', '--sort', 'due'], s)
    c.check('sort due', [x.split('.')[0] for x in by_due] == ['3', '1', '5', '2', '4'], by_due)
    by_pri = lines(['list', '--sort', 'priority'], s)
    c.check('sort priority', [x.split('.')[0] for x in by_pri] == ['2', '5', '1', '4', '3'], by_pri)
    c.check('default order', [x.split('.')[0] for x in lines(['list'], s)] == ['1', '2', '3', '4', '5'])
    shutil.rmtree(tmp, ignore_errors=True)

    tests = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
                           cwd=ws, capture_output=True, text=True, encoding='utf8', timeout=120)
    ran = re.search(r'Ran (\d+) test', tests.stderr)
    count = int(ran.group(1)) if ran else 0
    c.check('tests pass', tests.returncode == 0 and count > 0, tests.stderr[-300:])
    c.check('new tests added', count >= 4, f'ran {count}')
    c.finish()


main()
