"""Rendering of the built-in table formats."""
from tabulate import SEPARATING_LINE, simple_separated_format, tabulate, tabulate_formats

ROWS = [["spam", 41.9999], ["eggs", 451.0]]
HEADERS = ["strings", "numbers"]


def test_simple():
    expected = "\n".join([
        "strings      numbers",
        "---------  ---------",
        "spam         41.9999",
        "eggs        451",
    ])
    assert tabulate(ROWS, headers=HEADERS) == expected


def test_plain():
    expected = "strings      numbers\nspam         41.9999\neggs        451"
    assert tabulate(ROWS, headers=HEADERS, tablefmt="plain") == expected


def test_grid():
    expected = "\n".join([
        "+-----------+-----------+",
        "| strings   |   numbers |",
        "+===========+===========+",
        "| spam      |   41.9999 |",
        "+-----------+-----------+",
        "| eggs      |  451      |",
        "+-----------+-----------+",
    ])
    assert tabulate(ROWS, headers=HEADERS, tablefmt="grid") == expected


def test_pipe():
    expected = "\n".join([
        "| strings   |   numbers |",
        "|:----------|----------:|",
        "| spam      |   41.9999 |",
        "| eggs      |  451      |",
    ])
    assert tabulate(ROWS, headers=HEADERS, tablefmt="pipe") == expected


def test_github():
    expected = "\n".join([
        "| strings   |   numbers |",
        "|-----------|-----------|",
        "| spam      |   41.9999 |",
        "| eggs      |  451      |",
    ])
    assert tabulate(ROWS, headers=HEADERS, tablefmt="github") == expected


def test_psql():
    expected = "\n".join([
        "+-----------+-----------+",
        "| strings   |   numbers |",
        "|-----------+-----------|",
        "| spam      |   41.9999 |",
        "| eggs      |  451      |",
        "+-----------+-----------+",
    ])
    assert tabulate(ROWS, headers=HEADERS, tablefmt="psql") == expected


def test_rst():
    expected = "\n".join([
        "=========  =========",
        "strings      numbers",
        "=========  =========",
        "spam         41.9999",
        "eggs        451",
        "=========  =========",
    ])
    assert tabulate(ROWS, headers=HEADERS, tablefmt="rst") == expected


def test_html_escapes_cells():
    result = tabulate([["<i>", "&"]], tablefmt="html")
    assert "<td>&lt;i&gt;</td>" in result
    assert "<td>&amp;</td>" in result


def test_latex():
    expected = "\n".join([
        "\\begin{tabular}{lr}",
        "\\hline",
        " strings   &   numbers \\\\",
        "\\hline",
        " spam      &   41.9999 \\\\",
        " eggs      &  451      \\\\",
        "\\hline",
        "\\end{tabular}",
    ])
    assert tabulate(ROWS, headers=HEADERS, tablefmt="latex") == expected


def test_tsv():
    assert tabulate([["a", 1], ["b", 2]], tablefmt="tsv") == "a\t1\nb\t2"


def test_simple_separated_format():
    fmt = simple_separated_format(";")
    assert tabulate([["a", 1], ["b", 2]], tablefmt=fmt) == "a;1\nb;2"


def test_unknown_format_falls_back_to_simple():
    assert tabulate(ROWS, headers=HEADERS, tablefmt="no-such-format") == tabulate(ROWS, headers=HEADERS)


def test_known_formats_listed():
    for name in ("plain", "simple", "grid", "pipe", "html", "latex", "tsv", "rst"):
        assert name in tabulate_formats


def test_separating_line():
    result = tabulate([["a", 1], SEPARATING_LINE, ["b", 2]])
    assert result == "-  -\na  1\n-  -\nb  2\n-  -"


def test_multiline_cells_grid():
    expected = "\n".join([
        "+-----+---+",
        "| one | 1 |",
        "| two |   |",
        "+-----+---+",
    ])
    assert tabulate([["one\ntwo", 1]], tablefmt="grid") == expected
