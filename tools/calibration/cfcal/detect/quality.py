"""What cfcal detect measures about each detection, and the flags and corner σ it derives (README.md, "cfcal detect").

All of it works on the grey image and the canonical corners alone (no camera model), so it means the same for every image.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from cfcal.markers import TAG36H11_BLACK_CELLS
from cfcal.synth.scene import tag_bitmap

#: The default thresholds. `cfcal detect` records the ones it used in extensions["cfcal.detect"].thresholds.
THRESHOLDS = {
    'smallEdgePx': 20.0,  # `small`: the mean edge of the black square is under this
    'edgeOfImagePx': 10.0,  # `edge-of-image` (truncated): a corner is closer than this to the image border
    'obliqueAspect': 0.5,  # `oblique`: the shorter pair of opposite edges is under this fraction of the longer pair, …
    'obliqueSkewDeg': 30.0,  # … or an interior angle is more than this from 90°
    'blurSigmaPx': 1.2,  # `blurry`: the fitted blur σ of the tag's edges is above this, in the fit's pixels (FIT_CELL_PX)
    'lowMargin': 40.0,  # `low-margin`: AprilTag's decision margin is under this
    'occludedFraction': 0.015,  # `occluded`: more than this fraction of the tag (and its 1-cell white ring) does not fit the code
    'maxHammingUsed': 1,  # observations with more corrected bits are kept but not used
}

#: The corner σ model (README.md, "cfcal detect", "What each observation records"): σ = BASE · √(REF_EDGE / edge) · √(1 + (blurσ / BLUR_REF)²) · (1 + MARGIN_REF / margin).
SIGMA_MODEL = {'basePx': 0.016, 'refEdgePx': 30.0, 'blurRefPx': 0.55, 'marginRef': 50.0, 'minPx': 0.02, 'maxPx': 20.0}

#: Blur σ (px) tried when fitting the ideal tag; the best fit's σ is the tag's blur estimate.
BLUR_STEPS = (0.4, 0.6, 0.8, 1.0, 1.3, 1.6, 2.0, 2.5, 3.0, 4.0, 5.0)

#: A pixel does not fit the ideal tag when its residual exceeds this fraction of the fitted contrast.
RESIDUAL_FRACTION = 0.25

#: The template fit's resolution cap (#211): a tag whose cells span more than this many pixels is fitted on its crop
#: resampled (box filter) to this many pixels a cell. At full phone resolution a cell is 15–50 px, and per pixel the print's
#: grain and halftone, the phone's sharpening halo and JPEG ringing differ from the ideal tag by more than RESIDUAL_FRACTION:
#: they are finer than a cell, so at 8 px a cell they average out, while a finger or a shadow, which is not, still shows.
FIT_CELL_PX = 8.0

#: The tag's 8 black-square cells and a 1-cell white ring round them: tag36h11 always prints at least that much white.
RING_CELLS = 1


@dataclass
class Measures:
    edge_px: float
    aspect: float
    skew_deg: float
    sharpness: float  # variance of the Laplacian over the tag's quad (the issue's local sharpness)
    blur_sigma_px: float | None = None  # image px
    fit_scale: float = 1.0  # the template fit's pixels per image pixel (FIT_CELL_PX)
    code_mismatch_cells: int | None = None  # cells of the 8 × 8 square whose mean disagrees with the code
    occluded_fraction: float | None = None
    contrast: float | None = None
    fit_rms: float | None = None
    flags: list[str] = field(default_factory=list)


def edge_lengths(corners: np.ndarray) -> np.ndarray:
    return np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)


def geometry(corners: np.ndarray) -> tuple[float, float, float]:
    """(mean edge, aspect, skew): aspect = the shorter of the two opposite-edge pairs over the longer; skew = the largest
    departure of an interior angle from 90°."""
    edges = edge_lengths(corners)
    a, b = (edges[0] + edges[2]) / 2, (edges[1] + edges[3]) / 2
    aspect = min(a, b) / max(a, b) if max(a, b) > 0 else 0.0
    skew = 0.0
    for k in range(4):
        u, v = corners[k - 1] - corners[k], corners[(k + 1) % 4] - corners[k]
        cos = np.dot(u, v) / max(np.linalg.norm(u) * np.linalg.norm(v), 1e-12)
        skew = max(skew, abs(90.0 - np.degrees(np.arccos(np.clip(cos, -1, 1)))))
    return float(edges.mean()), float(aspect), float(skew)


def _crop_box(corners: np.ndarray, shape: tuple[int, int], pad: float) -> tuple[int, int, int, int]:
    lo = np.floor(corners.min(axis=0) - pad).astype(int)
    hi = np.ceil(corners.max(axis=0) + pad).astype(int) + 1
    x0, y0 = max(lo[0], 0), max(lo[1], 0)
    x1, y1 = min(hi[0], shape[1]), min(hi[1], shape[0])
    return x0, y0, x1, y1


def laplacian_sharpness(gray: np.ndarray, corners: np.ndarray) -> float:
    """Variance of the Laplacian over the tag's quad."""
    x0, y0, x1, y1 = _crop_box(corners, gray.shape, 2)
    crop = gray[y0:y1, x0:x1].astype(np.float64)
    if crop.size == 0:
        return 0.0
    lap = cv2.Laplacian(crop, cv2.CV_64F)
    mask = np.zeros(crop.shape, np.uint8)
    cv2.fillConvexPoly(mask, np.round((corners - [x0, y0]) * 16).astype(np.int32), 1, lineType=cv2.LINE_8, shift=4)
    values = lap[mask > 0]
    return float(values.var()) if values.size > 1 else 0.0


def template_fit(gray: np.ndarray, corners: np.ndarray, marker_id: int, debug: dict | None = None,
                 max_cell_px: float = FIT_CELL_PX) -> dict | None:
    """Fit the ideal tag (its code, the black border and a 1-cell white ring), mapped through the corners' homography, to
    the image: pixel ≈ black + contrast · blurred(ideal). Gives the blur σ that fits best, the contrast and the fraction
    of the tag's area that does not fit (|residual| > 25 % of the contrast, after a 1-px opening that drops lone noisy
    pixels): an occluder, a reflection or a fold. None when the tag is too close to the border to fit.

    A tag with cells of more than `max_cell_px` is fitted on its crop shrunk (INTER_AREA) to that: `fitScale` is the fit's
    pixels per image pixel (1 when not shrunk) and `blurSigmaPx` is in image pixels (the fit's σ / fitScale)."""
    cells = TAG36H11_BLACK_CELLS + 2 * RING_CELLS
    scale = 8  # template px per cell
    ideal = np.ones((cells, cells), np.float32)
    ideal[RING_CELLS:RING_CELLS + 8, RING_CELLS:RING_CELLS + 8] = tag_bitmap(marker_id).astype(np.float32)
    ideal = cv2.resize(ideal, (cells * scale, cells * scale), interpolation=cv2.INTER_NEAREST)
    # Template coordinates: the black square's corners c0..c3 (TL, TR, BR, BL as printed) at cell (1,1), (9,1), (9,9), (1,9),
    # in the pixel-centre convention (cell boundary at template pixel −0.5 + k·scale).
    lo, hi = RING_CELLS * scale - 0.5, (RING_CELLS + 8) * scale - 0.5
    src = np.array([[lo, lo], [hi, lo], [hi, hi], [lo, hi]], np.float32)
    pad = float(np.mean(edge_lengths(corners))) / 8 * RING_CELLS + 6
    x0, y0, x1, y1 = _crop_box(corners, gray.shape, pad)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    h = cv2.getPerspectiveTransform(src, (corners - [x0, y0]).astype(np.float32))
    # The fit's region: the ring and square, wholly inside the image (a crop cut by the border would bias it).
    full = np.array([[-0.5, -0.5], [cells * scale - 0.5, -0.5], [cells * scale - 0.5, cells * scale - 0.5], [-0.5, cells * scale - 0.5]], np.float32)
    outline = cv2.perspectiveTransform(full[None], h)[0] + [x0, y0]
    if (outline < -0.5).any() or (outline[:, 0] > gray.shape[1] - 0.5).any() or (outline[:, 1] > gray.shape[0] - 0.5).any():
        return None
    image = gray[y0:y1, x0:x1].astype(np.float32)
    factor = min(1.0, max_cell_px * 8 / float(np.mean(edge_lengths(corners))))
    fx = fy = 1.0
    if factor < 1:
        small = (max(int(round((x1 - x0) * factor)), 8), max(int(round((y1 - y0) * factor)), 8))
        fx, fy = small[0] / (x1 - x0), small[1] / (y1 - y0)
        image = cv2.resize(image, small, interpolation=cv2.INTER_AREA)
    # The corners in the fit's pixels (pixel-centre convention: a pixel's edge −0.5 scales about the crop's corner).
    dst = ((corners - [x0, y0] + 0.5) * [fx, fy] - 0.5).astype(np.float32)
    h = cv2.getPerspectiveTransform(src, dst)
    size = (image.shape[1], image.shape[0])
    # Render at 4× and box-filter down, as a pixel integrates light: a plain warp aliases when a cell is ~2 px.
    up = 4 if np.mean(edge_lengths(dst)) < 96 else 1
    to_fine = np.array([[up, 0, (up - 1) / 2], [0, up, (up - 1) / 2], [0, 0, 1]], np.float64)
    fine = cv2.warpPerspective(ideal, to_fine @ h, (size[0] * up, size[1] * up), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=-1)
    inside = cv2.resize((fine >= 0).astype(np.float32), size, interpolation=cv2.INTER_AREA)
    warped = cv2.resize(np.where(fine < 0, 1.0, fine).astype(np.float32), size, interpolation=cv2.INTER_AREA)
    region = inside > 0.999  # pixels wholly on the tag or its ring
    values = image[region]
    best = None
    for sigma in BLUR_STEPS:
        model = cv2.GaussianBlur(warped, (0, 0), sigma)[region]
        design = np.column_stack([np.ones_like(model), model])
        (black, contrast), *_ = np.linalg.lstsq(design, values, rcond=None)
        residual = values - (black + contrast * model)
        # A robust score: occluded pixels should not drag the blur estimate.
        score = float(np.median(np.abs(residual)))
        if best is None or score < best[0]:
            best = (score, sigma, float(black), float(contrast), residual)
    _, sigma, black, contrast, residual = best
    fit_scale = float(np.sqrt(fx * fy))
    if debug is not None:
        debug.update(image=image, region=region, model=cv2.GaussianBlur(warped, (0, 0), sigma), black=black, contrast=contrast)
    if contrast <= 1:
        return {'blurSigmaPx': sigma / fit_scale, 'fitScale': fit_scale, 'contrast': contrast, 'occludedFraction': 1.0,
                'fitRms': float(np.sqrt(np.mean(residual ** 2)))}
    # The code read cell by cell (#211): the mean of each cell's middle half, black or white about the fitted mid-level.
    # AprilTag reads a bit from one sample at the cell's centre, which at full resolution can fall on a halftone dot or grain.
    tmpl = cv2.warpPerspective(image, h, (cells * scale, cells * scale), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    means = tmpl.reshape(cells, scale, cells, scale)[:, scale // 4:scale - scale // 4, :, scale // 4:scale - scale // 4].mean(axis=(1, 3))
    square = slice(RING_CELLS, RING_CELLS + 8)
    code_mismatch = int(((means[square, square] > black + contrast / 2) != tag_bitmap(marker_id)).sum())
    bad = np.zeros(region.shape, np.uint8)
    bad[region] = (np.abs(residual) > RESIDUAL_FRACTION * contrast).astype(np.uint8)
    bad = cv2.morphologyEx(bad, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return {'blurSigmaPx': sigma / fit_scale, 'fitScale': fit_scale, 'black': black, 'contrast': contrast,
            'occludedFraction': float(bad[region].mean()), 'codeMismatchCells': code_mismatch,
            'fitRms': float(np.sqrt(np.mean(residual ** 2)))}


def corner_sigma(edge_px: float, blur_sigma_px: float | None, margin: float, model: dict = SIGMA_MODEL) -> float:
    """The corners' 1σ per axis (px), from the tag's size, its blur and AprilTag's decision margin (README.md, "cfcal detect")."""
    blur = blur_sigma_px if blur_sigma_px is not None else 2.0
    sigma = (model['basePx'] * np.sqrt(model['refEdgePx'] / max(edge_px, 1.0)) * np.sqrt(1 + (blur / model['blurRefPx']) ** 2)
             * (1 + model['marginRef'] / max(margin, 1.0)))
    return float(np.clip(sigma, model['minPx'], model['maxPx']))


def measure(gray: np.ndarray, corners: np.ndarray, marker_id: int, margin: float, hamming: int, thresholds: dict = THRESHOLDS,
            fit: dict | None = None) -> Measures:
    """Every measure of one detection, and its flags (README.md, "cfcal detect"). `fit`: the template fit the refinement
    already made (on the detector's corners, at most a few tenths of a pixel away); made here when there is none."""
    edge, aspect, skew = geometry(corners)
    m = Measures(edge_px=edge, aspect=aspect, skew_deg=skew, sharpness=laplacian_sharpness(gray, corners))
    if fit is None:
        fit = template_fit(gray, corners, marker_id)
    if fit is not None:
        m.blur_sigma_px, m.occluded_fraction, m.contrast, m.fit_rms = fit['blurSigmaPx'], fit['occludedFraction'], fit['contrast'], fit['fitRms']
        m.fit_scale = fit.get('fitScale', 1.0)
        m.code_mismatch_cells = fit.get('codeMismatchCells')
    h, w = gray.shape
    border = thresholds['edgeOfImagePx']
    # Corners are pixel-centre coordinates: the image spans [−0.5, w − 0.5].
    distance = min(float((corners[:, 0] + 0.5).min()), float((corners[:, 1] + 0.5).min()),
                   float((w - 0.5 - corners[:, 0]).min()), float((h - 0.5 - corners[:, 1]).min()))
    if distance < border:
        m.flags.append('edge-of-image')
    # Judged in the fit's pixels: blur relative to the tag's cells once they exceed FIT_CELL_PX, so the same tag is as blurry
    # at native resolution as downscaled (#211).
    if m.blur_sigma_px is not None and m.blur_sigma_px * m.fit_scale > thresholds['blurSigmaPx']:
        m.flags.append('blurry')
    if edge < thresholds['smallEdgePx']:
        m.flags.append('small')
    if aspect < thresholds['obliqueAspect'] or skew > thresholds['obliqueSkewDeg']:
        m.flags.append('oblique')
    if margin < thresholds['lowMargin']:
        m.flags.append('low-margin')
    if hamming > 0:
        m.flags.append('hamming')
    if m.occluded_fraction is not None and m.occluded_fraction > thresholds['occludedFraction']:
        m.flags.append('occluded')
    return m
