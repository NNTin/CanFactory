"""The corner error model of `cfcal solve` (#212): what the residuals say each observation's corner σ really is.

`cfcal detect` states a corner σ that shrinks with the tag's size (σ ∝ 1/√edge, cfcal.detect.quality.corner_sigma). Real
photos add errors that do not: JPEG blocking, print grain and halftone (a floor, the same number of pixels on every tag), and
errors that grow with the tag's image (a card that is not flat, a print that is not square, the distortion model's own misfit
towards the edge; a fraction of the edge). Whitened by the stated σ alone, the large tags, which see the most distortion and
pin the intrinsics, then carry the largest χ²: a global gate rejects them first, and the self-calibration fits what is left,
the centre (the first real-photo trial: 7 % rejected in the centre, 72 % at radius 0.5–0.7).

The model: each observation's corners have, per axis,
    σ_eff² = σ² + τ² + (ρ·e)²
with σ the stated cornerSigmaPx, e the tag's mean edge (px), τ (px) the floor and ρ the relative misfit. τ and ρ (and the
variance factor s², by which the solve then scales every σ_eff as before) are fitted to the residuals of the observations a
round was solved from, by maximum likelihood with a redescending loss: each observation's term is
    8·log(s²·σ_eff²) + S / (s²·σ_eff²),   S its 8 squared residuals (px²),
until S / (s²·σ_eff²) reaches the outlier gate's χ², and the value at that boundary beyond it, so that an outlier pulls on
nothing. The terms only inflate the stated σ, never shrink it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from cfcal.transforms import _clean

#: Below this many observations the error model is not fitted (τ = ρ = 0): the stated σ and the variance factor, as before.
MIN_OBSERVATIONS = 30
#: The bounds of τ (px) and ρ; LOG_ZERO is the log-parameter a term at its lower bound has (it counts as absent).
TAU_MAX_PX = 20.0
RHO_MAX = 0.2
LOG_ZERO = math.log(1e-9)
#: τ and ρ are used only when 2·ΔNLL over the stated σ × one factor exceeds χ²₂(1 − 10⁻³): two more parameters must earn it.
LIKELIHOOD_RATIO = 13.816


@dataclass(frozen=True)
class ErrorModel:
    tau_px: float = 0.0
    rho: float = 0.0
    s2: float = 1.0  # the stated σ's own factor
    observations: int = 0
    improvement: float = 0.0  # 2·ΔNLL of the full model over the stated σ × one factor

    def sigma(self, sigma_px, edge_px):
        """σ_eff (px per axis) for stated σ and edges (arrays): the stated σ never shrinks (its factor is max(s², 1))."""
        sigma_px, edge_px = np.asarray(sigma_px, dtype=float), np.asarray(edge_px, dtype=float)
        return np.sqrt(max(self.s2, 1.0) * sigma_px ** 2 + self.tau_px ** 2 + (self.rho * edge_px) ** 2)

    @property
    def active(self) -> bool:
        return self.tau_px > 0 or self.rho > 0

    def to_json(self) -> dict:
        return {'statedSigmaFactor': _clean(math.sqrt(self.s2), 9), 'floorPx': _clean(self.tau_px, 9), 'relativeMisfit': _clean(self.rho, 9),
                'observations': self.observations, 'likelihoodRatio': _clean(min(self.improvement, 1e12), 6)}


def edges(corners: np.ndarray) -> np.ndarray:
    """(n, 4, 2) corners → (n,) mean edge (px)."""
    corners = np.asarray(corners, dtype=float).reshape(-1, 4, 2)
    return np.linalg.norm(corners - np.roll(corners, -1, axis=1), axis=2).mean(axis=1)


def fit(squared_px: np.ndarray, sigma_px: np.ndarray, edge_px: np.ndarray, cap: float) -> ErrorModel:
    """The error model from each observation's sum of 8 squared residuals (px²), its stated σ and its edge; `cap` is the χ² at
    which an observation stops counting (the outlier gate's). τ and ρ are kept only when they explain the residuals
    significantly better than the stated σ times one factor (the likelihood-ratio test, LIKELIHOOD_RATIO); else the model is
    inactive and the solve is as without it."""
    S = np.asarray(squared_px, dtype=float)
    s = np.asarray(sigma_px, dtype=float)
    e = np.asarray(edge_px, dtype=float)
    ok = np.isfinite(S) & (s > 0) & (e > 0)
    S, s, e = S[ok], s[ok], e[ok]
    n = int(S.size)
    if n < MIN_OBSERVATIONS:
        return ErrorModel(observations=n)
    s2, e2 = s * s, e * e
    beyond = 8 * np.log(np.maximum(S, 1e-300) / cap) + cap  # the redescending part: the term at v = S / cap

    def nll(p):
        a, t, r = np.exp(p[0]), np.exp(2 * p[1]), np.exp(2 * p[2])
        v = a * s2 + t + r * e2
        u = S / v
        return float(np.where(u <= cap, 8 * np.log(v) + u, beyond).sum())

    a0 = math.log(max(float(np.median(S / s2)) / 7.344, 1e-12))  # the median of χ²₈ is 7.344
    bounds_a = (math.log(1e-8), math.log(1e8))
    null = minimize(lambda p: nll([p[0], LOG_ZERO, LOG_ZERO]), [a0], method='L-BFGS-B', bounds=[bounds_a])
    best = None
    floor0 = math.sqrt(float(np.median(S)) / 8)
    for t0 in (math.log(1e-3 * floor0), math.log(floor0)):
        for r0 in (math.log(1e-4), math.log(max(floor0 / float(np.median(e)), 1e-5))):
            res = minimize(nll, [float(null.x[0]), t0, r0], method='L-BFGS-B',
                           bounds=[bounds_a, (LOG_ZERO, math.log(TAU_MAX_PX)), (LOG_ZERO, math.log(RHO_MAX))])
            if best is None or res.fun < best.fun:
                best = res
    improvement = 2 * (float(null.fun) - float(best.fun))
    if improvement <= LIKELIHOOD_RATIO:
        return ErrorModel(0.0, 0.0, float(math.exp(null.x[0])), n, max(improvement, 0.0))
    a, lt, lr = best.x
    tau = 0.0 if lt <= LOG_ZERO + 1e-6 else math.exp(lt)
    rho = 0.0 if lr <= LOG_ZERO + 1e-6 else math.exp(lr)
    return ErrorModel(tau, rho, float(math.exp(a)), n, improvement)
