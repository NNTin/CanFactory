"""Test helpers: small scenes, and a sub-pixel corner measurement independent of any tag detector."""
from __future__ import annotations


import cv2
import numpy as np

from cfcal.camera import Camera
from cfcal.markers import corner_model
from cfcal.synth import generate, resolve_spec
from cfcal.transforms import Pose


def small_spec(preset: str = 'ring', **override) -> dict:
    """A preset at 320 × 240 with three cameras: quick to render."""
    base = {'image': {'width': 320, 'height': 240}, 'camera': {'focalPx': 280}, 'cameras': {'count': 3}}
    spec = resolve_spec(preset, base)
    return resolve_spec(preset, _merge(spec, override))


def _merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def decode(png: bytes) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)


def session_camera(doc: dict) -> Camera:
    return Camera.from_json(doc['cameras'][0])


def ground_truth_corners(doc: dict, image_id: str, marker_id: int) -> np.ndarray:
    """Project X_k(s) through the session's solution: the ground truth as a solver would compute it."""
    solution = doc['solution']
    camera = session_camera(doc)
    world_from_camera = Pose.from_json(next(p for p in solution['cameraPoses'] if p['imageId'] == image_id)['worldFromCamera'])
    world_from_marker = Pose.from_json(next(p for p in solution['markerPoses'] if p['markerId'] == marker_id)['worldFromMarker'])
    size = next(m for m in doc['markers'] if m['id'] == marker_id)['sizeMm']
    return camera.project_world(world_from_camera, world_from_marker.apply(corner_model(size)))


def measure_corners(image: np.ndarray, camera: Camera, approx: np.ndarray, levels: tuple[float, float], window: int = 2) -> np.ndarray:
    """The black square's corners as the image shows them, to about 0.01 px, without a tag detector.

    Each pixel of a box-filtered image holds the fraction of it that is black, so summing that fraction along a pixel row
    (or column) across an edge gives where the edge crosses that row, exactly: area is conserved, whatever the edge's angle or
    sub-pixel phase. (Thresholding an interpolated profile instead is biased by up to ±0.125 px, depending on that phase.) This
    measures a point per row or column along each edge (10–90 %), takes the points to the undistorted image plane, where a
    straight 3D edge is straight, fits a line per edge and intersects neighbouring lines. `approx` only says where to look; its
    error must be well under `window` px, and the black border and white margin must each be wider than `window` px.
    """
    black, white = levels
    dark = (white - image.astype(np.float64)) / (white - black)  # 1 on black, 0 on white
    lines = []
    for k in range(4):
        a, b = approx[k], approx[(k + 1) % 4]
        d = b - a
        # Cross the edge along the pixel axis most nearly perpendicular to it: rows for steep edges, columns for flat ones.
        along_rows = abs(d[1]) >= abs(d[0])
        i, j = (1, 0) if along_rows else (0, 1)  # i: the axis stepped through, j: the axis summed across
        lo, hi = sorted((a[i], b[i]))
        span = hi - lo
        points = []
        for t in range(int(np.ceil(lo + 0.1 * span)), int(np.floor(lo + 0.9 * span)) + 1):
            # Where the approximate edge crosses this row/column; the strip's ends say which side is black.
            centre = a[j] + (t - a[i]) / d[i] * d[j]
            c0, c1 = int(np.floor(centre)) - window, int(np.floor(centre)) + window + 1
            strip = dark[t, c0:c1 + 1] if along_rows else dark[c0:c1 + 1, t]
            covered = strip.sum() if strip[0] > strip[-1] else (1 - strip).sum()
            edge = (c0 - 0.5) + covered
            points.append([edge, t] if along_rows else [t, edge])
        xy = camera.undistort(camera.pixel_to_normalized(np.array(points, dtype=float)))
        mean = xy.mean(axis=0)
        _, _, vt = np.linalg.svd(xy - mean)
        lines.append((mean, vt[0]))
    corners = []
    for k in range(4):
        # Corner k is where edge k−1 (from corner k−1 to k) meets edge k (from corner k to k+1).
        (p1, d1), (p2, d2) = lines[k - 1], lines[k]
        s = np.linalg.solve(np.column_stack([d1, -d2]), p2 - p1)
        corners.append(p1 + s[0] * d1)
    return camera.normalized_to_pixel(camera.distort(np.array(corners)))


def generated(spec: dict, seed: int):
    return generate(spec, seed, 'test', ['synth', '--seed', str(seed)])
