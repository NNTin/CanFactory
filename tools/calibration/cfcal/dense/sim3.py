"""A similarity worldFromModel (p_world = s·R·p_model + t) from point pairs: Umeyama's closed form inside RANSAC.

`cfcal dense` (option A) fits it from COLMAP's camera centres to the camera centres of `cfcal solve`'s `worldFromCamera`.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np

#: The fewest point pairs that fix a similarity, and the fewest shared images the alignment accepts.
MIN_POINTS = 3
#: Enumerate every minimal sample up to this many; draw this many at random above it.
MAX_SAMPLES = 2000


class AlignmentError(ValueError):
    pass


@dataclass(frozen=True)
class Sim3:
    scale: float
    R: np.ndarray
    t: np.ndarray

    def apply(self, points) -> np.ndarray:
        return self.scale * (np.asarray(points, dtype=float) @ self.R.T) + self.t

    def colmap_line(self) -> str:
        """COLMAP's Sim3d text (`colmap model_transformer --transform_path`): `scale qw qx qy qz tx ty tz`."""
        from cfcal.transforms import matrix_to_quat
        q = matrix_to_quat(self.R)
        return ' '.join(repr(float(v)) for v in (self.scale, *q, *self.t))


def umeyama(src, dst, weights=None) -> Sim3:
    """The least-squares similarity dst ≈ s·R·src + t (Umeyama 1991), with R a proper rotation; with `weights` (e.g. 1/σ² of
    each dst point, #213) the weighted least squares."""
    src, dst = np.asarray(src, dtype=float), np.asarray(dst, dtype=float)
    if src.shape != dst.shape or src.ndim != 2 or src.shape[1] != 3 or len(src) < MIN_POINTS:
        raise AlignmentError(f'A similarity needs at least {MIN_POINTS} pairs of 3D points.')
    w = np.ones(len(src)) if weights is None else np.asarray(weights, dtype=float)
    if w.shape != (len(src),) or not np.all(np.isfinite(w)) or np.any(w < 0) or not w.sum() > 0:
        raise AlignmentError('The weights must be finite, non-negative and not all zero.')
    w = w / w.sum()
    mu_s, mu_d = w @ src, w @ dst
    a, b = src - mu_s, dst - mu_d
    var_s = float(w @ (a * a).sum(axis=1))
    if var_s <= 0:
        raise AlignmentError('The model points coincide.')
    cov = (b * w[:, None]).T @ a
    U, D, Vt = np.linalg.svd(cov)
    S = np.eye(3)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        S[2, 2] = -1
    R = U @ S @ Vt
    scale = float(np.trace(np.diag(D) @ S) / var_s)
    if not scale > 0:
        raise AlignmentError('The fitted scale is not positive: the points are degenerate.')
    return Sim3(scale, R, mu_d - scale * R @ mu_s)


def _degenerate(points: np.ndarray, spread: float) -> bool:
    """Three points that are (nearly) collinear leave the rotation about their line free."""
    a, b, c = points
    area2 = np.linalg.norm(np.cross(b - a, c - a))
    return area2 < 1e-3 * spread * spread


@dataclass
class Fit:
    sim3: Sim3
    inliers: np.ndarray          # bool, per pair
    residuals: np.ndarray        # |dst − sim3(src)| per pair (dst units)
    threshold: float
    samples: int

    @property
    def rms(self) -> float:
        r = self.residuals[self.inliers]
        return float(math.sqrt(float(np.mean(r * r)))) if len(r) else math.inf


def ransac_sim3(src, dst, threshold: float, seed: int = 0, refinements: int = 10, weights=None) -> Fit:
    """The similarity with the most pairs within `threshold` (dst units; ties: the lower RMS), refitted on its inliers until
    the inlier set stops changing (weighted by `weights`, e.g. 1/σ² of each dst point, when given). Every minimal sample is tried when there are at most MAX_SAMPLES of them, else MAX_SAMPLES
    are drawn from a generator seeded with `seed`, so the result is deterministic."""
    src, dst = np.asarray(src, dtype=float), np.asarray(dst, dtype=float)
    n = len(src)
    w = np.ones(n) if weights is None else np.asarray(weights, dtype=float)
    if n < MIN_POINTS:
        raise AlignmentError(f'{n} shared images: the alignment needs at least {MIN_POINTS}.')
    if not threshold > 0:
        raise AlignmentError('The inlier threshold must be positive.')
    spread_src = float(np.sqrt(((src - src.mean(axis=0)) ** 2).sum(axis=1).mean()))
    spread_dst = float(np.sqrt(((dst - dst.mean(axis=0)) ** 2).sum(axis=1).mean()))
    if spread_src <= 0 or spread_dst <= 0:
        raise AlignmentError('The camera centres coincide: they fix no similarity.')
    if math.comb(n, MIN_POINTS) <= MAX_SAMPLES:
        samples = list(itertools.combinations(range(n), MIN_POINTS))
    else:
        rng = np.random.default_rng(seed)
        samples = [tuple(rng.choice(n, MIN_POINTS, replace=False)) for _ in range(MAX_SAMPLES)]
    best = None
    for sample in samples:
        idx = list(sample)
        if _degenerate(src[idx], spread_src) or _degenerate(dst[idx], spread_dst):
            continue
        try:
            sim3 = umeyama(src[idx], dst[idx])
        except AlignmentError:
            continue
        residuals = np.linalg.norm(dst - sim3.apply(src), axis=1)
        inliers = residuals <= threshold
        key = (int(inliers.sum()), -float(np.sqrt(np.mean(residuals[inliers] ** 2))) if inliers.any() else -math.inf)
        if best is None or key > best[0]:
            best = (key, inliers)
    if best is None:
        raise AlignmentError('Every sample of camera centres is collinear: the cameras fix no similarity.')
    inliers = best[1]
    for _ in range(refinements):
        if inliers.sum() < MIN_POINTS:
            break
        sim3 = umeyama(src[inliers], dst[inliers], w[inliers])
        residuals = np.linalg.norm(dst - sim3.apply(src), axis=1)
        again = residuals <= threshold
        if again.sum() < MIN_POINTS or np.array_equal(again, inliers):
            inliers = again if again.sum() >= MIN_POINTS else inliers
            break
        inliers = again
    if inliers.sum() < MIN_POINTS:
        raise AlignmentError(f'Only {int(inliers.sum())} camera centres agree within {threshold:g} mm: the SfM model and the '
                             'marker solution disagree.')
    sim3 = umeyama(src[inliers], dst[inliers], w[inliers])
    residuals = np.linalg.norm(dst - sim3.apply(src), axis=1)
    return Fit(sim3, residuals <= threshold, residuals, threshold, len(samples))
