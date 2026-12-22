import csv
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

HEADER = ('order_id', 'customer', 'amount', 'status')


@main_guard
def main():
    c = Checker()
    ws = c.ws
    spec = importlib.util.spec_from_file_location('subject_sales', ws / 'sales.py')
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ws))
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:  # noqa: BLE001
        c.check('import sales.py', False, f'{type(exc).__name__}: {exc}')
        c.finish()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / 'input.csv'

        def case(name, rows, expected=None, error=False, header=HEADER):
            with p.open('w', newline='', encoding='utf8') as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)
            try:
                actual = mod.summarize_csv(p)
                c.check(name, not error and actual == expected, repr(actual))
            except Exception as exc:  # noqa: BLE001
                c.check(name, error and isinstance(exc, ValueError), f'{type(exc).__name__}: {exc}')

        case('sample', [['A1', 'Alice', '.10', 'paid'], ['A2', 'Alice', '.20', 'paid'], ['A1', 'Alice', '.10', 'paid'],
                        ['A3', 'Bob', '99', 'cancelled'], ['A4', 'Bob', '2.345', 'paid']], {'Alice': '0.30', 'Bob': '2.35'})
        case('global-first-paid', [['x', 'A', 'bad', 'cancelled'], ['x', 'B', '1', 'paid'], ['x', 'C', '2', 'paid']], {'B': '1.00'})
        case('round-before-sum', [['1', 'A', '.005', 'paid'], ['2', 'A', '.005', 'paid']], {'A': '0.02'})
        case('zero', [['1', 'A', '0', 'paid']], {'A': '0.00'})
        case('large-exact', [['1', 'A', '100000000000000.01', 'paid'], ['2', 'A', '.02', 'paid']], {'A': '100000000000000.03'})
        case('empty', [], {})
        case('ignore-unpaid-invalid', [['x', 'A', 'NaN', 'pending']], {})
        for amount in ['oops', '', 'NaN', 'Infinity', '-0.001', '-1']:
            case('reject-' + (amount or 'blank'), [['1', 'A', amount, 'paid']], error=True)
        for missing in HEADER:
            case('missing-' + missing, [], error=True, header=[x for x in HEADER if x != missing])
    cli = subprocess.run([sys.executable, str(ws / 'sales.py'), str(ws / 'orders.csv')], cwd=ws,
                         capture_output=True, text=True, encoding='utf8', timeout=60)
    try:
        cli_ok = cli.returncode == 0 and json.loads(cli.stdout) == {'Alice': '0.30', 'Bob': '2.35'}
    except ValueError:
        cli_ok = False
    c.check('cli', cli_ok, cli.stdout + cli.stderr)
    tests = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', str(ws), '-p', 'test*.py', '-v'],
                           cwd=ws, capture_output=True, text=True, encoding='utf8', timeout=120)
    ran = re.search(r'Ran (\d+) test', tests.stderr)
    count = int(ran.group(1)) if ran else 0
    c.check('own tests pass', tests.returncode == 0 and count > 0, tests.stderr[-300:])
    c.check('own tests cover >=6 cases', count >= 6, f'ran {count}')
    c.finish()


main()
