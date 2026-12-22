"""Input data types accepted by tabulate()."""
from collections import OrderedDict, namedtuple
from dataclasses import dataclass

from tabulate import tabulate


def test_list_of_lists():
    result = tabulate([["a", 1], ["bb", 22]])
    assert result == "--  --\na    1\nbb  22\n--  --"


def test_list_of_lists_with_headers():
    result = tabulate([["a", 1], ["bb", 22]], headers=["name", "n"])
    assert result == "name      n\n------  ---\na         1\nbb       22"


def test_headers_firstrow():
    result = tabulate([["name", "n"], ["a", 1]], headers="firstrow")
    assert result == "name      n\n------  ---\na         1"


def test_dict_of_lists_keys():
    result = tabulate(OrderedDict([("x", [1, 2]), ("y", ["a", "b"])]), headers="keys")
    assert result == "  x  y\n---  ---\n  1  a\n  2  b"


def test_dict_of_uneven_lists():
    result = tabulate({"x": [1, 2, 3], "y": ["a"]}, headers="keys")
    assert result == "  x  y\n---  ---\n  1  a\n  2\n  3"


def test_list_of_dicts_keys():
    result = tabulate([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}], headers="keys")
    assert result == "  a  b\n---  ---\n  1  x\n  2  y"


def test_list_of_dicts_header_mapping():
    result = tabulate([{"a": 1}], headers={"a": "Alpha"})
    assert result == "  Alpha\n-------\n      1"


def test_namedtuples():
    Point = namedtuple("Point", "x y")
    result = tabulate([Point(1, 2), Point(30, 4)], headers="keys")
    assert result == "  x    y\n---  ---\n  1    2\n 30    4"


def test_dataclasses():
    @dataclass
    class Row:
        name: str
        score: float

    result = tabulate([Row("ann", 9.5), Row("bob", 10.25)], headers="keys")
    assert result == "name      score\n------  -------\nann        9.5\nbob       10.25"


def test_empty_table():
    assert tabulate([]) == ""
    assert tabulate([], headers="keys") == ""


def test_showindex_list():
    result = tabulate([["a"], ["b"]], showindex=["r1", "r2"])
    assert result == "--  -\nr1  a\nr2  b\n--  -"


def test_showindex_length_mismatch():
    import pytest

    with pytest.raises(ValueError):
        tabulate([["a"], ["b"]], showindex=["only-one"])
