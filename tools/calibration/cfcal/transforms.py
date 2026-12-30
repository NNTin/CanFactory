"""Rotations and rigid transforms, in the conventions of docs/calibration.md ("Transforms").

`aFromB` maps points from frame B into frame A: p_A = R·p_B + t, so t is frame B's origin in frame A. Rotations are unit
quaternions [w, x, y, z], scalar first, stored canonical (w ≥ 0).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def quat_canonical(q) -> np.ndarray:
    """The unit quaternion for q's rotation with w ≥ 0 (q and −q are the same rotation)."""
    q = np.asarray(q, dtype=float)
    norm = np.linalg.norm(q)
    if not np.isfinite(norm) or norm == 0:
        raise ValueError(f'Not a rotation quaternion: {q.tolist()}.')
    q = q / norm
    return -q if q[0] < 0 else q


def quat_to_matrix(q) -> np.ndarray:
    w, x, y, z = quat_canonical(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def matrix_to_quat(R) -> np.ndarray:
    """The canonical quaternion of a rotation matrix (Shepperd's method, stable for every angle)."""
    R = np.asarray(R, dtype=float)
    if R.shape != (3, 3):
        raise ValueError('A rotation matrix is 3 × 3.')
    trace = np.trace(R)
    if trace > max(R[0, 0], R[1, 1], R[2, 2]):
        s = 2 * np.sqrt(1 + trace)
        q = [s / 4, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] >= R[1, 1] and R[0, 0] >= R[2, 2]:
        s = 2 * np.sqrt(1 + R[0, 0] - R[1, 1] - R[2, 2])
        q = [(R[2, 1] - R[1, 2]) / s, s / 4, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] >= R[2, 2]:
        s = 2 * np.sqrt(1 + R[1, 1] - R[0, 0] - R[2, 2])
        q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, s / 4, (R[1, 2] + R[2, 1]) / s]
    else:
        s = 2 * np.sqrt(1 + R[2, 2] - R[0, 0] - R[1, 1])
        q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, s / 4]
    return quat_canonical(q)


def quat_multiply(a, b) -> np.ndarray:
    """The Hamilton product a ⊗ b: the rotation b, then a (as matrices, R(a)·R(b))."""
    aw, ax, ay, az = np.asarray(a, dtype=float)
    bw, bx, by, bz = np.asarray(b, dtype=float)
    return np.array([
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ])


def rotvec_to_matrix(v) -> np.ndarray:
    """exp([v]×): a rotation of |v| rad about v."""
    v = np.asarray(v, dtype=float)
    angle = np.linalg.norm(v)
    if angle < 1e-12:
        return np.eye(3) + skew(v)
    k = skew(v / angle)
    return np.eye(3) + np.sin(angle) * k + (1 - np.cos(angle)) * (k @ k)


def matrix_to_rotvec(R) -> np.ndarray:
    q = matrix_to_quat(R)
    angle = 2 * np.arctan2(np.linalg.norm(q[1:]), q[0])
    sin_half = np.linalg.norm(q[1:])
    return np.zeros(3) if sin_half < 1e-15 else q[1:] / sin_half * angle


def skew(v) -> np.ndarray:
    x, y, z = v
    return np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]], dtype=float)


def look_at(eye, target, up=(0.0, 0.0, 1.0), roll_rad: float = 0.0) -> 'Pose':
    """worldFromCamera of an OpenCV camera (x right, y down, z forward) at `eye`, looking at `target`, with world `up` up."""
    eye, target, up = (np.asarray(p, dtype=float) for p in (eye, target, up))
    z = target - eye
    z /= np.linalg.norm(z)
    x = np.cross(z, up)
    if np.linalg.norm(x) < 1e-9:
        raise ValueError('The view direction is parallel to up.')
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.column_stack([x, y, z]) @ rotvec_to_matrix([0.0, 0.0, roll_rad])
    return Pose(R, eye)


@dataclass(frozen=True)
class Pose:
    """A rigid transform aFromB: p_A = R·p_B + t."""
    R: np.ndarray
    t: np.ndarray

    def __post_init__(self):
        object.__setattr__(self, 'R', np.asarray(self.R, dtype=float).reshape(3, 3))
        object.__setattr__(self, 't', np.asarray(self.t, dtype=float).reshape(3))

    @staticmethod
    def identity() -> 'Pose':
        return Pose(np.eye(3), np.zeros(3))

    @staticmethod
    def from_quat(q, t) -> 'Pose':
        return Pose(quat_to_matrix(q), t)

    @staticmethod
    def from_json(pose: dict) -> 'Pose':
        """From the schema's `{ q: [w, x, y, z], tMm: [x, y, z] }`."""
        return Pose.from_quat(pose['q'], pose['tMm'])

    @property
    def q(self) -> np.ndarray:
        return matrix_to_quat(self.R)

    def to_json(self, decimals: int = 12) -> dict:
        """The schema's pose, rounded (to 1e-12 by default) so that output is stable; the quaternion stays unit to 1e-6."""
        q = np.round(self.q, decimals)
        q = q / np.linalg.norm(q)
        return {'q': [_clean(c, decimals) for c in q], 'tMm': [_clean(c, decimals) for c in self.t]}

    def inverse(self) -> 'Pose':
        """bFromA from aFromB: R′ = Rᵀ, t′ = −Rᵀ·t."""
        return Pose(self.R.T, -self.R.T @ self.t)

    def __matmul__(self, other: 'Pose') -> 'Pose':
        """aFromB @ bFromC = aFromC."""
        return Pose(self.R @ other.R, self.R @ other.t + self.t)

    def apply(self, points) -> np.ndarray:
        """Points (…, 3) from frame B into frame A."""
        return np.asarray(points, dtype=float) @ self.R.T + self.t

    def almost_equal(self, other: 'Pose', rotation: float = 1e-9, translation: float = 1e-9) -> bool:
        return bool(np.abs(self.R - other.R).max() <= rotation and np.abs(self.t - other.t).max() <= translation)


def _clean(value: float, decimals: int) -> float:
    """value rounded, with −0 written as 0 and whole numbers as ints, so that JSON output reads the same everywhere."""
    rounded = round(float(value), decimals)
    if rounded == 0:
        return 0
    return int(rounded) if rounded.is_integer() and abs(rounded) < 2**53 else rounded
