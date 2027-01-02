"""cfcal markers: which printed markers to reprint, replace or watch (#235; README.md, "cfcal markers"; cfcal.markerhealth).

It reads a session (solve.json, or detect.json before a solve, or any later session that carries them) or a `cfcal run` work
directory (its solve.json, else its detect.json), prints the per-tag summary and writes it into the session, under
extensions["cfcal.markers"] (in place, or to -o). It judges nothing new: every reprint comes from a flag or warning detect and
the solve already raise; the watch thresholds are the summary's own and advisory (no check uses them).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from cfcal import markerhealth
from cfcal.session import read_session, write_session

NAME = 'markers'
HELP = ('Per-tag summary of a session or a cfcal run work directory: detected / used / rejected / set-aside counts with the '
        'reasons, size in the photos, scale and twist, and a verdict (ok, watch, reprint / replace) with an action naming the '
        'marker id and size to print from the Calibration page; written to extensions["cfcal.markers"].')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('session', type=Path, help='a session (solve.json or detect.json) or a cfcal run work directory')
    parser.add_argument('-o', '--out', type=Path, help='write the session with the summary here (default: in place)')
    parser.add_argument('--json', type=Path, help='also write the summary alone to this JSON file')
    parser.add_argument('--no-write', action='store_true', help='print only; leave the session unchanged')


def resolve(path: Path) -> Path:
    """A session file, or a work directory's solve.json, else its detect.json."""
    if path.is_dir():
        for name in ('solve.json', 'detect.json'):
            if (path / name).is_file():
                return path / name
        raise FileNotFoundError(f'{path}: no solve.json or detect.json in this work directory.')
    if not path.is_file():
        raise FileNotFoundError(f'{path}: no such session.')
    return path


def run(args: argparse.Namespace, argv: list[str]) -> int:
    source = resolve(args.session)
    doc = read_session(source)
    if not doc.get('observations'):
        raise ValueError(f'{source}: no observations: run cfcal detect first.')
    summary = markerhealth.summarise(doc)
    for line in markerhealth.lines(summary):
        print(line)
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    if not args.no_write:
        doc.setdefault('extensions', {})[markerhealth.EXTENSION] = summary
        out = args.out or source
        write_session(out, doc)
        print(f'{out}: extensions["{markerhealth.EXTENSION}"] written')
    return 0
