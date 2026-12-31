"""`cfcal mesh-clean`: turn a reconstructed mesh into the object alone, closed, in mm (README.md, "cfcal mesh-clean").

The operations run in a fixed order (the first three only when asked, the others always, with their defaults), and each is logged
into the session's provenance and `extensions["cfcal.mesh-clean"]`:

1. `crop`: keep the faces whose centroid is inside a box given in the world frame (`--crop`), or above the support plane
   (`--above-support`);
2. `remove-support`: drop the faces lying in, or below, the support plane (z = 0 when the anchor is declared flat on the support,
   else `--support-z`);
3. `remove-markers`: drop the faces lying on a marker's printed card (its pose from the solution, its black square plus a
   margin);
4. `keep`: the largest component (by area), or every component (`--keep all`), e.g. after a crop;
5. `fill-holes`: close boundary loops up to `--max-hole-mm` of perimeter, and with `--cap-support` the loops the support removal
   left on the support plane (the object's footprint);
6. `degenerate`: drop zero-area and duplicated triangles (the mesh gate refuses them);
7. `winding`: make the winding consistent and every closed component face outwards.

Nothing here judges the result: `cfcal validate` does, through CanFactory's own mesh gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import trimesh

from cfcal import meshes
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


@dataclass
class Result:
    mesh: trimesh.Trimesh
    operations: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return '; '.join(op['summary'] for op in self.operations)


def support_z(doc: dict, options: Options) -> float:
    if options.support_z is not None:
        return float(options.support_z)
    if ((doc.get('solution') or {}).get('gauge') or {}).get('ground') == 'anchor-on-support':
        return 0.0
    raise CleanError('The support plane is unknown: the solve did not declare the anchor flat on the support (cfcal solve '
                     '--ground-anchor), so give its height with --support-z.')


def clean(mesh: trimesh.Trimesh, doc: dict, component: int, options: Options) -> Result:
    result = Result(mesh)
    needs_support = options.above_support or options.remove_support or options.cap_support
    z0 = support_z(doc, options) if needs_support else None

    def log(op: str, summary: str, **details):
        result.operations.append({'op': op, 'summary': summary, **details})

    def faces_before() -> int:
        return len(result.mesh.faces)

    # 1. crop
    if options.crop is not None or options.above_support:
        lo = np.full(3, -np.inf) if options.crop is None else np.asarray(options.crop[0], float)
        hi = np.full(3, np.inf) if options.crop is None else np.asarray(options.crop[1], float)
        if options.above_support:
            lo[2] = max(lo[2], z0 - options.support_tolerance_mm)
        centroids = result.mesh.triangles_center
        inside = np.all((centroids >= lo) & (centroids <= hi), axis=1)
        before = faces_before()
        result.mesh = meshes.keep_faces(result.mesh, inside)
        box = [[_num(v) for v in lo], [_num(v) for v in hi]]
        log('crop', f'crop to {box} (world mm): {before - len(result.mesh.faces)} of {before} faces outside',
            boxMm=box, removed=before - len(result.mesh.faces))
        _require_faces(result.mesh, 'the crop')

    # 2. support plane
    if options.remove_support:
        z = result.mesh.vertices[result.mesh.faces][:, :, 2]
        on = np.all(z <= z0 + options.support_tolerance_mm, axis=1)
        result.mesh = meshes.keep_faces(result.mesh, ~on)
        log('remove-support', f'removed {int(on.sum())} faces in or below the support plane z = {_num(z0)} mm '
                              f'(±{_num(options.support_tolerance_mm)} mm)', supportZMm=_num(z0), removed=int(on.sum()))
        _require_faces(result.mesh, 'removing the support plane')

    # 3. marker cards
    if options.remove_markers:
        poses = [p for p in (doc.get('solution') or {}).get('markerPoses', []) if p['componentId'] == component]
        if not poses:
            raise CleanError('--remove-markers needs the solution’s marker poses (cfcal solve) in the reconstruction’s component.')
        sizes = {marker_key(m): edge_mm(m) for m in doc['markers']}
        removed_total, per_marker = np.zeros(len(result.mesh.faces), dtype=bool), {}
        tri = result.mesh.vertices[result.mesh.faces]
        for p in poses:
            key = marker_key(p)
            half = sizes[key] / 2 * (1 + 2 * options.marker_margin)
            local = Pose.from_json(p['worldFromMarker']).inverse().apply(tri.reshape(-1, 3)).reshape(-1, 3, 3)
            on = np.all((np.abs(local[..., 0]) <= half) & (np.abs(local[..., 1]) <= half)
                        & (np.abs(local[..., 2]) <= options.marker_thickness_mm), axis=1)
            if on.any():
                per_marker[key] = int(on.sum())
            removed_total |= on
        result.mesh = meshes.keep_faces(result.mesh, ~removed_total)
        # Cards lying on the support plane went with it (step 2): none of their faces is left to remove here.
        on_support = sorted(marker_key(p) for p in poses if options.remove_support
                            and abs(Pose.from_json(p['worldFromMarker']).t[2] - z0) <= options.support_tolerance_mm)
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

    # 5. holes
    loops, stray = meshes.boundary_loops(result.mesh)
    filled, capped, left = [], [], []
    for loop in loops:
        perimeter = meshes.loop_perimeter(result.mesh, loop)
        on_support = z0 is not None and bool(np.all(np.abs(result.mesh.vertices[loop][:, 2] - z0) <= options.support_tolerance_mm))
        if options.cap_support and on_support:
            capped.append(perimeter)
        elif perimeter <= options.max_hole_mm:
            filled.append(perimeter)
        else:
            left.append(perimeter)
            continue
        result.mesh = meshes.fill_loop(result.mesh, loop)
    summary = (f'filled {len(filled)} hole(s) up to {_num(options.max_hole_mm)} mm of perimeter'
               + (f', capped {len(capped)} footprint loop(s) on the support plane' if options.cap_support else '')
               + (f'; left {len(left)} larger hole(s) open (perimeters {", ".join(f"{p:.1f}" for p in sorted(left))} mm)' if left else '')
               + (f'; {stray} boundary edges are not simple loops' if stray else ''))
    log('fill-holes', summary, filled=len(filled), capped=len(capped), leftOpen=[_num(p, 3) for p in sorted(left)],
        maxHoleMm=_num(options.max_hole_mm), strayBoundaryEdges=stray)

    # 6. degenerate triangles
    result.mesh, dropped = meshes.drop_degenerate(meshes.merged(result.mesh))
    log('degenerate', f'dropped {dropped} zero-area or duplicated triangle(s)', removed=dropped)
    _require_faces(result.mesh, 'dropping degenerate triangles')

    # 7. winding
    result.mesh, flipped, inverted = meshes.fix_winding(result.mesh)
    log('winding', f're-wound {flipped} face(s) for a consistent, outward winding ({inverted} closed component(s) were inside out)',
        flipped=flipped, inverted=inverted)
    return result


def _require_faces(mesh: trimesh.Trimesh, after: str) -> None:
    if len(mesh.faces) == 0:
        raise CleanError(f'Nothing of the mesh is left after {after}: check the crop box and the support height.')


def _num(value: float, digits: int = 4):
    if not np.isfinite(value):
        return None
    rounded = round(float(value), digits)
    return int(rounded) if rounded.is_integer() else rounded
