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
