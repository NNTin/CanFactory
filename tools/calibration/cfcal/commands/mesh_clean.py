"""cfcal mesh-clean: the object alone, closed, as a binary STL in mm in the world frame (README.md, "cfcal mesh-clean")."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np

from cfcal import __version__, meshes, support as supports
from cfcal.meshclean import (MARKER_MARGIN, MARKER_THICKNESS_MM, MAX_HOLE_MM, SKIRT_MAX_MM, SUPPORT_TOLERANCE_MM, CleanError,
                             Options, clean)
from cfcal.session import append_provenance, provenance_entry, read_session, write_session

NAME = 'mesh-clean'
HELP = ('Keep the object of a reconstructed mesh (largest component or a world-frame crop box), remove the support plane and '
        'marker cards, fill small holes, fix the winding and write an STL in mm (README.md, "cfcal mesh-clean").')
EXTENSION = 'cfcal.mesh-clean'


def _box(text: str) -> tuple[np.ndarray, np.ndarray]:
    try:
        values = [float(v) for v in text.split(',')]
    except ValueError:
        values = []
    if len(values) != 6 or not all(np.isfinite(values)):
        raise argparse.ArgumentTypeError('--crop is xmin,ymin,zmin,xmax,ymax,zmax in world mm')
    lo, hi = np.array(values[:3]), np.array(values[3:])
    if np.any(lo >= hi):
        raise argparse.ArgumentTypeError('--crop: each min must be below its max')
    return lo, hi


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('session', type=Path, help='the session with a solution (cfcal solve) and, usually, reconstruction.mesh')
    parser.add_argument('-o', '--out', type=Path, required=True, help='the session to write (may be the input)')
    parser.add_argument('--stl', type=Path, required=True, help='the cleaned STL to write, in the output session’s directory')
    parser.add_argument('--mesh', type=Path, help='the mesh to clean (default: reconstruction.mesh.file)')
    parser.add_argument('--component', type=int, help='the component whose world frame the mesh is in, when the session has '
                                                       'no reconstruction yet (default: the only one)')
    parser.add_argument('--crop', type=_box, help='keep only faces inside this world-frame box: xmin,ymin,zmin,xmax,ymax,zmax (mm)')
    parser.add_argument('--above-support', action='store_true', help='keep only faces above the support plane')
    parser.add_argument('--remove-support', action='store_true', help='remove the faces in or below the support plane')
    parser.add_argument('--support-z', type=float, help='the support plane z = this in world mm: an override (default: fitted '
                                                        'to the mesh, or z = 0 when the anchor was declared flat on the support)')
    parser.add_argument('--fit-support', action='store_true',
                        help='fit the support plane to the mesh even when the anchor was declared flat on the support')
    parser.add_argument('--support-radius', type=float, default=supports.RADIUS_MM, metavar='MM',
                        help=f'fit the support plane to the surface within this of where the cameras look (default '
                             f'{supports.RADIUS_MM:g} mm)')
    parser.add_argument('--support-tolerance', type=float, default=SUPPORT_TOLERANCE_MM, metavar='MM',
                        help=f'how close to the support plane a face counts as on it (default {SUPPORT_TOLERANCE_MM:g} mm)')
    parser.add_argument('--remove-skirt', action='store_true',
                        help='after --remove-support: cut off the skirt where the surface blends into the table, at the height '
                             'where the cross-section stops shrinking, and carry the cut straight down to the support plane')
    parser.add_argument('--skirt-max-mm', type=float, default=SKIRT_MAX_MM, metavar='MM',
                        help=f'how far above the support plane to look for the skirt’s top (default {SKIRT_MAX_MM:g} mm)')
    parser.add_argument('--remove-markers', action='store_true', help='remove the faces on the marker cards (solution poses)')
    parser.add_argument('--marker-margin', type=float, default=MARKER_MARGIN,
                        help=f'the card around each black square, a fraction of its edge per side (default {MARKER_MARGIN:g})')
    parser.add_argument('--marker-thickness', type=float, default=MARKER_THICKNESS_MM, metavar='MM',
                        help=f'how close to a card’s plane a face counts as on it (default {MARKER_THICKNESS_MM:g} mm)')
    parser.add_argument('--keep', choices=('largest', 'all'), default='largest',
                        help='keep the largest component (default) or all that are left after the crop')
    parser.add_argument('--max-hole-mm', type=float, default=MAX_HOLE_MM,
                        help=f'close boundary loops up to this perimeter (default {MAX_HOLE_MM:g} mm)')
    parser.add_argument('--cap-support', action='store_true',
                        help='close the object’s footprint loops left on the support plane (after --remove-support)')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    doc = read_session(args.session)
    source_dir, out_dir = args.session.resolve().parent, args.out.resolve().parent
    recon = doc.get('reconstruction')
    mesh_path = args.mesh
    if mesh_path is None:
        if not recon or 'mesh' not in recon:
            print('cfcal mesh-clean: the session records no mesh (reconstruction.mesh); give one with --mesh.', file=sys.stderr)
            return 2
        mesh_path = source_dir / recon['mesh']['file']
    stl = args.stl.resolve()
    try:
        relative = Path(os.path.relpath(stl, out_dir))
    except ValueError:
        relative = Path('..')
    if relative.is_absolute() or '..' in relative.parts:
        print(f'cfcal mesh-clean: --stl must be inside the output session’s directory ({out_dir}): sessions hold relative paths '
              'without "..".', file=sys.stderr)
        return 2
    if recon is not None:
        component = recon['componentId']
    else:
        ids = [c['id'] for c in (doc.get('solution') or {}).get('components', [])]
        component = args.component if args.component is not None else (ids[0] if len(ids) == 1 else None)
        if component is None or (ids and component not in ids):
            print('cfcal mesh-clean: the session has no reconstruction; name the mesh’s component with --component '
                  f'(the solution has {ids or "none"}).', file=sys.stderr)
            return 2
    if args.fit_support and args.support_z is not None:
        print('cfcal mesh-clean: --fit-support and --support-z contradict each other: give one.', file=sys.stderr)
        return 2
    if args.support_radius <= 0:
        print('cfcal mesh-clean: --support-radius must be positive.', file=sys.stderr)
        return 2
    for name in ('support_tolerance', 'marker_thickness', 'max_hole_mm', 'skirt_max_mm'):
        if getattr(args, name) < 0:
            print(f'cfcal mesh-clean: --{name.replace("_", "-")} cannot be negative.', file=sys.stderr)
            return 2
    options = Options(crop=args.crop, above_support=args.above_support, remove_support=args.remove_support,
                      support_z=args.support_z, support_tolerance_mm=args.support_tolerance, remove_markers=args.remove_markers,
                      marker_margin=args.marker_margin, marker_thickness_mm=args.marker_thickness, keep=args.keep,
                      max_hole_mm=args.max_hole_mm, cap_support=args.cap_support, remove_skirt=args.remove_skirt,
                      skirt_max_mm=args.skirt_max_mm, fit_support=args.fit_support, support_radius_mm=args.support_radius)
    try:
        source_bytes = Path(mesh_path).read_bytes()
        mesh = meshes.load(mesh_path)
        result = clean(mesh, doc, component, options)
    except (OSError, meshes.MeshError, CleanError) as error:
        print(f'cfcal mesh-clean: {error}', file=sys.stderr)
        return 2
    data = meshes.to_stl(result.mesh, 'cfcal mesh-clean, mm, world frame')
    stl.parent.mkdir(parents=True, exist_ok=True)
    stl.write_bytes(data)

    if recon is None:
        recon = doc['reconstruction'] = {'componentId': component, 'pipeline': []}
    pipeline = recon.setdefault('pipeline', [])
    if len(pipeline) < 32:
        pipeline.append({'tool': 'cfcal mesh-clean', 'version': __version__, 'args': [str(a)[:256] for a in argv][:64]})
    recon['mesh'] = {'file': relative.as_posix(), 'sha256': meshes.sha256(data), 'frame': 'world', 'units': 'mm',
                     'triangles': int(len(result.mesh.faces)), 'bboxMm': meshes.bbox(result.mesh)}
    found = result.support
    if found is not None and found.method == 'fitted-support-plane':
        # The world's up and the support frame, from the geometry (#226): recorded in the gauge, where validate reads it.
        gauge = doc['solution']['gauge']
        solve_ground = supports.solve_ground(doc)
        gauge['ground'] = 'fitted-support-plane'
        gauge['support'] = {**found.gauge(component), 'solveGround': solve_ground}
    elif found is not None and doc['solution']['gauge'].get('ground') == 'fitted-support-plane':
        # An earlier fit is replaced by an explicit plane: the gauge goes back to what the solve declared.
        gauge = doc['solution']['gauge']
        gauge['ground'] = supports.solve_ground(doc)
        gauge.pop('support', None)
    # This run's mesh warnings replace an earlier mesh-clean's (#231's crop-cuts-footprint; the support's when a plane was found).
    if doc.get('solution') is not None:
        issues = doc['solution'].setdefault('issues', [])
        replaced = {'crop-cuts-footprint'} | ({'support-not-planar', 'support-small'} if found is not None else set())
        issues[:] = ([i for i in issues if i.get('code') not in replaced] + (found.warnings if found is not None else [])
                     + [{k: w[k] for k in ('code', 'severity', 'message')} for w in result.warnings])
    extensions = doc.setdefault('extensions', {})
    extensions[EXTENSION] = {'source': {'file': str(Path(mesh_path).name), 'sha256': meshes.sha256(source_bytes)},
                             'operations': result.operations, 'warnings': result.warnings}
    append_provenance(doc, provenance_entry('mesh-clean', argv, notes=result.summary()))
    write_session(args.out, doc)
    print(f'{args.stl}: {len(result.mesh.faces)} triangles, bbox {recon["mesh"]["bboxMm"]["min"]} … '
          f'{recon["mesh"]["bboxMm"]["max"]} mm')
    for op in result.operations:
        print(f'  {op["op"]}: {op["summary"]}')
    if found is not None:
        for warning in found.warnings:
            print(f'cfcal mesh-clean: WARNING ({warning["code"]}): {warning["message"]}', file=sys.stderr)
    for warning in result.warnings:
        print(f'cfcal mesh-clean: WARNING ({warning["code"]}): {warning["message"]}', file=sys.stderr)
    print('Not validated: run cfcal validate on the output session before using the STL.')
    return 0
