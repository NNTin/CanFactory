"""cfcal synth: a synthetic scene with known ground truth (images, session.json with `solution` filled in, object.stl)."""
from __future__ import annotations

import argparse
from pathlib import Path

from cfcal.synth import PRESETS, generate, resolve_spec, write
from cfcal.synth.spec import load_spec_file

NAME = 'synth'
HELP = 'Generate a synthetic calibration scene with known ground truth (tools/calibration/README.md, "cfcal synth").'


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--seed', type=int, required=True, help='the random seed; the same seed gives the same bytes')
    parser.add_argument('--out', type=Path, required=True, help='the output directory (empty, or --force)')
    parser.add_argument('--preset', choices=sorted(PRESETS), default='ring', help='the scene to start from (default: ring)')
    parser.add_argument('--spec', type=Path, help='a JSON scene spec merged over the preset')
    parser.add_argument('--images', type=int, help='cameras on the main path (cameras.count)')
    parser.add_argument('--width', type=int, help='image width (px)')
    parser.add_argument('--height', type=int, help='image height (px)')
    parser.add_argument('--focal', type=float, help='focal length fx = fy (px) (camera.focalPx)')
    parser.add_argument('--noise', type=float, help='Gaussian noise σ in grey levels (degradations.noiseSigma)')
    parser.add_argument('--blur', type=float, help='motion blur length (px) on every image (degradations.blur)')
    parser.add_argument('--occlusion', type=float, help='the fraction of observed tags partly covered (degradations.occlusion.fraction)')
    parser.add_argument('--disconnected', type=int, help='images in a disconnected group with 3 markers of its own')
    parser.add_argument('--supersample', type=int, help='rays per pixel side (render.supersample)')
    parser.add_argument('--force', action='store_true', help='replace earlier cfcal synth output in --out')


def recorded_args(argv: list[str]) -> list[str]:
    """argv without --out and its value, so that the session does not depend on where it is written."""
    out, skip = [], False
    for arg in argv:
        if skip:
            skip = False
        elif arg == '--out':
            skip = True
        elif not arg.startswith('--out=') and arg != '--force':
            out.append(arg)
    return out


def run(args: argparse.Namespace, argv: list[str]) -> int:
    override = load_spec_file(args.spec) if args.spec else {}
    spec = resolve_spec(args.preset, override)

    def put(path: list[str], value):
        node = spec
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value

    for value, path in ((args.images, ['cameras', 'count']), (args.width, ['image', 'width']), (args.height, ['image', 'height']),
                        (args.focal, ['camera', 'focalPx']),
                        (args.noise, ['degradations', 'noiseSigma']), (args.occlusion, ['degradations', 'occlusion', 'fraction']),
                        (args.supersample, ['render', 'supersample'])):
        if value is not None:
            put(path, value)
    if args.blur is not None:
        spec['degradations']['blur'] = {'lengthPx': args.blur, 'fraction': 1 if args.blur > 0 else 0}
    if args.disconnected is not None:
        spec['disconnected'].update({'images': args.disconnected, 'markers': 3 if args.disconnected else 0})
    spec = resolve_spec(args.preset, spec)  # check the flags' values too
    result = generate(spec, args.seed, args.preset, ['synth', *recorded_args(argv[1:])])
    write(result, args.out, force=args.force)
    solution = result.session['solution']
    print(f"{args.out}: {len(result.images)} images, {len(result.session['markers'])} markers, "
          f"{len(result.session['observations'])} observations, {len(solution['components'])} component(s)")
    return 0
