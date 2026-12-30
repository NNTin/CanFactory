"""cfcal validate: check sessions against the schema and the referential rules, as the browser does."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cfcal.session import SessionError, extension_warnings, read_session

NAME = 'validate'
HELP = 'Validate calibration sessions or marker inventories (docs/calibration.md, "Validation").'


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('files', nargs='+', type=Path, help='session JSON files')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    failed = 0
    for path in args.files:
        try:
            doc = read_session(path)
        except SessionError as error:
            print(error, file=sys.stderr)
            failed += 1
            continue
        for warning in extension_warnings(doc):
            print(f'{path}: warning: {warning}', file=sys.stderr)
        print(f'{path}: valid {doc["kind"]}')
    return 1 if failed else 0
