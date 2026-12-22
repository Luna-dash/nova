"""Reference solution: restore the optional sign in the thousands-separator regex + regression test."""
import sys
from pathlib import Path

ws = Path(sys.argv[1])
init = ws / 'tabulate' / '__init__.py'
src = init.read_text(encoding='utf-8')
bad = 'r"^(([0-9]{1,3})(?:,([0-9]{3}))*)?(?(1)\\.[0-9]*|\\.[0-9]+)?$"'
good = 'r"^(([+-]?[0-9]{1,3})(?:,([0-9]{3}))*)?(?(1)\\.[0-9]*|\\.[0-9]+)?$"'
assert src.count(bad) == 1
init.write_text(src.replace(bad, good), encoding='utf-8', newline='\n')

(ws / 'tests' / 'test_regressions.py').write_text('''"""Regression: signed numbers with thousands separators must align on the decimal point."""
from tabulate import _afterpoint, tabulate


def test_signed_thousands_afterpoint():
    assert _afterpoint("-4,500.00") == 2
    assert _afterpoint("+1,250.00") == 2


def test_negative_thousands_floatfmt_alignment():
    rows = [["rent", -4500], ["salary", 18250.5], ["coffee", -38.2], ["bonus", 1200]]
    expected = "\\n".join([
        "item       amount",
        "------  ---------",
        "rent    -4,500.00",
        "salary  18,250.50",
        "coffee     -38.20",
        "bonus    1,200.00",
    ])
    assert tabulate(rows, headers=["item", "amount"], floatfmt=",.2f") == expected


def test_plus_sign_thousands_floatfmt_alignment():
    expected = "\\n".join([
        "---------",
        "+1,250.00",
        "    +6.80",
        "  -300.00",
        "---------",
    ])
    assert tabulate([[1250], [6.8], [-300]], floatfmt="+,.2f") == expected
''', encoding='utf-8', newline='\n')
