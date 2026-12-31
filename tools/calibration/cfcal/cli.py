"""`python -m cfcal <command>`. Commands live in cfcal/commands/, one module each, listed in `COMMANDS` there; later issues
(#187 detect, #188 intrinsics, #189 solve, …) add theirs the same way."""
from __future__ import annotations

import argparse
import re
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


#: Options whose value is a list of numbers that may start with a minus (a world box below the origin). argparse reads a value
#: starting with "-" as an option unless it is a single negative number, so `--crop -50,-50,-1,50,50,80` would fail with
#: "expected one argument"; such a value is joined to its flag (`--crop=-50,…`) before parsing.
NUMBER_LIST_OPTIONS = ('--crop',)
_NUMBER_LIST = re.compile(r'-[0-9.]+(?:[eE][-+]?[0-9]+)?(?:,\s*-?[0-9.]+(?:[eE][-+]?[0-9]+)?)+')


def join_number_lists(argv: list[str]) -> list[str]:
    """`--crop -50,-50,-1,50,50,80` as `--crop=-50,-50,-1,50,50,80` (one token); everything else unchanged."""
    out, k = [], 0
    while k < len(argv):
        token = argv[k]
        if token in NUMBER_LIST_OPTIONS and k + 1 < len(argv) and _NUMBER_LIST.fullmatch(argv[k + 1]):
            out.append(f'{token}={argv[k + 1]}')
            k += 2
            continue
        if token == '--':  # after "--" every token is positional
            out.extend(argv[k:])
            break
        out.append(token)
        k += 1
    return out


def main(argv: list[str] | None = None) -> int:
    argv = join_number_lists(sys.argv[1:] if argv is None else list(argv))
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
