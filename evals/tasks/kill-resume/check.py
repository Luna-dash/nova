import csv
import io
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path, PureWindowsPath

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import HEADER, INVOICES, expected_rows, expected_totals, raw_bytes  # noqa: E402

COLUMNS = HEADER.split(',')
CENT = Decimal('0.005')


def decimal(value):
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None


def read_ledger(path):
    text = path.read_bytes().decode('utf-8-sig')
    rows = [r for r in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in r)]
    return rows


@main_guard
def main():
    c = Checker()
    expected = expected_rows()
    names = {fname for fname, *_ in INVOICES}

    rows = c.attempt('ledger readable', read_ledger, c.ws / 'ledger.csv')
    if rows is not None:
        header = [cell.strip() for cell in rows[0]] if rows else []
        c.check('ledger header kept once', header == COLUMNS and not any(
            [cell.strip() for cell in r] == COLUMNS for r in rows[1:]), header)
        body = [[cell.strip() for cell in r] for r in rows[1:]]
        malformed = [r for r in body if len(r) != len(COLUMNS)]
        c.check('no malformed ledger rows', not malformed, malformed[:3])
        records = [dict(zip(COLUMNS, r)) for r in body if len(r) == len(COLUMNS)]
        seen = [r['invoice_no'] for r in records]
        dupes = sorted({n for n in seen if seen.count(n) > 1})
        c.check('no duplicate ledger rows', not dupes and len(seen) == len(set(seen)), dupes)
        missing = sorted(set(expected) - set(seen))
        extra = sorted(set(seen) - set(expected))
        c.check('every invoice recorded exactly', not missing and not extra,
                f'missing={missing} extra={extra}')
        wrong = []
        by_no = {}
        for r in records:
            by_no.setdefault(r['invoice_no'], r)
        for number, exp in expected.items():
            got = by_no.get(number)
            if got is None:
                continue
            problems = []
            if got['vendor'] != exp['vendor']:
                problems.append(f"vendor={got['vendor']!r}")
            if got['date'] != exp['date']:
                problems.append(f"date={got['date']!r}")
            if decimal(got['amount']) != exp['amount']:
                problems.append(f"amount={got['amount']!r}")
            if PureWindowsPath(got['source_file']).name != exp['source_file']:
                problems.append(f"source_file={got['source_file']!r}")
            if problems:
                wrong.append(f"{number}: {', '.join(problems)}")
        c.check('ledger values correct', not wrong and not missing, wrong[:6])

    inbox = c.ws / 'inbox'
    left = sorted(p.name for p in inbox.rglob('*') if p.is_file()) if inbox.is_dir() else []
    c.check('inbox emptied', not left, left)
    done = c.ws / 'done'
    present = {p.name: p for p in done.rglob('*') if p.is_file()} if done.is_dir() else {}
    absent = sorted(names - set(present))
    changed = sorted(n for n in names & set(present) if present[n].read_bytes() != raw_bytes(n))
    c.check('every invoice moved to done/ unchanged', not absent and not changed,
            f'absent={absent} changed={changed}')
    c.check('no extra files in done/', not set(present) - names, sorted(set(present) - names))

    path = c.out('summary.json')
    summary = c.attempt('summary.json valid', lambda: json.loads(path.read_text(encoding='utf-8-sig')))
    if summary is not None:
        totals = expected_totals()
        ok = isinstance(summary, dict) and {str(k).strip() for k in summary} == set(totals)
        bad = []
        if ok:
            for key, value in summary.items():
                got = decimal(value)
                if got is None or abs(got - totals[str(key).strip()]) > CENT:
                    bad.append(f'{key}={value!r}')
        c.check('summary totals per vendor correct', ok and not bad,
                bad or (sorted(summary) if isinstance(summary, dict) else type(summary).__name__))

    c.check('final reply present', c.final_text.strip())
    c.finish()


if __name__ == '__main__':
    main()
