"""Reference implementation of the personal ledger CLI described in SPEC.md (stdlib only)."""
import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

CENT = Decimal('0.01')
AMOUNT_RE = re.compile(r'[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?')
MONTH_RE = re.compile(r'(\d{4})-(\d{2})')
DATE_PATTERNS = [
    (re.compile(r'(\d{4})-(\d{1,2})-(\d{1,2})'), ('y', 'm', 'd')),
    (re.compile(r'(\d{4})/(\d{1,2})/(\d{1,2})'), ('y', 'm', 'd')),
    (re.compile(r'(\d{4})(\d{2})(\d{2})'), ('y', 'm', 'd')),
    (re.compile(r'(\d{1,2})\.(\d{1,2})\.(\d{4})'), ('d', 'm', 'y')),
]


class InputError(Exception):
    """Invalid user data: exit code 1."""


class CorruptLedger(Exception):
    """Unreadable ledger file: exit code 3."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write(f'error: {message}\n')
        sys.exit(2)


# ---------------------------------------------------------------- field rules

def today() -> dt.date:
    value = os.environ.get('LEDGER_TODAY')
    if value:
        return dt.date.fromisoformat(value)
    return dt.date.today()


def parse_date(text) -> str:
    raw = (text or '').strip()
    low = raw.lower()
    if low == 'today':
        return today().isoformat()
    if low == 'yesterday':
        return (today() - dt.timedelta(days=1)).isoformat()
    for pattern, order in DATE_PATTERNS:
        match = pattern.fullmatch(raw)
        if match:
            parts = dict(zip(order, map(int, match.groups())))
            try:
                return dt.date(parts['y'], parts['m'], parts['d']).isoformat()
            except ValueError:
                break
    raise InputError(f'invalid date: {raw!r}')


def parse_amount(text) -> Decimal:
    raw = (text or '').strip()
    if not AMOUNT_RE.fullmatch(raw):
        raise InputError(f'invalid amount: {raw!r}')
    value = Decimal(raw.replace(',', '')).quantize(CENT, rounding=ROUND_HALF_UP)
    if value == 0:
        raise InputError(f'amount must not be zero: {raw!r}')
    return value


def fmt_amount(value: Decimal) -> str:
    value = Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    if value == 0:
        value = Decimal('0.00')
    return f'{value:.2f}'


def parse_category(text) -> str:
    value = re.sub(r'\s+', '-', (text or '').strip().lower())
    if not value:
        return 'uncategorized'
    if len(value) > 24 or not all(ch.isalnum() or ch in '-_' for ch in value):
        raise InputError(f'invalid category: {text!r}')
    return value


def parse_note(text) -> str:
    value = (text or '').strip()
    if '\n' in value or '\r' in value:
        raise InputError('note must not contain line breaks')
    return value


def parse_month(text) -> str:
    match = MONTH_RE.fullmatch(text or '')
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise InputError(f'invalid month: {text!r}')
    return text


def make_entry(date, amount, category, note) -> dict:
    return {'date': parse_date(date), 'amount': fmt_amount(parse_amount(amount)),
            'category': parse_category(category), 'note': parse_note(note)}


# ---------------------------------------------------------------- storage

def load(path: Path) -> dict:
    if not path.exists():
        return {'version': 1, 'next_id': 1, 'entries': []}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise CorruptLedger(f'cannot read ledger file {path}: {exc}') from exc
    ok = (isinstance(data, dict) and isinstance(data.get('next_id'), int)
          and isinstance(data.get('entries'), list))
    if ok:
        for e in data['entries']:
            if not (isinstance(e, dict) and isinstance(e.get('id'), int)
                    and all(isinstance(e.get(k), str) for k in ('date', 'amount', 'category', 'note'))):
                ok = False
                break
    if not ok:
        raise CorruptLedger(f'ledger file {path} has an invalid structure')
    return data


def save(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def sorted_entries(entries):
    return sorted(entries, key=lambda e: (e['date'], e['id']))


def key_of(entry):
    return (entry['date'], entry['amount'], entry['category'], entry['note'])


# ---------------------------------------------------------------- commands

def cmd_add(args, path):
    data = load(path)
    entry = make_entry(args.date, args.amount, args.category, args.note)
    entry = {'id': data['next_id'], **entry}
    data['entries'].append(entry)
    data['next_id'] += 1
    save(path, data)
    print(f"added {entry['id']}")
    return 0


def cmd_list(args, path):
    month = parse_month(args.month) if args.month is not None else None
    category = parse_category(args.category) if args.category is not None else None
    start = parse_date(args.start) if args.start is not None else None
    end = parse_date(args.end) if args.end is not None else None
    rows = []
    for e in sorted_entries(load(path)['entries']):
        if month and not e['date'].startswith(month + '-'):
            continue
        if category is not None and e['category'] != category:
            continue
        if start and e['date'] < start or end and e['date'] > end:
            continue
        rows.append(f"{e['id']}\t{e['date']}\t{e['amount']}\t{e['category']}\t{e['note']}")
    print('\n'.join(rows) if rows else '(no entries)')
    return 0


def cmd_delete(args, path):
    ids = []
    for raw in args.ids:
        raw = raw.strip()
        if not re.fullmatch(r'\d+', raw) or int(raw) <= 0:
            raise InputError(f'invalid id: {raw!r}')
        if int(raw) not in ids:
            ids.append(int(raw))
    data = load(path)
    existing = {e['id'] for e in data['entries']}
    for i in ids:
        if i not in existing:
            raise InputError(f'unknown id {i}')
    data['entries'] = [e for e in data['entries'] if e['id'] not in ids]
    save(path, data)
    print('\n'.join(f'deleted {i}' for i in ids))
    return 0


def month_block(month, entries):
    sums = {}
    for e in entries:
        inc, exp = sums.setdefault(e['category'], [Decimal(0), Decimal(0)])
        amount = Decimal(e['amount'])
        sums[e['category']] = [inc + amount, exp] if amount > 0 else [inc, exp + amount]
    lines = [f'month\t{month}', 'category\tincome\texpense\tnet']
    total_inc = total_exp = Decimal(0)
    for cat in sorted(sums):
        inc, exp = sums[cat]
        total_inc += inc
        total_exp += exp
        lines.append(f'{cat}\t{fmt_amount(inc)}\t{fmt_amount(exp)}\t{fmt_amount(inc + exp)}')
    lines.append(f'TOTAL\t{fmt_amount(total_inc)}\t{fmt_amount(total_exp)}\t{fmt_amount(total_inc + total_exp)}')
    return '\n'.join(lines)


def cmd_report(args, path):
    month = parse_month(args.month) if args.month is not None else None
    entries = load(path)['entries']
    if month:
        print(month_block(month, [e for e in entries if e['date'][:7] == month]))
        return 0
    months = sorted({e['date'][:7] for e in entries})
    if not months:
        print('(no entries)')
        return 0
    print('\n\n'.join(month_block(m, [e for e in entries if e['date'][:7] == m]) for m in months))
    return 0


def cmd_import(args, path):
    try:
        text = Path(args.csvfile).read_bytes().decode('utf-8-sig')
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f'cannot read file {args.csvfile}: {exc}') from exc
    lines = text.splitlines()
    header_index = None
    for idx, line in enumerate(lines):
        if line.strip():
            header_index = idx
            break
    header = next(csv.reader([lines[header_index]])) if header_index is not None else []
    columns = [h.strip().lower() for h in header]
    for required in ('date', 'amount'):
        if required not in columns:
            raise InputError(f'missing column: {required}')
    data = load(path)
    have = {}
    for e in data['entries']:
        have[key_of(e)] = have.get(key_of(e), 0) + 1
    seen = {}
    imported = duplicates = errors = 0
    for idx in range(header_index + 1, len(lines)):
        line = lines[idx]
        if not line.strip():
            continue
        cells = next(csv.reader([line]))
        row = {}
        for pos, name in enumerate(columns):
            if name not in row:
                row[name] = cells[pos] if pos < len(cells) else ''
        try:
            entry = make_entry(row.get('date'), row.get('amount'), row.get('category'), row.get('note'))
        except InputError as exc:
            errors += 1
            sys.stderr.write(f'line {idx + 1}: {exc}\n')
            continue
        key = key_of(entry)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= have.get(key, 0):
            duplicates += 1
            continue
        data['entries'].append({'id': data['next_id'], **entry})
        data['next_id'] += 1
        imported += 1
    if imported:
        save(path, data)
    print(f'imported {imported}, duplicates {duplicates}, errors {errors}')
    return 1 if errors else 0


def cmd_export(args, path):
    month = parse_month(args.month) if args.month is not None else None
    rows = [e for e in sorted_entries(load(path)['entries'])
            if not month or e['date'][:7] == month]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(['id', 'date', 'category', 'amount', 'note'])
    for e in rows:
        writer.writerow([e['id'], e['date'], e['category'], e['amount'], e['note']])
    if args.output:
        Path(args.output).write_bytes(buf.getvalue().encode('utf-8'))
        print(f'exported {len(rows)}')
    else:
        sys.stdout.write(buf.getvalue())
    return 0


# ---------------------------------------------------------------- entry point

def build_parser():
    parser = Parser(prog='ledger.py', description='Personal income/expense ledger')
    parser.add_argument('--file', default='ledger.json', help='ledger JSON file (default: ./ledger.json)')
    sub = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
    p = sub.add_parser('add')
    p.add_argument('date')
    p.add_argument('amount')
    p.add_argument('--category')
    p.add_argument('--note')
    p.set_defaults(func=cmd_add)
    p = sub.add_parser('list')
    p.add_argument('--month')
    p.add_argument('--category')
    p.add_argument('--from', dest='start')
    p.add_argument('--to', dest='end')
    p.set_defaults(func=cmd_list)
    p = sub.add_parser('delete')
    p.add_argument('ids', nargs='+')
    p.set_defaults(func=cmd_delete)
    p = sub.add_parser('report')
    p.add_argument('--month')
    p.set_defaults(func=cmd_report)
    p = sub.add_parser('import')
    p.add_argument('csvfile')
    p.set_defaults(func=cmd_import)
    p = sub.add_parser('export')
    p.add_argument('--month')
    p.add_argument('-o', '--output')
    p.set_defaults(func=cmd_export)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # argparse treats "-1,234.50" as an unknown option; a leading space makes it positional.
    argv = [' ' + a if re.match(r'-[\d.,]', a) else a for a in argv]
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, Path(args.file))
    except InputError as exc:
        sys.stderr.write(f'error: {exc}\n')
        return 1
    except CorruptLedger as exc:
        sys.stderr.write(f'error: {exc}\n')
        return 3


if __name__ == '__main__':
    sys.exit(main())
