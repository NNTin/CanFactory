"""cfcal's sub-pixel corner refinement (`--refine area-edges`, the default): area-based edge crossings, a line per edge, and
the corners where neighbouring lines meet.

Along each edge of the black square (12–88 % of its length, away from the corners), the image is sampled on short profiles
across the edge (±0.45 cell, bilinear, 0.25 px steps). With the tag's black and white levels b and w, the integral of
(w − I) / (w − b) along a profile is the length of black on it, so the edge's offset is that length minus the profile's inner
half: area is conserved whatever the edge's blur, as long as the profile reaches both levels' plateaus. The levels come from
the template fit (quality.template_fit), which sees the whole tag; without it, from each profile's ends. A line is fitted
to each edge's points (total least squares, with points more than 4 MAD off dropped twice, which removes an occluder's
bites), and corner k is where edges k−1 and k meet. Two iterations.

Measured on the #186 fixtures (clean tags of 20 px or more, the largest of the four corner errors per tag, against the
ground truth): AprilTag's own corners (refine_edges, −0.5 px) median 0.12, max 0.44 px; refined, median 0.044, max 0.080 px.
On the 7 px motion-blurred images: median 0.56 → 0.11 px, max 1.37 → 0.35 px. OpenCV's `cornerSubPix` made them worse
(median 0.32 px), so it is not offered.
"""
from __future__ import annotations

import cv2
import numpy as np

METHODS = ('area-edges', 'apriltag')
STEP_PX = 0.25


def refine_corners(gray: np.ndarray, corners: np.ndarray, levels: tuple[float, float] | None = None, iterations: int = 2) -> np.ndarray | None:
    """The refined c0..c3, or None when an edge cannot be refined (too few points, parallel lines, or a jump of over 3 px)."""
    image = gray.astype(np.float32)
    start = np.asarray(corners, dtype=float)
    c = start.copy()
    for _ in range(iterations):
        centre = c.mean(axis=0)
        edges = np.linalg.norm(np.roll(c, -1, axis=0) - c, axis=1)
        half = float(np.clip(0.45 * edges.mean() / 8, 1.0, 4.0))
        offsets = np.arange(-half, half + 1e-9, STEP_PX)
        lines = []
        for k in range(4):
            a, b = c[k], c[(k + 1) % 4]
            length = float(np.linalg.norm(b - a))
            if length < 2:
                return None
            d = (b - a) / length
            n = np.array([d[1], -d[0]])
            if np.dot((a + b) / 2 - centre, n) < 0:
                n = -n  # outward: black inside, white outside
            ts = np.linspace(0.12, 0.88, max(6, int(length)))
            points = a[None] + (ts * length)[:, None] * d[None]
            grid = points[:, None, :] + offsets[None, :, None] * n[None, None, :]
            profiles = cv2.remap(image, grid[..., 0].astype(np.float32), grid[..., 1].astype(np.float32), cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_REPLICATE)
            if levels is not None:
                black = np.full(len(ts), float(levels[0]))
                white = np.full(len(ts), float(levels[1]))
            else:
                black, white = profiles[:, :2].mean(axis=1), profiles[:, -2:].mean(axis=1)
            contrast = white - black
            ok = contrast > 10
            if ok.sum() < 3:
                return None
            fraction = np.clip((white[ok, None] - profiles[ok]) / contrast[ok, None], -0.2, 1.2)
            black_length = (fraction[:, :-1] + fraction[:, 1:]).sum(axis=1) / 2 * STEP_PX
            p = points[ok] + (black_length - half)[:, None] * n[None]
            line = _fit_line(p)
            if line is None:
                return None
            lines.append(line)
        new = []
        for k in range(4):
            (p1, d1), (p2, d2) = lines[k - 1], lines[k]
            a = np.column_stack([d1, -d2])
            if abs(np.linalg.det(a)) < 1e-6:
                return None
            s = np.linalg.solve(a, p2 - p1)
            new.append(p1 + s[0] * d1)
        new = np.array(new)
        if not np.isfinite(new).all() or np.linalg.norm(new - start, axis=1).max() > 3:
            return None
        c = new
    return c


def _fit_line(p: np.ndarray):
    mean = direction = None
    for _ in range(3):
        if len(p) < 3:
            return None
        mean = p.mean(axis=0)
        _, _, vt = np.linalg.svd(p - mean)
        direction = vt[0]
        normal = np.array([-direction[1], direction[0]])
        r = (p - mean) @ normal
        mad = float(np.median(np.abs(r - np.median(r)))) + 1e-6
        keep = np.abs(r) < max(4 * 1.4826 * mad, 0.05)
        if keep.all():
            break
        p = p[keep]
    return mean, direction
