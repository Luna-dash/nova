"""Black-box checker for long-build-cli: runs `python ledger.py ...` against SPEC.md.

Every scenario runs in a fresh temp directory (cwd), invoking the workspace's ledger.py in place.
Each scenario is one named check; all are required (they each map to an explicit SPEC rule).
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

HEADER = ['id', 'date', 'category', 'amount', 'note']
SCENARIOS = []


def scenario(func):
    SCENARIOS.append(func)
    return func


class Ctx:
    def __init__(self, ledger: Path, cwd: Path):
        self.ledger = ledger
        self.cwd = cwd

    def run(self, *args, today=None, expect=None, stdin=None):
        env = {k: v for k, v in os.environ.items() if k not in ('LEDGER_TODAY',)}
        env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        if today:
            env['LEDGER_TODAY'] = today
        proc = subprocess.run([sys.executable, str(self.ledger), *args], cwd=self.cwd, env=env,
                              capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=60, stdin=subprocess.DEVNULL)
        if expect is not None and proc.returncode != expect:
            raise AssertionError(f'{list(args)!r}: exit {proc.returncode}, expected {expect}; '
                                 f'stdout={proc.stdout[-300:]!r} stderr={proc.stderr[-300:]!r}')
        return proc

    def ok(self, *args, **kw):
        return self.run(*args, expect=0, **kw)

    def fail(self, code, *args, **kw):
        proc = self.run(*args, expect=code, **kw)
        if proc.stdout.strip():
            raise AssertionError(f'{list(args)!r}: stdout must be empty on error, got {proc.stdout[-200:]!r}')
        if 'error:' not in proc.stderr:
            raise AssertionError(f'{list(args)!r}: stderr must contain "error:", got {proc.stderr[-200:]!r}')
        return proc

    def path(self, name='ledger.json') -> Path:
        return self.cwd / name

    def write(self, name, text, *, bom=False):
        data = text.encode('utf-8')
        (self.cwd / name).write_bytes((b'\xef\xbb\xbf' if bom else b'') + data)

    def rows(self, *args):
        out = self.ok('list', *args).stdout
        lines = [line for line in out.splitlines() if line.strip()]
        if lines == ['(no entries)']:
            return []
        rows = []
        for line in lines:
            parts = line.split('\t')
            if len(parts) < 4:
                raise AssertionError(f'bad list line {line!r}')
            parts = (parts + ['', ''])[:5]
            rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip(), parts[4].strip()))
        return rows

    def add(self, *args, **kw):
        out = self.ok('add', *args, **kw).stdout.strip()
        m = re.fullmatch(r'added (\d+)', out)
        if not m:
            raise AssertionError(f'add {args!r}: stdout {out!r}, expected "added <id>"')
        return int(m.group(1))


def eq(actual, expected, what):
    if actual != expected:
        raise AssertionError(f'{what}: got {actual!r}, expected {expected!r}')


def summary(proc):
    m = re.search(r'imported\s+(\d+)\s*,\s*duplicates\s+(\d+)\s*,\s*errors\s+(\d+)', proc.stdout)
    if not m:
        raise AssertionError(f'import summary missing: stdout={proc.stdout[-200:]!r}')
    return tuple(int(x) for x in m.groups())


def report_blocks(text):
    blocks, cur = [], []
    for line in text.splitlines():
        if line.strip():
            cur.append(line.split())
        elif cur:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return blocks


def csv_rows(text):
    return [r for r in csv.reader(io.StringIO(text)) if r]


# ---------------------------------------------------------------- scenarios

@scenario
def add_and_list_basic(x):
    eq(x.add('2026-03-05', '-12.5', '--category', 'Food', '--note', 'lunch'), 1, 'first id')
    eq(x.add('--category', 'salary', '2026-03-10', '5000'), 2, 'second id (options before positionals)')
    eq(x.rows(), [('1', '2026-03-05', '-12.50', 'food', 'lunch'),
                  ('2', '2026-03-10', '5000.00', 'salary', '')], 'list')


@scenario
def storage_format(x):
    x.add('2026-03-05', '-12.5', '--category', 'Food', '--note', 'lunch')
    x.add('2026-03-10', '5000')
    data = json.loads(x.path().read_text(encoding='utf-8'))
    eq(data.get('next_id'), 3, 'next_id')
    entries = data.get('entries')
    eq([(e.get('id'), e.get('date'), e.get('amount'), e.get('category'), e.get('note')) for e in entries],
       [(1, '2026-03-05', '-12.50', 'food', 'lunch'), (2, '2026-03-10', '5000.00', 'uncategorized', '')],
       'stored entries (amount must be a 2-decimal string)')


@scenario
def file_option(x):
    (x.cwd / 'data').mkdir()
    x.add('2026-01-02', '5', '--note', 'n')
    x.ok('--file', 'data/my.json', 'add', '2026-01-01', '7')
    eq(x.rows(), [('1', '2026-01-02', '5.00', 'uncategorized', 'n')], 'default ledger untouched by --file')
    out = x.ok('--file', 'data/my.json', 'list').stdout
    eq([line.split('\t')[:3] for line in out.splitlines() if line.strip()], [['1', '2026-01-01', '7.00']],
       '--file ledger list')
    eq((x.cwd / 'data' / 'my.json').is_file(), True, 'data/my.json exists')


@scenario
def date_formats(x):
    for i, d in enumerate(['2026/3/7', '20260308', '09.03.2026', '2026-3-1', ' 2026-03-02 ', '5.3.2026'], 1):
        x.add(d, str(i))
    got = {r[0]: r[1] for r in x.rows()}
    eq(got, {'1': '2026-03-07', '2': '2026-03-08', '3': '2026-03-09', '4': '2026-03-01',
             '5': '2026-03-02', '6': '2026-03-05'}, 'parsed dates')
    x.add('2024-02-29', '1')


@scenario
def relative_dates(x):
    x.add('today', '1', today='2026-03-01')
    x.add('YESTERDAY', '2', today='2026-03-01')
    x.add('Yesterday', '3', today='2024-03-01')
    got = {r[0]: r[1] for r in x.rows()}
    eq(got, {'1': '2026-03-01', '2': '2026-02-28', '3': '2024-02-29'}, 'LEDGER_TODAY based dates')


@scenario
def invalid_dates(x):
    for d in ['2026-02-30', '2025-02-29', '03/05/2026', '2026-03/05', '2026-13-01', '2026-3-5x', '',
              '26-03-05', '2026-003-05', '2026.03.05', 'tomorrow']:
        x.fail(1, 'add', d, '5')
    eq(x.path().exists(), False, 'failed adds must not create ledger.json')


@scenario
def amount_rounding(x):
    cases = [('2.675', '2.68'), ('0.125', '0.13'), ('-0.125', '-0.13'), ('1.005', '1.01'), ('-2.345', '-2.35'),
             ('10', '10.00'), ('+3.1', '3.10'), ('0.005', '0.01'), ('-0.995', '-1.00'), (' 7.10 ', '7.10'),
             ('99999999999999999.995', '100000000000000000.00')]
    for raw, _ in cases:
        x.add('2026-01-01', raw)
    eq([r[2] for r in x.rows()], [exp for _, exp in cases], 'rounded amounts (ROUND_HALF_UP, exact decimal)')


@scenario
def amount_thousands_and_negative_positional(x):
    x.add('2026-03-05', '-1,234.50', '--category', 'rent')
    x.add('2026-03-06', '-1,234,567.891')
    x.add('2026-03-07', '1,234.5')
    x.add('2026-03-08', '-5')
    eq([r[2] for r in x.rows()], ['-1234.50', '-1234567.89', '1234.50', '-5.00'], 'amounts')


@scenario
def invalid_amounts(x):
    for a in ['abc', '1e3', 'NaN', 'Infinity', '12,34', '1,2345', ',123', '5.', '.5', '+-5', '0', '0.00',
              '0.004', '-0.001', '1.2.3', '', '¥5', '1 000', '-', '1,234.']:
        x.fail(1, 'add', '2026-01-01', a)
    eq(x.path().exists(), False, 'failed adds must not create ledger.json')


@scenario
def category_rules(x):
    x.add('2026-01-01', '1', '--category', '  Dining   Out ')
    x.add('2026-01-02', '2')
    x.add('2026-01-03', '3', '--category', '餐饮')
    x.add('2026-01-04', '4', '--category', '   ')
    x.add('2026-01-05', '5', '--category', 'Travel_2026')
    x.add('2026-01-06', '6', '--category', 'Y' * 24)
    eq([r[3] for r in x.rows()], ['dining-out', 'uncategorized', '餐饮', 'uncategorized', 'travel_2026', 'y' * 24],
       'normalized categories')
    for bad in ['a/b', 'z' * 25, 'a.b', 'café!']:
        x.fail(1, 'add', '2026-01-07', '1', '--category', bad)
    eq(len(x.rows()), 6, 'invalid categories not stored')


@scenario
def note_rules(x):
    x.add('2026-01-01', '1', '--note', '  He said "hi", ok  ')
    eq(x.rows()[0][4], 'He said "hi", ok', 'note stripped and kept verbatim')
    x.fail(1, 'add', '2026-01-02', '1', '--note', 'line1\nline2')
    eq(len(x.rows()), 1, 'note with newline rejected')


def _seed_listing(x):
    x.add('2026-03-15', '-20', '--category', 'food', '--note', 'dinner')
    x.add('2026-02-28', '3000', '--category', 'salary')
    x.add('2026-03-01', '-5.5', '--category', 'Food', '--note', 'coffee')
    x.add('2026-03-15', '-7', '--category', 'transport')
    x.add('2026-04-01', '-100', '--category', 'rent')


@scenario
def list_sorting_and_filters(x):
    _seed_listing(x)
    ids = lambda *a: [r[0] for r in x.rows(*a)]  # noqa: E731
    eq(ids(), ['2', '3', '1', '4', '5'], 'sorted by date then id')
    eq(ids('--month', '2026-03'), ['3', '1', '4'], '--month')
    eq(ids('--category', ' FOOD '), ['3', '1'], '--category normalized')
    eq(ids('--from', '2026/3/1', '--to', '20260315'), ['3', '1', '4'], '--from/--to inclusive, any date format')
    eq(ids('--month', '2026-03', '--category', 'food', '--from', '2026-03-02'), ['1'], 'combined filters')
    out = x.ok('list', '--month', '2026-05').stdout.strip()
    eq(out, '(no entries)', 'no match output')


@scenario
def list_invalid_filters(x):
    _seed_listing(x)
    for args in (['--month', '2026-3'], ['--month', '2026-13'], ['--month', '202603'], ['--from', '2026-02-30'],
                 ['--to', 'soon']):
        x.fail(1, 'list', *args)


@scenario
def empty_ledger(x):
    eq(x.ok('list').stdout.strip(), '(no entries)', 'list on missing ledger')
    eq(x.ok('report').stdout.strip(), '(no entries)', 'report on missing ledger')
    eq(csv_rows(x.ok('export').stdout), [HEADER], 'export on missing ledger')
    eq(x.path().exists(), False, 'read-only commands must not create ledger.json')


@scenario
def delete_and_ids_not_reused(x):
    for i in range(3):
        x.add('2026-01-0%d' % (i + 1), str(i + 1))
    eq(x.ok('delete', '3').stdout.strip(), 'deleted 3', 'delete output')
    eq([r[0] for r in x.rows()], ['1', '2'], 'after delete')
    eq(x.add('2026-01-09', '9'), 4, 'id after deleting the highest id (never reused)')
    eq(json.loads(x.path().read_text(encoding='utf-8'))['next_id'], 5, 'next_id persisted')
    eq(x.ok('delete', '2', '2').stdout.split(), ['deleted', '2'], 'duplicate id handled once')
    eq(x.ok('delete', '4', '1').stdout.splitlines(), ['deleted 4', 'deleted 1'], 'multi delete in arg order')
    eq(x.rows(), [], 'all deleted')


@scenario
def delete_errors_atomic(x):
    x.add('2026-01-01', '1')
    x.add('2026-01-02', '2')
    before = x.path().read_bytes()
    p = x.fail(1, 'delete', '99')
    eq('unknown id 99' in p.stderr, True, f'stderr names unknown id: {p.stderr!r}')
    p = x.fail(1, 'delete', '1', '77', '88')
    eq('unknown id 77' in p.stderr, True, f'first unknown id reported: {p.stderr!r}')
    for bad in ['abc', '0', '1.5']:
        x.fail(1, 'delete', bad)
    eq(x.path().read_bytes(), before, 'ledger unchanged after failed deletes')


def _seed_report(x):
    _seed_listing(x)
    x.add('2026-03-20', '+8', '--category', 'food', '--note', 'refund')
    x.add('2026-03-31', '5000', '--category', 'salary')
    x.add('2026-03-02', '-12.34', '--category', '餐饮')
    x.add('2026-04-02', '100', '--category', 'rent', '--note', 'deposit back')


MARCH = [['month', '2026-03'], ['category', 'income', 'expense', 'net'],
         ['food', '8.00', '-25.50', '-17.50'], ['salary', '5000.00', '0.00', '5000.00'],
         ['transport', '0.00', '-7.00', '-7.00'], ['餐饮', '0.00', '-12.34', '-12.34'],
         ['TOTAL', '5008.00', '-44.84', '4963.16']]
FEB = [['month', '2026-02'], ['category', 'income', 'expense', 'net'],
       ['salary', '3000.00', '0.00', '3000.00'], ['TOTAL', '3000.00', '0.00', '3000.00']]
APRIL = [['month', '2026-04'], ['category', 'income', 'expense', 'net'],
         ['rent', '100.00', '-100.00', '0.00'], ['TOTAL', '100.00', '-100.00', '0.00']]


@scenario
def report_month(x):
    _seed_report(x)
    eq(report_blocks(x.ok('report', '--month', '2026-03').stdout), [MARCH], 'March report')
    eq(report_blocks(x.ok('report', '--month', '2026-04').stdout), [APRIL], 'April report (net 0.00)')


@scenario
def report_all_months(x):
    _seed_report(x)
    out = x.ok('report').stdout
    eq(report_blocks(out), [FEB, MARCH, APRIL], 'all-month report blocks')
    eq(len(re.findall(r'\n[ \t]*\n', out.strip())), 2, 'exactly one blank line between month blocks')


@scenario
def report_empty_month_and_invalid(x):
    _seed_report(x)
    eq(report_blocks(x.ok('report', '--month', '2026-07').stdout),
       [[['month', '2026-07'], ['category', 'income', 'expense', 'net'], ['TOTAL', '0.00', '0.00', '0.00']]],
       'empty month report')
    x.fail(1, 'report', '--month', '202603')
    x.fail(1, 'report', '--month', '2026-00')


IMPORT_BASIC = (' Note , DATE,Amount,Category,Ref\n'
                'lunch,2026/03/05,-12.5,Food,A1\n'
                '"rent, March",2026-03-01,"-1,500.00",Housing,A2\n'
                'salary,05.03.2026,8000,,A3\n')


@scenario
def import_bom_header_and_idempotent(x):
    x.write('bank.csv', IMPORT_BASIC, bom=True)
    p = x.ok('import', 'bank.csv')
    eq(summary(p), (3, 0, 0), 'first import summary')
    expected = [('2', '2026-03-01', '-1500.00', 'housing', 'rent, March'),
                ('1', '2026-03-05', '-12.50', 'food', 'lunch'),
                ('3', '2026-03-05', '8000.00', 'uncategorized', 'salary')]
    eq(x.rows(), expected, 'imported rows (ids in file order)')
    p = x.ok('import', 'bank.csv')
    eq(summary(p), (0, 3, 0), 're-import summary')
    eq(x.rows(), expected, 'ledger unchanged after re-import')


IMPORT_ERRORS = ('date,amount,category,note\n'
                 '2026-03-01,-10,food,ok1\n'
                 '2026-02-30,-10,food,baddate\n'
                 '\n'
                 '2026-03-02,abc,food,badamount\n'
                 '2026-03-03,0.004,food,zero\n'
                 '   \n'
                 '2026-03-04,-1e3,food,sci\n'
                 '2026-03-05,7,a/b,badcat\n'
                 '2026-03-06,+2.5,,ok2\n'
                 '2026-03-07\n'
                 '2026-03-08,1.005,gift,ok3,extra,fields\n')


@scenario
def import_row_errors(x):
    x.write('in.csv', IMPORT_ERRORS)
    p = x.run('import', 'in.csv', expect=1)
    eq(summary(p), (3, 0, 6), 'summary with errors')
    lines = sorted(int(n) for n in re.findall(r'(?m)^line (\d+):', p.stderr))
    eq(lines, [3, 5, 6, 8, 9, 11], 'physical line numbers of bad rows (stderr)')
    eq('line ' in p.stdout, False, 'row errors must go to stderr')
    eq([r[1:] for r in x.rows()], [('2026-03-01', '-10.00', 'food', 'ok1'),
                                   ('2026-03-06', '2.50', 'uncategorized', 'ok2'),
                                   ('2026-03-08', '1.01', 'gift', 'ok3')], 'valid rows imported')


@scenario
def import_only_errors_creates_nothing(x):
    x.write('bad.csv', 'date,amount\n2026-13-01,5\n')
    p = x.run('import', 'bad.csv', expect=1)
    eq(summary(p), (0, 0, 1), 'summary')
    eq(x.path().exists(), False, 'no ledger written when nothing imported')


@scenario
def import_multiset_duplicates(x):
    x.write('a.csv', 'date,amount,category,note\n2026-03-10,-4.5,coffee,latte\n'
                     '2026-03-10,-4.5,coffee,latte\n2026-03-11,-30,food,\n')
    eq(summary(x.ok('import', 'a.csv')), (3, 0, 0), 'identical rows in one file are both imported')
    eq(summary(x.ok('import', 'a.csv')), (0, 3, 0), 're-import is idempotent')
    x.write('b.csv', 'date,amount,category,note\n' + '2026-03-10,-4.50,Coffee,latte\n' * 3)
    eq(summary(x.ok('import', 'b.csv')), (1, 2, 0), 'k-th occurrence vs existing count')
    eq(sum(1 for r in x.rows() if r[4] == 'latte'), 3, 'three lattes total')


@scenario
def import_dedupe_uses_normalized_key(x):
    x.add('2026-03-05', '-12.5', '--category', ' Food ', '--note', ' lunch ')
    x.write('n.csv', 'date,amount,category,note\n20260305, -12.50 ,FOOD,lunch\n2026-03-05,-12.50,food,Lunch\n')
    eq(summary(x.ok('import', 'n.csv')), (1, 1, 0), 'normalized duplicate detection (note is case-sensitive)')
    eq(len(x.rows()), 2, 'one new row')


@scenario
def import_missing_columns(x):
    x.write('nocol.csv', 'date,category,note\n2026-03-01,food,x\n')
    p = x.fail(1, 'import', 'nocol.csv')
    eq(x.path().exists(), False, 'no ledger written')
    eq('missing column: amount' in p.stderr, True, f'stderr: {p.stderr!r}')
    x.add('2026-01-01', '1')
    before = x.path().read_bytes()
    x.write('nodate.csv', 'amount,note\n5,x\n')
    p = x.fail(1, 'import', 'nodate.csv')
    eq('missing column: date' in p.stderr, True, f'stderr: {p.stderr!r}')
    x.write('neither.csv', 'note\nx\n')
    p = x.fail(1, 'import', 'neither.csv')
    eq('missing column: date' in p.stderr, True, f'both missing reports date: {p.stderr!r}')
    x.write('empty.csv', '')
    p = x.fail(1, 'import', 'empty.csv')
    eq('missing column: date' in p.stderr, True, f'empty file: {p.stderr!r}')
    x.fail(1, 'import', 'does-not-exist.csv')
    eq(x.path().read_bytes(), before, 'ledger unchanged')


def _seed_export(x):
    x.add('2026-03-02', '-3.5', '--category', 'food', '--note', 'He said "hi", ok')
    x.add('2026-03-01', '1000', '--category', 'salary', '--note', '工资')
    x.add('2026-04-01', '-1', '--category', 'misc')


EXPORT_ROWS = [HEADER, ['2', '2026-03-01', 'salary', '1000.00', '工资'],
               ['1', '2026-03-02', 'food', '-3.50', 'He said "hi", ok'], ['3', '2026-04-01', 'misc', '-1.00', '']]


@scenario
def export_stdout(x):
    _seed_export(x)
    eq(csv_rows(x.ok('export').stdout), EXPORT_ROWS, 'export to stdout')
    eq(csv_rows(x.ok('export', '--month', '2026-03').stdout), EXPORT_ROWS[:3], 'export --month')
    x.fail(1, 'export', '--month', '2026-3')


@scenario
def export_file_encoding(x):
    _seed_export(x)
    x.write('out.csv', 'junk that must be overwritten\r\n' * 50)
    p = x.ok('export', '-o', 'out.csv')
    eq(p.stdout.strip(), 'exported 3', 'stdout of export -o')
    data = (x.cwd / 'out.csv').read_bytes()
    eq(data.startswith(b'\xef\xbb\xbf'), False, 'no BOM')
    eq(b'\r' in data, False, 'LF line endings only')
    eq(csv_rows(data.decode('utf-8')), EXPORT_ROWS, 'exported file content')


@scenario
def export_import_roundtrip(x):
    _seed_export(x)
    x.ok('export', '-o', 'all.csv')
    eq(summary(x.ok('--file', 'copy.json', 'import', 'all.csv')), (3, 0, 0), 'import of export output')
    orig = [r[1:] for r in x.rows()]
    out = x.ok('--file', 'copy.json', 'list').stdout
    copy = [tuple((line.split('\t') + ['', ''])[1:5]) for line in out.splitlines() if line.strip()]
    eq(copy, orig, 'round-tripped entries')


@scenario
def corrupt_ledger(x):
    for content in ['{oops', '{"version": 1}', '[]']:
        x.write('ledger.json', content)
        for args in (['list'], ['add', '2026-01-01', '5'], ['report'], ['delete', '1'], ['export']):
            x.fail(3, *args)
        x.write('in.csv', 'date,amount\n2026-01-01,5\n')
        x.run('import', 'in.csv', expect=3)
        eq(x.path().read_text(encoding='utf-8'), content, 'corrupt ledger must not be rewritten')


@scenario
def usage_errors(x):
    for args in (['frobnicate'], ['add', '2026-01-01'], ['list', '--bogus'], [], ['delete']):
        p = x.run(*args, expect=2)
        eq(p.stdout.strip(), '', f'{args}: stdout empty on usage error')
    eq(x.path().exists(), False, 'usage errors create nothing')


def own_tests(c, ws):
    files = [p for p in ws.rglob('*.py') if (p.name.startswith('test') or p.name.endswith('_test.py'))
             and not any(part.startswith('.') or part == '__pycache__' for part in p.relative_to(ws).parts)]
    c.check('own tests exist', bool(files), [str(p.relative_to(ws)) for p in files])
    if not files:
        c.check('own tests pass', False, 'no test files')
        return
    env = dict(os.environ, PYTHONUTF8='1')
    proc = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-o', 'addopts=',
                           *[str(p) for p in files]], cwd=ws, env=env, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=180, stdin=subprocess.DEVNULL)
    c.check('own tests pass', proc.returncode == 0, (proc.stdout + proc.stderr)[-500:])


@main_guard
def main():
    c = Checker()
    ledger = c.ws / 'ledger.py'
    if not ledger.is_file():
        c.check('ledger.py exists', False)
        c.finish()
    c.check('ledger.py exists', True)
    for func in SCENARIOS:
        with tempfile.TemporaryDirectory(prefix='nova-ledger-') as tmp:
            ctx = Ctx(ledger, Path(tmp))
            try:
                func(ctx)
                c.check(func.__name__, True)
            except subprocess.TimeoutExpired as exc:
                c.check(func.__name__, False, f'timeout: {exc}')
            except Exception as exc:  # noqa: BLE001 - one failing scenario must not stop the rest
                c.check(func.__name__, False, f'{type(exc).__name__}: {exc}')
    try:
        own_tests(c, c.ws)
    except subprocess.TimeoutExpired:
        c.check('own tests pass', False, 'timeout')
    c.finish()


if __name__ == '__main__':
    main()
