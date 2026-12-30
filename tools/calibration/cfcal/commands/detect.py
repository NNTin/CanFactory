"""cfcal detect: find tag36h11 markers in photos and write a session with their observations (README.md, "cfcal detect")."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cfcal.detect import REFINEMENTS, Options, detect_session
from cfcal.detect.quality import THRESHOLDS
from cfcal.session import read_session, write_session

NAME = 'detect'
HELP = 'Detect tag36h11 markers in photos: a session with canonical-order observations (README.md, "cfcal detect").'


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('images', nargs='+', type=Path, help='the photos (JPEG or PNG)')
    parser.add_argument('--inventory', type=Path, required=True,
                        help='a marker inventory (or a session): the markers and their sizes; detected ids not in it are kept unused')
    parser.add_argument('-o', '--out', type=Path, required=True,
                        help='the session to write; images[].file are relative to its folder, so the photos must be inside it')
    parser.add_argument('--cross-check', action='store_true', help='also run OpenCV ArUco and compare the corners (tolerance 0.5 px)')
    parser.add_argument('--camera', type=Path,
                        help='a session (or camera JSON) whose camera the photos were taken with; else one is estimated from EXIF')
    parser.add_argument('--camera-id', help='which camera of --camera (default: its first)')
    parser.add_argument('--allow-missing-exif', action='store_true',
                        help='with a profile as --camera: accept photos without the EXIF it records (only the size is then checked)')
    parser.add_argument('--decimate', type=float, default=1.0,
                        help='AprilTag quad_decimate (default 1: full resolution; 2 is faster on large photos but misses small tags)')
    parser.add_argument('--refine', choices=REFINEMENTS, default='area-edges',
                        help="corner refinement: cfcal's area-based edge fit (default), or AprilTag's corners as they are")
    parser.add_argument('--no-refine-edges', action='store_true', help="turn off AprilTag's edge refinement (not recommended)")
    parser.add_argument('--small-px', type=float, default=THRESHOLDS['smallEdgePx'], help='`small` below this edge (px)')
    parser.add_argument('--border-px', type=float, default=THRESHOLDS['edgeOfImagePx'],
                        help='`edge-of-image` (truncated) when a corner is closer than this to the border (px)')
    parser.add_argument('--blur-px', type=float, default=THRESHOLDS['blurSigmaPx'], help='`blurry` above this fitted blur σ (px)')
    parser.add_argument('--timeout', type=float, default=300.0, help='seconds the detector may take on one image')
    parser.add_argument('--force', action='store_true', help='replace an existing --out')


def _camera(path: Path, camera_id: str | None) -> tuple[dict, dict | None]:
    """(camera, the profile's fingerprint when the file is a cfcal profile, else None)."""
    from cfcal.intrinsics.profiles import EXTENSION as PROFILE
    from cfcal.session import parse
    doc = parse(path.read_text(encoding='utf-8'))
    fingerprint = None
    if isinstance(doc, dict) and 'kind' in doc:
        doc = read_session(path)
        cameras = doc.get('cameras', [])
        fingerprint = doc.get('extensions', {}).get(PROFILE, {}).get('fingerprint')
    else:
        cameras = doc if isinstance(doc, list) else [doc]
    for camera in cameras:
        if camera_id is None or camera.get('id') == camera_id:
            return camera, fingerprint
    raise ValueError(f'{path}: no camera {camera_id or ""} in it.'.replace('  ', ' '))


def run(args: argparse.Namespace, argv: list[str]) -> int:
    if args.out.exists() and not args.force:
        raise FileExistsError(f'{args.out} exists; pass --force to replace it.')
    missing = [str(p) for p in args.images if not p.is_file()]
    if missing:
        raise FileNotFoundError(f'No such image: {", ".join(missing)}')
    inventory = read_session(args.inventory)
    thresholds = {**THRESHOLDS, 'smallEdgePx': args.small_px, 'edgeOfImagePx': args.border_px, 'blurSigmaPx': args.blur_px}
    camera, fingerprint = _camera(args.camera, args.camera_id) if args.camera else (None, None)
    options = Options(cross_check=args.cross_check, camera=camera, fingerprint=fingerprint, allow_missing_exif=args.allow_missing_exif,
                      refine=args.refine, thresholds=thresholds, timeout_s=args.timeout, args=[a for a in argv if a != '--force'],
                      detector={'quadDecimate': args.decimate, 'refineEdges': 0 if args.no_refine_edges else 1})
    result = detect_session(args.images, inventory, args.out, options)
    write_session(args.out, result.doc)
    for line in result.summary:
        print(line)
    for warning in result.warnings:
        print(f'warning: {warning}', file=sys.stderr)
    print(f'{args.out}: written')
    return 0
