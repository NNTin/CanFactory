import math

import numpy as np
import pytest

from cfcal.markers import corner_model, signed_area
from cfcal.transforms import (Pose, look_at, matrix_to_quat, matrix_to_rotvec, quat_canonical, quat_multiply, quat_to_matrix,
                              rotvec_to_matrix)

rng = np.random.default_rng(7)


def random_quats(n=200):
    q = rng.normal(size=(n, 4))
    # Include the awkward cases: identity, 180° turns about each axis and w = 0 mixtures.
    special = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1], [0, 1, 1, 0], [1e-9, 1, 0, 0], [-1, 0, 0, 0]], float)
    return np.vstack([q, special])


def test_quaternion_matrix_round_trip():
    for q in random_quats():
        canonical = quat_canonical(q)
        assert canonical[0] >= 0 and math.isclose(np.linalg.norm(canonical), 1)
        R = quat_to_matrix(q)
        assert np.allclose(R @ R.T, np.eye(3), atol=1e-12) and math.isclose(np.linalg.det(R), 1)
        back = matrix_to_quat(R)
        assert back[0] >= 0
        # The same rotation (q and −q are; when w = 0 both signs are canonical).
        assert np.allclose(quat_to_matrix(back), R, atol=1e-12)
        if canonical[0] > 1e-6:
            assert np.allclose(back, canonical, atol=1e-12)


def test_quaternion_product_is_matrix_product():
    for a, b in zip(random_quats(50), random_quats(50)[::-1]):
        assert np.allclose(quat_to_matrix(quat_multiply(quat_canonical(a), quat_canonical(b))), quat_to_matrix(a) @ quat_to_matrix(b), atol=1e-12)


def test_known_rotation():
    # 90° about z: x → y. q = [cos 45°, 0, 0, sin 45°].
    q = [math.cos(math.pi / 4), 0, 0, math.sin(math.pi / 4)]
    assert np.allclose(quat_to_matrix(q) @ [1, 0, 0], [0, 1, 0])
    assert np.allclose(rotvec_to_matrix([0, 0, math.pi / 2]), quat_to_matrix(q))
    assert np.allclose(matrix_to_rotvec(quat_to_matrix(q)), [0, 0, math.pi / 2])


def test_rotvec_round_trip():
    for v in rng.normal(size=(100, 3)):
        v = v / np.linalg.norm(v) * rng.uniform(0, math.pi - 1e-3)
        assert np.allclose(matrix_to_rotvec(rotvec_to_matrix(v)), v, atol=1e-10)


def test_a_from_b_convention_and_inverse():
    # worldFromMarker: the marker's origin at (160, 30, 0), turned 30° about z (docs/calibration.md's example).
    q = [math.cos(math.radians(15)), 0, 0, math.sin(math.radians(15))]
    world_from_marker = Pose.from_quat(q, [160, 30, 0])
    assert np.allclose(world_from_marker.apply([0, 0, 0]), [160, 30, 0])  # t is B's origin in A
    assert np.allclose(world_from_marker.apply([10, 0, 0]), [160 + 10 * math.cos(math.radians(30)), 30 + 10 * math.sin(math.radians(30)), 0])
    for qa, qb in zip(random_quats(50), random_quats(50)[::-1]):
        a_from_b = Pose.from_quat(qa, rng.normal(size=3) * 100)
        b_from_c = Pose.from_quat(qb, rng.normal(size=3) * 100)
        assert (a_from_b @ a_from_b.inverse()).almost_equal(Pose.identity(), 1e-12, 1e-10)
        p = rng.normal(size=(5, 3)) * 50
        assert np.allclose((a_from_b @ b_from_c).apply(p), a_from_b.apply(b_from_c.apply(p)))
        assert np.allclose(a_from_b.inverse().apply(a_from_b.apply(p)), p)


def test_pose_json_round_trip_is_canonical_and_unit():
    for q in random_quats():
        pose = Pose.from_quat(q, rng.normal(size=3) * 1000)
        stored = pose.to_json()
        assert stored['q'][0] >= 0
        assert abs(math.sqrt(sum(c * c for c in stored['q'])) - 1) <= 1e-6
        assert Pose.from_json(stored).almost_equal(pose, 1e-10, 1e-9)
    assert Pose.identity().to_json() == {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}


def test_look_at_is_an_opencv_camera():
    pose = look_at([0, -500, 300], [0, 0, 0])
    z = pose.R[:, 2]
    assert np.allclose(z, -np.array([0, -500, 300]) / np.linalg.norm([0, -500, 300]))  # forward, at the target
    assert pose.R[:, 0] @ [1, 0, 0] > 0.99  # x right (world +x seen from −y)
    assert pose.R[:, 1][2] < 0  # y down: image down is world down-ish
    assert np.isclose(np.linalg.det(pose.R), 1)


def test_corner_model():
    c = corner_model(100)
    assert c.tolist() == [[-50, 50, 0], [50, 50, 0], [50, -50, 0], [-50, -50, 0]]  # TL, TR, BR, BL as printed
    # Seen from the front (a camera above, looking down −z with image v along −y), the corners run clockwise.
    image = np.column_stack([c[:, 0], -c[:, 1]])
    assert signed_area(image) > 0


@pytest.mark.parametrize('size', [4, 37.5, 1000])
def test_corner_edges_are_the_size(size):
    c = corner_model(size)
    assert np.allclose(np.linalg.norm(c - np.roll(c, -1, axis=0), axis=1), size)
