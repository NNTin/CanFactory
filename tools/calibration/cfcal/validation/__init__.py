"""`cfcal validate SESSION -o OUT`: the metric validation of a reconstruction (README.md, "cfcal validate").

Each check is `pass`, `fail` or `not_checked`, with its value, tolerance and unit, in `validation.checks[]`. A check that could
not run is `not_checked`, never `pass`. Pass and fail rest on measured, independent evidence: marker edges triangulated in the
mesh's frame, held-out markers predicted by a solve that did not see them, the mesh's own size against the user's reference
dimensions, and CanFactory's own mesh gate. The solver's reported σ is never used as proof: #189 found it optimistic on detected
corners (the actual errors sit 7–10 σ out), so where a σ is quoted it is labelled a lower bound and never makes a check pass.
It only makes `alignment` stricter (#213): a camera whose solve pose σ already exceeds the tolerance is left out of the RMS
(it cannot be judged against it), and a median camera σ above the tolerance fails the check (cfcal.posesigma).

The verdict: `fail` when any check fails; `pass` only when every REQUIRED check passed (the optional ones, `reprojection-dense`
and `bbox`, may be `not_checked`); otherwise `incomplete`, which must not be used as validated either. Under fallback B
(`cfcal dense --fixed-poses`) `alignment` is `not_checked` (the model's cameras are the solve's) and `reprojection-dense` is
required in its place (`required_checks`).
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import trimesh

from cfcal import meshes
from cfcal.camera import Camera
from cfcal.markers import card_corners, card_twists, corner_model, edge_mm, marker_key
from cfcal.posesigma import camera_sigmas, screen, spread_mm
from cfcal.solve import Options as SolveOptions
from cfcal.solve import TWIST_PRIOR_REL, SolveError, solve
from cfcal.transforms import Pose
from cfcal.validation import gate, sizes, visibility
from cfcal.validation.frames import Frame, FrameError, View, component_images, model_frame, solution_frame
from cfcal.support import Support, from_gauge, from_world_z, solve_ground
from cfcal.validation.geometry import bbox_upright, fit_marker_pose, triangulate
from cfcal.validation.tolerances import (ALIGNMENT_MIN_COUNT, ALIGNMENT_SPREAD_PERCENT, OVERRIDABLE, Tolerances,
                                         length_tolerance_mm)

EXTENSION = 'cfcal.validate'
REQUIRED = ('marker-edge-length', 'marker-edge-length-max', 'holdout-marker-distance', 'reprojection', 'alignment',
            'mesh-integrity', 'completeness')
#: Markers held out, one re-solve each, by default.
HOLDOUT = 5
AXES = 'xyz'


class ValidateError(ValueError):
    pass


@dataclass
class Expect:
    axis: str
    value: float
    tolerance: float | None  # None: the length rule

    @staticmethod
    def parse(text: str) -> 'Expect':
        m = re.fullmatch(r'\s*([xyz])\s*=\s*([0-9]+(?:\.[0-9]*)?)\s*(?:(?:±|\+-|\+/-)\s*([0-9]+(?:\.[0-9]*)?))?\s*(?:mm)?\s*', text)
        if not m:
            raise ValueError(f'--expect {text!r}: write AXIS=VALUE or AXIS=VALUE±TOLERANCE in mm, e.g. x=34±0.3')
        return Expect(m.group(1), float(m.group(2)), None if m.group(3) is None else float(m.group(3)))


@dataclass
class Options:
    mesh: Path | None = None
    model: Path | None = None
    expect: list[Expect] = field(default_factory=list)
    bbox_frame: str | None = None  # world, support or upright; None: support when the session has a fitted plane, else world
    holdout: int = HOLDOUT
    crop: tuple[np.ndarray, np.ndarray] | None = None
    support_z: float | None = None
    tolerances: Tolerances = field(default_factory=Tolerances)
    mesh_gate: bool = True


@dataclass
class Result:
    checks: list[dict]
    verdict: str
    details: dict
    mesh_file: str | None = None

    def by_id(self) -> dict:
        return {c['id']: c for c in self.checks}


def _num(value: float, digits: int = 4):
    rounded = round(float(value), digits)
    return 0 if rounded == 0 else (int(rounded) if rounded.is_integer() else rounded)


def _check(id: str, status: str, message: str, value: float | None = None, tolerance: float | None = None,
           unit: str | None = None) -> dict:
    out: dict = {'id': id, 'status': status}
    if value is not None and np.isfinite(value):
        out['value'] = _num(value)
    if tolerance is not None and np.isfinite(tolerance):
        out['tolerance'] = _num(tolerance)
    if unit is not None:
        out['unit'] = unit
    out['message'] = message[:2000]
    return out


def _observations(doc: dict, frame: Frame) -> dict[str, list]:
    """marker key → [(camera, worldFromCamera, corners)] of the used observations in the frame's images."""
    out: dict[str, list] = {}
    for o in doc.get('observations', []):
        if not o.get('used') or 'outlier' in o.get('flags', []):
            continue
        view = frame.views.get(o['imageId'])
        if view is None:
            continue
        out.setdefault(marker_key(o), []).append((view.camera, view.world_from_camera, np.asarray(o['corners'], float)))
    return out


# --- marker-edge-length ---------------------------------------------------------------------------------------------


def marker_edges(doc: dict, frame: Frame, component: int, tol: Tolerances) -> tuple[list[dict], dict]:
    sizes = {marker_key(m): edge_mm(m) for m in doc['markers']}
    members = {marker_key(r) for c in doc['solution']['components'] if c['id'] == component for r in c['markers']}
    obs = _observations(doc, frame)
    rows, skipped = [], []
    for key in sorted(members, key=lambda k: int(k.split(':')[1])):
        views = obs.get(key, [])
        corners = [triangulate([(cam, pose, c[k]) for cam, pose, c in views]) for k in range(4)] if len(views) >= 2 else [None]
        if any(c is None for c in corners):
            skipped.append(key)
            continue
        corners = np.asarray(corners)
        edges = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
        known = sizes[key]
        rows.append({'marker': key, 'knownMm': _num(known), 'views': len(views), 'edgesMm': [_num(e) for e in edges],
                     'errorMm': [_num(e - known) for e in edges], 'relativePercent': [_num((e / known - 1) * 100) for e in edges]})
    details = {'frame': frame.source, 'markers': rows, 'notTriangulated': skipped}
    where = f'Marker corners triangulated with the cameras of {frame.description}'
    if not rows:
        reason = f'{where}: no marker is seen in two views with enough baseline.'
        return [_check('marker-edge-length', 'not_checked', reason), _check('marker-edge-length-max', 'not_checked', reason)], details
    relative = np.concatenate([r['relativePercent'] for r in rows])
    mean = float(np.mean(relative))
    t, unit, _, looser = tol.fixed('marker-edge-length')
    n_edges = len(relative)
    scale = _check('marker-edge-length', 'pass' if abs(mean) <= t else 'fail',
                   f'{tol.note("marker-edge-length", looser)}{where}: the mean relative error of {n_edges} edges of {len(rows)} '
                   f'marker(s) against their known sizes, i.e. the scale error of the mesh’s frame; |{mean:+.3f} %| against '
                   f'{t:g} %.' + (f' Not triangulated (fewer than two views): {", ".join(skipped)}.' if skipped else ''),
                   mean, t, unit)
    worst = None
    for r in rows:
        for e, err in zip(r['edgesMm'], r['errorMm']):
            limit, loose = tol.length('marker-edge-length-max', r['knownMm'])
            ratio = abs(err) / limit if limit > 0 else np.inf
            if worst is None or ratio > worst[0]:
                worst = (ratio, r['marker'], e, err, limit, loose, r['knownMm'])
    ratio, key, e, err, limit, loose, known = worst
    worst_check = _check('marker-edge-length-max', 'pass' if ratio <= 1 else 'fail',
                         f'{tol.note("marker-edge-length-max", loose)}The worst single edge, relative to its tolerance: {key} '
                         f'({known:g} mm) measures {e:g} mm, {err:+.3f} mm against ±{limit:.3g} mm '
                         f'({tol.rule_text("marker-edge-length-max")}). {where}.', abs(err), limit, 'mm')
    return [scale, worst_check], details


# --- holdout-marker-distance ---------------------------------------------------------------------------------------


def original_solve_options(doc: dict) -> dict:
    """How the session's solution was solved, so that a held-out re-solve repeats it: the gauge's ground, and whether the
    intrinsics were refined (asked for in the last `cfcal solve`'s provenance args, or kept per `solution.solver`), fx = fy, and
    whether the cards were held flat (--rigid-cards, in the solve's settings). cfcal solve has no other options: its loss is always Huber, with its scale derived from the data, as it is in the re-solve."""
    sol = doc['solution']
    solver = sol.get('solver') or {}
    ground = solve_ground(doc) == 'anchor-on-support'  # a support plane fitted later (#226) is not the solve's
    refine = bool(solver.get('refinedIntrinsics'))
    # A self-calibration records whether it tied fx = fy (#216); one from before that option refined them apart.
    square = bool(solver.get('squarePixels', False)) if refine else True
    # Whether the cards were held flat (#227). The solve's settings are the source of truth: a solve from before the option
    # records none and held them flat (its provenance args cannot say so, the flag did not exist).
    settings = ((doc.get('extensions') or {}).get('cfcal.solve') or {}).get('settings') or {}
    rigid = bool(settings.get('rigidCards', True))
    source = 'solution.solver and solution.gauge'
    for entry in reversed(doc.get('provenance') or []):
        if entry.get('tool') == 'cfcal' and entry.get('step') == 'solve':
            args = entry.get('args') or []
            refine = refine or '--refine-intrinsics' in args
            if '--refine-intrinsics' in args and not solver.get('refinedIntrinsics'):
                square = '--free-aspect' not in args  # undone, so not recorded: as asked
            ground = ground or '--ground-anchor' in args
            source = 'the last cfcal solve (its provenance args), solution.solver and solution.gauge'
            break
    out = {'groundAnchor': ground, 'refineIntrinsics': refine, 'squarePixels': square, 'rigidCards': rigid, 'source': source}
    if solver.get('tool') != 'cfcal solve':
        out['note'] = (f'The solution is from {solver.get("tool", "an unknown solver")!r}, not cfcal solve: the re-solves use '
                       'cfcal solve with these options.')
    if solver.get('loss') not in (None, 'huber'):
        out['note'] = (out.get('note', '') + f' Its loss was {solver["loss"]!r}; cfcal solve always uses Huber.').strip()
    return out


def holdout(doc: dict, component: int, count: int, tol: Tolerances) -> tuple[dict, dict]:
    sol = doc['solution']
    comp = next(c for c in sol['components'] if c['id'] == component)
    anchor = marker_key(comp['anchor'])
    poses = {marker_key(p): p for p in sol['markerPoses'] if p['componentId'] == component}
    sizes = {marker_key(m): edge_mm(m) for m in doc['markers']}
    images = set(comp['imageIds'])
    seen: dict[str, set] = {}
    for o in doc.get('observations', []):
        if o.get('used') and o['imageId'] in images:
            seen.setdefault(marker_key(o), set()).add(o['imageId'])
    candidates = sorted((k for k in poses if k != anchor and len(seen.get(k, ())) >= 2),
                        key=lambda k: (-len(seen[k]), int(k.split(':')[1])))[:max(0, count)]
    rows, skipped = [], []
    used = original_solve_options(doc)
    options = SolveOptions(anchor=int(anchor.split(':')[1]), ground=used['groundAnchor'],
                           refine_intrinsics=used['refineIntrinsics'], square_pixels=used['squarePixels'],
                           rigid_cards=used['rigidCards'])
    for key in candidates:
        trial = copy.deepcopy(doc)
        for name in ('solution', 'reconstruction', 'validation'):
            trial.pop(name, None)
        trial['observations'] = [o for o in trial['observations'] if marker_key(o) != key]
        try:
            solve(trial, options)
        except SolveError as error:
            skipped.append({'marker': key, 'reason': f'the re-solve failed: {error}'})
            continue
        frame = solution_frame(trial, next((c['id'] for c in trial['solution']['components']
                                            if marker_key(c['anchor']) == anchor), -1))
        views = [(frame.views[o['imageId']].camera, frame.views[o['imageId']].world_from_camera, np.asarray(o['corners'], float))
                 for o in doc['observations'] if marker_key(o) == key and o.get('used') and o['imageId'] in frame.views]
        prior = None if used['rigidCards'] else TWIST_PRIOR_REL * sizes[key]  # its twist free, as the solve's (#227)
        predicted = fit_marker_pose(sizes[key], views, prior) if len(views) >= 2 else None
        if predicted is None:
            skipped.append({'marker': key, 'reason': 'without it, fewer than two of its views stay connected to the anchor'})
            continue
        reference = Pose.from_json(poses[key]['worldFromMarker'])
        model = corner_model(sizes[key])
        error = float(np.linalg.norm(predicted.apply(model) - reference.apply(model), axis=1).max())
        distance = float(np.linalg.norm(reference.t))  # from the anchor, the world origin
        limit, loose = tol.length('holdout-marker-distance', distance)
        sigma = (poses[key].get('sigma') or {}).get('translationMm')
        rows.append({'marker': key, 'views': len(views), 'errorMm': _num(error), 'distanceToAnchorMm': _num(distance),
                     'toleranceMm': _num(limit), 'looser': loose,
                     **({'solverSigmaMmLowerBound': _num(float(np.linalg.norm(sigma)))} if sigma else {})})
    details = {'anchor': anchor, 'solveOptions': used, 'heldOut': rows, 'skipped': skipped}
    if not rows:
        why = '; '.join(f"{s['marker']}: {s['reason']}" for s in skipped) or 'no marker besides the anchor is seen in two images'
        return _check('holdout-marker-distance', 'not_checked', f'No marker could be held out ({why}).'), details
    worst = max(rows, key=lambda r: r['errorMm'] / r['toleranceMm'] if r['toleranceMm'] else np.inf)
    sigma_note = ''
    if 'solverSigmaMmLowerBound' in worst:
        sigma_note = (f' The solver’s reported σ for it is {worst["solverSigmaMmLowerBound"]:g} mm: a lower bound (#189), '
                      'quoted only for comparison, deciding nothing.')
    message = (f'{tol.note("holdout-marker-distance", worst["looser"])}{len(rows)} marker(s) held out in turn: each re-solved '
               f'without its observations (anchor {anchor} kept, and the original solve’s options: ground anchor '
               f'{"yes" if used["groundAnchor"] else "no"}, intrinsics refined {"yes" if used["refineIntrinsics"] else "no"}), '
               f'then its pose predicted from its own corners with those '
               f'cameras fixed, and compared with the solution. Worst: {worst["marker"]}, its corners up to {worst["errorMm"]:g} '
               f'mm off, against ±{worst["toleranceMm"]:g} mm for its {worst["distanceToAnchorMm"]:g} mm from the anchor '
               f'({tol.rule_text("holdout-marker-distance")}).{sigma_note}')
    if skipped:
        message += ' Not held out: ' + '; '.join(f"{s['marker']} ({s['reason']})" for s in skipped) + '.'
    status = 'pass' if all(r['errorMm'] <= r['toleranceMm'] for r in rows) else 'fail'
    return _check('holdout-marker-distance', status, message, worst['errorMm'], worst['toleranceMm'], 'mm'), details


# --- reprojection ---------------------------------------------------------------------------------------------------


def reprojection(doc: dict, component: int, tol: Tolerances) -> tuple[list[dict], dict]:
    sol = doc['solution']
    frame = solution_frame(doc, component)
    sizes = {marker_key(m): edge_mm(m) for m in doc['markers']}
    poses = {marker_key(p): Pose.from_json(p['worldFromMarker']) for p in sol['markerPoses'] if p['componentId'] == component}
    twists = card_twists(doc)  # each card's twist as the solve fitted it (#227)
    residuals = []
    for o in doc.get('observations', []):
        key = marker_key(o)
        if not o.get('used') or o['imageId'] not in frame.views or key not in poses:
            continue
        view = frame.views[o['imageId']]
        world = poses[key].apply(card_corners(sizes[key], twists.get(key, 0.0)))
        try:
            uv = view.camera.project_world(view.world_from_camera, world)
        except ValueError:
            residuals.extend([np.inf] * 4)
            continue
        residuals.extend(np.linalg.norm(uv - np.asarray(o['corners'], float), axis=1))
    t, unit, _, looser = tol.fixed('reprojection')
    dense = reprojection_dense(doc, tol)
    if not residuals:
        return [_check('reprojection', 'not_checked', 'No used observation in the reconstruction’s component.'), dense], {}
    r = np.asarray(residuals)
    rms = float(np.sqrt(np.mean(r ** 2)))
    details = {'corners': int(r.size), 'rmsPx': _num(rms), 'p95Px': _num(float(np.percentile(r, 95))), 'maxPx': _num(float(r.max()))}
    check = _check('reprojection', 'pass' if rms <= t else 'fail',
                   f'{tol.note("reprojection", looser)}The solution’s marker-corner reprojection, recomputed from its poses '
                   f'and cameras over {r.size} corners of the used observations in component {component}: RMS {rms:.3f} px '
                   f'(p95 {details["p95Px"]} px, max {details["maxPx"]} px) against {t:g} px. A consistency check of the '
                   'solve, not of the mesh.', rms, t, unit)
    return [check, dense], details


def reprojection_dense(doc: dict, tol: Tolerances) -> dict:
    """The dense model's own fit: the mean reprojection error of its feature tracks, as `cfcal dense` (#190) recorded it in
    `extensions["cfcal.dense"].sparse.meanReprojectionErrorPx` (COLMAP's figure for the aligned model). `not_checked` when it
    is not there (no dense step, or one that triangulated no point)."""
    sparse = ((doc.get('extensions') or {}).get('cfcal.dense') or {}).get('sparse') or {}
    value = sparse.get('meanReprojectionErrorPx')
    points = sparse.get('points')
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not np.isfinite(value) or not points:
        return _check('reprojection-dense', 'not_checked',
                      'The dense step (cfcal dense, #190) recorded no reprojection error of its feature tracks '
                      '(extensions["cfcal.dense"].sparse.meanReprojectionErrorPx over at least one point): not run on this '
                      'session. Optional, but without it the dense model’s own fit is unknown.')
    t, unit, _, looser = tol.fixed('reprojection-dense')
    registered = sparse.get('registeredImages')
    of = f' of {registered} of {sparse["images"]} registered images' if registered is not None and 'images' in sparse else ''
    return _check('reprojection-dense', 'pass' if value <= t else 'fail',
                  f'{tol.note("reprojection-dense", looser)}The dense model’s mean reprojection error over its {points} '
                  f'triangulated feature points{of}, as cfcal dense recorded it (COLMAP’s own figure, not recomputed): '
                  f'{value:.3f} px against {t:g} px. A consistency check of the dense model, not of its scale.', value, t, unit)


# --- alignment ------------------------------------------------------------------------------------------------------


#: Fallback B (`cfcal dense --fixed-poses`): the dense model's cameras are the solve's, held fixed.
FIXED_POSES = 'fixed-marker-triangulation'


def required_checks(doc: dict) -> tuple[str, ...]:
    """REQUIRED, except under fallback B, where `alignment` cannot be checked (the model's cameras are the solve's) and
    `reprojection-dense`, the dense model's own fit to its photos, carries the weight instead (#213)."""
    method = ((doc.get('reconstruction') or {}).get('alignment') or {}).get('method')
    if method == FIXED_POSES:
        return tuple('reprojection-dense' if r == 'alignment' else r for r in REQUIRED)
    return REQUIRED


def alignment(doc: dict, component: int, model: Frame | None, tol: Tolerances) -> tuple[dict, dict]:
    """The Sim3's RMS against the solve's camera centres, over the cameras whose solve pose can be judged against the tolerance
    (cfcal.posesigma: the weak-pose ones are left out and named; #213)."""
    recon = doc.get('reconstruction') or {}
    record = recon.get('alignment')
    if not record:
        return _check('alignment', 'not_checked', 'The reconstruction records no Sim3 alignment (reconstruction.alignment, '
                                                  'cfcal dense, #190), so the mesh’s placement in the marker frame is not '
                                                  'checked.'), {}
    if record['method'] == FIXED_POSES:
        return _check('alignment', 'not_checked', 'Fallback B (cfcal dense --fixed-poses): the dense model was built on the '
                                                  'solve’s own camera poses, held fixed, so comparing its cameras with the '
                                                  'solve’s would compare them with themselves (0 mm by construction). Not '
                                                  'checked; reprojection-dense, the dense model’s fit to its photos, is '
                                                  'required instead.'), {'method': record['method']}
    solution = solution_frame(doc, component)
    spread = spread_mm([v.centre for v in solution.views.values()])
    default = ALIGNMENT_SPREAD_PERCENT / 100 * spread
    t = tol.overrides.get('alignment', default)
    looser = t > default
    note = tol.note('alignment', looser)
    poses = screen(camera_sigmas(doc, component), t)
    if model is not None:
        shared = sorted(set(model.views) & set(solution.views))
        errors = {i: float(np.linalg.norm(model.views[i].centre - solution.views[i].centre)) for i in shared}
        judged = [i for i in shared if i not in poses.weak]
        every = float(np.sqrt(np.mean([e * e for e in errors.values()]))) if errors else np.inf
        rms = float(np.sqrt(np.mean([errors[i] ** 2 for i in judged]))) if judged else np.inf
        count = len(judged)
        how = f'recomputed from the dense model’s camera centres mapped by worldFromModel, over {count} of its {len(shared)} cameras'
        if record.get('rmsMm') is not None:
            how += f' (the dense step recorded {record["rmsMm"]:g} mm over {record.get("count", "?")} points)'
        if len(judged) < len(shared):
            how += f'; over all {len(shared)} it would be {every:.3f} mm'
    else:
        rms, count = float(record['rmsMm']), record.get('count')
        errors = {}
        how = 'as the dense step recorded it (not recomputed: no --model)'
    weak = poses.to_json()
    for i, entry in weak['weakPoseImages'].items():
        entry['errorMm'] = _num(errors[i]) if i in errors else None
    details = {'method': record['method'], 'rmsMm': _num(rms) if np.isfinite(rms) else None, 'count': count,
               'cameraSpreadMm': _num(spread), 'recomputed': model is not None, 'poseSigma': weak}
    if model is not None:
        details['allCamerasRmsMm'] = _num(every) if np.isfinite(every) else None
    if count is not None and count < ALIGNMENT_MIN_COUNT:
        return _check('alignment', 'fail', f'{note}{poses.message()}The {record["method"]} alignment rests on {count} point(s), '
                                           f'fewer than {ALIGNMENT_MIN_COUNT} ({how}).', rms, t, 'mm'), details
    # A solve whose median camera σ exceeds the tolerance cannot place the mesh to within it, whatever the RMS: fail, and say
    # why (the tolerance is not loosened to the poses' uncertainty).
    status = 'pass' if rms <= t and not poses.exceeds_tolerance else 'fail'
    return _check('alignment', status, f'{note}{poses.message()}The {record["method"]} alignment’s RMS against #189’s camera '
                                       f'centres, {how}: {rms:.3f} mm against {t:.3g} mm, 0.5 % of the cameras’ spread '
                                       f'({spread:.1f} mm RMS from their centroid).'
                                       + ('' if count is not None else ' Its inlier count is not recorded.'),
                  rms, t, 'mm'), details


# --- mesh-integrity, bbox, completeness -----------------------------------------------------------------------------


def mesh_integrity(stl: Path, enabled: bool) -> tuple[dict, dict]:
    if not enabled:
        return _check('mesh-integrity', 'not_checked', 'Skipped (--no-mesh-gate).'), {}
    info, why = gate.inspect(stl)
    if info is None:
        return _check('mesh-integrity', 'not_checked', f'CanFactory’s mesh gate could not run: {why}. ({gate.CALL_PATH})'), {}
    verdict = info.get('gate')
    if not isinstance(verdict, dict) or 'pass' not in verdict:
        return _check('mesh-integrity', 'not_checked', 'This checkout’s stl-scad inspect reports no "gate": update it. '
                                                       f'({gate.CALL_PATH})'), {'inspect': info}
    details = {'gate': verdict, 'topology': info.get('topology'), 'sha256': info.get('sha256'), 'format': info.get('format')}
    if verdict['pass']:
        repairs = verdict.get('meshRepairs', 0)
        return _check('mesh-integrity', 'pass', f'CanFactory’s mesh gate accepts it as the worker would: one closed, consistently '
                                                f'wound solid of {verdict["triangles"]} triangles, {verdict["volume"]:g} mm³'
                                                + (f', after {repairs} float32 sliver repair(s)' if repairs else '')
                                                + f'. ({gate.CALL_PATH})', 0, 0, 'count'), details
    topology = info.get('topology') or {}
    problems = int(topology.get('openOrNonManifoldEdges', 0)) + int(topology.get('windingConflicts', 0)) + int(topology.get('degenerate', 0))
    return _check('mesh-integrity', 'fail', f'CanFactory’s mesh gate refuses it: {verdict["error"]} (open or non-manifold edges '
                                            f'{topology.get("openOrNonManifoldEdges", "?")}, winding conflicts '
                                            f'{topology.get("windingConflicts", "?")}, degenerate {topology.get("degenerate", "?")}, '
                                            f'bodies {topology.get("bodies", "?")}). ({gate.CALL_PATH})',
                  problems, 0, 'count'), details


def bbox(mesh: trimesh.Trimesh, options: Options, tol: Tolerances, found: Support | None = None) -> tuple[list[dict], dict]:
    """The `bbox` checks: the mesh's size along the frame's axes against the user's reference dimensions. The size is measured
    robustly (sizes.measure, #209): planes fitted to each side's outermost faces, a trimmed percentile where a side has none.
    The raw extremes of the vertices, which one noisy vertex sets, are kept beside it in the details and the message."""
    # A support plane fitted to the geometry (#226) is "up": the support and upright frames stand on it. Otherwise up is world
    # z, which means something only when the anchor lies on the support (or --support-z says where it is).
    fitted = found is not None and found.method == 'fitted-support-plane'
    R = found.world_from_support.R if fitted else np.eye(3)
    up = 'the fitted support plane’s normal' if fitted else 'world z'
    frame_name = options.bbox_frame or ('support' if fitted else 'world')
    if frame_name == 'upright':
        _, turn = bbox_upright(mesh.vertices @ R)
        frame = (f'the smallest box upright on the support (turned {turn:.2f}° about {up}; x the longer horizontal side, y the '
                 'shorter, z the height)') if fitted else (
                 f'the smallest upright box (turned {turn:.2f}° about world z; x the longer horizontal side, y the shorter, z '
                 'the height)')
    else:
        turn = 0.0
        frame = ('the support frame’s axes (z the fitted plane’s normal, x the world x turned into the plane)'
                 if frame_name == 'support' and fitted else 'the world axes')
    t = np.radians(turn)
    axes = np.array([[np.cos(t), np.sin(t), 0.0], [-np.sin(t), np.cos(t), 0.0], [0.0, 0.0, 1.0]]) @ R.T
    measured_sizes = sizes.measure(mesh, axes)
    size, raw = np.asarray(measured_sizes['sizeMm']), np.asarray(measured_sizes['rawSizeMm'])
    how = {a['axis']: a['how'] for a in measured_sizes['axes']}
    details = {'frame': frame_name, 'sizeMm': [_num(v) for v in size], 'rawSizeMm': [_num(v) for v in raw],
               'turnDeg': _num(turn), 'method': measured_sizes['method'],
               'axes': [_rounded(a) for a in measured_sizes['axes']],
               'minFaceAreaMm2': _num(measured_sizes['minFaceAreaMm2'])}
    if not options.expect:
        return [_check('bbox', 'not_checked', f'No reference dimensions (--expect x=34±0.3): the mesh’s size, '
                                              f'{" × ".join(f"{v:.3f}" for v in size)} mm along {frame} (the raw extremes '
                                              f'of its vertices {" × ".join(f"{v:.3f}" for v in raw)} mm), is not checked '
                                              'against anything.')], details
    checks, worst = [], None
    seen = set()
    for e in options.expect:
        if e.axis in seen:
            raise ValidateError(f'--expect gives {e.axis} twice.')
        seen.add(e.axis)
        measured = float(size[AXES.index(e.axis)])
        raw_axis = float(raw[AXES.index(e.axis)])
        # Judged against the owner's rule, never against an override: an override is the tolerance, not the default.
        rule = length_tolerance_mm(e.value)
        if e.tolerance is not None:
            limit, source = e.tolerance, f'±{e.tolerance:g} mm as given in --expect'
        elif 'bbox' in tol.overrides:
            limit, source = tol.overrides['bbox'], f'±{tol.overrides["bbox"]:g} mm by --tolerance bbox'
        else:
            limit, source = rule, f'±{rule:.3g} mm by the default rule'
        looser = limit > rule
        error = measured - e.value
        status = 'pass' if abs(error) <= limit else 'fail'
        if looser:
            note = f'TOLERANCE {limit:g} mm IS LOOSER THAN THE DEFAULT {rule:.3g} mm. '
        elif limit != rule:
            note = f'TOLERANCE OVERRIDDEN to {limit:g} mm (the default is {rule:.3g} mm). '
        else:
            note = ''
        checks.append(_check(f'bbox-{e.axis}', status, f'{note}The mesh’s {e.axis} size along {frame}: {measured:.3f} mm '
                                                       f'({_HOW[how[e.axis]]}; the raw extremes of the vertices '
                                                       f'{raw_axis:.3f} mm) against the reference {e.value:g} mm, '
                                                       f'{error:+.3f} mm, {source}.',
                             error, limit, 'mm'))
        ratio = abs(error) / limit if limit > 0 else (0 if error == 0 else np.inf)
        if worst is None or ratio > worst[0]:
            worst = (ratio, e.axis, error, limit)
        details.setdefault('expect', []).append({'axis': e.axis, 'referenceMm': e.value, 'measuredMm': _num(measured),
                                                 'rawMm': _num(raw_axis), 'rawErrorMm': _num(raw_axis - e.value),
                                                 'errorMm': _num(error), 'toleranceMm': _num(limit),
                                                 'defaultToleranceMm': _num(rule), 'looser': looser})
    failed = [c['id'] for c in checks if c['status'] == 'fail']
    loose_axes = [x['axis'] for x in details['expect'] if x['looser']]
    summary = _check('bbox', 'fail' if failed else 'pass',
                     (f'TOLERANCE LOOSER THAN THE DEFAULT on {", ".join(loose_axes)}. ' if loose_axes else '') +
                     f'{len(checks)} reference dimension(s) along {frame}: ' + (f'{", ".join(failed)} outside tolerance; '
                                                                                if failed else 'all within tolerance; ')
                     + f'the worst, {worst[1]}, {worst[2]:+.3f} mm against ±{worst[3]:g} mm.', abs(worst[2]), worst[3], 'mm')
    return [summary, *checks], details


_HOW = {'plane-to-plane': 'between the planes fitted to its two sides',
        'fitted': 'between the surfaces fitted to its two sides, a curved side at its fitted peak',
        'mixed': 'a fitted face on one side, a trimmed percentile of the surface on the other',
        'percentile': f'the {sizes.PERCENTILE:g}–{100 - sizes.PERCENTILE:g} % range of the surface, no side being a plane'}


def _rounded(value):
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    if isinstance(value, float):
        return _num(value)
    return value


def completeness(mesh: trimesh.Trimesh, frame: Frame | None, options: Options, support: Support | None, tol: Tolerances
                 ) -> tuple[dict, dict]:
    loops, stray = meshes.boundary_loops(mesh)
    holes = {'count': len(loops), 'perimetersMm': sorted(_num(meshes.loop_perimeter(mesh, loop), 2) for loop in loops)[-20:],
             'strayBoundaryEdges': stray}
    hole_text = (f' Holes: {len(loops)} open boundary loop(s)' + (f', perimeters up to {max(holes["perimetersMm"]):g} mm' if loops else '')
                 + '.')
    if frame is None:
        return _check('completeness', 'not_checked', 'The cameras of the mesh’s frame are unknown (an alignment without '
                                                     '--model), so what they saw is not known.' + hole_text), {'holes': holes}
    seen = visibility.completeness(mesh, list(frame.views.values()), options.crop, support)
    details = {'holes': holes, **{k: (_num(v) if isinstance(v, float) else v) for k, v in seen.items()}}
    if not seen.get('samples'):
        return _check('completeness', 'not_checked', 'No surface to measure inside the crop box.' + hole_text), details
    t, unit, _, looser = tol.fixed('completeness')
    where = 'the crop box' if options.crop is not None else 'the whole mesh'
    support = (f'; {seen["supportAreaMm2"]:.0f} mm² lying on the support plane is left out' if seen['supportAreaMm2'] else '')
    status = 'pass' if seen['seen2'] >= t else 'fail'
    return _check('completeness', status, f'{tol.note("completeness", looser)}The share of the surface of {where} '
                                          f'({seen["areaMm2"]:.0f} mm²{support}) seen from two or more of {seen["cameras"]} '
                                          f'cameras: {seen["seen2"]:.3f} (from one or more: {seen["seen1"]:.3f}), against at '
                                          f'least {t:g}. Unseen surface was filled in by the mesher, not measured. An estimate '
                                          f'from {seen["samples"]} seeded samples.' + hole_text, seen['seen2'], t, unit), details


# --- orchestration --------------------------------------------------------------------------------------------------


def verdict(checks: list[dict], required: tuple[str, ...] = REQUIRED) -> str:
    status = {c['id']: c['status'] for c in checks}
    if 'fail' in status.values():
        return 'fail'
    if all(status.get(r) == 'pass' for r in required):
        return 'pass'
    return 'incomplete'


def dimensions(checks: list[dict]) -> dict:
    """Which of the mesh's dimensions were checked directly: the axes whose `bbox-<axis>` passed against a reference the user
    measured independently (`--expect`). The scale checks validate the frame, not the mesh's surface (#194's dense run passed
    every one of them with the cleaned mesh 4–5 mm oversize), so a PASS without them says nothing about the mesh's size, and
    no dimension read from the mesh may be marked `measured` (packages/contracts/src/parts/measured.ts refuses one)."""
    status = {c['id']: c['status'] for c in checks}
    verified = [a for a in AXES if status.get(f'bbox-{a}') == 'pass']
    unverified = [a for a in AXES if a not in verified]
    if not verified:
        message = ('DIMENSIONS UNVERIFIED: no reference dimension passed (no --expect, so bbox is not_checked, or it failed). '
                   'The checks cover the scale, the alignment and the mesh\'s integrity, not its size: no dimension read from '
                   'this mesh may be marked measured.')
    elif unverified:
        message = (f'Dimensions verified along {", ".join(verified)} only (bbox-{", bbox-".join(verified)} passed); along '
                   f'{", ".join(unverified)} they are UNVERIFIED and may not be marked measured.')
    else:
        message = 'Dimensions verified along x, y and z: bbox-x, bbox-y and bbox-z passed against the reference dimensions.'
    return {'verified': bool(verified), 'axes': verified, 'unverifiedAxes': unverified, 'message': message}


def _relative_label(path: Path, base: Path) -> str:
    """`path` relative to the session's directory when it lies inside it (the report then reads the same anywhere)."""
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def validate_reconstruction(doc: dict, session_dir: Path, options: Options) -> Result:
    if not doc.get('solution'):
        raise ValidateError('The session has no solution: run cfcal solve first.')
    recon = doc.get('reconstruction')
    if not recon:
        raise ValidateError('The session has no reconstruction: run cfcal mesh-clean (or cfcal dense, #190) first.')
    component = recon['componentId']
    if not component_images(doc, component):
        raise ValidateError(f'reconstruction.componentId {component} is not a component of the solution.')
    unknown = set(options.tolerances.overrides) - set(OVERRIDABLE)
    if unknown:
        raise ValidateError(f'--tolerance: no such check {", ".join(sorted(unknown))} (one of {", ".join(OVERRIDABLE)}).')
    mesh_record = recon.get('mesh')
    if options.mesh is not None:
        stl = Path(options.mesh)
    elif mesh_record:
        stl = session_dir / mesh_record['file']
    else:
        raise ValidateError('The reconstruction records no mesh (reconstruction.mesh); give one with --mesh.')
    try:
        data = stl.read_bytes()
    except OSError as error:
        raise ValidateError(f'{stl}: {error.strerror}') from None
    digest = meshes.sha256(data)
    if mesh_record and mesh_record.get('sha256') and mesh_record['sha256'] != digest:
        raise ValidateError(f'{stl} is not the mesh the session records (sha256 {digest[:12]}… ≠ reconstruction.mesh.sha256 '
                            f'{mesh_record["sha256"][:12]}…): validate the recorded mesh, or record this one (cfcal mesh-clean).')
    mesh = meshes.from_stl_bytes(data)
    tol = options.tolerances

    model, unmatched, frame_note = None, [], ''
    if options.model is not None:
        try:
            model, unmatched = model_frame(doc, component, Path(options.model), _relative_label(Path(options.model), session_dir))
        except FrameError as error:
            raise ValidateError(str(error)) from None
    has_alignment = bool(recon.get('alignment'))
    if model is not None:
        mesh_frame = model
    elif has_alignment:
        mesh_frame, frame_note = None, ('The mesh came through a Sim3 alignment, but the dense model’s cameras were not given '
                                        '(--model DIR, a COLMAP text model), so the marker corners cannot be measured in the '
                                        'mesh’s frame.')
    else:
        mesh_frame = solution_frame(doc, component)

    checks: list[dict] = []
    details: dict = {'mesh': {'file': stl.name, 'sha256': digest, 'triangles': int(len(mesh.faces))},
                     'meshFrame': mesh_frame.description if mesh_frame else frame_note}
    if unmatched:
        details['modelImagesNotInSession'] = unmatched[:50]

    if mesh_frame is not None:
        edge_checks, details['markerEdges'] = marker_edges(doc, mesh_frame, component, tol)
    else:
        solve_frame = solution_frame(doc, component)
        info, details['markerEdgesSolveFrame'] = marker_edges(doc, solve_frame, component, tol)
        edge_checks = [_check(c['id'], 'not_checked', f'{frame_note} For information only, in the solve’s frame: '
                                                      f'{c.get("value", "–")} {c.get("unit", "")} ({c["status"]} there).')
                       for c in info]
    checks += edge_checks
    check, details['holdout'] = holdout(doc, component, options.holdout, tol)
    checks.append(check)
    reprojection_checks, details['reprojection'] = reprojection(doc, component, tol)
    checks += reprojection_checks
    check, details['alignment'] = alignment(doc, component, model, tol)
    checks.append(check)
    check, details['meshIntegrity'] = mesh_integrity(stl, options.mesh_gate)
    checks.append(check)
    # The support plane: --support-z, else the anchor declared on it, else the plane mesh-clean fitted (#226).
    if options.support_z is not None:
        found = from_world_z(options.support_z, 'support-z')
    elif doc['solution']['gauge'].get('ground') == 'anchor-on-support':
        found = from_world_z(0.0, 'anchor-on-support')
    else:
        found = from_gauge(doc, component)
    if found is not None and found.method == 'fitted-support-plane':
        details['support'] = {'method': found.method, **{k: found.details.get(k) for k in (
            'rmsMm', 'inlierFraction', 'tiltFromWorldZDeg', 'spreadMm', 'spreadDeg', 'planar')}}
    elif found is not None:
        details['support'] = {'method': found.method, 'supportZMm': found.details['supportZMm']}
    bbox_checks, details['bbox'] = bbox(mesh, options, tol, found)
    checks += bbox_checks
    check, details['completeness'] = completeness(mesh, mesh_frame, options, found, tol)
    checks.append(check)
    details['tolerances'] = tol.record()
    required = required_checks(doc)
    details['required'] = list(required)
    result = Result(checks, verdict(checks, required), details, stl.name)
    details['verdict'] = result.verdict
    details['dimensions'] = dimensions(result.checks)
    return result
