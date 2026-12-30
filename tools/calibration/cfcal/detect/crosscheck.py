"""The optional cross-check: OpenCV ArUco (`DICT_APRILTAG_36h11`), an independent implementation, on the same image.

It runs in cfcal's own process; pupil-apriltags never does (apriltag.py), so the two libraries do not share a process.

ArUco returns c0..c3 in the canonical order. Its corner refinement matters (measured on the #186 fixtures' clean tags of
20 px or more, against the ground truth):

| `cornerRefinementMethod` | median / p90 corner error |
| --- | --- |
| NONE | 0.64 / 1.05 px, pulled 0.5 px towards the centre |
| SUBPIX | 0.38 / 0.73 px, pulled 0.28 px towards the centre |
| CONTOUR | 0.68 / 0.89 px |
| APRILTAG | 0.61 / 0.73 px, offset (+0.43, +0.43) px: AprilTag's pixel-corner origin again |
| APRILTAG, −0.5 px | **0.13 / 0.26 px** |

So the cross-check uses APRILTAG refinement and the same −0.5 px origin shift as the primary detector.
"""
from __future__ import annotations

import cv2
import numpy as np

from cfcal import limit_opencv_threads

limit_opencv_threads()

PIXEL_OFFSET_PX = -0.5
REFINEMENT = 'CORNER_REFINE_APRILTAG'


def detector() -> cv2.aruco.ArucoDetector:
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_APRILTAG
    return cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11), params)


def detect(aruco: cv2.aruco.ArucoDetector, gray: np.ndarray) -> list[tuple[int, np.ndarray]]:
    """(id, canonical corners) for every tag ArUco finds."""
    corners, ids, _ = aruco.detectMarkers(gray)
    if ids is None:
        return []
    return [(int(i), c.reshape(4, 2).astype(float) + PIXEL_OFFSET_PX) for i, c in zip(ids.ravel(), corners)]


def agreement(corners: np.ndarray, candidates: list[tuple[int, np.ndarray]], marker_id: int) -> float | None:
    """The largest corner distance (px) to ArUco's detection of the same id (the nearest, if it has several); None if ArUco
    did not find it."""
    best = None
    for i, other in candidates:
        if i == marker_id:
            d = float(np.linalg.norm(other - corners, axis=1).max())
            best = d if best is None else min(best, d)
    return best
