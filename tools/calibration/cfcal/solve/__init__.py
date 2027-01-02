"""`cfcal solve` (#189): camera and marker poses jointly from marker observations alone, at metric scale (README.md, "cfcal solve").

The world frame of each component is its anchor marker's frame: the scale is real (from the markers' sizes), the origin and
orientation are arbitrary. Nothing about marker positions is assumed; disconnected components are never merged.

Stages:
1. Observations: every `used` one (and those an earlier solve rejected as outliers, which are tried again), of images that are
   not `used: false`, whitened by their `cornerSigmaPx`. IPPE_SQUARE gives both planar poses of each (cfcal.solve.init).
2. Rounds, until the inlier set stops changing: the image–marker graph's components, an anchor each, the spanning-tree
   initialisation, then one joint robust bundle adjustment (Huber, scale HUBER_K × the robust residual scale). Each
   observation's χ² (8 whitened coordinates, over the variance factor) is tested against χ²₈(1 − OUTLIER_ALPHA); those over
   are outliers for the next round, those under (again) inliers. A round that splits a component re-solves the parts apart.
3. A final linear least-squares polish on the inliers (and the intrinsics, with --refine-intrinsics, kept only where the
   views constrain them), then the covariance (JᵀJ)⁻¹·s², s² = Σr² / (m − n), and the diagnostics.

Every card has a twist throughout (#227; cfcal.solve.ba): the one out-of-plane shape of its four corners, with a Gaussian prior
of σ TWIST_PRIOR_REL × its edge around 0, so that a card that is bent, twisted or propped on a soft support is fitted, not
rejected wholesale. --rigid-cards holds every card flat (as before #227).
"""
from __future__ import annotations

import dataclasses
import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from scipy.stats import chi2, fisher_exact

from cfcal import __version__
from cfcal.camera import Camera
from cfcal.markers import edge_mm, marker_key, signed_area
from cfcal.solve.ba import INTRINSICS, Observation, Problem, diagonal_blocks
from cfcal.solve.init import Component, Initialiser, components, default_anchor, ippe
from cfcal.solve import noise
from cfcal.transforms import Pose, _clean

EXTENSION = 'cfcal.solve'
FAMILY = 'tag36h11'

#: Corner σ (px) for observations without `cornerSigmaPx`. The variance factor rescales it; it sets only relative weights.
DEFAULT_SIGMA_PX = 0.5
#: Huber's threshold, in robust residual scales (whitened): residuals beyond it count linearly.
HUBER_K = 2.0
#: An observation is an outlier when its χ² (8 coordinates) exceeds χ²₈(1 − α) times the variance factor.
OUTLIER_ALPHA = 1e-3
OUTLIER_CHI2 = float(chi2.ppf(1 - OUTLIER_ALPHA, 8))
MAX_ROUNDS = 8
#: Before each round's adjustment, an observation whose RMS corner error at the initial poses exceeds this many robust
#: residual scales is left out of it (a gross error); the χ² test afterwards may bring it back.
GROSS_GATE = 20.0
#: Cold restarts of the rounds after a duplicate id or a contradicted size is found (they do not count as rounds).
MAX_RESTARTS = 3
#: The scale diagnostic flags a marker whose free scale is off by more than this and by more than 3σ: the epic's overall
#: accuracy target (±0.5 %, #181 question 9), which a size error eats directly.
SCALE_TOLERANCE = 0.005
SCALE_SIGMAS = 3.0
#: Self-calibration (--refine-intrinsics), for a camera in at least MIN_INTRINSICS_IMAGES images: undone (the camera held,
#: the solve repeated) when the views leave the intrinsics undetermined, σ(f) over INTRINSICS_REVERT_F_REL of f or σ(cx, cy)
#: over INTRINSICS_REVERT_C_REL of the image's size; kept with a warning when they miss `cfcal intrinsics board`'s limits,
#: σ(f) ≤ INTRINSICS_F_REL of f and σ(c) ≤ INTRINSICS_C_PX. Kept, their uncertainty is in every pose's sigma.
INTRINSICS_F_REL = 0.005
INTRINSICS_C_PX = 2.0
INTRINSICS_REVERT_F_REL = 0.02
INTRINSICS_REVERT_C_REL = 0.01
MIN_INTRINSICS_IMAGES = 5
#: The `outliers-correlated` test (#212): the rejection rate of the observations at radius ≥ CORRELATION_RADIUS of the half
#: diagonal (from the principal point), and of the largest quarter of the tags by edge, against the others'. Raised when a group
#: of at least CORRELATION_MIN observations is rejected CORRELATION_RATIO × as often as the rest, CORRELATION_EXCESS more, and a
#: one-sided Fisher exact test gives p < CORRELATION_P.
CORRELATION_RADIUS = 0.5
CORRELATION_SIZE_QUANTILE = 0.75
CORRELATION_MIN = 10
CORRELATION_RATIO = 2.0
CORRELATION_EXCESS = 0.10
CORRELATION_P = 1e-3
#: A duplicate id's second pose must be this far from the first (in marker sizes) or turned this much from it.
DUPLICATE_APART = 1.0
DUPLICATE_TURN_DEG = 15.0
#: Each card's twist (#227): the prior's σ, a fraction of the card's edge (1 mm on a 50 mm card: a realistic bend of 0.5–2 mm
#: is well inside it). `card-not-flat` warns of a card twisted by more than CARD_WARN_REL of its edge (its corners that far out
#: of one plane; 0.5 mm on a 50 mm card) and by more than CARD_WARN_SIGMAS σ.
TWIST_PRIOR_REL = 0.02
CARD_WARN_REL = 0.01
CARD_WARN_SIGMAS = 3.0


@dataclass
class Options:
    anchor: int | None = None
    ground: bool = False
    refine_intrinsics: bool = False
    #: Self-calibration ties fx = fy (square pixels, #216): a phone's pixels are square, and one parameter fewer helps a weakly
    #: constrained solve. False (--free-aspect) refines fx and fy apart.
    square_pixels: bool = True
    #: True (--rigid-cards): every card held perfectly flat, no twist (as before #227).
    rigid_cards: bool = False


class SolveError(ValueError):
    pass


def _stats(values) -> dict:
    v = np.asarray(values, dtype=float).ravel()
    if v.size == 0:
        return {'count': 0}
    return {'rmsPx': _clean(math.sqrt(float(np.mean(v ** 2))), 6), 'medianPx': _clean(float(np.median(v)), 6),
            'p95Px': _clean(float(np.percentile(v, 95)), 6), 'maxPx': _clean(float(v.max()), 6), 'count': int(v.size)}


def _ref(key: str) -> dict:
    family, id_ = key.split(':')
    return {'family': family, 'markerId': int(id_)}


def _rotation_angle(R) -> float:
    return float(np.arccos(np.clip((np.trace(R) - 1) / 2, -1, 1)))


def solve(doc: dict, options: Options | None = None) -> dict:
    """Solve the session in place: `solution`, `extensions["cfcal.solve"]`, the observations' outlier flags and, with
    --refine-intrinsics, self-calibrated cameras. Returns a short summary for the command to print."""
    options = options or Options()
    sizes = {marker_key(m): edge_mm(m) for m in doc.get('markers', [])}
    if not sizes:
        raise SolveError('The session has no markers: the solve needs their sizes.')
    cameras_json = {c['id']: c for c in doc.get('cameras', [])}
    cameras = {k: Camera.from_json(c) for k, c in cameras_json.items()}
    images = {i['id']: i for i in doc.get('images', [])}
    previous = (doc.get('extensions') or {}).get(EXTENSION) or {}
    retry = {(o['imageId'], o['markerId']) for o in previous.get('outliers', [])}

    # --- 1. observations --------------------------------------------------------------------------------------------
    candidates: list[Observation] = []
    excluded = defaultdict(int)
    for index, o in enumerate(doc.get('observations', [])):
        image = images.get(o['imageId'])
        if image is None or image.get('used') is False:
            excluded['image-not-used'] += 1
            continue
        earlier_outlier = not o['used'] and 'outlier' in o.get('flags', []) and (o['imageId'], o['markerId']) in retry
        if not o['used'] and not earlier_outlier:
            excluded['not-used'] += 1
            continue
        corners = np.asarray(o['corners'], dtype=float)
        if signed_area(corners) <= 0:
            excluded['mirrored'] += 1
            continue
        sigma = o.get('cornerSigmaPx') or DEFAULT_SIGMA_PX
        candidates.append(Observation(index, o['imageId'], marker_key(o), corners, float(sigma), image['cameraId']))
    if not candidates:
        raise SolveError('No usable observations: run cfcal detect first, or check that observations are `used`.')
    ippes = [ippe(o, cameras[o.camera], sizes[o.marker]) for o in candidates]
    keep = [n for n, s in enumerate(ippes) if s.poses]
    if len(keep) < len(candidates):
        excluded['no-planar-pose'] += len(candidates) - len(keep)
        candidates = [candidates[n] for n in keep]
        ippes = [ippes[n] for n in keep]
    anchor_key = None
    if options.anchor is not None:
        anchor_key = f'{FAMILY}:{options.anchor}'
        if anchor_key not in sizes:
            raise SolveError(f'--anchor {options.anchor}: marker {anchor_key} is not in the session’s markers.')
        if not any(o.marker == anchor_key for o in candidates):
            raise SolveError(f'--anchor {options.anchor}: no usable observation sees marker {anchor_key}.')

    issues: list[dict] = []
    refine: list[str] = []
    if options.refine_intrinsics:
        camera_candidates = defaultdict(set)
        for o in candidates:
            camera_candidates[o.camera].add(o.image)
        refine = [k for k in sorted(camera_candidates) if len(camera_candidates[k]) >= MIN_INTRINSICS_IMAGES]
        for k in sorted(camera_candidates):
            if k not in refine:
                issues.append({'code': 'intrinsics-not-refined', 'severity': 'warning',
                               'message': f'Camera {k} is in only {len(camera_candidates[k])} images (fewer than {MIN_INTRINSICS_IMAGES}): '
                                          'its intrinsics were not refined.'})
    intrinsics_report: dict = {}
    while True:
        run = _run(candidates, ippes, cameras, sizes, anchor_key, refine, options.square_pixels, not options.rigid_cards)
        failed = []
        if refine:
            if run.lu is None:
                failed = list(refine)
            else:
                spans = run.problem.blocks('camera')
                for (key, _, _), block in zip(spans, diagonal_blocks(run.lu, run.problem.n_params, [(c, w) for _, c, w in spans])):
                    sd = run.problem.intrinsics_sigma(np.sqrt(np.maximum(np.diag(block) * run.cov_factor, 0)))
                    cam = run.problem.cameras[key]
                    good = bool(sd[0] <= INTRINSICS_F_REL * cam.fx and sd[1] <= INTRINSICS_F_REL * cam.fy
                                and sd[2] <= INTRINSICS_C_PX and sd[3] <= INTRINSICS_C_PX)
                    determined = bool(np.all(np.isfinite(sd)) and sd[0] <= INTRINSICS_REVERT_F_REL * cam.fx
                                      and sd[1] <= INTRINSICS_REVERT_F_REL * cam.fy and sd[2] <= INTRINSICS_REVERT_C_REL * cam.width
                                      and sd[3] <= INTRINSICS_REVERT_C_REL * cam.height)
                    intrinsics_report[key] = {'sigma': dict(zip(INTRINSICS, (_clean(v, 9) for v in sd))),
                                              'constrained': 'well' if good else ('weakly' if determined else 'no')}
                    if not determined:
                        failed.append(key)
        if not failed:
            break
        for key in failed:
            issues.append({'code': 'intrinsics-unconstrained', 'severity': 'warning',
                           'message': f'The views do not determine camera {key}’s intrinsics (σ(f) over {INTRINSICS_REVERT_F_REL:.0%} of f or '
                                      f'σ(cx, cy) over {INTRINSICS_REVERT_C_REL:.0%} of the image): they were kept as they were and the solve '
                                      'was repeated with them held. More views from different angles and distances, filling the frame, '
                                      'or a board calibration (cfcal intrinsics board) fix it.'})
        refine = [k for k in refine if k not in failed]
    problem, lu, J = run.problem, run.lu, run.J
    stated_candidates, candidates = candidates, run.candidates
    inlier, comps, comp_anchor, anchors = run.inlier, run.comps, run.comp_anchor, set(run.comp_anchor.values())
    active_index = np.flatnonzero(inlier)
    active = [candidates[n] for n in active_index]
    free_scale, variance_factor, rounds = run.free_scale, run.variance_factor, run.rounds
    iterations, converged = run.iterations, run.converged
    s2, cov_factor, dof, n = run.s2, run.cov_factor, run.dof, problem.n_params
    camera_images = defaultdict(set)
    for o in active:
        camera_images[o.camera].add(o.image)
    refined = list(refine)
    for key in refined:
        if intrinsics_report[key]['constrained'] == 'weakly':
            sd = intrinsics_report[key]['sigma']
            issues.append({'code': 'intrinsics-weakly-constrained', 'severity': 'warning',
                           'message': f"Camera {key}'s self-calibration is weakly determined (σ fx {sd['fx']:.3g}, fy {sd['fy']:.3g}, cx "
                                      f"{sd['cx']:.3g}, cy {sd['cy']:.3g} px; a board calibration reaches σ(f) ≤ {INTRINSICS_F_REL:.1%} of f "
                                      f'and σ(c) ≤ {INTRINSICS_C_PX:g} px). It is kept and its uncertainty is in every pose’s sigma; a board '
                                      'calibration would do better.'})
    final_cameras = problem.cameras
    wfc, wfm = problem.world_from_camera, problem.world_from_marker
    scales = dict(problem.scales)
    twists = dict(problem.twists)
    stated_s2 = run.stated_s2
    sigma = math.sqrt(stated_s2)  # the residuals ÷ the stated σ
    scale_sigma = {}
    if lu is not None:
        spans = problem.blocks('scale')
        for (key, _, _), block in zip(spans, diagonal_blocks(lu, n, [(c, w) for _, c, w in spans])):
            scale_sigma[key] = math.sqrt(max(float(block[0, 0]) * cov_factor, 0.0))
    twist_sigma = {}
    if lu is not None:
        spans = problem.blocks('twist')
        for (key, _, _), block in zip(spans, diagonal_blocks(lu, n, [(c, w) for _, c, w in spans])):
            twist_sigma[key] = math.sqrt(max(float(block[0, 0]) * cov_factor, 0.0))

    pose_sigma: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
    unconstrained_cov = lu is None
    if lu is not None:
        spans = problem.blocks('image') + problem.blocks('marker')
        for (key, _, _), block, kind in zip(spans, diagonal_blocks(lu, n, [(c, w) for _, c, w in spans]),
                                            ['image'] * len(problem.blocks('image')) + ['marker'] * len(problem.blocks('marker'))):
            d = np.diag(block) * cov_factor
            if np.any(~np.isfinite(d)) or np.any(d < 0):
                unconstrained_cov = True
                continue
            pose_sigma[(kind, key)] = (np.sqrt(d[:3]), np.sqrt(d[3:]), block[3:, 3:] * cov_factor)
    if unconstrained_cov:
        issues.append({'code': 'covariance-singular', 'severity': 'warning',
                       'message': 'Some poses are not determined by the views (the normal equations are singular): their σ is not reported.'})

    # --- diagnostics -------------------------------------------------------------------------------------------------
    errors = problem.pixel_errors()  # (n, 4) px
    whitened = problem.whitened()
    q_all = _chi2_all(candidates, final_cameras, sizes, wfc, wfm, comps, scales, twists)
    scale = _scale_factors(problem, J, lu, whitened, cov_factor, active, cameras=final_cameras, sizes=sizes, anchors=anchors, refine=refined,
                           square=options.square_pixels,
                           free_scale=free_scale, scale_sigma=scale_sigma, twist=run.twist)
    duplicates = [{'marker': t['marker'], 'twins': t['twins']} for _, t in sorted(run.twins.items())]

    comp_of_image = {i: c for c, comp in enumerate(comps) for i in comp.images}
    comp_of_marker = {mk: c for c, comp in enumerate(comps) for mk in comp.markers}

    # Residual statistics per observation, image, marker, component.
    by_image, by_marker, by_comp = defaultdict(list), defaultdict(list), defaultdict(list)
    obs_records = []
    for k, (o, e) in enumerate(zip(active, errors)):
        by_image[o.image].append(e)
        by_marker[o.marker].append(e)
        by_comp[comp_of_image[o.image]].append(e)
    row_of = {int(n): k for k, n in enumerate(active_index)}
    for n, o in enumerate(candidates):
        record = {'imageId': o.image, 'markerId': int(o.marker.split(':')[1]), 'sigmaPx': _clean(stated_candidates[n].sigma, 6),
                  **({'sigmaEffPx': _clean(o.sigma, 6)} if run.model.active else {}),
                  'chi2': _clean(float(q_all[n]), 4) if np.isfinite(q_all[n]) else None,
                  'outlier': not bool(inlier[n]), 'ippeRatio': _clean(min(ippes[n].ratio, 1e9), 4)}
        if n in row_of:
            e = errors[row_of[n]]
            record.update({'rmsPx': _clean(math.sqrt(float(np.mean(e ** 2))), 6), 'maxPx': _clean(float(e.max()), 6)})
        obs_records.append({k: v for k, v in record.items() if v is not None})

    # --- issues -------------------------------------------------------------------------------------------------------
    if len(comps) > 1:
        issues.append({'code': 'disconnected-components', 'severity': 'warning',
                       'message': f'The images and markers form {len(comps)} groups that share no marker: each is solved in its own '
                                  'world frame (its anchor marker’s), and nothing relates them. They are never merged. Photograph '
                                  'markers that both groups see to connect them.'})
    for c, comp in enumerate(comps):
        if len(comp.images) == 1:
            issues.append({'code': 'component-single-image', 'severity': 'warning', 'imageId': comp.images[0],
                           'message': f'Component {c} has a single image: its markers’ poses come from one view, so each tag’s planar '
                                      'flip is unchecked and the relative poses are weak.'})
    solved_images = set(comp_of_image)
    for image_id in images:
        if image_id in solved_images:
            continue
        if images[image_id].get('used') is False:
            continue
        seen = [o for o in candidates if o.image == image_id]
        if seen:
            issues.append({'code': 'image-unconstrained', 'severity': 'warning', 'imageId': image_id,
                           'message': f'Every observation of image {image_id} was rejected as an outlier: it has no pose.'})
        else:
            issues.append({'code': 'image-not-connected', 'severity': 'warning', 'imageId': image_id,
                           'message': f'Image {image_id} has no usable marker observation: it has no pose.'})
    for key in sorted(sizes, key=lambda k: (k.split(':')[0], int(k.split(':')[1]))):
        if key in comp_of_marker:
            continue
        if any(o.marker == key for o in candidates):
            issues.append({'code': 'marker-unconstrained', 'severity': 'warning', 'marker': _ref(key),
                           'message': f'Every observation of marker {key} was rejected as an outlier: it has no pose.'})
        else:
            issues.append({'code': 'marker-not-observed', 'severity': 'info', 'marker': _ref(key),
                           'message': f'No usable observation sees marker {key}.'})
    marker_images = defaultdict(set)
    image_markers = defaultdict(set)
    for o in active:
        marker_images[o.marker].add(o.image)
        image_markers[o.image].add(o.marker)
    for key, imgs in sorted(marker_images.items()):
        if len(imgs) == 1 and len(comps[comp_of_marker[key]].images) > 1:
            issues.append({'code': 'marker-single-view', 'severity': 'warning', 'marker': _ref(key),
                           'message': f'Marker {key} is seen in one image only: its pose rests on that view, its planar flip is '
                                      'unchecked and its scale factor is undetermined. Photograph it from another angle.'})
    for key, mks in sorted(image_markers.items()):
        if len(mks) == 1:
            issues.append({'code': 'image-single-marker', 'severity': 'info', 'imageId': key,
                           'message': f'Image {key} sees one usable marker: its pose rests on that one tag (and its planar flip).'})
    for key, info in sorted(scale.items()):
        if info.get('flagged'):
            issues.append({'code': 'marker-scale', 'severity': 'warning', 'marker': _ref(key),
                           'message': f"Marker {key}'s views suggest a size {info['scaleFactor']:.4f} × the one used "
                                      f"({info['scaleFactor'] * sizes[key]:.2f} mm, not {sizes[key]:g} mm; σ {info['sigma']:.4f}): "
                                      'mis-printed (printer scaling) or mis-registered. Measure its black square and set measuredSizeMm, '
                                      'or correct the inventory, and solve again.'
                                      + (' Its observations do not fit its size, so it was solved with this scale free: it does not set the '
                                         'metric scale.' if info.get('method') == 'free-scale' else '')})
    cards = {}
    for key in sorted(problem.twist_free, key=lambda k: int(k.split(':')[1])):
        w, sd = twists.get(key, 0.0), twist_sigma.get(key)
        edge = sizes[key] * scales.get(key, 1.0)
        flagged = bool(abs(w) > CARD_WARN_REL * edge and sd is not None and abs(w) > CARD_WARN_SIGMAS * sd)
        cards[key] = {'twistMm': w, 'sigmaMm': sd, 'flagged': flagged}
        if flagged:
            issues.append({'code': 'card-not-flat', 'severity': 'warning', 'marker': _ref(key),
                           'message': f'Card {key} ({sizes[key]:g} mm) is not flat: bent or twisted by about {2 * abs(w):.2g} mm across it '
                                      f'(its corners {abs(w):.2g} ± {sd:.1g} mm out of one plane). The solve modelled it, but a card that '
                                      'bends may also move between photos: reprint it on stiffer card, or stiffen or flatten it.'})
    for dup in duplicates:
        for twin in dup['twins']:
            issues.append({'code': 'duplicate-marker-id', 'severity': 'error', 'marker': _ref(dup['marker']),
                           'message': f"Marker {dup['marker']} cannot be explained by one pose: images {', '.join(twin['images'])} see it "
                                      f"at a second, consistent pose {twin['apartMm']:.0f} mm and {twin['turnedDeg']:.0f}° from the first. Two "
                                      'physical markers share this id. Those observations were left out (flagged outlier); remove or '
                                      'renumber one marker and photograph again, or keep only one in the inventory.'})
    outliers = [candidates[n] for n in np.flatnonzero(~inlier)]
    if outliers:
        issues.append({'code': 'outliers-rejected', 'severity': 'info',
                       'message': f'{len(outliers)} of {len(candidates)} observations were rejected as outliers (χ² over '
                                  f'{OUTLIER_CHI2:.1f} × the variance factor); they are flagged `outlier` and not used.'})
    for cam_id in sorted(camera_images):
        if cameras_json[cam_id]['source'] == 'exif-estimate' and cam_id not in refined:
            issues.append({'code': 'intrinsics-estimated', 'severity': 'warning',
                           'message': f'Camera {cam_id} has exif-estimate intrinsics (a guess, no calibration): the poses and the '
                                      'metric scale inherit their error. Calibrate it (cfcal intrinsics board)'
                                      + ('.' if options.refine_intrinsics else ', or solve with --refine-intrinsics if the views '
                                         'can determine them.')})
    if not converged:
        issues.append({'code': 'not-converged', 'severity': 'warning',
                       'message': 'The optimiser or the outlier rounds stopped at their limit before converging.'})
    model = run.model
    if stated_s2 > 4:
        explained = (f' The error model accounts for it: {model.tau_px:.3g} px of floor and {model.rho:.3g} × the tag’s edge on top of '
                     f'{math.sqrt(max(model.s2, 1)):.3g} × the stated σ (cfcal.solve errorModel). The outlier test, the weights and every σ '
                     'use it.' if model.active else ' The poses’ σ are scaled by it.')
        issues.append({'code': 'residuals-above-sigma', 'severity': 'warning',
                       'message': f'The residuals are {sigma:.2f} × the corners’ stated σ (variance factor {stated_s2:.2f}): the σ are '
                                  'optimistic or the model misfits (intrinsics, a bent print).' + explained})
    correlation = _outlier_correlation(candidates, inlier, final_cameras)
    found = [(k, v) for k, v in correlation.items() if v.get('correlated')]
    if found:
        where = {'radius': f'at the image’s edge (radius ≥ {CORRELATION_RADIUS:g} of the half diagonal)',
                 'size': 'on the largest tags (the top quarter by edge)'}
        parts = [f"{where[k]}: {v['rate']:.0%} rejected, against {v['restRate']:.0%} of the others" for k, v in found]
        issues.append({'code': 'outliers-correlated', 'severity': 'warning',
                       'message': 'The rejected observations concentrate ' + '; and '.join(parts) + '. The χ² test is throwing away '
                                  'the views that pin the distortion: the intrinsics are likely wrong (or the large cards are not '
                                  'flat). ' + correlated_advice(options.refine_intrinsics)})
    if options.ground and len(comps) > 1:
        issues.append({'code': 'ground-assumed-for-every-anchor', 'severity': 'info',
                       'message': '--ground-anchor declares every component’s anchor flat on the support surface.'})

    # --- write ----------------------------------------------------------------------------------------------------------
    def pose_entry(kind, key, pose):
        out = {}
        sig = pose_sigma.get((kind, key))
        if sig is not None:
            out['sigma'] = {'rotationRad': [_clean(min(v, math.pi), 12) for v in sig[0]],
                            'translationMm': [_clean(min(v, 10_000), 9) for v in sig[1]]}
        return pose.to_json(), out

    solution_components, camera_poses, marker_poses = [], [], []
    for c, comp in enumerate(comps):
        solution_components.append({'id': c, 'anchor': _ref(comp_anchor[c]), 'imageIds': list(comp.images),
                                    'markers': [_ref(k) for k in comp.markers]})
        for image_id in comp.images:
            pj, extra = pose_entry('image', image_id, wfc[image_id])
            camera_poses.append({'imageId': image_id, 'componentId': c, 'worldFromCamera': pj, **extra})
        for key in comp.markers:
            if key == comp_anchor[c]:
                entry = {**_ref(key), 'componentId': c, 'worldFromMarker': {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}}
            else:
                pj, extra = pose_entry('marker', key, wfm[key])
                entry = {**_ref(key), 'componentId': c, 'worldFromMarker': pj, **extra}
            if scale.get(key, {}).get('scaleFactor') is not None:
                entry['scaleFactor'] = _clean(min(max(scale[key]['scaleFactor'], 0.1), 10), 9)
            marker_poses.append(entry)
    camera_poses.sort(key=lambda p: p['imageId'])
    marker_poses.sort(key=lambda p: (p['family'], p['markerId']))

    overall = _stats(errors)
    doc['solution'] = {
        'solver': {'tool': 'cfcal solve', 'version': __version__, 'loss': 'huber',
                   'lossScalePx': _clean(min(max(HUBER_K * math.sqrt(variance_factor) * float(np.median([o.sigma for o in active])), 1e-9), 100), 6),
                   'refinedIntrinsics': bool(refined), **({'squarePixels': options.square_pixels} if refined else {}),
                   'iterations': min(iterations, 1_000_000), 'converged': bool(converged)},
        'gauge': {'kind': 'anchor-marker', 'ground': 'anchor-on-support' if options.ground else 'none'},
        'components': solution_components,
        'cameraPoses': camera_poses,
        'markerPoses': marker_poses,
        'residuals': {k: overall[k] for k in ('rmsPx', 'p95Px', 'maxPx', 'count') if k in overall},
        'issues': issues[:500],
    }

    # Observations: outliers flagged and unused; inliers (including re-admitted ones) used, unflagged.
    for n, o in enumerate(candidates):
        obs = doc['observations'][o.index]
        flags = [f for f in obs.get('flags', []) if f != 'outlier']
        if not inlier[n]:
            flags.append('outlier')
        if flags:
            obs['flags'] = flags
        else:
            obs.pop('flags', None)
        obs['used'] = bool(inlier[n])

    # Refined cameras.
    for key in refined:
        cam = final_cameras[key]
        sd = intrinsics_report[key]['sigma']
        cam_errors = [e for o, e in zip(active, errors) if o.camera == key]
        entry = cam.to_json(key, 'self', rmsPx=_stats(cam_errors)['rmsPx'],
                            stddev={'fx': sd['fx'], 'fy': sd['fy'], 'cx': sd['cx'], 'cy': sd['cy'],
                                    'distortion': [sd['k1'], sd['k2'], sd['p1'], sd['p2'], 0]})
        for extra in ('device', 'lensId', 'notes'):
            if extra in cameras_json[key]:
                entry[extra] = cameras_json[key][extra]
        doc['cameras'] = [entry if c['id'] == key else c for c in doc['cameras']]

    distances = {}
    for c, comp in enumerate(comps):
        for key in comp.markers:
            if key == comp_anchor[c]:
                continue
            t = wfm[key].t
            d = float(np.linalg.norm(t))
            sig = pose_sigma.get(('marker', key))
            sd = float(math.sqrt(max(t @ sig[2] @ t / max(d * d, 1e-12), 0))) if sig is not None and d > 0 else None
            distances[key] = {'componentId': c, 'distanceMm': _clean(d, 6), **({'sigmaMm': _clean(sd, 6)} if sd is not None else {})}
    weights = [(v['scaleFactor'], v['sigma']) for k, v in scale.items() if v.get('scaleFactor') is not None and not v.get('flagged') and v['sigma'] > 0]
    consistency = None
    if weights:
        lam = np.array([w[0] for w in weights])
        w = 1 / np.array([w[1] for w in weights]) ** 2
        mean = float((lam * w).sum() / w.sum())
        consistency = {'weightedMean': _clean(mean, 9), 'sigma': _clean(float(1 / math.sqrt(w.sum())), 9),
                       'chi2': _clean(float(((lam - mean) ** 2 * w).sum()), 4), 'markers': len(weights)}

    extension = {
        'settings': {'defaultSigmaPx': DEFAULT_SIGMA_PX, 'huberK': HUBER_K, 'grossGate': GROSS_GATE, 'outlierAlpha': OUTLIER_ALPHA, 'outlierChi2': _clean(OUTLIER_CHI2, 4),
                     'scaleTolerance': SCALE_TOLERANCE, 'scaleSigmas': SCALE_SIGMAS, 'maxRounds': MAX_ROUNDS,
                     'squarePixels': options.square_pixels, 'rigidCards': options.rigid_cards,
                     'twistPriorRel': TWIST_PRIOR_REL, 'cardWarnRel': CARD_WARN_REL, 'cardWarnSigmas': CARD_WARN_SIGMAS,
                     'intrinsicsLimits': {'fRel': INTRINSICS_F_REL, 'cPx': INTRINSICS_C_PX, 'revertFRel': INTRINSICS_REVERT_F_REL,
                                          'revertCRel': INTRINSICS_REVERT_C_REL, 'minImages': MIN_INTRINSICS_IMAGES}},
        'worldFrame': 'Each component’s world frame is its anchor marker’s frame: the scale is metric (from the marker sizes), '
                      'the origin and orientation are arbitrary.',
        'observations': {'candidates': len(candidates), 'inliers': int(inlier.sum()), 'outliers': int((~inlier).sum()),
                         'excluded': dict(excluded)},
        'rounds': rounds,
        'errorModel': {**model.to_json(), 'active': model.active,
                       'meaning': 'σ_eff² = max(s², 1)·σ² + floorPx² + (relativeMisfit·edge)², σ the stated cornerSigmaPx and s = '
                                  'statedSigmaFactor, fitted to the residuals (cfcal.solve.noise); used by the outlier test, the '
                                  'weights and the covariance when active, else the stated σ.'},
        'outlierCorrelation': {k: {kk: (_clean(vv, 6) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in correlation.items()},
        'varianceFactor': _clean(stated_s2, 6), 'covarianceFactor': _clean(cov_factor, 6), 'sigmaScale': _clean(sigma, 6), 'dof': int(dof),
        'residuals': {'overall': overall,
                      'images': {k: _stats(v) for k, v in sorted(by_image.items())},
                      'markers': {k: _stats(v) for k, v in sorted(by_marker.items(), key=lambda kv: int(kv[0].split(':')[1]))},
                      'components': {str(k): _stats(v) for k, v in sorted(by_comp.items())},
                      'observations': obs_records},
        'outliers': [{'imageId': o.image, 'markerId': int(o.marker.split(':')[1]),
                      'chi2': _clean(float(q_all[n]), 4) if np.isfinite(q_all[n]) else None,
                      'reason': 'duplicate-id' if int(n) in run.excluded else 'chi2'}
                     for n, o in zip(np.flatnonzero(~inlier), outliers)],
        'scale': {k: {kk: (_clean(vv, 9) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in sorted(scale.items())},
        'cards': {'meaning': 'Each card’s twist w (mm, #227): c0 and c2 w out of the card’s plane, c1 and c3 −w (a bend or twist across '
                             'it of about 2|w|), fitted with a prior of σ twistPriorRel × its edge around 0; flagged (card-not-flat) '
                             'over cardWarnRel × its edge and cardWarnSigmas σ. Absent with --rigid-cards.',
                  **{k: {kk: (_clean(vv, 6) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in cards.items()}}
                 if cards else None,
        'anchorDistances': distances,
        'duplicates': duplicates,
        'errorBudget': {
            'poses': 'sigma = √(diag((JᵀJ)⁻¹)·max(s², 1)), s² the variance factor Σr²/(m − n): the corner noise as the residuals '
                     'show it (never below the stated cornerSigmaPx), propagated, with the corners’ errors taken as independent. '
                     'A detector’s error that is shared by a tag’s corners (its edges all shifted in or out) is absorbed by the '
                     'pose and is not in sigma. '
                     + ('The intrinsics were refined, so their uncertainty is included.' if refined else
                        'The intrinsics are held fixed: their own uncertainty (cameras[].stddev) is NOT in sigma.'),
            'markerSizes': 'The scale is the marker sizes’ (measuredSizeMm, else sizeMm): a print error of x % is a scale error of x %, '
                           'not in sigma. The scale factors check the sizes against each other, not against a ruler.',
            'sizeConsistency': consistency,
            'intrinsics': {k: {'source': 'self' if k in refined else cameras_json[k]['source'],
                               'refined': k in refined, **({'sigma': intrinsics_report[k]['sigma'],
                                                            'squarePixels': options.square_pixels} if k in refined else {}),
                               # A self-calibration the views could not determine was undone: its σ is not the camera's.
                               **({'selfCalibration': 'reverted'} if k in intrinsics_report and k not in refined else {})}
                           for k in sorted(camera_images)},
        },
    }
    doc.setdefault('extensions', {})[EXTENSION] = _drop_none(extension)
    # A per-tag summary (cfcal markers, #235) of the session before this solve no longer describes it.
    doc['extensions'].pop('cfcal.markers', None)
    return {'components': len(comps), 'images': len(solved_images), 'markers': len(comp_of_marker), 'inliers': int(inlier.sum()),
            'outliers': int((~inlier).sum()), 'rmsPx': overall.get('rmsPx'), 'p95Px': overall.get('p95Px'), 'sigmaScale': sigma,
            'issues': issues, 'refined': refined}


@dataclass
class _Run:
    problem: Problem
    J: object
    lu: object
    inlier: np.ndarray
    comps: list
    comp_anchor: dict
    free_scale: list
    variance_factor: float
    s2: float
    cov_factor: float
    dof: int
    rounds: list
    iterations: int
    converged: bool
    twins: dict
    excluded: set
    candidates: list  # with the error model's σ
    model: noise.ErrorModel
    stated_s2: float  # Σr²/(m − n) whitened by the stated σ: what `residuals-above-sigma` and sigmaScale report
    twist: bool  # each card's twist free (#227)


def _effective(stated: list[Observation], model: noise.ErrorModel, edge: np.ndarray) -> list[Observation]:
    """The observations with the error model's σ (cfcal.solve.noise); the stated ones while it is inactive."""
    if not model.active:
        return list(stated)
    sig = model.sigma([o.sigma for o in stated], edge)
    return [dataclasses.replace(o, sigma=float(v)) for o, v in zip(stated, sig)]


def _twist_prior(markers, sizes, scales, twist: bool) -> dict | None:
    """Each card's twist prior σ (mm), TWIST_PRIOR_REL × its edge; None with rigid cards."""
    if not twist:
        return None
    return {m: TWIST_PRIOR_REL * sizes[m] * scales.get(m, 1.0) for m in markers}


def _run(candidates, ippes, cameras, sizes, anchor_key, refine, square: bool = True, twist: bool = True) -> _Run:
    """The rounds (stage 2) and the final polish (stage 3), with the intrinsics of `refine` free throughout (fx = fy with
    `square`) and, with `twist`, each card's twist (#227)."""
    stated = list(candidates)
    edge = noise.edges(np.array([o.corners for o in stated]))
    model = noise.ErrorModel()
    cams = dict(cameras)
    initialiser = Initialiser(candidates, ippes, cams, sizes)
    inlier = np.ones(len(candidates), dtype=bool)
    solved_inlier = inlier
    wfc: dict[str, Pose] = {}
    wfm: dict[str, Pose] = {}
    anchors_prev: set[str] = set()
    variance_factor = 1.0
    free_scale: list[str] = []  # markers whose size the views contradict: solved with a free scale, flagged
    scales: dict[str, float] = {}
    twists: dict[str, float] = {}  # each card's twist (mm), carried from round to round
    twins: dict[str, dict] = {}  # markers whose id two physical markers share
    dropped_anchors: set[str] = set()  # default anchors that lost most of their observations: not chosen again
    excluded: set[int] = set()  # the twins' observations, kept out
    restarts = 0
    rounds = []
    iterations = 0
    converged = True
    round_ = 0
    while round_ < MAX_ROUNDS + restarts:
        round_ += 1
        candidates = _effective(stated, model, edge)
        active = [candidates[n] for n in np.flatnonzero(inlier)]
        active_index = np.flatnonzero(inlier)
        comps = components(active)
        anchors, init_records = [], []
        new_wfc, new_wfm = {}, {}
        initialiser.cameras = cams
        initialiser.scales = dict(scales)
        for comp in comps:
            if anchor_key in comp.markers:
                anchor = anchor_key
            else:
                kept = [m for m in comp.markers if m in anchors_prev]
                anchor = kept[0] if len(kept) == 1 else default_anchor(comp, active, avoid=set(twins) | dropped_anchors)
            anchors.append(anchor)
            start = (wfc, wfm) if wfc and anchor in anchors_prev else None
            ci, cm, record = initialiser.run(Component(comp.images, comp.markers, [int(active_index[n]) for n in comp.observations]),
                                             anchor, start)
            new_wfc.update(ci)
            new_wfm.update(cm)
            init_records.append(record)
        # Gross errors (an observation of another physical marker, a wrong id) at the initial poses sit this adjustment out:
        # Huber bounds their pull but does not remove it, and against a marker's few good views a few gross ones can drag
        # it. The χ² test after the adjustment decides, as for every observation, whether they come back.
        gate = Problem(active, cams, sizes, new_wfc, new_wfm, [], [], scales=scales, twists=twists).whitened()
        scale0 = max(1.4826 * float(np.median(np.abs(gate))), 1e-12)
        rms0 = np.sqrt((gate ** 2).mean(axis=(1, 2)))
        gross = rms0 > GROSS_GATE * scale0
        if gross.all():
            gross[:] = False
        fit = [o for o, g in zip(active, gross) if not g]
        fitted = np.zeros(len(candidates), dtype=bool)  # the observations this round's poses are solved from
        fitted[active_index[~gross]] = True
        problem = Problem(fit, cams, sizes, new_wfc, new_wfm, list(new_wfc), [m for m in new_wfm if m not in anchors], refine,
                          scale_markers=[m for m in free_scale if m in new_wfm], scales=scales, square_pixels=square,
                          twist_prior=_twist_prior(new_wfm, sizes, scales, twist), twists=twists)
        result = problem.optimize(loss='huber', f_scale=HUBER_K * math.sqrt(variance_factor), max_nfev=200)
        # Nodes that only gross observations saw keep their initial poses (the χ² test then rejects those observations).
        problem.world_from_camera = {**new_wfc, **problem.world_from_camera}
        problem.world_from_marker = {**new_wfm, **problem.world_from_marker}
        scales.update(problem.scales)
        twists.update(problem.twists)
        cams = dict(problem.cameras)
        if result is not None:
            iterations += result.nfev
        # Only the last round's adjustment counts: an earlier round's (round 1 starts from the initial poses, and its IRLS
        # may hit its step limit) merely proposes the inliers the next round re-tests and re-solves from.
        converged = result is None or result.converged
        wfc, wfm = problem.world_from_camera, problem.world_from_marker
        r = problem.whitened()
        # The error model (#212): what the residuals of the observations this round was solved from say each corner σ is. The
        # χ² test below, the next round's weights and the final covariance use it; a global gate on the stated σ alone rejects
        # the large, peripheral tags first (cfcal.solve.noise).
        fit_index = active_index[~gross]
        r_px = r / problem.w[:, None, None]
        model = noise.fit((r_px ** 2).sum(axis=(1, 2)), np.array([stated[n].sigma for n in fit_index]), edge[fit_index], OUTLIER_CHI2)
        candidates = _effective(stated, model, edge)
        r = r_px / np.array([candidates[n].sigma for n in fit_index])[:, None, None]
        variance_factor = max((1.4826 * float(np.median(np.abs(r)))) ** 2, 1e-12)
        q = _chi2_all(candidates, cams, sizes, wfc, wfm, comps, scales, twists)
        new_inlier = q <= OUTLIER_CHI2 * variance_factor
        new_inlier[list(excluded)] = False
        # A marker with rejected observations in two or more images may be two physical markers with one id.
        comp_of = {}
        for c, comp in enumerate(comps):
            comp_of.update({('i', i): c for i in comp.images})
            comp_of.update({('m', m): c for m in comp.markers})
        found_twins = []
        for key in sorted({o.marker for o in candidates}):
            by_comp = defaultdict(list)  # a marker that lost every observation is in no component: group by its images'
            for n, o in enumerate(candidates):
                if o.marker == key and o.image in wfc and n not in excluded:
                    by_comp[comp_of.get(('i', o.image))].append(n)
            for c, mine in by_comp.items():
                if c is None or len({candidates[n].image for n in mine if not new_inlier[n]}) < 2:
                    continue
                in_comp = comp_of.get(('m', key)) == c
                twin = _twin_test(key, mine, candidates, ippes, wfc, wfm[key] if in_comp else None, sizes[key],
                                  in_comp and key in anchors)
                if twin is not None and not twin['observations'] <= excluded:
                    if key in twins:
                        twins[key]['observations'] |= twin['observations']
                        twins[key]['twins'] += twin['twins']
                    else:
                        twins[key] = twin
                    excluded |= twin['observations']
                    found_twins.append(key)
                    break
        # A card that loses most of its observations may have been posed on the wrong planar branch: a twisted card's two IPPE
        # branches fit a near-frontal view about equally, the initialisation scores them as if it were flat, and the adjustment
        # does not undo a wrong one (#227). Its pose and twist are fitted again from each of its views' branches, the cameras
        # held; if one then explains most of its observations, it is taken and they are inliers again.
        reposed = []
        if twist:
            for key in sorted({o.marker for o in candidates}):
                if key in anchors or key in twins or key in free_scale or key not in wfm:
                    continue
                mine = [n for n, o in enumerate(candidates) if o.marker == key and o.image in wfc and n not in excluded]
                if len({candidates[n].image for n in mine}) < 2 or np.mean(~new_inlier[mine]) <= 0.5:
                    continue
                found = _repose_test(key, mine, candidates, ippes, cams, sizes, wfc, wfm, variance_factor, scales, twists)
                if found is not None:
                    reposed.append(key)
                    wfm[key], twists[key] = found['pose'], found['twist']
                    new_inlier[[n for n, ok in zip(mine, found['inlier']) if ok]] = True
        # A marker that loses most of its observations may be mis-sized rather than wrongly seen: if a free scale explains
        # them, it stays in the solve with that scale (so its size no longer sets the metric scale) and is flagged.
        sized = []
        for key in sorted({o.marker for o in candidates}):
            if key in free_scale or key in twins or key not in wfm:
                continue
            mine = [n for n, o in enumerate(candidates) if o.marker == key and o.image in wfc]
            if len({candidates[n].image for n in mine}) < 2 or np.mean(~new_inlier[mine]) < 0.5:
                continue
            test = _size_test(key, [candidates[n] for n in mine], cams, sizes, wfc, wfm, key in anchors, variance_factor, twists)
            if test is not None:
                sized.append(key)
                free_scale.append(key)
                scales[key] = test['scale']
                if key not in anchors:
                    wfm[key] = test['pose']
        # An anchor whose own observations the χ² test rejects (most of them, in two or more images) leaves the world frame on
        # what is left of it, and the poses were built out from it: a twisted anchor card's IPPE branches fit its views about
        # equally, and a wrong start there is not undone by the adjustment (#227). Start again from another anchor; a named
        # --anchor is kept. With rigid cards (--rigid-cards) the rounds are as before #227.
        lost = []
        for key in anchors if twist else ():
            mine = [n for n, o in enumerate(candidates) if o.marker == key and n not in excluded]
            if (key != anchor_key and key not in dropped_anchors and len({candidates[n].image for n in mine}) >= 2
                    and np.mean(~new_inlier[mine]) > 0.5):
                lost.append(key)
        dropped_anchors |= set(lost)
        restart = bool((found_twins or sized or lost) and restarts < MAX_RESTARTS)
        rounds.append({'round': round_, 'components': len(comps), 'inliers': int(inlier.sum()), 'errorModel': model.to_json(),
                       'grossGated': int(gross.sum()), 'robustScale': _clean(math.sqrt(variance_factor), 6), 'nfev': result.nfev if result is not None else 0,
                       'irlsSteps': result.steps if result is not None else 0, 'freeScale': sized, 'refined': list(refine),
                       'duplicateIds': found_twins, 'anchorsRejected': lost, 'reposed': reposed, 'restart': restart,
                       'init': init_records})
        anchors_prev = set(anchors)
        if restart:
            # Poses built through a twin or a wrong size may have dragged other observations out: start again from every
            # observation not excluded, initialised afresh, with what was learnt (the twins left out, the free scales).
            restarts += 1
            inlier = np.ones(len(candidates), dtype=bool)
            inlier[list(excluded)] = False
            wfc, wfm, anchors_prev = {}, {}, set()
            twists = {}
            continue
        if np.array_equal(new_inlier, inlier):
            break
        if not new_inlier.any():
            raise SolveError('Every observation was rejected as an outlier: the observations do not fit one scene.')
        solved_inlier, inlier = fitted, new_inlier
    else:
        # The rounds did not settle: keep the observations the poses were solved from (the last adjustment's, without the
        # gross ones it left out), not the untried set the last χ² test proposed. Leaving gross ones out may split a
        # component: the part without an anchor is re-expressed in its own anchor's frame below.
        converged = False
        inlier = solved_inlier

    candidates = _effective(stated, model, edge)
    active = [candidates[n] for n in np.flatnonzero(inlier)]
    comps = components(active)
    comp_anchor = {}
    for c, comp in enumerate(comps):
        found = [m for m in comp.markers if m in anchors_prev]
        comp_anchor[c] = found[0] if found else default_anchor(comp, active, avoid=set(twins) | dropped_anchors)
        # The world frame is the anchor's frame, so the anchor is held at exactly the identity: re-express the component
        # in it (a no-op when the anchor was the one the rounds held fixed).
        to_anchor = wfm[comp_anchor[c]].inverse()
        if not to_anchor.almost_equal(Pose.identity()):
            for i in comp.images:
                wfc[i] = to_anchor @ wfc[i]
            for m in comp.markers:
                wfm[m] = to_anchor @ wfm[m]
        wfm[comp_anchor[c]] = Pose.identity()
    anchors = set(comp_anchor.values())
    # Only the nodes the final observations reach are posed (a node seen only by observations left out has none).
    wfc = {i: wfc[i] for comp in comps for i in comp.images}
    wfm = {m: wfm[m] for comp in comps for m in comp.markers}
    problem = Problem(active, cams, sizes, wfc, wfm, list(wfc), [m for m in wfm if m not in anchors], refine,
                      scale_markers=[m for m in free_scale if m in wfm], scales=scales, square_pixels=square,
                      twist_prior=_twist_prior(wfm, sizes, scales, twist), twists=twists)
    result = problem.optimize(loss='linear', max_nfev=200)
    if result is not None:
        iterations += result.nfev
        converged &= result.converged
    r = problem.whitened()
    prior = problem.prior_residuals()  # the twists' prior rows: one residual and one parameter each
    dof = r.size + prior.size - problem.n_params
    s2 = float(((r ** 2).sum() + (prior ** 2).sum()) / dof) if dof > 0 else 1.0
    stated_w = 1.0 / np.array([stated[n].sigma for n in np.flatnonzero(inlier)])
    r_stated = r / problem.w[:, None, None] * stated_w[:, None, None]
    stated_s2 = float(((r_stated ** 2).sum() + (prior ** 2).sum()) / dof) if dof > 0 else 1.0
    # The covariance's scale. Residuals show only the part of the corner error the model cannot absorb: a uniform bias of
    # a tag's edges is absorbed by its depth. So a variance factor under 1 is not taken as evidence that the corners are
    # better than their stated σ; one over 1 (σ optimistic, or a misfit) inflates every σ.
    cov_factor = max(s2, 1.0)
    J, lu = problem.normal_factor()
    return _Run(problem, J, lu, inlier, comps, comp_anchor, free_scale, variance_factor, s2, cov_factor, int(dof), rounds,
                iterations, converged, twins, excluded, candidates, model, stated_s2, twist)


def correlated_advice(refined: bool) -> str:
    """The remedy `outliers-correlated` ends with (#232): --refine-intrinsics only when the solve did not already run with it."""
    if refined:
        return ('The intrinsics were already refined in this solve (--refine-intrinsics) and still do not fit the whole frame: '
                'calibrate the camera with a board (cfcal intrinsics board) or apply a saved profile, and solve again.')
    return ('Calibrate with a board (cfcal intrinsics board) or a profile; with an EXIF estimate, solve with '
            '--refine-intrinsics.')


def _outlier_correlation(candidates: list[Observation], inlier: np.ndarray, cameras: dict[str, Camera]) -> dict:
    """Whether the rejections correlate with the image radius or the tag's size (the `outliers-correlated` test)."""
    if len(candidates) == 0:
        return {}
    corners = np.array([o.corners for o in candidates])
    centre = corners.mean(axis=1)
    radius = np.array([math.hypot(c[0] - cameras[o.camera].cx, c[1] - cameras[o.camera].cy)
                       / (math.hypot(cameras[o.camera].width, cameras[o.camera].height) / 2) for o, c in zip(candidates, centre)])
    edge = noise.edges(corners)
    rejected = ~np.asarray(inlier, dtype=bool)
    out = {}
    for key, group in (('radius', radius >= CORRELATION_RADIUS), ('size', edge >= np.quantile(edge, CORRELATION_SIZE_QUANTILE))):
        n_g, n_r = int(group.sum()), int((~group).sum())
        if n_g < CORRELATION_MIN or n_r < CORRELATION_MIN:
            out[key] = {'observations': n_g, 'note': 'too few observations in a group to test'}
            continue
        k_g, k_r = int(rejected[group].sum()), int(rejected[~group].sum())
        rate, rest = k_g / n_g, k_r / n_r
        p = float(fisher_exact([[k_g, n_g - k_g], [k_r, n_r - k_r]], alternative='greater')[1])
        out[key] = {'observations': n_g, 'rejected': k_g, 'rate': rate, 'restObservations': n_r, 'restRejected': k_r,
                    'restRate': rest, 'p': p,
                    'correlated': bool(rate >= CORRELATION_RATIO * rest and rate - rest >= CORRELATION_EXCESS and p < CORRELATION_P)}
    if 'size' in out:
        out['size']['minEdgePx'] = float(np.quantile(edge, CORRELATION_SIZE_QUANTILE))
    return out


def _drop_none(value):
    if isinstance(value, dict):
        return {k: _drop_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_drop_none(v) for v in value]
    return value


def _chi2_all(candidates, cameras, sizes, wfc, wfm, comps, scales=None, twists=None) -> np.ndarray:
    """Each candidate's χ² (Σ of its 8 squared whitened residuals) at the poses; ∞ when its image or marker has no pose, or
    they are in different components (nothing relates their frames)."""
    comp_of = {}
    for c, comp in enumerate(comps):
        for i in comp.images:
            comp_of[('i', i)] = c
        for m in comp.markers:
            comp_of[('m', m)] = c
    q = np.full(len(candidates), np.inf)
    ok = [n for n, o in enumerate(candidates) if o.image in wfc and o.marker in wfm
          and comp_of.get(('i', o.image)) is not None and comp_of.get(('i', o.image)) == comp_of.get(('m', o.marker))]
    if ok:
        sub = [candidates[n] for n in ok]
        problem = Problem(sub, cameras, sizes, wfc, wfm, [], [], scales=scales, twists=twists)
        r = problem.whitened()
        q[ok] = (r ** 2).sum(axis=(1, 2))
    return q


def _size_test(key, mine, cameras, sizes, wfc, wfm, is_anchor, variance_factor, twists=None) -> dict | None:
    """Whether a free scale explains a marker's rejected observations: its pose (unless it is the anchor) and λ fitted to all
    of them with the cameras held. Yes when most then pass the χ² test and λ is off by more than the scale tolerance and 3σ."""
    problem = Problem(mine, cameras, sizes, wfc, wfm, [], [] if is_anchor else [key], scale_markers=[key], twists=twists)
    problem.optimize(loss='huber', f_scale=HUBER_K * math.sqrt(variance_factor), max_nfev=60)
    q = (problem.whitened() ** 2).sum(axis=(1, 2))
    lam = problem.scales[key]
    J, lu = problem.normal_factor()
    if lu is None:
        return None
    (_, col, _), = problem.blocks('scale')
    sigma = math.sqrt(max(float(lu.solve(np.eye(problem.n_params)[:, col])[col]) * variance_factor, 0.0))
    if np.mean(q <= OUTLIER_CHI2 * variance_factor) < 0.5:
        return None
    if abs(lam - 1) <= SCALE_TOLERANCE or abs(lam - 1) <= SCALE_SIGMAS * sigma:
        return None
    return {'scale': float(lam), 'sigma': sigma, 'pose': problem.world_from_marker[key]}


#: The re-pose test (#227) tries at most this many distinct branch proposals, distinct when this far apart (as the twin test's).
REPOSE_PROPOSALS = 8


def _repose_test(key, mine, candidates, ippes, cameras, sizes, wfc, wfm, variance_factor, scales, twists) -> dict | None:
    """Whether another planar branch explains a card's rejected observations: its pose and twist fitted to all of them, the
    cameras held, from each distinct proposal of its views (both IPPE branches, through their solved cameras) and from its
    current pose. Yes when the best fit passes the χ² test for most of them (the current pose passes fewer: it lost most)."""
    size = sizes[key] * scales.get(key, 1.0)
    obs = [candidates[n] for n in mine]
    proposals = [wfm[key]]
    for n in mine:
        for P in ippes[n].poses:
            Q = wfc[candidates[n].image] @ Pose(P.R, P.t * scales.get(key, 1.0))
            if all(np.linalg.norm(Q.t - R.t) > CLUSTER_SIZE_REL * size or math.degrees(_rotation_angle(Q.R @ R.R.T)) > CLUSTER_DEG
                   for R in proposals):
                proposals.append(Q)
    gate = OUTLIER_CHI2 * variance_factor
    best = None
    for start in proposals[:REPOSE_PROPOSALS + 1]:
        problem = Problem(obs, cameras, sizes, wfc, {**wfm, key: start}, [], [key], scales=scales,
                          twist_prior={key: TWIST_PRIOR_REL * size}, twists={key: twists.get(key, 0.0)})
        problem.optimize(loss='huber', f_scale=HUBER_K * math.sqrt(variance_factor), max_nfev=60)
        q = (problem.whitened() ** 2).sum(axis=(1, 2))
        score = (int((q <= gate).sum()), -float(np.minimum(q, 10 * gate).sum()))
        if best is None or score > best[0]:
            best = (score, problem.world_from_marker[key], problem.twists[key], q <= gate)
    (passing, _), pose, w, inlier = best
    if passing <= len(obs) / 2:
        return None
    return {'pose': pose, 'twist': float(w), 'inlier': inlier}


def _scale_factors(problem: Problem, J, lu, r, s2, active, cameras, sizes, anchors, refine, square=True, free_scale=(),
                   scale_sigma=None, twist: bool = True) -> dict:
    """Per marker, the free scale λ the views suggest (the size they imply over the size used), with every pose (and the
    refined intrinsics) free with it: one Gauss–Newton step from the solution (where Jᵀr = 0),
        δλ = −jᵀr / (jᵀj − (Jᵀj)ᵀ(JᵀJ)⁻¹(Jᵀj)),  σ_λ² = s² / (the same denominator),
    then, when |δλ| > 0.2 %, a full re-solve with λ free for that marker."""
    out = {}
    if lu is None:
        return out
    dl = problem.scale_derivatives()  # (n, 4, 2)
    prior = problem.prior_residuals()  # J's last rows: the twists' priors, which λ does not touch
    markers = sorted({o.marker for o in active}, key=lambda k: int(k.split(':')[1]))
    rows = np.arange(len(active))
    for key in markers:
        mask = np.array([o.marker == key for o in active])
        if key in free_scale:
            out[key] = {'scaleFactor': float(problem.scales[key]), 'sigma': float((scale_sigma or {}).get(key, 0.0)), 'method': 'free-scale',
                        'flagged': True, 'images': int(len({active[n].image for n in rows[mask]}))}
            continue
        j = np.zeros_like(r)
        j[mask] = dl[mask]
        j = np.concatenate([j.ravel(), np.zeros(prior.size)])
        b = J.T @ j
        denominator = float(j @ j - b @ lu.solve(b))
        if not np.isfinite(denominator) or denominator <= 1e-9 * max(float(j @ j), 1e-300):
            out[key] = {'scaleFactor': None, 'note': 'undetermined: the views do not separate this marker’s size from its distance'}
            continue
        delta = -float(j @ np.concatenate([r.ravel(), prior])) / denominator
        sigma = math.sqrt(s2 / denominator)
        lam, method = 1 + delta, 'gauss-newton'
        if abs(delta) > 0.002:
            sub = Problem(active, cameras, sizes, problem.world_from_camera, problem.world_from_marker, list(problem.world_from_camera),
                          [m for m in problem.world_from_marker if m not in anchors], refine, scale_markers=[*free_scale, key],
                          scales={**problem.scales, key: lam}, square_pixels=square,
                          twist_prior=_twist_prior(problem.world_from_marker, sizes, problem.scales, twist) if problem.twist_free else None,
                          twists=problem.twists)
            sub.optimize(loss='linear', max_nfev=100)
            lam, method = sub.scales[key], 'refit'
        flagged = abs(lam - 1) > SCALE_TOLERANCE and abs(lam - 1) > SCALE_SIGMAS * sigma
        out[key] = {'scaleFactor': float(lam), 'sigma': float(sigma), 'method': method, 'flagged': bool(flagged),
                    'images': int(len({active[n].image for n in rows[mask]}))}
    return out


#: Two single-view poses of a marker are one cluster when within this fraction of its size and this angle of each other.
CLUSTER_SIZE_REL = 0.2
CLUSTER_DEG = 10.0


def _twin_test(key, mine, candidates, ippes, wfc, current: Pose, size: float, is_anchor: bool) -> dict | None:
    """Whether a marker's observations show two physical markers with one id. Every observation, mapped through its image's
    solved pose, proposes the marker's pose (both IPPE branches); proposals are clustered greedily (each cluster the largest
    set of observations with a proposal within CLUSTER_SIZE_REL × size and CLUSTER_DEG of one proposal), clusters seen from
    fewer than two images are dropped. Two clusters further apart than DUPLICATE_APART × size or DUPLICATE_TURN_DEG are two
    markers: the main one (the largest; for the anchor, the one at the identity) keeps the id."""
    props = [(n, wfc[candidates[n].image] @ p) for n in mine for p in ippes[n].poses]
    remaining = set(mine)
    clusters = []
    while remaining:
        best = None
        for n, P in props:
            if n not in remaining:
                continue
            support = {m for m, Q in props if m in remaining and np.linalg.norm(Q.t - P.t) <= CLUSTER_SIZE_REL * size
                       and math.degrees(_rotation_angle(Q.R @ P.R.T)) <= CLUSTER_DEG}
            if best is None or len(support) > len(best[0]):
                best = (support, P)
        if best is None or len({candidates[n].image for n in best[0]}) < 2:
            break
        clusters.append(best)
        remaining -= best[0]
    if len(clusters) < 2:
        return None
    if is_anchor:
        main = min(range(len(clusters)), key=lambda c: np.linalg.norm(clusters[c][1].t - current.t))
    else:
        main = 0
    main_pose = clusters[main][1]
    twins = []
    for c, (members, P) in enumerate(clusters):
        if c == main:
            continue
        apart = float(np.linalg.norm(P.t - main_pose.t))
        turned = math.degrees(_rotation_angle(P.R @ main_pose.R.T))
        if apart > DUPLICATE_APART * size or turned > DUPLICATE_TURN_DEG:
            twins.append((members, P, apart, turned))
    if not twins:
        return None
    excluded = set().union(*(t[0] for t in twins))
    return {'marker': key, 'mainPose': main_pose, 'observations': excluded,
            'twins': [{'images': sorted({candidates[n].image for n in members}), 'observations': len(members),
                       'apartMm': _clean(apart, 3), 'turnedDeg': _clean(turned, 3), 'pose': P.to_json(9)}
                      for members, P, apart, turned in twins]}
