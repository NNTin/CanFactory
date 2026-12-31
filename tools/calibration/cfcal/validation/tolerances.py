"""The default tolerances of `cfcal validate`, from the owner's accuracy target on #181 (question 9): ±0.3 mm on features
under 50 mm and ±0.5 % overall. They are never loosened silently: an override is recorded in the check's message, in
`extensions["cfcal.validate"].tolerances` and at the top of the report, and one looser than the default says so.
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: ±0.3 mm on a feature under 50 mm.
FEATURE_MM = 0.3
FEATURE_LIMIT_MM = 50.0
#: ±0.5 % overall.
OVERALL_PERCENT = 0.5


def length_tolerance_mm(length_mm: float) -> float:
    """The owner's rule for a length: 0.3 mm under 50 mm, else 0.5 % of it. Read literally: from 50 mm on, 0.5 % (0.25 mm at
    50 mm) is tighter than 0.3 mm, and the rule is not rounded up to the looser of the two."""
    return FEATURE_MM if abs(length_mm) < FEATURE_LIMIT_MM else OVERALL_PERCENT / 100 * abs(length_mm)


#: The fixed defaults, by check id: (value, unit, 'max' when the measured value must not exceed it, 'min' when it must reach it).
#: Checks judged by the length rule above (marker-edge-length-max, holdout-marker-distance, bbox-*) have no entry: their
#: tolerance depends on the length measured. A --tolerance for one of those replaces the rule by a fixed value in mm.
FIXED = {
    # The mean relative error of the triangulated marker edges: the scale error of the mesh's frame. ±0.5 % overall.
    'marker-edge-length': (OVERALL_PERCENT, '%', 'max'),
    # The RMS corner reprojection error of the solution, recomputed (px). 1 px: twice the solver's default corner σ (0.5 px).
    'reprojection': (1.0, 'px', 'max'),
    # The dense model's mean feature-track reprojection error, as cfcal dense recorded it (COLMAP's own figure; px). 1 px, as the
    # solution's: the dense skill's "below about 1 px is healthy".
    'reprojection-dense': (1.0, 'px', 'max'),
    # The share of the crop box's visible surface seen from two or more cameras.
    'completeness': (0.9, 'ratio', 'min'),
}
#: The alignment: the RMS of the aligned camera centres against #189's, within 0.5 % of the cameras' spread (the RMS distance of
#: their centres from their centroid): the owner's overall target over the region the alignment spans.
ALIGNMENT_SPREAD_PERCENT = OVERALL_PERCENT
#: Fewest images the Sim3 must use (#190: at least 3 shared images).
ALIGNMENT_MIN_COUNT = 3

OVERRIDABLE = ('marker-edge-length', 'marker-edge-length-max', 'holdout-marker-distance', 'reprojection', 'reprojection-dense',
               'alignment', 'completeness', 'bbox')


@dataclass
class Tolerances:
    """The defaults, with the user's overrides (`--tolerance ID=VALUE`)."""
    overrides: dict[str, float] = field(default_factory=dict)

    def fixed(self, check: str) -> tuple[float, str, str, bool]:
        """(tolerance, unit, sense, looser than the default) for a check with a fixed default."""
        default, unit, sense = FIXED[check]
        value = self.overrides.get(check, default)
        looser = value > default if sense == 'max' else value < default
        return value, unit, sense, looser

    def length(self, check: str, length_mm: float) -> tuple[float, bool]:
        """(tolerance in mm, looser than the default) for a length of `length_mm`, by the rule or an override."""
        default = length_tolerance_mm(length_mm)
        if check in self.overrides:
            value = self.overrides[check]
            return value, value > default
        return default, False

    def rule_text(self, check: str) -> str:
        """How a length check's tolerance was set: the rule, or the override that replaced it."""
        if check in self.overrides:
            return f'--tolerance {check}={self.overrides[check]:g} replaces the rule of 0.3 mm under 50 mm, else 0.5 %'
        return '0.3 mm under 50 mm, else 0.5 %'

    def note(self, check: str, looser: bool) -> str:
        if check not in self.overrides:
            return ''
        return (f'TOLERANCE OVERRIDDEN to {self.overrides[check]:g}' + (', LOOSER THAN THE DEFAULT' if looser else '') + '. ')

    def record(self) -> dict:
        return {'rule': {'featureMm': FEATURE_MM, 'featureLimitMm': FEATURE_LIMIT_MM, 'overallPercent': OVERALL_PERCENT},
                'fixed': {k: {'value': v, 'unit': u, 'sense': s} for k, (v, u, s) in FIXED.items()},
                'alignmentSpreadPercent': ALIGNMENT_SPREAD_PERCENT, 'alignmentMinCount': ALIGNMENT_MIN_COUNT,
                'overrides': dict(self.overrides)}
