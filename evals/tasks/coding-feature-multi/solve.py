"""Reference solution for due dates and priorities."""
import sys
from pathlib import Path

ws = Path(sys.argv[1])
(ws / 'todo' / 'model.py').write_text('''"""Task model."""
from dataclasses import dataclass
from datetime import date

PRIORITIES = ('high', 'normal', 'low')


@dataclass
class Task:
    id: int
    title: str
    done: bool = False
    due: date | None = None
    priority: str = 'normal'

    def to_dict(self):
        return {'id': self.id, 'title': self.title, 'done': self.done,
                'due': self.due.isoformat() if self.due else None, 'priority': self.priority}

    @classmethod
    def from_dict(cls, data):
        due = data.get('due')
        return cls(id=int(data['id']), title=str(data['title']), done=bool(data.get('done', False)),
                   due=date.fromisoformat(due) if due else None, priority=data.get('priority') or 'normal')
''', encoding='utf-8')
(ws / 'todo' / 'cli.py').write_text('''"""Command line interface: python -m todo <command>."""
import argparse
import os
import sys
from datetime import date

from . import storage
from .model import PRIORITIES, Task


def format_task(task):
    text = f"{task.id}. [{'x' if task.done else ' '}] {task.title}"
    if task.due:
        text += f' (due {task.due.isoformat()})'
    if task.priority != 'normal':
        text += f' !{task.priority}'
    return text


def parse_date(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f'invalid date: {text}') from None


def main(argv=None, store=None):
    store = store or os.environ.get('TODO_FILE', 'todo.json')
    parser = argparse.ArgumentParser(prog='todo')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('add')
    add.add_argument('title')
    add.add_argument('--due', type=parse_date)
    add.add_argument('--priority', choices=PRIORITIES, default='normal')
    show = sub.add_parser('list')
    show.add_argument('--overdue', action='store_true')
    show.add_argument('--today', type=parse_date)
    show.add_argument('--sort', choices=('due', 'priority'))
    done = sub.add_parser('done')
    done.add_argument('id', type=int)
    args = parser.parse_args(argv)

    tasks = storage.load(store)
    if args.command == 'add':
        task = Task(id=max((t.id for t in tasks), default=0) + 1, title=args.title,
                    due=args.due, priority=args.priority)
        tasks.append(task)
        storage.save(store, tasks)
        print(f'added {task.id}')
    elif args.command == 'list':
        shown = sorted(tasks, key=lambda t: t.id)
        if args.overdue:
            today = args.today or date.today()
            shown = [t for t in shown if not t.done and t.due and t.due < today]
        if args.sort == 'due':
            shown.sort(key=lambda t: (t.due is None, t.due or date.max, t.id))
        elif args.sort == 'priority':
            shown.sort(key=lambda t: (PRIORITIES.index(t.priority), t.id))
        for task in shown:
            print(format_task(task))
    elif args.command == 'done':
        for task in tasks:
            if task.id == args.id:
                task.done = True
                storage.save(store, tasks)
                print(f'done {task.id}')
                break
        else:
            print(f'no task {args.id}', file=sys.stderr)
            return 1
    return 0
''', encoding='utf-8')
(ws / 'tests' / 'test_features.py').write_text('''import contextlib
import io
import os
import tempfile
import unittest

from todo.cli import main


def run(argv, store):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        main(argv, store)
    return out.getvalue().splitlines()


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.store = os.path.join(tempfile.mkdtemp(), 't.json')

    def test_format(self):
        run(['add', 'a', '--due', '2026-01-02', '--priority', 'high'], self.store)
        self.assertEqual(run(['list'], self.store), ['1. [ ] a (due 2026-01-02) !high'])

    def test_overdue(self):
        run(['add', 'a', '--due', '2026-01-01'], self.store)
        run(['add', 'b', '--due', '2026-02-01'], self.store)
        self.assertEqual(run(['list', '--overdue', '--today', '2026-01-15'], self.store), ['1. [ ] a (due 2026-01-01)'])

    def test_invalid_date(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
            main(['add', 'x', '--due', 'nope'], self.store)
        self.assertEqual(ctx.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
''', encoding='utf-8')
