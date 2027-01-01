"""Test helpers for cfcal solve: run it on a synth scene's observations and compare it with the scene's ground truth."""
from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field

import numpy as np

from cfcal.solve import Options, solve
from cfcal.synth import generate, resolve_spec
from cfcal.transforms import Pose, matrix_to_rotvec


def scene(preset: str, seed: int, **override) -> dict:
    """A synth scene's ground-truth session (observations only for the phone presets)."""
    return generate(resolve_spec(preset, override or None), seed, preset).session


def strip(truth: dict) -> dict:
    """What a solver gets: the session without solution, reconstruction or synth's ground truth."""
    doc = copy.deepcopy(truth)
    for key in ('solution', 'reconstruction'):
        doc.pop(key, None)
    doc['extensions'] = {}
    return doc


@dataclass
class Comparison:
    doc: dict
    summary: dict
    marker_t: dict = field(default_factory=dict)  # key → translation error (mm)
    marker_r: dict = field(default_factory=dict)  # key → rotation error (deg)
    marker_z: dict = field(default_factory=dict)  # key → errors over σ, 6 per pose (rotation x, y, z, translation x, y, z)
    camera_t: dict = field(default_factory=dict)
    camera_r: dict = field(default_factory=dict)
    camera_z: dict = field(default_factory=dict)
    distance_rel: list = field(default_factory=list)  # (key a, key b, relative error) for every marker pair of a component
    edge_px: dict = field(default_factory=dict)  # marker → median edge (px) over its observations
    distance_mm: dict = field(default_factory=dict)  # marker → median camera distance (mm)
    size_mm: dict = field(default_factory=dict)

    @property
    def z_all(self) -> np.ndarray:
        return np.concatenate([np.ravel(list(self.marker_z.values())), np.ravel(list(self.camera_z.values()))])


def solve_and_compare(truth: dict, options: Options | None = None, doc: dict | None = None) -> Comparison:
    doc = strip(truth) if doc is None else doc
    summary = solve(doc, options)
    synth = truth['extensions']['cfcal.synth']
    scene_marker = {m['markerId']: Pose.from_json(m['sceneFromMarker']) for m in synth['markers']}
    scene_camera = {i['imageId']: Pose.from_json(i['sceneFromCamera']) for i in synth['images']}
    sol = doc['solution']
    out = Comparison(doc, summary)
    anchors = {c['id']: c['anchor']['markerId'] for c in sol['components']}
    for o in truth['observations']:
        out.edge_px.setdefault(o['markerId'], []).append(o['edgePx'])
        out.distance_mm.setdefault(o['markerId'], []).append(
            float(np.linalg.norm(scene_camera[o['imageId']].t - scene_marker[o['markerId']].t)))
    out.edge_px = {k: float(np.median(v)) for k, v in out.edge_px.items()}
    out.distance_mm = {k: float(np.median(v)) for k, v in out.distance_mm.items()}
    out.size_mm = {m['id']: m['sizeMm'] for m in truth['markers']}

    def compare(est: Pose, true: Pose, sigma: dict | None):
        dt = est.t - true.t
        dr = matrix_to_rotvec(est.R @ true.R.T)  # R̂ = exp([δ]×)·R: δ about the world axes, as sigma
        z = None
        if sigma:
            z = np.concatenate([dr / np.asarray(sigma['rotationRad']), dt / np.asarray(sigma['translationMm'])])
        return float(np.linalg.norm(dt)), float(np.degrees(np.linalg.norm(dr))), z

    marker_world = {}
    for p in sol['markerPoses']:
        world_from_scene = scene_marker[anchors[p['componentId']]].inverse()
        true = world_from_scene @ scene_marker[p['markerId']]
        est = Pose.from_json(p['worldFromMarker'])
        marker_world[p['markerId']] = (p['componentId'], est, true)
        if p['markerId'] == anchors[p['componentId']]:
            continue
        t, r, z = compare(est, true, p.get('sigma'))
        out.marker_t[p['markerId']], out.marker_r[p['markerId']] = t, r
        if z is not None:
            out.marker_z[p['markerId']] = z
    for p in sol['cameraPoses']:
        world_from_scene = scene_marker[anchors[p['componentId']]].inverse()
        t, r, z = compare(Pose.from_json(p['worldFromCamera']), world_from_scene @ scene_camera[p['imageId']], p.get('sigma'))
        out.camera_t[p['imageId']], out.camera_r[p['imageId']] = t, r
        if z is not None:
            out.camera_z[p['imageId']] = z
    for (a, (ca, ea, ta)), (b, (cb, eb, tb)) in itertools.combinations(sorted(marker_world.items()), 2):
        if ca != cb:
            continue
        true = np.linalg.norm(ta.t - tb.t)
        out.distance_rel.append((a, b, float((np.linalg.norm(ea.t - eb.t) - true) / true)))
    return out


#: The thresholds of #189's "known configurations": for 100 mm tags at 0.5–1.5 m (a median camera distance of 1 m), at the
#: default corner noise (σ 0.25 px on a 4032 × 3024 phone image).
TRANSLATION_MM = 0.5
ROTATION_DEG = 0.1
DISTANCE_REL = 0.002
REFERENCE_SIZE_MM = 100.0
REFERENCE_DISTANCE_MM = 1000.0


def allowance(size_mm: float, distance_mm: float) -> float:
    """The tag-size and distance rule: a tag's pose error grows as its image shrinks, i.e. as distance / size (its edge in
    pixels is f·s/z). A marker gets the reference thresholds × max(1, (100 mm / s) · (z / 1 m)), z its median camera distance;
    bigger or nearer tags are not given tighter thresholds."""
    return max(1.0, (REFERENCE_SIZE_MM / size_mm) * (distance_mm / REFERENCE_DISTANCE_MM))


#: The first real-photo trial as a synthetic scene (#212, #216): 25 portrait 1200 × 1600 photos (WhatsApp's size), a 23 mm
#: equivalent lens (f 1070 px) with the trial's distortion, ten 30 mm cards flat on the support and seven 50 mm cards on soft
#: supports (up to 25 mm high, tilted up to 12°). The corners' error is a real photo's (spec.cornerErrors): the stated σ is cfcal
#: detect's model (0.04 px at a 30 px edge, ∝ 1/√edge), the corners also carry an unstated 0.15 px floor (the trial's clean
#: 30 mm tags fitted to 0.14 px: JPEG q≈61, print grain) and every card is twisted by up to ±0.4 mm (not flat).
TRIAL_LIKE = {
    'image': {'width': 1200, 'height': 1600},
    'camera': {'focalPx': 1070, 'principalOffsetPx': [-10.5, -31.0], 'distortion': [0.066, -0.051, -0.0035, -0.0003, 0.0]},
    'markers': [{'layout': 'plane', 'count': 10, 'sizesMm': [30], 'radiusMm': [70, 230]},
                {'layout': 'scattered', 'count': 7, 'sizesMm': [50], 'radiusMm': [120, 300], 'heightMm': [0, 25], 'maxTiltDeg': 12}],
    'object': {'shape': 'box', 'sizeMm': [60, 50, 120], 'radiusMm': 30, 'heightMm': 60, 'facets': 48},
    'cameras': {'count': 25, 'radiusMm': [300, 800], 'heightMm': [250, 650], 'jitterMm': 0, 'rollDeg': 15, 'arcDeg': 300,
                'targetMm': [0, 0, 20]},
    'observations': {'render': False, 'cornerNoisePx': 0.04, 'outliers': {'fraction': 0.0, 'shiftPx': [1, 7]}, 'maxDistanceMm': 0},
    'cornerErrors': {'statedSigma': 'detect', 'floorPx': 0.15, 'warpMm': 0.4},
}
#: The trial's start: no EXIF, so cfcal detect's 26 mm-equivalent default (12 % off), the centre, no distortion.
TRIAL_START_FOCAL_PX = 1201.85


def trial_like(seed: int) -> tuple[dict, dict]:
    """The trial-like scene's ground truth and what the solver gets: the camera reset to the trial's start."""
    truth = scene('ring', seed, **copy.deepcopy(TRIAL_LIKE))
    doc = strip(truth)
    cam = doc['cameras'][0]
    cam.update(fx=TRIAL_START_FOCAL_PX, fy=TRIAL_START_FOCAL_PX, cx=(cam['width'] - 1) / 2, cy=(cam['height'] - 1) / 2,
               distortion=[0, 0, 0, 0, 0], source='exif-estimate')
    return truth, doc


def rejection_by(doc: dict, camera: dict) -> dict:
    """The rejection rate of the observations at radius ≥ 0.5 of the half diagonal (from camera's principal point) and of the
    others, and of the top quarter by edge and the others."""
    half = float(np.hypot(camera['width'], camera['height'])) / 2
    rows = []
    for o in doc['observations']:
        c = np.asarray(o['corners'], dtype=float)
        m = c.mean(axis=0)
        rows.append((float(np.hypot(m[0] - camera['cx'], m[1] - camera['cy'])) / half,
                     float(np.mean(np.linalg.norm(c - np.roll(c, -1, axis=0), axis=1))), 'outlier' in o.get('flags', [])))
    r, e, bad = (np.array(v) for v in zip(*rows))
    big = e >= np.quantile(e, 0.75)
    return {'outer': float(bad[r >= 0.5].mean()), 'inner': float(bad[r < 0.5].mean()),
            'large': float(bad[big].mean()), 'small': float(bad[~big].mean()), 'overall': float(bad.mean())}


#: Cards at mixed heights and angles, as the owner places them (#181, #227): the trial-like scene's camera and shoot, with ten
#: 30 mm and seven 50 mm cards propped up to 60 and 100 mm high and tilted up to 40° and 60°, none assumed flat on the support.
#: The stated σ is right (cfcal detect's model, no floor), so that what is left is the cards' own shape (spec.cornerErrors
#: warpMm, bendMm), set per test.
PROPPED = {**copy.deepcopy(TRIAL_LIKE),
           'markers': [{'layout': 'scattered', 'count': 10, 'sizesMm': [30], 'radiusMm': [70, 230], 'heightMm': [0, 60], 'maxTiltDeg': 40},
                       {'layout': 'scattered', 'count': 7, 'sizesMm': [50], 'radiusMm': [120, 300], 'heightMm': [0, 100], 'maxTiltDeg': 60}],
           'observations': {**TRIAL_LIKE['observations'], 'cornerNoisePx': 0.1},
           'cornerErrors': {'statedSigma': 'detect', 'floorPx': 0.0, 'warpMm': 0, 'bendMm': 0}}


def propped(seed: int, warp_mm: float = 0.0, bend_mm: float = 0.0) -> dict:
    """The propped-cards scene's ground truth, its cards twisted by up to ±warp_mm and bent by up to ±bend_mm."""
    spec = copy.deepcopy(PROPPED)
    spec['cornerErrors'].update(warpMm=warp_mm, bendMm=bend_mm)
    return scene('ring', seed, **spec)
