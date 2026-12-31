"""cfcal dense: COLMAP SfM aligned to the marker world frame (or fixed poses), then an OpenMVS mesh in mm (README.md,
"cfcal dense")."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cfcal.dense import SESSION_FILE, DenseError, Options, reconstruct
from cfcal.dense.engines import DockerRunner, EngineError, LocalRunner
from cfcal.session import append_provenance, provenance_entry, read_session, write_session

NAME = 'dense'
HELP = ('Dense reconstruction on the CPU: COLMAP SfM aligned to the marker world frame by a Sim3 (or --fixed-poses), then an '
        'OpenMVS mesh in the world frame, in mm (README.md, "cfcal dense").')


def _positive(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('must be ≥ 0')
    return number


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('session', type=Path, help='a solved session (cfcal solve): cameras, images and solution.cameraPoses')
    parser.add_argument('--images', type=Path, required=True, help='the directory that holds the session\'s photos')
    parser.add_argument('-o', '--out', type=Path, required=True,
                        help=f'the work directory; it receives {SESSION_FILE}, mesh.stl, the COLMAP and OpenMVS files and logs/')
    parser.add_argument('--force', action='store_true', help='replace the work directory\'s contents')
    parser.add_argument('--fixed-poses', action='store_true',
                        help='fallback B: triangulate with the solve\'s poses held (no SfM), for scenes SfM cannot register')
    parser.add_argument('--component', type=int, help='the solution component to reconstruct (default: the one with most images)')
    parser.add_argument('--matcher', choices=['exhaustive', 'sequential'], default='exhaustive',
                        help='COLMAP matcher: exhaustive (default, ≲ 150 photos) or sequential (photos in shooting order)')
    parser.add_argument('--align-threshold-mm', type=float,
                        help='Sim3 RANSAC inlier threshold on camera centres (default max(2 mm, 1 %% of the cameras\' spread))')
    scale = parser.add_argument_group('downscaling (README.md, "Downscaling")')
    scale.add_argument('--max-image-size', type=_positive, default=0, help='COLMAP feature extraction: longest side in px (0: full)')
    scale.add_argument('--dense-max-image-size', type=_positive, default=0,
                       help='the undistorted images OpenMVS reads: longest side in px (0: full)')
    scale.add_argument('--resolution-level', type=_positive, default=1,
                       help='DensifyPointCloud: halve the images this many times (default 1)')
    scale.add_argument('--max-resolution', type=_positive, default=2560, help='DensifyPointCloud: longest side cap (default 2560)')
    scale.add_argument('--refine', action='store_true',
                       help='run OpenMVS RefineMesh on the mesh (opt-in: it biased the size by 0.7–1.4 mm on the phone-resolution '
                            'rehearsal, #209; a refined mesh must pass bbox-* like any other)')
    scale.add_argument('--refine-resolution-level', type=_positive, default=1, help='RefineMesh (with --refine): halvings (default 1)')
    scale.add_argument('--no-refine', action='store_true', help='skip RefineMesh (the default; kept for older command lines)')
    parser.add_argument('--texture', action='store_true', help='also run TextureMesh (an OBJ in mvs/; off by default)')
    runner = parser.add_argument_group('engines (README.md, "Engines")')
    runner.add_argument('--runner', choices=['local', 'docker'], default='local',
                        help='local: the conda-forge builds in --engines-prefix (default); docker: pinned images by digest')
    runner.add_argument('--engines-prefix', type=Path,
                        help='the engines\' conda prefix (default $CFCAL_ENGINES_PREFIX or ~/.local/opt/calibration-engines/env)')
    runner.add_argument('--colmap-image', help='with --runner docker: the COLMAP image, repo@sha256:…')
    runner.add_argument('--openmvs-image', help='with --runner docker: the OpenMVS image, repo@sha256:…')
    runner.add_argument('--timeout', type=float,
                        help='seconds any one engine step may run (default: no limit); time spent waiting for the '
                             'ao-heavy slot does not count')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    doc = read_session(args.session)
    try:
        if args.runner == 'docker':
            runner = DockerRunner(images={'colmap': args.colmap_image, 'openmvs': args.openmvs_image}, timeout=args.timeout)
        else:
            runner = LocalRunner(**({'prefix': args.engines_prefix} if args.engines_prefix else {}), timeout=args.timeout)
        options = Options(fixed_poses=args.fixed_poses, component=args.component, matcher=args.matcher,
                          max_image_size=args.max_image_size, dense_max_image_size=args.dense_max_image_size,
                          resolution_level=args.resolution_level, max_resolution=args.max_resolution,
                          refine=args.refine and not args.no_refine, refine_resolution_level=args.refine_resolution_level,
                          texture=args.texture, align_threshold_mm=args.align_threshold_mm)
        summary = reconstruct(doc, args.images, args.out, options, runner, force=args.force)
    except (DenseError, EngineError) as error:
        print(f'cfcal dense: {error}', file=sys.stderr)
        return 2
    append_provenance(doc, provenance_entry('dense', argv))
    write_session(args.out / SESSION_FILE, doc)
    a, check, mesh = summary['alignment'], summary['check'], summary['mesh']
    print(f"{args.out / SESSION_FILE}: component {summary['component']}, {summary['mode']}, {summary['registered']}/{summary['images']} "
          f"images registered, {summary['points']} sparse points; {mesh['triangles']} triangles in {args.out / mesh['file']}; "
          f"{summary['seconds']:.0f} s")
    if a['method'] == 'sim3-camera-centres':
        print(f"  alignment: scale {a['scale']:.6g}, {a['inliers']}/{a['sharedImages']} camera centres within "
              f"{a['thresholdMm']} mm, RMS {a['rmsMm']} mm")
    else:
        print(f"  fixed poses: {a['images']} images, held to {a['poseDriftMm']} mm")
    if check['markers']:
        print(f"  marker check: {check['markers']} markers triangulated, edge error median {check['edgeRelErrorMedian'] * 100:+.3f} %, "
              f"max |{check['edgeRelErrorMaxAbs'] * 100:.3f}| %" +
              (f", {check['solutionRmsMm']} mm RMS from the solution's corners" if 'solutionRmsMm' in check else ''))
    else:
        print('  marker check: no marker is seen in 2 registered images; the scale is unchecked', file=sys.stderr)
    return 0
