"""`cfcal mesh-clean`: turn a reconstructed mesh into the object alone, closed, in mm (README.md, "cfcal mesh-clean").

The operations run in a fixed order (the first three only when asked, the others always, with their defaults), and each is logged
into the session's provenance and `extensions["cfcal.mesh-clean"]`:

1. `crop`: keep the faces whose centroid is inside a box given in the world frame (`--crop`), or above the support plane
   (`--above-support`);
0. `support-plane` (whenever a step below needs it): where the support plane is. By default it is fitted to the mesh itself
   (cfcal.support, #226): no marker is assumed to lie on the support, and the plane may be tilted in the world frame (the
   anchor's). The explicit overrides: `--support-z` (the plane z = that in the world frame), or the anchor declared flat on
   the support (`cfcal solve --ground-anchor`, z = 0) unless `--fit-support` asks for the fit anyway. With a fitted plane every
   step below works in the support frame (z up from the plane) and the cleaned mesh is put back into the world frame;
2. `remove-support`: cut the mesh with the plane `--support-tolerance` above the support plane: the faces in or below it go,
   those crossing it are cut, and the cut
   outline is carried straight down to the support plane, so the footprint is a flat loop on it even where the support is
   uneven or soft and the object sunk into it (#218; dropping whole faces left a jagged boundary off the plane that no cap
   closed);
3. `remove-markers`: drop the faces lying on a marker's printed card (its pose from the solution, its black square plus a
   margin);
4. `keep`: the largest component (by area), or every component (`--keep all`), e.g. after a crop;
5. `remove-skirt` (`--remove-skirt`, after `--remove-support`): the dense surface does not stop at the support plane, it blends
   into the table over a few mm, a skirt round the base that the fixed band of step 2 leaves (#209). The horizontal
   cross-section is followed up from the band's top: where it stops shrinking (its outline moves in by less than `SKIRT_RATE`
   mm over the next `SKIRT_SPAN_MM` of height) is the object's base edge. The mesh is cut there and the cut outline carried
   straight down to the support plane, so the object stands on it with walls that continue its own; what was removed is logged;
6. `fill-holes`: close boundary loops up to `--max-hole-mm` of perimeter, and with `--cap-support` the loops the support removal
   left on the support plane (the object's footprint), as flat polygons by ear clipping (any simple outline, holes included).
   A boundary left open that runs into a `--crop` wall is the object joined to the support beyond the box: its cut outline is
   not a closed loop, so steps 2 and 5 carry none of it down and the cap closes none of it. That is warned as
   `crop-cuts-footprint`, naming the loops and the walls (#231); the mesh is left open there, for a better crop or a hand edit;
7. `degenerate`: drop zero-area and duplicated triangles (the mesh gate refuses them);
8. `winding`: make the winding consistent and every closed component face outwards.

Nothing here judges the result: `cfcal validate` does, through CanFactory's own mesh gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import trimesh

from cfcal import meshes, support as supports
from cfcal.markers import edge_mm, marker_key
from cfcal.transforms import Pose

#: The default largest hole closed without being asked for by name: a perimeter of 20 mm, a hole about 6 mm across.
MAX_HOLE_MM = 20.0
#: A face is on the support plane when all its vertices are within this of it (mm).
SUPPORT_TOLERANCE_MM = 1.0
#: The printed card around a marker's black square, as a fraction of its edge on each side: 0.25 is 2 of the 8 cells of black
#: square (the quiet zone CanFactory's sheets print), so the card is 1.5 × the square.
MARKER_MARGIN = 0.25
#: A face is on a marker's card when within this of its plane (mm): a card on a stand, or a thick print.
MARKER_THICKNESS_MM = 1.5

#: The skirt search: heights from the support band's top up to SKIRT_MAX_MM above the plane, every SKIRT_STEP_MM.
SKIRT_MAX_MM = 10.0
SKIRT_STEP_MM = 0.25
#: The cross-section has stopped shrinking where its outline moves inwards by less than SKIRT_RATE mm over the next
#: SKIRT_SPAN_MM of height (a wall within about 6° of vertical): the skirt ends there.
SKIRT_RATE = 0.1
SKIRT_SPAN_MM = 1.0
#: Vertices this close to a cut plane (mm) are put on it before the cut (see cut_and_wall).
CUT_SNAP_MM = 0.01
#: An open boundary touches a crop wall when a vertex of it is within this many median edge lengths of the wall (the crop keeps
#: faces by centroid, so the cut runs about half a face from the wall), and at least CROP_WALL_MIN_MM.
CROP_WALL_EDGES = 1.5
CROP_WALL_MIN_MM = 0.5
#: The crop-cuts-footprint message names at most this many loops (the largest); the extension keeps them all.
CROP_WARN_LOOPS = 8


class CleanError(ValueError):
    pass


@dataclass
class Options:
    crop: tuple[np.ndarray, np.ndarray] | None = None
    above_support: bool = False
    remove_support: bool = False
    support_z: float | None = None
    support_tolerance_mm: float = SUPPORT_TOLERANCE_MM
    remove_markers: bool = False
    marker_margin: float = MARKER_MARGIN
    marker_thickness_mm: float = MARKER_THICKNESS_MM
    keep: str = 'largest'
    max_hole_mm: float = MAX_HOLE_MM
    cap_support: bool = False
    remove_skirt: bool = False
    skirt_max_mm: float = SKIRT_MAX_MM
    fit_support: bool = False
    support_radius_mm: float = supports.RADIUS_MM


@dataclass
class Result:
    mesh: trimesh.Trimesh
    operations: list[dict] = field(default_factory=list)
    support: supports.Support | None = None
    warnings: list[dict] = field(default_factory=list)  # {'code', 'severity', 'message', ...}, as the solution's issues

    def summary(self) -> str:
        return '; '.join(op['summary'] for op in self.operations)


def find_support(mesh: trimesh.Trimesh, doc: dict, component: int, options: Options) -> supports.Support:
    """The support plane: --support-z, else the anchor declared on the support (unless --fit-support), else fitted."""
    if options.support_z is not None:
        return supports.from_world_z(options.support_z, 'support-z')
    declared = supports.solve_ground(doc) == 'anchor-on-support'
    if declared and not options.fit_support:
        return supports.from_world_z(0.0, 'anchor-on-support')
    try:
        return supports.fit(mesh, doc, component, options.support_radius_mm)
    except supports.SupportError as error:
        raise CleanError(f'The support plane could not be found in the mesh: {error}') from None


def support_summary(found: supports.Support) -> str:
    if found.method == 'support-z':
        return f'the support plane z = {_num(found.details["supportZMm"])} mm in the world frame, as given by --support-z'
    if found.method == 'anchor-on-support':
        return 'the support plane z = 0: the anchor was declared flat on the support (cfcal solve --ground-anchor)'
    d = found.details
    on = [m['marker'] for m in d['markers'] if m['onPlane']]
    return (f'fitted the support plane to the mesh (RANSAC, then a trimmed least-squares fit on {d["points"]} points within '
            f'{_num(d["radiusMm"])} mm of where the cameras look): RMS {d["rmsMm"]:.3f} mm, {d["inlierFraction"]:.0%} of the '
            f'surface near the object on it, {d["tiltFromWorldZDeg"]:.2f}° from world z, its quarters within '
            f'{d["spreadMm"]:.3f} mm and {d["spreadDeg"]:.2f}°; ' +
            (f'{len(on)} marker card(s) lie on it ({", ".join(on)})' if on else 'no marker card lies on it')
            + ''.join(f'. WARNING: {w["message"]}' for w in found.warnings))


def clean(mesh: trimesh.Trimesh, doc: dict, component: int, options: Options) -> Result:
    result = Result(mesh)
    if options.remove_skirt and not options.remove_support:
        raise CleanError('--remove-skirt follows the surface up from the support plane once the plane is removed: give '
                         '--remove-support as well.')
    needs_support = options.above_support or options.remove_support or options.cap_support
    found = find_support(mesh, doc, component, options) if needs_support else None
    result.support = found
    # A fitted plane: every step works in the support frame (z up from the plane, z0 = 0); the world crop box is applied in
    # the world frame first. A world-z plane (--support-z, the anchor) keeps the world frame, z0 its height.
    frame = found.world_from_support if found is not None and found.method == 'fitted-support-plane' else None
    z0 = None if found is None else (0.0 if frame is not None else found.details['supportZMm'])

    def log(op: str, summary: str, **details):
        result.operations.append({'op': op, 'summary': summary, **details})

    def faces_before() -> int:
        return len(result.mesh.faces)

    if found is not None:
        d = found.details
        log('support-plane', support_summary(found), method=found.method,
            **({'supportZMm': _num(z0)} if frame is None else
               {'worldFromSupport': frame.to_json(), 'rmsMm': _num(d['rmsMm']), 'robustSigmaMm': _num(d['robustSigmaMm']),
                'inlierFraction': _num(d['inlierFraction']), 'radiusMm': _num(d['radiusMm']), 'points': d['points'],
                'tiltFromWorldZDeg': _num(d['tiltFromWorldZDeg']), 'spreadMm': _num(d['spreadMm']),
                'spreadDeg': _num(d['spreadDeg']), 'planar': d['planar'], 'markers': d['markers'],
                'warnings': [w['code'] for w in found.warnings]}))

    # 1. crop
    if options.crop is not None or options.above_support:
        lo = np.full(3, -np.inf) if options.crop is None else np.asarray(options.crop[0], float)
        hi = np.full(3, np.inf) if options.crop is None else np.asarray(options.crop[1], float)
        if options.above_support and frame is None:
            lo[2] = max(lo[2], z0 - options.support_tolerance_mm)
        centroids = result.mesh.triangles_center
        inside = np.all((centroids >= lo) & (centroids <= hi), axis=1)
        if options.above_support and frame is not None:
            # The box is in the world frame; "above the support" is along the fitted plane's normal.
            inside &= found.height(centroids) >= -options.support_tolerance_mm
        before = faces_before()
        result.mesh = meshes.keep_faces(result.mesh, inside)
        box = [[_num(v) for v in lo], [_num(v) for v in hi]]
        log('crop', f'crop to {box} (world mm): {before - len(result.mesh.faces)} of {before} faces outside',
            boxMm=box, removed=before - len(result.mesh.faces))
        _require_faces(result.mesh, 'the crop')

    if frame is not None:
        result.mesh = trimesh.Trimesh(frame.inverse().apply(result.mesh.vertices), result.mesh.faces, process=False)

    # 2. support plane
    if options.remove_support:
        z_cut = z0 + options.support_tolerance_mm
        z = result.mesh.vertices[result.mesh.faces][:, :, 2]
        below = int(np.all(z <= z_cut, axis=1).sum())
        straddling = int((np.any(z < z_cut, axis=1) & np.any(z > z_cut, axis=1)).sum())
        before = faces_before()
        result.mesh, walls = cut_and_wall(result.mesh, z0, z_cut)
        log('remove-support', f'cut the mesh at z = {_num(z_cut)} mm, the support plane z = {_num(z0)} mm + '
                              f'{_num(options.support_tolerance_mm)} mm: removed {below} faces in or below it, cut {straddling} '
                              f'crossing it, and carried {walls} cut outline(s) straight down to the support plane '
                              f'({before} faces before, {len(result.mesh.faces)} after)',
            supportZMm=_num(z0), cutZMm=_num(z_cut), removed=below, cut=straddling, walls=walls)
        _require_faces(result.mesh, 'removing the support plane')

    # 3. marker cards
    if options.remove_markers:
        poses = [p for p in (doc.get('solution') or {}).get('markerPoses', []) if p['componentId'] == component]
        if not poses:
            raise CleanError('--remove-markers needs the solution’s marker poses (cfcal solve) in the reconstruction’s component.')
        sizes = {marker_key(m): edge_mm(m) for m in doc['markers']}

        def placed(p) -> Pose:  # the marker in the frame the mesh is in now
            pose = Pose.from_json(p['worldFromMarker'])
            return frame.inverse() @ pose if frame is not None else pose

        removed_total, per_marker = np.zeros(len(result.mesh.faces), dtype=bool), {}
        tri = result.mesh.vertices[result.mesh.faces]
        for p in poses:
            key = marker_key(p)
            half = sizes[key] / 2 * (1 + 2 * options.marker_margin)
            local = placed(p).inverse().apply(tri.reshape(-1, 3)).reshape(-1, 3, 3)
            on = np.all((np.abs(local[..., 0]) <= half) & (np.abs(local[..., 1]) <= half)
                        & (np.abs(local[..., 2]) <= options.marker_thickness_mm), axis=1)
            if on.any():
                per_marker[key] = int(on.sum())
            removed_total |= on
        result.mesh = meshes.keep_faces(result.mesh, ~removed_total)
        # Cards lying on the support plane went with it (step 2): none of their faces is left to remove here.
        on_support = sorted(marker_key(p) for p in poses if options.remove_support
                            and abs(placed(p).t[2] - z0) <= options.support_tolerance_mm)
        note = (f'; {len(on_support)} of the {len(poses)} markers lie on the support plane and were removed with it'
                if on_support else '')
        log('remove-markers', f'removed {int(removed_total.sum())} faces on {len(per_marker)} marker card(s) (the square + '
                              f'{_num(options.marker_margin)} of its edge each side, ±{_num(options.marker_thickness_mm)} mm)'
                              + note,
            removed=int(removed_total.sum()), markers=per_marker, onSupport=on_support)
        _require_faces(result.mesh, 'removing the marker cards')

    # 4. components
    labels = meshes.face_components(result.mesh)
    count = int(labels.max()) + 1
    if options.keep == 'largest' and count > 1:
        area = np.bincount(labels, weights=result.mesh.area_faces, minlength=count)
        best = int(np.argmax(area))
        result.mesh = meshes.keep_faces(result.mesh, labels == best)
        log('keep', f'kept the largest of {count} components ({_num(area[best], 1)} of {_num(area.sum(), 1)} mm² of surface)',
            components=count, keptAreaMm2=_num(area[best], 3), totalAreaMm2=_num(area.sum(), 3))
    else:
        log('keep', f'kept all {count} component(s)', components=count)

    # 5. the skirt
    if options.remove_skirt:
        profile = section_profile(result.mesh, z0, options.support_tolerance_mm, options.skirt_max_mm)
        height, rates = skirt_height(profile)
        shrink = [{'heightMm': _num(r['heightMm'], 3), 'shrinkMm': None if r['shrinkMm'] is None else _num(r['shrinkMm'], 3)}
                  for r in rates]
        if height is None:
            log('remove-skirt', f'no base edge found between {_num(options.support_tolerance_mm)} and '
                                f'{_num(options.skirt_max_mm)} mm above the support plane (the cross-section shrinks by '
                                f'{_num(SKIRT_RATE)} mm or more per {_num(SKIRT_SPAN_MM)} mm all the way up): nothing cut',
                cutHeightMm=None, removed=0, shrinkProfile=shrink, rateMm=SKIRT_RATE, spanMm=SKIRT_SPAN_MM)
        else:
            before_area, before_faces = float(result.mesh.area), len(result.mesh.faces)
            below = next((p for p in profile if p['areaMm2'] is not None), profile[0])
            result.mesh, walls = cut_and_wall(result.mesh, z0, z0 + height)
            at = next(p for p in profile if p['heightMm'] == height)
            widened = None
            if below['areaMm2'] and at['areaMm2'] and at['perimeterMm']:
                widened = (below['areaMm2'] - at['areaMm2']) / at['perimeterMm']
            log('remove-skirt', f'cut the mesh {_num(height)} mm above the support plane, where its cross-section stops '
                                f'shrinking (by under {_num(SKIRT_RATE)} mm per {_num(SKIRT_SPAN_MM)} mm of height), and carried '
                                f'{walls} cut outline(s) straight down to it ({before_faces} faces before, '
                                f'{len(result.mesh.faces)} after)' + (f', the skirt reaching {_num(widened, 2)} mm out at '
                                                                    f'{_num(below["heightMm"])} mm' if widened is not None else ''),
                cutHeightMm=_num(height), cutZMm=_num(z0 + height), walls=walls,
                skirtWidthMm=None if widened is None else _num(widened, 3), areaBeforeMm2=_num(before_area, 1),
                areaAfterMm2=_num(float(result.mesh.area), 1), shrinkProfile=shrink, rateMm=SKIRT_RATE, spanMm=SKIRT_SPAN_MM)
            _require_faces(result.mesh, 'removing the skirt')

    # 6. holes: the footprint on the support plane as flat polygons (nested loops are its holes), the rest with a fan
    loops, stray = meshes.boundary_loops(result.mesh)
    walls_of = _crop_walls(result.mesh, options, frame)
    filled, footprint, left, at_walls = [], [], [], []
    for loop in loops:
        perimeter = meshes.loop_perimeter(result.mesh, loop)
        on_support = z0 is not None and bool(np.all(np.abs(result.mesh.vertices[loop][:, 2] - z0) <= options.support_tolerance_mm))
        if options.cap_support and on_support:
            footprint.append(loop)
        elif perimeter <= options.max_hole_mm:
            filled.append(perimeter)
            result.mesh = meshes.fill_loop(result.mesh, loop)
        else:
            left.append(perimeter)
            walls = walls_of(result.mesh.vertices[loop])
            if walls:
                at_walls.append({'perimeterMm': _num(perimeter, 3), 'points': len(loop), 'walls': walls})
    stray_at_walls = walls_of(result.mesh.vertices[meshes.stray_boundary_vertices(result.mesh)]) if stray else []
    result.mesh, capped, fanned = meshes.cap_planar(result.mesh, footprint)
    summary = (f'filled {len(filled)} hole(s) up to {_num(options.max_hole_mm)} mm of perimeter'
               + (f', capped {len(footprint)} footprint loop(s) on the support plane'
                  + (f' ({sum(map(len, footprint))} points)' if footprint else '') if options.cap_support else '')
               + (f' ({fanned} not a simple outline in the plane, closed with a fan)' if fanned else '')
               + (f'; left {len(left)} larger hole(s) open (perimeters {", ".join(f"{p:.1f}" for p in sorted(left))} mm)' if left else '')
               + (f'; {stray} boundary edges are not simple loops' if stray else ''))
    log('fill-holes', summary, filled=len(filled), capped=len(footprint), cappedFlat=capped, cappedFan=fanned,
        footprintPerimetersMm=[_num(meshes.loop_perimeter(result.mesh, loop), 3) for loop in footprint],
        footprintPoints=[len(loop) for loop in footprint],  # the ear clipping is about O(n²) in these
        leftOpen=[_num(p, 3) for p in sorted(left)], maxHoleMm=_num(options.max_hole_mm), strayBoundaryEdges=stray,
        **({'cropWallLoops': at_walls, 'strayAtCropWalls': stray_at_walls} if options.crop is not None else {}))
    if at_walls or stray_at_walls:
        result.warnings.append(_crop_warning(at_walls, stray_at_walls, result.operations))

    if frame is not None:
        # Back into the world frame, as the STL holds it (float32): the turn moves vertices a hair, and two that were apart
        # in the support frame can merge there, so the last two steps see the mesh as it will be written.
        world = frame.apply(result.mesh.vertices).astype(np.float32).astype(np.float64)
        result.mesh = trimesh.Trimesh(world, result.mesh.faces, process=False)

    # 7. degenerate triangles
    result.mesh, dropped = meshes.drop_degenerate(meshes.merged(result.mesh))
    log('degenerate', f'dropped {dropped} zero-area or duplicated triangle(s)', removed=dropped)
    _require_faces(result.mesh, 'dropping degenerate triangles')

    # 8. winding
    result.mesh, flipped, inverted = meshes.fix_winding(result.mesh)
    log('winding', f're-wound {flipped} face(s) for a consistent, outward winding ({inverted} closed component(s) were inside out)',
        flipped=flipped, inverted=inverted)
    return result


def _crop_walls(mesh: trimesh.Trimesh, options: Options, frame):
    """A function: points (in the frame the mesh is in) → the finite --crop walls they touch, as
    [{'wall': 'x-min', 'atMm': -25.0}, …]; always [] without --crop."""
    if options.crop is None or len(mesh.faces) == 0:
        return lambda points: []
    lo, hi = (np.asarray(v, float) for v in options.crop)
    lengths = mesh.edges_unique_length
    near = max(CROP_WALL_MIN_MM, CROP_WALL_EDGES * float(np.median(lengths))) if len(lengths) else CROP_WALL_MIN_MM

    def touching(points: np.ndarray) -> list[dict]:
        if len(points) == 0:
            return []
        world = frame.apply(points) if frame is not None else np.asarray(points, float)
        out = []
        for axis, name in enumerate('xyz'):
            for side, bound in (('min', lo[axis]), ('max', hi[axis])):
                if np.isfinite(bound) and bool(np.any(np.abs(world[:, axis] - bound) <= near)):
                    out.append({'wall': f'{name}-{side}', 'atMm': _num(bound)})
        return out
    return touching


def _crop_warning(loops: list[dict], stray_walls: list[dict], operations: list[dict]) -> dict:
    """`crop-cuts-footprint` (#231): the open boundaries at the crop box, and what the cut and cap steps therefore did not do."""
    def wall_text(walls):
        return ', '.join(f"{w['wall']} ({w['wall'][0]} = {w['atMm']:g} mm)" for w in walls)
    names = sorted({w['wall'] for loop in loops for w in loop['walls']} | {w['wall'] for w in stray_walls})
    ranked = sorted(loops, key=lambda loop: -loop['perimeterMm'])
    parts = [f"a loop of {loop['perimeterMm']:g} mm at {wall_text(loop['walls'])}" for loop in ranked[:CROP_WARN_LOOPS]]
    if len(ranked) > CROP_WARN_LOOPS:
        parts.append(f'{len(ranked) - CROP_WARN_LOOPS} smaller loop(s) (all in extensions["cfcal.mesh-clean"].warnings)')
    if stray_walls:
        parts.append(f'boundary edges that are not simple loops at {wall_text(stray_walls)}')
    done = {op['op']: op for op in operations}
    steps = []
    for op in ('remove-support', 'remove-skirt'):
        if op in done and done[op].get('walls') is not None:
            steps.append(f"{op} carried {done[op]['walls']} cut outline(s) down")
    if 'fill-holes' in done and 'capped' in done['fill-holes']:
        steps.append(f"fill-holes capped {done['fill-holes']['capped']} footprint loop(s)")
    return {'code': 'crop-cuts-footprint', 'severity': 'warning', 'walls': names, 'loops': loops,
            'strayAtWalls': stray_walls,
            'message': (f'The mesh is open at the crop box: {"; ".join(parts)}. The object is joined to the support beyond '
                        'the box, so its cut outline there is not a closed loop: it is not carried down to the support plane '
                        'and not capped' + (f' ({", ".join(steps)})' if steps else '') + '. The mesh stays open there '
                        '(mesh-integrity will fail): tighten or move the crop, or clean the mesh by hand.')}


def _require_faces(mesh: trimesh.Trimesh, after: str) -> None:
    if len(mesh.faces) == 0:
        raise CleanError(f'Nothing of the mesh is left after {after}: check the crop box and the support height.')


def _num(value: float, digits: int = 4):
    if not np.isfinite(value):
        return None
    rounded = round(float(value), digits)
    return int(rounded) if rounded.is_integer() else rounded


# --- the skirt where the surface meets the support (#209) -------------------------------------------------------------



def cross_section(mesh: trimesh.Trimesh, z: float) -> np.ndarray:
    """The points where the horizontal plane at height z cuts the mesh's edges (x, y). Half-open: a vertex on the plane
    counts with the side below it, so the section exactly at a planar cut (the support cut, #218) is its outline."""
    tri = mesh.vertices[mesh.faces]
    points = []
    for a, b in ((0, 1), (1, 2), (2, 0)):
        za, zb = tri[:, a, 2] - z, tri[:, b, 2] - z
        cut = (za <= 0) != (zb <= 0)
        t = za[cut] / (za[cut] - zb[cut])
        points.append(tri[cut, a, :2] + t[:, None] * (tri[cut, b, :2] - tri[cut, a, :2]))
    return np.vstack(points) if points else np.zeros((0, 2))


def section_profile(mesh: trimesh.Trimesh, z0: float, start_mm: float, max_mm: float = SKIRT_MAX_MM,
                    step_mm: float = SKIRT_STEP_MM) -> list[dict]:
    """The horizontal cross-section's convex hull (area and perimeter) every step from z0 + start_mm to z0 + max_mm."""
    from scipy.spatial import ConvexHull, QhullError
    profile = []
    for h in np.arange(start_mm, max_mm + SKIRT_SPAN_MM + 1e-9, step_mm):
        points = cross_section(mesh, z0 + h)
        try:
            hull = ConvexHull(points) if len(points) >= 3 else None
        except QhullError:
            hull = None
        profile.append({'heightMm': float(h), 'areaMm2': float(hull.volume) if hull else None,
                        'perimeterMm': float(hull.area) if hull else None})
    return profile


def skirt_height(profile: list[dict], step_mm: float = SKIRT_STEP_MM) -> tuple[float | None, list[dict]]:
    """The lowest height of the profile where the outline stops shrinking: its inward movement over the next SKIRT_SPAN_MM
    of height, (area(h) − area(h + span)) / perimeter(h), is below SKIRT_RATE. None when it never does within the profile."""
    ahead = int(round(SKIRT_SPAN_MM / step_mm))
    rates = []
    for k in range(len(profile) - ahead):
        here, there = profile[k], profile[k + ahead]
        if here['areaMm2'] is None or there['areaMm2'] is None or not here['perimeterMm']:
            rates.append({'heightMm': here['heightMm'], 'shrinkMm': None})
            continue
        shrink = (here['areaMm2'] - there['areaMm2']) / here['perimeterMm']
        rates.append({'heightMm': here['heightMm'], 'shrinkMm': shrink})
        if shrink < SKIRT_RATE:
            return here['heightMm'], rates
    return None, rates


def cut_and_wall(mesh: trimesh.Trimesh, z0: float, z_cut: float) -> tuple[trimesh.Trimesh, int]:
    """The mesh above the plane z = z_cut, the outline of the cut carried straight down to the support plane z0 as vertical
    walls (their open bottom is the footprint, which --cap-support closes). Returns the mesh and the number of cut loops."""
    # A vertex a hair off the plane makes two cut points on its edges closer than meshes.MERGE_MM, which merge into a pinch
    # that no wall or cap closes (a carpet's pile rising to just above the cut at the object's wall, #226): such vertices are
    # put on the plane first, a move of at most CUT_SNAP_MM.
    vertices = mesh.vertices.copy()
    near = np.abs(vertices[:, 2] - z_cut) < CUT_SNAP_MM
    vertices[near, 2] = z_cut
    # trimesh's slice_faces_plane needs nothing beyond numpy (slice_mesh_plane imports shapely, not an approved dependency).
    vertices, faces = trimesh.intersections.slice_faces_plane(vertices, mesh.faces, np.array([0.0, 0, 1]),
                                                             np.array([0.0, 0, z_cut]))[:2]
    if len(faces) == 0:
        return trimesh.Trimesh(np.zeros((0, 3)), np.zeros((0, 3), int), process=False), 0
    above = meshes.merged(trimesh.Trimesh(vertices, faces, process=False))
    loops, _ = meshes.boundary_loops(above)
    vertices, faces, walled = [above.vertices], [above.faces], 0
    count = len(above.vertices)
    for loop in loops:
        if not np.all(np.abs(above.vertices[loop][:, 2] - z_cut) <= 1e-3):
            continue
        walled += 1
        foot = above.vertices[loop].copy()
        foot[:, 2] = z0
        ids = np.arange(count, count + len(loop))
        count += len(loop)
        vertices.append(foot)
        for k in range(len(loop)):
            u, v = loop[k], loop[(k + 1) % len(loop)]
            fu, fv = ids[k], ids[(k + 1) % len(loop)]
            # The faces above use the cut edge as u → v: the wall uses it as v → u.
            faces.append([[v, u, fu], [v, fu, fv]])
    out = trimesh.Trimesh(np.vstack(vertices), np.vstack([np.asarray(f).reshape(-1, 3) for f in faces]), process=False)
    return out, walled
