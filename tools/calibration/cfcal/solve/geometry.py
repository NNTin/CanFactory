"""Vectorised rotations for the solve: exp of many rotation vectors and SO(3)'s left Jacobian.

A pose's rotation is parametrised about a reference R₀ as R = exp([φ]×)·R₀, a rotation about frame A's axes: the same δ the
schema's `sigma.rotationRad` is the σ of (docs/calibration.md, "solution"). Its exact derivative is
d(exp([φ]×)·v)/dφ = −[exp([φ]×)·v]× · J_l(φ), with J_l the left Jacobian.
"""
from __future__ import annotations

import numpy as np


def skew_many(v: np.ndarray) -> np.ndarray:
    """[v]× for every row of v (…, 3) → (…, 3, 3)."""
    v = np.asarray(v, dtype=float)
    out = np.zeros(v.shape[:-1] + (3, 3))
    out[..., 0, 1], out[..., 0, 2] = -v[..., 2], v[..., 1]
    out[..., 1, 0], out[..., 1, 2] = v[..., 2], -v[..., 0]
    out[..., 2, 0], out[..., 2, 1] = -v[..., 1], v[..., 0]
    return out


def _coefficients(theta: np.ndarray):
    """sin θ / θ, (1 − cos θ) / θ², (θ − sin θ) / θ³, with their series near 0."""
    small = theta < 1e-4
    t = np.where(small, 1.0, theta)
    t2 = theta * theta
    a = np.where(small, 1 - t2 / 6, np.sin(t) / t)
    b = np.where(small, 0.5 - t2 / 24, (1 - np.cos(t)) / (t * t))
    c = np.where(small, 1 / 6 - t2 / 120, (t - np.sin(t)) / (t * t * t))
    return a, b, c


def exp_many(phi: np.ndarray) -> np.ndarray:
    """exp([φ]×) for every row of φ (n, 3) → (n, 3, 3) (Rodrigues)."""
    phi = np.asarray(phi, dtype=float).reshape(-1, 3)
    theta = np.linalg.norm(phi, axis=1)
    a, b, _ = _coefficients(theta)
    k = skew_many(phi)
    return np.eye(3) + a[:, None, None] * k + b[:, None, None] * (k @ k)


def left_jacobian_many(phi: np.ndarray) -> np.ndarray:
    """J_l(φ) = I + (1 − cos θ)/θ² [φ]× + (θ − sin θ)/θ³ [φ]×², (n, 3) → (n, 3, 3): exp(φ + dφ) ≈ exp(J_l dφ)·exp(φ)."""
    phi = np.asarray(phi, dtype=float).reshape(-1, 3)
    theta = np.linalg.norm(phi, axis=1)
    _, b, c = _coefficients(theta)
    k = skew_many(phi)
    return np.eye(3) + b[:, None, None] * k + c[:, None, None] * (k @ k)


def log_rotation(R: np.ndarray) -> np.ndarray:
    """The rotation vector of R (3 × 3): the inverse of exp."""
    from cfcal.transforms import matrix_to_rotvec
    return matrix_to_rotvec(R)
