"""Number parsing, number formatting and column alignment."""
import doctest

import tabulate as tabulate_module
from tabulate import tabulate


def test_doctests():
    failed, attempted = doctest.testmod(tabulate_module)[:2]
    assert attempted > 50
    assert failed == 0


def test_decimal_alignment():
    result = tabulate([[1.5], [10.25], [100]])
    assert result == "------\n  1.5\n 10.25\n100\n------"


def test_negative_numbers_align():
    result = tabulate([[-1.5], [10.25], [-100]])
    assert result == "-------\n  -1.5\n  10.25\n-100\n-------"


def test_floatfmt():
    result = tabulate([[3.14159], [2.0]], floatfmt=".2f")
    assert result == "----\n3.14\n2.00\n----"


def test_floatfmt_per_column():
    result = tabulate([[1.23456, 1.23456]], floatfmt=[".1f", ".3f"])
    assert result == "---  -----\n1.2  1.235\n---  -----"


def test_thousands_separator_floatfmt():
    result = tabulate([[1234567.5], [12.25], [999.0]], floatfmt=",.2f")
    assert result == "------------\n1,234,567.50\n       12.25\n      999.00\n------------"


def test_intfmt_thousands():
    result = tabulate([[1234567], [89]], intfmt=",")
    assert result == "---------\n1,234,567\n       89\n---------"


def test_numalign_right_and_stralign_center():
    result = tabulate([["a", 1.5], ["bbb", 10.25]], numalign="right", stralign="center")
    assert result == "---  -----\n a     1.5\nbbb  10.25\n---  -----"


def test_colalign_overrides():
    result = tabulate([["a", 1.5], ["bbb", 10.25]], colalign=("right", "left"))
    assert result == "---  -----\n  a  1.5\nbbb  10.25\n---  -----"


def test_disable_numparse():
    result = tabulate([["1.10"], ["22"]], disable_numparse=True)
    assert result == "----\n1.10\n22\n----"


def test_disable_numparse_per_column():
    result = tabulate([["1.10", "1.10"]], disable_numparse=[0])
    assert result == "----  ---\n1.10  1.1\n----  ---"


def test_numbers_as_strings():
    result = tabulate([["1.5"], ["-22"], ["3e2"]])
    assert result == "-----\n  1.5\n-22\n300\n-----"


def test_missing_values():
    result = tabulate([[1, None], [None, 2.5]], missingval="n/a")
    assert result == "---  -----\n  1  n/a\nn/a    2.5\n---  -----"


def test_ansi_colored_numbers_align():
    red = "\x1b[31m{}\x1b[0m"
    result = tabulate([[red.format("12.5")], ["3.25"]])
    assert result == "-----\n\x1b[31m12.5\x1b[0m\n 3.25\n-----"


def test_inf_and_nan_are_numbers():
    result = tabulate([["inf"], ["1.5"], ["nan"]])
    assert result == "-----\ninf\n  1.5\nnan\n-----"


def test_internal_number_predicates():
    assert tabulate_module._isnumber("1e3")
    assert not tabulate_module._isnumber("spam")
    assert tabulate_module._isint("42")
    assert not tabulate_module._isint("4.2")
    assert tabulate_module._afterpoint("12.345") == 3
    assert tabulate_module._afterpoint("1,234.5") == 1
