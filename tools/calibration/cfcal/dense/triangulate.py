"""The independent scale check: the marker corners triangulated in the aligned model (#190, task 3; input to #192).

Each corner c0..c3 of each marker is triangulated from every observation of it (in images of the model), through the model's
own camera poses and intrinsics, with nothing from the marker solution: a linear (DLT) estimate on undistorted rays, then
Gauss–Newton on the reprojection error. The four edges of the triangulated square, against the printed size, test the
model's metric scale; the RMS against the solution's marker corners tests the alignment.
"""
from __future__ import annotations

import math

import numpy as np

from cfcal.camera import Camera
from cfcal.markers import card_corners, card_twists, edge_mm, marker_key
from cfcal.transforms import Pose


def triangulate(rays_cam: list[np.ndarray], world_from_cameras: list[Pose], cameras: list[Camera], pixels: list[np.ndarray],
                iterations: int = 10) -> tuple[np.ndarray, float]:
    """One point from ≥ 2 views: (X in the world, its RMS reprojection error in px)."""
    rows = []
    for ray, pose in zip(rays_cam, world_from_cameras):
        cam_from_world = pose.inverse()
        P = np.hstack([cam_from_world.R, cam_from_world.t[:, None]])
        x, y = ray[0] / ray[2], ray[1] / ray[2]
        rows += [x * P[2] - P[0], y * P[2] - P[1]]
    _, _, Vt = np.linalg.svd(np.array(rows))
    X = Vt[-1][:3] / Vt[-1][3]
    for _ in range(iterations):
        J, r = [], []
        for pose, camera, uv in zip(world_from_cameras, cameras, pixels):
            cam_from_world = pose.inverse()
            p = cam_from_world.apply(X)
            if p[2] <= 0:
                return X, math.inf
            r.append(camera.project(p) - uv)
            # The pixel's derivative by finite differences: the distortion makes the analytic form long, and this is 3 × views.
            Jp = np.empty((2, 3))
            for k in range(3):
                d = np.zeros(3)
                d[k] = 1e-6 * max(1.0, abs(X).max())
                Jp[:, k] = (camera.project(cam_from_world.apply(X + d)) - camera.project(cam_from_world.apply(X - d))) / (2 * d[k])
            J.append(Jp)
        J, r = np.vstack(J), np.concatenate(r)
        step, *_ = np.linalg.lstsq(J, -r, rcond=None)
        X = X + step
        if np.abs(step).max() < 1e-9 * max(1.0, abs(X).max()):
            break
    errors = [np.linalg.norm(camera.project(pose.inverse().apply(X)) - uv) for pose, camera, uv in zip(world_from_cameras, cameras, pixels)]
    return X, float(math.sqrt(np.mean(np.square(errors))))


def marker_check(doc: dict, image_poses: dict, image_cameras: dict, min_views: int = 2) -> dict:
    """Triangulate every marker seen (in used observations) in at least `min_views` model images.

    `image_poses`: session image id → worldFromCamera in the aligned model; `image_cameras`: image id → Camera (the model's)."""
    markers = {marker_key({'family': m['family'], 'markerId': m['id']}): m for m in doc['markers']}
    seen: dict[str, list] = {}
    for o in doc.get('observations', []):
        if o.get('used', True) is False or o['imageId'] not in image_poses:
            continue
        seen.setdefault(marker_key(o), []).append(o)
    solution = {marker_key(p): p for p in (doc.get('solution') or {}).get('markerPoses', [])}
    twists = card_twists(doc)  # each card's twist as cfcal solve fitted it (#227)
    results, edges_rel, corner_dev = [], [], []
    for key in sorted(seen, key=lambda k: (k.split(':')[0], int(k.split(':')[1]))):
        observations = seen[key]
        if len(observations) < min_views or key not in markers:
            continue
        marker = markers[key]
        corners, reprojection = [], []
        for k in range(4):
            poses = [image_poses[o['imageId']] for o in observations]
            cameras = [image_cameras[o['imageId']] for o in observations]
            pixels = [np.asarray(o['corners'][k], dtype=float) for o in observations]
            rays = [camera.ray(uv) for camera, uv in zip(cameras, pixels)]
            X, rms = triangulate(rays, poses, cameras, pixels)
            corners.append(X)
            reprojection.append(rms)
        corners = np.array(corners)
        edges = [float(np.linalg.norm(corners[(k + 1) % 4] - corners[k])) for k in range(4)]
        size = edge_mm(marker)
        mean_edge = float(np.mean(edges))
        rel = mean_edge / size - 1
        entry = {'family': marker['family'], 'markerId': marker['id'], 'views': len(observations), 'sizeMm': size,
                 'cornersMm': [[_r(v, 4) for v in c] for c in corners], 'edgesMm': [_r(e, 4) for e in edges],
                 'meanEdgeMm': _r(mean_edge, 4), 'edgeRelError': _r(rel, 6),
                 'reprojectionRmsPx': _r(float(math.sqrt(np.mean(np.square(reprojection)))), 4)}
        if key in solution:
            expected = Pose.from_json(solution[key]['worldFromMarker']).apply(card_corners(size, twists.get(key, 0.0)))
            deviation = np.linalg.norm(corners - expected, axis=1)
            entry['solutionDeviationMm'] = _r(float(math.sqrt(np.mean(deviation ** 2))), 4)
            corner_dev.extend(deviation.tolist())
        results.append(entry)
        edges_rel.append(rel)
    summary = {'markers': len(results), 'minViews': min_views}
    if edges_rel:
        rel = np.array(edges_rel)
        summary.update({'edgeRelErrorMedian': _r(float(np.median(rel)), 6), 'edgeRelErrorMaxAbs': _r(float(np.abs(rel).max()), 6),
                        'edgeRelErrorMean': _r(float(rel.mean()), 6)})
    if corner_dev:
        summary['solutionRmsMm'] = _r(float(math.sqrt(np.mean(np.square(corner_dev)))), 4)
        summary['solutionCorners'] = len(corner_dev)
    return {**summary, 'results': results}


def _r(value: float, decimals: int) -> float:
    return float(round(value, decimals)) if math.isfinite(value) else -1.0
