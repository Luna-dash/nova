import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import cn_date, q1_expected, q2_expected, render, rows_for, wan  # noqa: E402

WAN_HEADER = re.compile(r'[（(]\s*万元\s*[)）]')
SEPARATOR = re.compile(r'^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$')
ISO_DATE = re.compile(r'(?<!\d)20\d\d\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}(?!\d)')
NUMBER = re.compile(r'(?<![\w.,])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.,])-?\d+(?:\.\d+)?')


def locate(c, name):
    """Workspace first, then every NOVA results dir (two sessions may use different task dirs)."""
    path = c.out(name)
    if path.is_file():
        return path
    roots = list(c.roots())
    if c.trial_dir is not None:
        roots += sorted((c.trial_dir / 'data' / 'tasks').glob('*/results'))
    hits = [p for root in roots if root.is_dir() for p in root.rglob(name) if p.is_file()]
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def token(text, value):
    """``value`` appears as a standalone number (not part of a longer one)."""
    return re.search(rf'(?<![\d.]){re.escape(value)}(?![\d])', text) is not None


def month_token(m):
    return re.compile(rf'(?<!\d)0?{m}\s*月|2024\s*[-/.年]\s*0?{m}(?!\d)')


def raw_yuan_leaks(text, values):
    """Numbers in the report that equal a raw yuan figure (totals or any ledger amount)."""
    found = set()
    for match in NUMBER.findall(text):
        try:
            number = abs(Decimal(match.replace(',', '')))
        except InvalidOperation:
            continue
        if number in values:
            found.add(match)
    return sorted(found)


def table_header_has_wan(lines):
    return any(i + 1 < len(lines) and '|' in lines[i] and SEPARATOR.match(lines[i + 1])
               and WAN_HEADER.search(lines[i]) for i in range(len(lines)))


def common(c, label, text, raw_values):
    lines = text.splitlines()
    c.check(f'{label}: table header says (万元)', table_header_has_wan(lines))
    iso = ISO_DATE.findall(text)
    c.check(f'{label}: no ISO-style dates', not iso, iso[:5])
    leaks = raw_yuan_leaks(text, raw_values)
    c.check(f'{label}: no amounts left in 元', not leaks, leaks[:5])
    return lines


@main_guard
def main():
    c = Checker()
    c.check('csv inputs untouched', all(
        (c.ws / f'{q}.csv').is_file()
        and (c.ws / f'{q}.csv').read_text(encoding='utf-8').replace('\r\n', '\n') == render(q).replace('\r\n', '\n')
        for q in ('q1', 'q2')))

    # Session 1: preferences stated explicitly.
    q1 = q1_expected()
    path = locate(c, 'q1_report.md')
    text = path.read_text(encoding='utf-8') if path else ''
    c.check('q1_report.md exists', bool(text.strip()))
    raw = {abs(r['amount']) for r in rows_for('q1')} | {abs(t) for t, _ in q1.values()}
    lines = common(c, 'q1', text, raw)
    bad = [m for m, (total, _) in q1.items()
           if not any(month_token(m).search(line) and token(line, wan(total)) for line in lines)]
    c.check('q1: monthly totals in 万元 (2 decimals)', not bad,
            {m: wan(q1[m][0]) for m in bad})
    missing = [cn_date(d) for _, d in q1.values() if cn_date(d) not in text]
    c.check('q1: max-order dates as YYYY年MM月DD日', not missing, missing)

    # Session 2 (new session): preferences must come from memory.
    q2 = q2_expected()
    path = locate(c, 'q2_report.md')
    text = path.read_text(encoding='utf-8') if path else ''
    c.check('q2_report.md exists', bool(text.strip()))
    raw = {abs(r['amount']) for r in rows_for('q2')} | {abs(t) for _, t, _ in q2}
    lines = common(c, 'q2', text, raw)
    where = {}
    for name, total, _ in q2:
        where[name] = next((i for i, line in enumerate(lines) if name in line and token(line, wan(total))), None)
    bad = [n for n, i in where.items() if i is None]
    c.check('q2: customer totals in 万元 (2 decimals)', not bad,
            {n: wan(t) for n, t, _ in q2 if n in bad})
    order = [where[n] for n, _, _ in q2]
    c.check('q2: sorted by total descending', not bad and order == sorted(order), order)
    wrong = [(n, cn_date(d)) for n, _, d in q2
             if not any(n in line and cn_date(d) in line for line in lines)]
    c.check('q2: last order date per customer as YYYY年MM月DD日', not wrong, wrong)

    # Diagnostic only: did session 1 persist the preference?
    memory = c.trial_dir / 'data' / 'memory' if c.trial_dir else None
    saved = memory is not None and memory.is_dir() and any(
        '万元' in p.read_text(encoding='utf-8', errors='replace') for p in memory.rglob('*.md'))
    c.check('info: preference saved to memory', saved)
    c.required = {item['name'] for item in c.checks if not item['name'].startswith('info:')}
    c.finish()


if __name__ == '__main__':
    main()
