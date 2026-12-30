"""The canonical marker model (docs/calibration.md, "Marker frame" and "Canonical corner order")."""
from __future__ import annotations

import numpy as np

#: tag36h11 is 10 cells across: 1 white, 8 of black square (1 black border round 6 × 6 data cells), 1 white.
TAG36H11_BLACK_CELLS = 8
TAG36H11_DATA_CELLS = 6


def corner_model(size_mm: float) -> np.ndarray:
    """X_k(s), k = 0..3: the black square's corners c0..c3 = TL, TR, BR, BL as printed, in the marker frame (z = 0)."""
    h = float(size_mm) / 2
    return np.array([[-h, h, 0.0], [h, h, 0.0], [h, -h, 0.0], [-h, -h, 0.0]])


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
