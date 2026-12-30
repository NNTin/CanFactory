"""cfcal synth-board: synthetic photos of a printed marker sheet with known intrinsics, to rehearse or test `cfcal intrinsics board`."""
from __future__ import annotations

import argparse
from pathlib import Path

from cfcal.intrinsics.board import LayoutError, load_board
from cfcal.synth.board import DEFAULTS, generate_board, write_board

NAME = 'synth-board'
HELP = ('Synthetic views of a printed marker sheet with known K and distortion: images/, layout.json and truth.json '
        '(README.md, "cfcal intrinsics").')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--layout', type=Path, required=True, help='a sheet layout JSON (the board)')
    parser.add_argument('--seed', type=int, required=True, help='the random seed; the same seed gives the same images')
    parser.add_argument('--out', type=Path, required=True, help='the output directory (empty, or --force)')
    parser.add_argument('--page', type=int, help='the layout page to render (default: the first)')
    parser.add_argument('--views', type=int, help=f'photos (default {DEFAULTS["views"]})')
    parser.add_argument('--width', type=int, help=f'image width (default {DEFAULTS["width"]} px)')
    parser.add_argument('--height', type=int, help=f'image height (default {DEFAULTS["height"]} px)')
    parser.add_argument('--focal', type=float, help=f'fx = fy (default {DEFAULTS["focalPx"]:g} px)')
    parser.add_argument('--noise', type=float, help=f'Gaussian noise σ in grey levels (default {DEFAULTS["noiseSigma"]:g})')
    parser.add_argument('--supersample', type=int, help=f'rays per pixel side (default {DEFAULTS["supersample"]})')
    parser.add_argument('--force', action='store_true', help='replace earlier output in --out')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    try:
        board = load_board(args.layout)
    except LayoutError as error:
        raise ValueError(str(error)) from None
    from cfcal.commands.synth import recorded_args
    result = generate_board(board, args.seed, page=args.page, args=recorded_args(argv), views=args.views, width=args.width,
                            height=args.height, focalPx=args.focal, noiseSigma=args.noise, supersample=args.supersample)
    write_board(result, args.layout, args.out, args.force)
    print(f'{args.out}: {len(result.images)} board views written')
    return 0
