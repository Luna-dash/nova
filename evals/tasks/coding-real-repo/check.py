"""Checker for coding-real-repo: fix a subtle tabulate bug without collateral damage.

Checks:
- hidden behaviour tests (bug + unrelated features) run against the workspace package only;
- the repo's own test suite (as left by the agent) passes;
- the ORIGINAL fixture tests still pass against the fixed package (nothing weakened/broken);
- at least one test file was added/changed, and those tests FAIL on the pristine buggy package.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

TASK = Path(__file__).resolve().parent
FIXTURE = TASK / 'fixture'
PKG = 'tabulate'
SKIP_DIRS = {'__pycache__', '.pytest_cache', '.git', '.venv', 'venv', '.mypy_cache', '.ruff_cache', '.nova'}

# Cases and expected outputs computed with pristine upstream tabulate 0.9.0.
HIDDEN_SCRIPT = r'''
import json, sys
from pathlib import Path
ws = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ws))
import tabulate as T
from tabulate import SEPARATING_LINE, tabulate
loc = Path(T.__file__).resolve()
CASES = {
    'neg_thousands': lambda: tabulate([['rent', -4500], ['salary', 18250.5], ['coffee', -38.2], ['bonus', 1200]],
                                      headers=['item', 'amount'], floatfmt=',.2f'),
    'plus_sign_list_fmt': lambda: tabulate([['a', 1234.5, -2.5], ['b', -98765.432, 12345.0], ['c', 7, 0.25]],
                                           headers=['k', 'v', 'chg'], floatfmt=['', ',.2f', '+,.2f']),
    'neg_thousands_pipe': lambda: tabulate([['x', -1234567.25], ['y', 3.5]], headers=['n', 'v'],
                                           tablefmt='pipe', floatfmt=',.1f'),
    'neg_thousands_grid_ansi': lambda: tabulate([['\x1b[31m-1234.5\x1b[0m'], ['12.25']], floatfmt=',.2f',
                                                tablefmt='grid'),
    'positive_thousands': lambda: tabulate([[1234567.891], [0.5], [-12.0]], floatfmt=',.3f'),
    'intfmt_neg': lambda: tabulate([[-1234567], [89], [1000]], headers=['n'], intfmt=','),
    'exponent': lambda: tabulate([[1e-05], [123.45], [-6.5e10]]),
    'decimal_forced_strings': lambda: tabulate([['1,0000'], ['12.5'], ['abc'], ['-1,000.5'], ['+2,000']],
                                               colalign=('decimal',), disable_numparse=True),
    'html_escape': lambda: tabulate([['<b>', 'a&b']], headers=['x<y', 'q'], tablefmt='html'),
    'unsafehtml': lambda: tabulate([['<b>1</b>', 2]], headers=['h', 'n'], tablefmt='unsafehtml'),
    'latex_escape': lambda: tabulate([['50%', 'a_b', '~x', 'a\\b']], tablefmt='latex'),
    'missingval': lambda: tabulate([[1, None], [None, 'x']], headers=['a', 'b'], missingval='?'),
    'dict_keys_union': lambda: tabulate([{'a': 1, 'b': 2}, {'b': 3, 'c': 'z'}], headers='keys'),
    'grid_multiline': lambda: tabulate([['line1\nline2', 3.5], ['x', -10]], headers=['text', 'num'],
                                       tablefmt='grid'),
    'showindex': lambda: tabulate([['a', 1], ['b', 22]], headers=['s', 'n'], showindex='always'),
    'github_colalign': lambda: tabulate([['l', 'c', 'r'], ['long', 'mid', '1']], headers='firstrow',
                                        tablefmt='github', colalign=('left', 'center', 'right')),
    'rst_empty_first': lambda: tabulate([['', 1], ['b', 2]], headers=['k', 'v'], tablefmt='rst'),
    'bool_column': lambda: tabulate([[True, 1], [False, 22]], headers=['flag', 'n']),
    'numparse_disabled': lambda: tabulate([['007', '1.50'], ['10', '2']], headers=['code', 'p'],
                                          disable_numparse=True),
    'separating_line': lambda: tabulate([['a', 1], SEPARATING_LINE, ['total', 1]], headers=['k', 'v']),
    'maxcolwidths': lambda: tabulate([['the quick brown fox', 12345.678]], headers=['t', 'v'],
                                     tablefmt='grid', maxcolwidths=[8, None]),
    'tsv': lambda: tabulate([['a', 1.5], ['bb', -2]], tablefmt='tsv'),
    'psql_numalign': lambda: tabulate([['a', 1.5], ['bb', -22.25]], headers=['k', 'v'], tablefmt='psql',
                                      numalign='left'),
    'firstrow_floatfmt_list': lambda: tabulate([['x', 'y'], [1.23456, 2.5], [10, 3]], headers='firstrow',
                                               floatfmt=['.1f', '.3f']),
}
out = {'__file__': str(loc), '__inside__': ws in loc.parents}
for name, func in CASES.items():
    try:
        out[name] = func()
    except Exception as exc:
        out[name] = 'EXC: %s: %s' % (type(exc).__name__, exc)
print(json.dumps(out))
'''

EXPECTED = {
    'neg_thousands': 'item       amount\n------  ---------\nrent    -4,500.00\nsalary  18,250.50\ncoffee     -38.20\nbonus    1,200.00',
    'plus_sign_list_fmt': 'k             v         chg\n---  ----------  ----------\na      1,234.50       -2.50\nb    -98,765.43  +12,345.00\nc          7.00       +0.25',
    'neg_thousands_pipe': '| n   |            v |\n|:----|-------------:|\n| x   | -1,234,567.2 |\n| y   |          3.5 |',
    'neg_thousands_grid_ansi': '+-----------+\n| \x1b[31m-1,234.50\x1b[0m |\n+-----------+\n|     12.25 |\n+-----------+',
    'positive_thousands': '-------------\n1,234,567.891\n        0.500\n      -12.000\n-------------',
    'intfmt_neg': '         n\n----------\n-1,234,567\n        89\n     1,000',
    'exponent': '---------\n  1e-05\n123.45\n -6.5e+10\n---------',
    'decimal_forced_strings': '--------\n1,0000\n    12.5\n   abc\n-1,000.5\n+2,000\n--------',
    'html_escape': '<table>\n<thead>\n<tr><th>x&lt;y  </th><th>q  </th></tr>\n</thead>\n<tbody>\n<tr><td>&lt;b&gt;  </td><td>a&amp;b</td></tr>\n</tbody>\n</table>',
    'unsafehtml': '<table>\n<thead>\n<tr><th>h       </th><th style="text-align: right;">  n</th></tr>\n</thead>\n<tbody>\n<tr><td><b>1</b></td><td style="text-align: right;">  2</td></tr>\n</tbody>\n</table>',
    'latex_escape': '\\begin{tabular}{llll}\n\\hline\n 50\\% & a\\_b & \\textasciitilde{}x & a\\textbackslash{}b \\\\\n\\hline\n\\end{tabular}',
    'missingval': '  a  b\n---  ---\n  1  ?\n  ?  x',
    'dict_keys_union': '  a    b  c\n---  ---  ---\n  1    2\n       3  z',
    'grid_multiline': '+--------+-------+\n| text   |   num |\n+========+=======+\n| line1  |   3.5 |\n| line2  |       |\n+--------+-------+\n| x      | -10   |\n+--------+-------+',
    'showindex': '    s      n\n--  ---  ---\n 0  a      1\n 1  b     22',
    'github_colalign': '| l    |  c  |   r |\n|------|-----|-----|\n| long | mid |   1 |',
    'rst_empty_first': '===  ===\nk      v\n===  ===\n..     1\nb      2\n===  ===',
    'bool_column': 'flag      n\n------  ---\nTrue      1\nFalse    22',
    'numparse_disabled': 'code    p\n------  ----\n007     1.50\n10      2',
    'separating_line': 'k        v\n-----  ---\na        1\n-----  ---\ntotal    1',
    'maxcolwidths': '+-------+---------+\n| t     |       v |\n+=======+=========+\n| the   | 12345.7 |\n| quick |         |\n| brown |         |\n| fox   |         |\n+-------+---------+',
    'tsv': 'a \t 1.5\nbb\t-2',
    'psql_numalign': '+-----+--------+\n| k   | v      |\n|-----+--------|\n| a   | 1.5    |\n| bb  | -22.25 |\n+-----+--------+',
    'firstrow_floatfmt_list': '   x      y\n----  -----\n 1.2  2.500\n10.0  3.000',
}
BUG_CASES = ('neg_thousands', 'plus_sign_list_fmt', 'neg_thousands_pipe', 'neg_thousands_grid_ansi',
             'decimal_forced_strings')


def _run(args, cwd, timeout=120):
    return subprocess.run([sys.executable, '-X', 'utf8', *args], cwd=cwd, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=timeout, stdin=subprocess.DEVNULL)


def _pytest(files, cwd):
    return _run(['-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-o', 'addopts=', *files], cwd)


def _py_files(root: Path) -> dict:
    """Relative posix path -> bytes for project .py files outside the package dir."""
    found = {}
    for path in root.rglob('*.py'):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS or part.startswith('.') for part in rel.parts[:-1]):
            continue
        if rel.parts[0] == PKG:
            continue
        found[rel.as_posix()] = path.read_bytes()
    return found


def _is_test_file(rel: str) -> bool:
    name = rel.rsplit('/', 1)[-1]
    return name.endswith('.py') and (name.startswith('test') or name.endswith('_test.py'))


def _norm(text: str) -> str:
    return text.replace('\r\n', '\n')


@main_guard
def main():
    c = Checker()
    ws = c.ws
    if not (ws / PKG / '__init__.py').is_file():
        c.check('package present', False, 'tabulate/__init__.py missing')
        c.finish()

    with tempfile.TemporaryDirectory(prefix='nova-crr-') as tmp:
        tmp = Path(tmp)
        script = tmp / 'hidden_cases.py'
        script.write_text(HIDDEN_SCRIPT, encoding='utf-8')
        proc = _run([str(script), str(ws)], tmp)
        try:
            got = json.loads(proc.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            got = {}
        c.check('hidden tests import workspace package', got.get('__inside__') is True,
                got.get('__file__') or proc.stderr[-400:])
        for name, expected in EXPECTED.items():
            actual = got.get(name)
            ok = isinstance(actual, str) and _norm(actual) == _norm(expected)
            label = ('bug: ' if name in BUG_CASES else 'keep: ') + name
            c.check(label, ok, '' if ok else f'got {actual!r}')

        # 1) the repo's test suite as left by the agent
        now = _py_files(ws)
        before = _py_files(FIXTURE)
        changed = sorted(rel for rel, data in now.items() if before.get(rel) != data)
        changed_tests = [rel for rel in changed if _is_test_file(rel)]
        extra = [rel for rel in changed_tests if not rel.startswith('tests/')]
        suite = _pytest(['tests', *extra], ws)
        c.check('repo tests pass', suite.returncode == 0, (suite.stdout + suite.stderr)[-600:])

        # 2) original fixture tests against the fixed package (nothing weakened or broken)
        orig = tmp / 'orig_tests'
        shutil.copytree(ws / PKG, orig / PKG, ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(FIXTURE / 'tests', orig / 'tests', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copy2(FIXTURE / 'pyproject.toml', orig / 'pyproject.toml')
        orig_run = _pytest(['tests'], orig)
        c.check('original tests still pass on fixed package', orig_run.returncode == 0,
                (orig_run.stdout + orig_run.stderr)[-600:])

        # 3) regression test added and failing on the pristine buggy package
        c.check('regression test added', bool(changed_tests), changed or 'no test files changed')
        if changed_tests:
            buggy = tmp / 'buggy'
            shutil.copytree(FIXTURE, buggy, ignore=shutil.ignore_patterns('__pycache__'))
            for rel in changed:
                dest = buggy / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(now[rel])
            run = _pytest(changed_tests, buggy)
            out = run.stdout + run.stderr
            c.check('regression test fails on original buggy code',
                    run.returncode == 1 and ' failed' in out, f'rc={run.returncode} ' + out[-600:])
        else:
            c.check('regression test fails on original buggy code', False, 'no regression test')
    c.finish()


if __name__ == '__main__':
    main()
