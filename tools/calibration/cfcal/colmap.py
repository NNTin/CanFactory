"""Exchange with COLMAP (docs/calibration.md, "Image frame", "Transforms" and "cameras[]").

- Pixels: COLMAP's origin is the top-left pixel's outer corner, so its pixel centres are at +0.5. Add 0.5 px to u, v, cx and
  cy on export; subtract it on import.
- Poses: COLMAP stores cameraFromWorld (`qvec` [w, x, y, z], `tvec`); sessions store worldFromCamera. Invert on exchange.
  COLMAP's qvec need not have w ≥ 0; imports are made canonical.
- Cameras: `opencv` is COLMAP's `OPENCV` when k3 = 0, else `FULL_OPENCV` with k4 = k5 = k6 = 0.
"""
from __future__ import annotations

import numpy as np

from cfcal.camera import Camera
from cfcal.transforms import Pose, quat_canonical

#: COLMAP's pixel centres are 0.5 px from the session's.
PIXEL_OFFSET = 0.5


def pixel_to_colmap(uv) -> np.ndarray:
    return np.asarray(uv, dtype=float) + PIXEL_OFFSET


def pixel_from_colmap(uv) -> np.ndarray:
    return np.asarray(uv, dtype=float) - PIXEL_OFFSET


def camera_to_colmap(camera: Camera) -> tuple[str, int, int, list[float]]:
    """(model, width, height, params) as in COLMAP's cameras.txt."""
    k1, k2, p1, p2, k3 = camera.distortion
    cx, cy = camera.cx + PIXEL_OFFSET, camera.cy + PIXEL_OFFSET
    if k3 == 0:
        return 'OPENCV', camera.width, camera.height, [camera.fx, camera.fy, cx, cy, k1, k2, p1, p2]
    return 'FULL_OPENCV', camera.width, camera.height, [camera.fx, camera.fy, cx, cy, k1, k2, p1, p2, k3, 0.0, 0.0, 0.0]


def camera_from_colmap(model: str, width: int, height: int, params) -> Camera:
    """A COLMAP camera as the `opencv` model. Refuses models it cannot express exactly (fisheye, k4–k6 ≠ 0)."""
    p = [float(v) for v in params]
    expected = {'SIMPLE_PINHOLE': 3, 'PINHOLE': 4, 'SIMPLE_RADIAL': 4, 'RADIAL': 5, 'OPENCV': 8, 'FULL_OPENCV': 12}
    if model not in expected:
        raise ValueError(f'COLMAP model {model} has no opencv equivalent in v1 (no fisheye).')
    if len(p) != expected[model]:
        raise ValueError(f'COLMAP model {model} takes {expected[model]} parameters, not {len(p)}.')
    if model == 'SIMPLE_PINHOLE':
        f, cx, cy = p; fx = fy = f; d = [0, 0, 0, 0, 0]
    elif model == 'PINHOLE':
        fx, fy, cx, cy = p; d = [0, 0, 0, 0, 0]
    elif model == 'SIMPLE_RADIAL':
        f, cx, cy, k1 = p; fx = fy = f; d = [k1, 0, 0, 0, 0]
    elif model == 'RADIAL':
        f, cx, cy, k1, k2 = p; fx = fy = f; d = [k1, k2, 0, 0, 0]
    elif model == 'OPENCV':
        fx, fy, cx, cy, k1, k2, p1, p2 = p; d = [k1, k2, p1, p2, 0]
    else:
        fx, fy, cx, cy, k1, k2, p1, p2, k3, k4, k5, k6 = p
        if any((k4, k5, k6)):
            raise ValueError('FULL_OPENCV with k4–k6 ≠ 0 (a rational model) has no opencv equivalent in v1.')
        d = [k1, k2, p1, p2, k3]
    return Camera(int(width), int(height), fx, fy, cx - PIXEL_OFFSET, cy - PIXEL_OFFSET, tuple(d))


def pose_to_colmap(world_from_camera: Pose) -> tuple[np.ndarray, np.ndarray]:
    """(qvec [w, x, y, z], tvec) of COLMAP's cameraFromWorld, for a session's worldFromCamera."""
    camera_from_world = world_from_camera.inverse()
    return camera_from_world.q, camera_from_world.t


def pose_from_colmap(qvec, tvec) -> Pose:
    """A session's worldFromCamera from COLMAP's cameraFromWorld (qvec need not be canonical)."""
    return Pose.from_quat(quat_canonical(qvec), tvec).inverse()


def cameras_txt_line(camera_id: int, camera: Camera) -> str:
    model, width, height, params = camera_to_colmap(camera)
    return ' '.join([str(camera_id), model, str(width), str(height), *(repr(float(v)) for v in params)])


def images_txt_line(image_id: int, world_from_camera: Pose, camera_id: int, name: str) -> str:
    """The first of an image's two lines in images.txt (the second lists its 2D points)."""
    qvec, tvec = pose_to_colmap(world_from_camera)
    return ' '.join([str(image_id), *(repr(float(v)) for v in qvec), *(repr(float(v)) for v in tvec), str(camera_id), name])
