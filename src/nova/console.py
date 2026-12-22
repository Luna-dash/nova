"""CMD-friendly entry point; execution still belongs to the existing CLI."""
import argparse
import os
import sys

from nova.app import build_parser, main as app_main


def command_args(argv, *, approval_mode=None):
    """Route CMD commands and apply an optional launcher-only approval default."""
    args = list(argv)
    parser, _ = build_parser()
    commands = next(action.choices for action in parser._actions
                    if isinstance(action, argparse._SubParsersAction))
    global_options = {option for action in parser._actions if action.dest != 'help'
                      for option in action.option_strings}
    index = 0
    while index < len(args):
        option, equals, _ = args[index].partition('=')
        if option not in global_options:
            break
        index += 1 if equals else 2
    if not (index < len(args) and args[index] in (*commands, '-h', '--help')):
        args.insert(min(index, len(args)), 'chat')
    command = args[index] if index < len(args) else None
    explicit = any(arg == '--approval-mode' or arg.startswith('--approval-mode=')
                   for arg in args[index + 1:])
    if (approval_mode and command in ('chat', 'run') and not explicit
            and not any(arg in ('-h', '--help') for arg in args[index + 1:])):
        args.extend(['--approval-mode', approval_mode])
    return args


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    return app_main(command_args(args, approval_mode=os.environ.get('NOVA_APPROVAL_MODE')))


if __name__ == '__main__':
    raise SystemExit(main())
