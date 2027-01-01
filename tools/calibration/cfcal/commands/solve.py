"""cfcal solve: camera and marker poses jointly from the observations, at metric scale (README.md, "cfcal solve")."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cfcal.session import append_provenance, provenance_entry, read_session, write_session
from cfcal.solve import Options, SolveError, solve

NAME = 'solve'
HELP = ('Estimate every camera pose and marker pose from the marker observations, at metric scale, with σ and diagnostics '
        '(README.md, "cfcal solve").')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('session', type=Path, help='the session with observations (cfcal detect) and cameras (cfcal intrinsics)')
    parser.add_argument('-o', '--out', type=Path, required=True, help='the session to write (may be the input)')
    parser.add_argument('--anchor', type=int, help='the tag36h11 id whose frame is the world frame of its component '
                                                   '(default: each component\'s most-observed marker)')
    parser.add_argument('--ground-anchor', action='store_true',
                        help='declare the anchor(s) flat on the support surface: world +z is then up (an assumption, recorded)')
    parser.add_argument('--refine-intrinsics', action='store_true',
                        help='also refine fx, fy, cx, cy, k1, k2, p1, p2 (kept only where the views constrain them)')
    parser.add_argument('--free-aspect', action='store_true',
                        help='with --refine-intrinsics, refine fx and fy apart (default: fx = fy, square pixels)')
    parser.add_argument('--rigid-cards', action='store_true',
                        help='hold every card perfectly flat (default: each card has a twist, fitted with a prior around 0)')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    doc = read_session(args.session)
    try:
        summary = solve(doc, Options(anchor=args.anchor, ground=args.ground_anchor, refine_intrinsics=args.refine_intrinsics,
                                     square_pixels=not args.free_aspect, rigid_cards=args.rigid_cards))
    except SolveError as error:
        print(f'cfcal solve: {error}', file=sys.stderr)
        return 2
    append_provenance(doc, provenance_entry('solve', argv))
    write_session(args.out, doc)
    print(f"{args.out}: {summary['components']} component(s), {summary['images']} images and {summary['markers']} markers posed; "
          f"{summary['inliers']} observations used, {summary['outliers']} rejected; corner RMS {summary['rmsPx']} px, "
          f"p95 {summary['p95Px']} px; residuals {summary['sigmaScale']:.2f} × the stated σ")
    if summary['refined']:
        print(f"  self-calibrated: {', '.join(summary['refined'])}")
    for issue in summary['issues']:
        where = issue.get('imageId') or (f"tag36h11:{issue['marker']['markerId']}" if 'marker' in issue else '')
        print(f"  {issue['severity']}: {issue['code']}{' ' + where if where else ''}: {issue['message']}", file=sys.stderr)
    return 0
