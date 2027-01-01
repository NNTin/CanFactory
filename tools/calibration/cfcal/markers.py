"""The canonical marker model (docs/calibration.md, "Marker frame" and "Canonical corner order")."""
from __future__ import annotations

import math

import numpy as np

#: tag36h11 is 10 cells across: 1 white, 8 of black square (1 black border round 6 × 6 data cells), 1 white.
TAG36H11_BLACK_CELLS = 8
TAG36H11_DATA_CELLS = 6


def corner_model(size_mm: float) -> np.ndarray:
    """X_k(s), k = 0..3: the black square's corners c0..c3 = TL, TR, BR, BL as printed, in the marker frame (z = 0)."""
    h = float(size_mm) / 2
    return np.array([[-h, h, 0.0], [h, h, 0.0], [h, -h, 0.0], [-h, -h, 0.0]])


#: A card's twist mode (#227): c0 and c2 out of its plane by +w, c1 and c3 by −w.
TWIST = np.array([1.0, -1.0, 1.0, -1.0])


def card_corners(size_mm: float, twist_mm: float = 0.0) -> np.ndarray:
    """The corners of a card twisted by w (cfcal solve, #227): c0 and c2 w out of its plane, c1 and c3 −w, and drawn in so that
    every edge keeps the printed length s (paper does not stretch): in the plane, the square's half-size is √((s/2)² − w²).
    w = 0 is `corner_model`."""
    X = corner_model(size_mm)
    if twist_mm:
        h = float(size_mm) / 2
        X[:, :2] *= math.sqrt(max(1 - (twist_mm / h) ** 2, 0.0))
        X[:, 2] = TWIST * twist_mm
    return X


def card_twists(doc: dict) -> dict[str, float]:
    """Each card's twist w (mm) that `cfcal solve` fitted (extensions["cfcal.solve"].cards; empty with --rigid-cards)."""
    cards = ((doc.get('extensions') or {}).get('cfcal.solve') or {}).get('cards') or {}
    return {k: float(v['twistMm']) for k, v in cards.items() if isinstance(v, dict) and 'twistMm' in v}


def edge_mm(marker: dict) -> float:
    """The edge `s` a solver uses: `measuredSizeMm`, else `sizeMm`."""
    return float(marker.get('measuredSizeMm', marker['sizeMm']))


def marker_key(ref: dict) -> str:
    """A marker's key: `tag36h11:10`, from a marker (`id`) or a marker ref / observation (`markerId`)."""
    return f"{ref['family']}:{ref['markerId'] if 'markerId' in ref else ref['id']}"


def signed_area(corners) -> float:
    """Shoelace area with v down: positive when c0..c3 run clockwise in the image, as a marker seen from its face does."""
    c = np.asarray(corners, dtype=float)
    u, v = c[:, 0], c[:, 1]
    return float((u * np.roll(v, -1) - np.roll(u, -1) * v).sum() / 2)
