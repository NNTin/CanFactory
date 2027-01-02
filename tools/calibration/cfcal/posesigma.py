"""Which camera poses of a solution are too uncertain to judge an alignment against (#213).

`cfcal dense` fits its Sim3 to the solve's camera centres and `cfcal validate` measures the `alignment` RMS against them. A
camera whose centre the solve knows only to σ|t| (the norm of `cameraPoses[].sigma.translationMm`, the centre's 1σ in the
world frame) cannot be checked against a tolerance smaller than σ|t|: one single-marker camera of the first real-photo trial
(σ|t| 37 mm) took the all-camera RMS from 3.81 mm to 8.28 mm. Such a *weak-pose* camera is left out of the fit and of the RMS,
and named. The tolerance is never loosened:

- σ|t| above the tolerance *and* above OUTLIER_FACTOR × the median σ|t|: weak. The screen is for a camera far worse placed
  than the others (a one-tag photo, σ|t| tens of mm), not for the ordinary ones. With the median just under the tolerance, a
  screen on the tolerance alone left out every ordinary camera just above it (the second real-photo trial: 9 of 25 cameras at
  σ|t| 2.53–2.89 mm against a 2.51 mm tolerance, median 2.34 mm; #233); relative to the median they stay in and are judged.
- When the median σ|t| passes NEAR_TOLERANCE_SHARE of the tolerance, the solve's poses are barely good enough for the check:
  the message names that cause and its remedy (improve the poses) beside the check's own verdict, which it does not change.
- When the median σ|t| itself exceeds the tolerance, the solve's poses are too uncertain for the check (it says so and fails:
  improve the poses).
- A camera without σ when others have one (the solve found its pose undetermined: `covariance-singular`) is weak. When no
  camera has σ (a solution from another solver, or synth's ground truth), nothing is screened, and the screen says so.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

#: A camera is weak above this many times the median σ|t| (and above the tolerance).
OUTLIER_FACTOR = 3.0
#: The median σ|t| above this share of the tolerance: the pose uncertainty is named as the likely cause of a failed check.
NEAR_TOLERANCE_SHARE = 0.8


def camera_sigmas(doc: dict, component: int) -> dict[str, float | None]:
    """σ|t| (mm) of each camera pose of a component, None where the solution records no σ."""
    out = {}
    for p in (doc.get('solution') or {}).get('cameraPoses', []):
        if p['componentId'] != component:
            continue
        sigma = (p.get('sigma') or {}).get('translationMm')
        out[p['imageId']] = float(np.linalg.norm(sigma)) if sigma else None
    return out


def spread_mm(centres) -> float:
    """The RMS distance of camera centres from their centroid (mm)."""
    c = np.asarray(centres, dtype=float)
    return float(np.sqrt(np.mean(np.sum((c - c.mean(axis=0)) ** 2, axis=1)))) if len(c) else 0.0


@dataclass
class Screen:
    tolerance_mm: float
    sigmas: dict[str, float | None]
    weak: dict[str, str] = field(default_factory=dict)  # image id → why
    median_mm: float | None = None
    limit_mm: float | None = None  # σ|t| above this is weak; None: nothing screened

    @property
    def screened(self) -> bool:
        return self.limit_mm is not None

    @property
    def exceeds_tolerance(self) -> bool:
        """The median camera σ|t| is above the tolerance: the poses cannot confirm an alignment to it."""
        return self.median_mm is not None and self.median_mm > self.tolerance_mm

    @property
    def near_tolerance(self) -> bool:
        """The median camera σ|t| is within the tolerance but above NEAR_TOLERANCE_SHARE of it: the poses barely suffice."""
        return (self.median_mm is not None and not self.exceeds_tolerance
                and self.median_mm > NEAR_TOLERANCE_SHARE * self.tolerance_mm)

    def weight(self, image_id: str) -> float:
        """1/σ² for a weighted fit (1 when nothing is screened). A camera without σ (its pose undetermined) weighs less than
        every camera with one: 1/(OUTLIER_FACTOR · the largest σ)², never more than a camera the solve did place. A σ of 0
        (not a real uncertainty) counts as the smallest positive σ."""
        if not self.screened:
            return 1.0
        known = [s for s in self.sigmas.values() if s is not None and math.isfinite(s) and s > 0]
        s = self.sigmas.get(image_id)
        if s is None or not math.isfinite(s):
            return 1.0 / (OUTLIER_FACTOR * max(known)) ** 2 if known else 1.0
        if s <= 0:
            return 1.0 / min(known) ** 2 if known else 1.0
        return 1.0 / (s * s)

    def message(self) -> str:
        if not self.screened:
            return 'The solution records no camera pose σ, so no camera was screened for a weak pose.'
        text = ''
        if self.weak:
            names = ', '.join(f'{i} ({"no σ" if self.sigmas[i] is None else f"σ|t| {self.sigmas[i]:.2f} mm"})'
                              for i in sorted(self.weak))
            text += (f'{len(self.weak)} camera(s) with a weak solve pose (σ|t| above {self.limit_mm:.3g} mm) left out: {names}. ')
        if self.exceeds_tolerance:
            text += (f'SOLVE POSE UNCERTAINTY EXCEEDS THE ALIGNMENT TOLERANCE: the median camera σ|t| is {self.median_mm:.3g} mm, '
                     f'above {self.tolerance_mm:.3g} mm, so the solve cannot place the cameras to within it. Improve the poses: '
                     'calibrate the intrinsics (cfcal intrinsics board), use bigger or closer markers, more markers per photo, '
                     'or a higher resolution. ')
        elif self.near_tolerance:
            text += (f'SOLVE POSE UNCERTAINTY NEAR THE ALIGNMENT TOLERANCE: the median camera σ|t| is {self.median_mm:.3g} mm, '
                     f'{self.median_mm / self.tolerance_mm:.0%} of {self.tolerance_mm:.3g} mm, so the solve places its cameras '
                     'barely within it. If the check fails, the likely cause is these poses, not one wrong camera: improve them '
                     '(calibrate the intrinsics with cfcal intrinsics board, use bigger or closer markers, more markers per '
                     'photo, or a higher resolution) rather than dropping photos. ')
        return text

    def to_json(self) -> dict:
        def r(v):
            return None if v is None else round(float(v), 4)
        return {'screened': self.screened, 'toleranceMm': r(self.tolerance_mm), 'medianSigmaMm': r(self.median_mm),
                'weakAboveMm': r(self.limit_mm), 'exceedsTolerance': self.exceeds_tolerance,
                'nearTolerance': self.near_tolerance, 'nearToleranceShare': NEAR_TOLERANCE_SHARE,
                'weakPoseImages': {i: {'sigmaMm': r(self.sigmas[i]), 'reason': why} for i, why in sorted(self.weak.items())}}


def screen(sigmas: dict[str, float | None], tolerance_mm: float) -> Screen:
    """Which cameras are weak against `tolerance_mm` (the rules above)."""
    known = [s for s in sigmas.values() if s is not None]
    out = Screen(tolerance_mm, dict(sigmas))
    if not known:
        return out
    out.median_mm = float(np.median(known))
    relative = OUTLIER_FACTOR * out.median_mm
    out.limit_mm = max(tolerance_mm, relative)
    for image_id, s in sigmas.items():
        if s is None:
            out.weak[image_id] = 'no σ: the solve left its pose undetermined'
        elif not math.isfinite(s) or s > out.limit_mm:
            out.weak[image_id] = (f'σ|t| above the tolerance {tolerance_mm:.3g} mm (and {OUTLIER_FACTOR:g} × the median '
                                  f'{out.median_mm:.3g} mm)' if tolerance_mm >= relative else
                                  f'σ|t| above {OUTLIER_FACTOR:g} × the median {out.median_mm:.3g} mm (and the tolerance '
                                  f'{tolerance_mm:.3g} mm)')
    return out
