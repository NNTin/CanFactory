import cv2
import numpy as np
import pytest

from cfcal.camera import Camera
from cfcal.transforms import Pose, quat_canonical

CAMERA = Camera(4000, 3000, 3200, 3180, 1999.5 + 7, 1499.5 - 4, (0.04, -0.08, 0.0005, -0.0003, 0.01))
rng = np.random.default_rng(3)


def test_projection_matches_opencv():
    points = np.column_stack([rng.uniform(-400, 400, 300), rng.uniform(-300, 300, 300), rng.uniform(300, 1500, 300)])
    ours = CAMERA.project(points)
    theirs, _ = cv2.projectPoints(points, np.zeros(3), np.zeros(3), CAMERA.K, np.array(CAMERA.distortion))
    assert np.abs(ours - theirs.reshape(-1, 2)).max() < 1e-8


def test_projection_with_a_pose_matches_opencv():
    world_from_camera = Pose.from_quat(quat_canonical([0.39, -0.92, 0.02, -0.01]), [60, -380, 420])
    points = np.column_stack([rng.uniform(-100, 100, 50), rng.uniform(-100, 100, 50), np.zeros(50)])
    camera_from_world = world_from_camera.inverse()
    rvec, _ = cv2.Rodrigues(camera_from_world.R)
    theirs, _ = cv2.projectPoints(points, rvec, camera_from_world.t, CAMERA.K, np.array(CAMERA.distortion))
    assert np.abs(CAMERA.project_world(world_from_camera, points) - theirs.reshape(-1, 2)).max() < 1e-8


def test_undistort_inverts_distort():
    u, v = np.meshgrid(np.linspace(0, 3999, 41), np.linspace(0, 2999, 31))
    uv = np.stack([u, v], axis=-1)
    ray = CAMERA.ray(uv)
    back = CAMERA.project(ray * 500)
    assert np.abs(back - uv).max() < 1e-9
    # And agrees with OpenCV's iterative undistortion, run to convergence.
    theirs = cv2.undistortPointsIter(uv.reshape(-1, 1, 2), CAMERA.K, np.array(CAMERA.distortion), None, None,
                                     (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 100, 1e-14)).reshape(-1, 2)
    assert np.abs(theirs - ray[..., :2].reshape(-1, 2)).max() < 1e-6


def test_pixel_origin_is_the_centre_of_the_top_left_pixel():
    pinhole = Camera(4, 3, 100, 100, 1.5, 1.0)
    # The optical axis hits (cx, cy) = the image centre ((w − 1) / 2, (h − 1) / 2) for a centred principal point.
    assert np.allclose(pinhole.project([0, 0, 10]), [1.5, 1.0])


def test_camera_json():
    stored = CAMERA.to_json('phone', 'board')
    assert stored['model'] == 'opencv' and len(stored['distortion']) == 5
    assert Camera.from_json(stored) == CAMERA
    with pytest.raises(ValueError):
        Camera(10, 10, 1, 1, 0, 0, (0, 0, 0, 0))
    with pytest.raises(ValueError):
        Camera.from_json({**stored, 'model': 'opencv-fisheye'})
    with pytest.raises(ValueError):
        CAMERA.project([0, 0, -1])
