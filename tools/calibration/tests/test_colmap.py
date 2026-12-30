"""The COLMAP exchange, against a case computed by hand (docs/calibration.md: invert poses, +0.5 px)."""
import math

import numpy as np
import pytest

from cfcal.camera import Camera
from cfcal.colmap import (camera_from_colmap, camera_to_colmap, cameras_txt_line, images_txt_line, pixel_from_colmap, pixel_to_colmap,
                          pose_from_colmap, pose_to_colmap)
from cfcal.transforms import Pose, look_at, rotvec_to_matrix

S = math.sqrt(0.5)


def test_hand_computed_pose():
    # A camera at C = (100, 0, 50) mm, turned 90° about world z: worldFromCamera = (Rz(90°), C).
    world_from_camera = Pose(rotvec_to_matrix([0, 0, math.pi / 2]), [100, 0, 50])
    qvec, tvec = pose_to_colmap(world_from_camera)
    # cameraFromWorld = (Rz(−90°), −Rz(−90°)·C). Rz(−90°) maps (x, y, z) → (y, −x, z), so −Rz(−90°)·C = −(0, −100, 50) = (0, 100, −50).
    assert np.allclose(qvec, [S, 0, 0, -S])
    assert np.allclose(tvec, [0, 100, -50])
    # The camera centre in COLMAP is −Rᵀ·t, which must be C again.
    R = rotvec_to_matrix([0, 0, -math.pi / 2])
    assert np.allclose(-R.T @ tvec, [100, 0, 50])
    assert pose_from_colmap(qvec, tvec).almost_equal(world_from_camera, 1e-12, 1e-9)
    # COLMAP may write −q for the same rotation; the import is canonical (w ≥ 0).
    imported = pose_from_colmap(-np.asarray(qvec), tvec)
    assert imported.almost_equal(world_from_camera, 1e-12, 1e-9)
    assert imported.q[0] >= 0


def test_hand_computed_pixels_and_camera():
    assert pixel_to_colmap([10, 20]).tolist() == [10.5, 20.5]
    assert pixel_from_colmap([0.5, 0.5]).tolist() == [0, 0]  # COLMAP's centre of the top-left pixel is the session's origin
    camera = Camera(4000, 3000, 3200, 3200, 1999.5, 1499.5, (0.04, -0.08, 0.0005, -0.0003, 0))
    assert camera_to_colmap(camera) == ('OPENCV', 4000, 3000, [3200, 3200, 2000.0, 1500.0, 0.04, -0.08, 0.0005, -0.0003])
    with_k3 = Camera(4000, 3000, 3200, 3200, 1999.5, 1499.5, (0.04, -0.08, 0.0005, -0.0003, 0.01))
    assert camera_to_colmap(with_k3) == ('FULL_OPENCV', 4000, 3000,
                                          [3200, 3200, 2000.0, 1500.0, 0.04, -0.08, 0.0005, -0.0003, 0.01, 0, 0, 0])
    assert cameras_txt_line(1, camera) == '1 OPENCV 4000 3000 3200.0 3200.0 2000.0 1500.0 0.04 -0.08 0.0005 -0.0003'
    for c in (camera, with_k3):
        assert camera_from_colmap(*camera_to_colmap(c)) == c


def test_projection_agrees_across_the_exchange():
    # The same world point lands 0.5 px further right and down in COLMAP's pixel frame: u_colmap = fx·x″ + cx_colmap.
    camera = Camera(640, 480, 500, 500, 319.5, 239.5, (0.02, -0.01, 0.001, 0.0, 0.0))
    world_from_camera = look_at([30, -400, 250], [5, 10, 0], roll_rad=0.3)
    point = np.array([12.0, -7.0, 3.0])
    session_uv = camera.project_world(world_from_camera, point)
    qvec, tvec = pose_to_colmap(world_from_camera)
    model, w, h, params = camera_to_colmap(camera)
    fx, fy, cx, cy, k1, k2, p1, p2 = params
    X = Pose.from_quat(qvec, tvec).apply(point)  # COLMAP: x_cam = R(qvec)·X + tvec
    x, y = X[0] / X[2], X[1] / X[2]
    r2 = x * x + y * y
    radial = 1 + k1 * r2 + k2 * r2 * r2
    xd = x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)
    yd = y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y
    assert np.allclose([fx * xd + cx, fy * yd + cy], pixel_to_colmap(session_uv), atol=1e-9)


def test_simple_models_and_refusals():
    assert camera_from_colmap('SIMPLE_RADIAL', 100, 80, [90, 50, 40, 0.1]) == Camera(100, 80, 90, 90, 49.5, 39.5, (0.1, 0, 0, 0, 0))
    assert camera_from_colmap('PINHOLE', 100, 80, [90, 91, 50, 40]) == Camera(100, 80, 90, 91, 49.5, 39.5)
    with pytest.raises(ValueError):
        camera_from_colmap('OPENCV_FISHEYE', 100, 80, [90, 90, 50, 40, 0, 0, 0, 0])
    with pytest.raises(ValueError):
        camera_from_colmap('FULL_OPENCV', 100, 80, [90, 90, 50, 40, 0, 0, 0, 0, 0, 0.1, 0, 0])
    with pytest.raises(ValueError):
        camera_from_colmap('OPENCV', 100, 80, [90, 90, 50])


def test_images_txt_line():
    line = images_txt_line(3, Pose.identity(), 1, 'IMG_0001.png')
    assert line == '3 1.0 0.0 0.0 0.0 0.0 0.0 0.0 1 IMG_0001.png'
