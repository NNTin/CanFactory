"""`python -m cfcal <command>`. Commands live in cfcal/commands/, one module each, listed in `COMMANDS` there; later issues
(#187 detect, #188 intrinsics, #189 solve, …) add theirs the same way."""
from __future__ import annotations

import argparse
import sys

from cfcal import __version__
from cfcal.commands import COMMANDS
from cfcal.session import SessionError


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog='cfcal', description='CanFactory calibration tools (docs/calibration.md).')
    root.add_argument('--version', action='version', version=f'cfcal {__version__}')
    sub = root.add_subparsers(dest='command', required=True, metavar='<command>')
    for command in COMMANDS:
        command.configure(sub.add_parser(command.NAME, help=command.HELP, description=command.HELP))
    return root


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    command = next(c for c in COMMANDS if c.NAME == args.command)
    try:
        return command.run(args, argv) or 0
    except SessionError as error:
        print(f'cfcal {args.command}: {error}', file=sys.stderr)
        return 1
    except (ValueError, FileExistsError, FileNotFoundError) as error:
        print(f'cfcal {args.command}: {error}', file=sys.stderr)
        return 2
