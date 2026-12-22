"""Command line interface: python -m todo <command>."""
import argparse
import os
import sys

from . import storage
from .model import Task


def format_task(task):
    return f"{task.id}. [{'x' if task.done else ' '}] {task.title}"


def main(argv=None, store=None):
    store = store or os.environ.get('TODO_FILE', 'todo.json')
    parser = argparse.ArgumentParser(prog='todo')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('add')
    add.add_argument('title')
    sub.add_parser('list')
    done = sub.add_parser('done')
    done.add_argument('id', type=int)
    args = parser.parse_args(argv)

    tasks = storage.load(store)
    if args.command == 'add':
        task = Task(id=max((t.id for t in tasks), default=0) + 1, title=args.title)
        tasks.append(task)
        storage.save(store, tasks)
        print(f'added {task.id}')
    elif args.command == 'list':
        for task in tasks:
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
