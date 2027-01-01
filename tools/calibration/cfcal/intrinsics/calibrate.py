"""Board calibration: OpenCV `calibrateCamera` on views of a known planar board, with honest uncertainty and coverage checks.

The model is v1's only one, `opencv`: pinhole with [k1, k2, p1, p2, k3] (owner decision Q6 on #181: a phone's main lens, no
fisheye). Pixel coordinates are the session's, whose origin is the centre of the top-left pixel: OpenCV's own convention,
so corners go to OpenCV unchanged.

What it reports (README.md, "cfcal intrinsics"):

- `rmsPx`: the RMS reprojection error over every used corner, √(Σ‖e‖² / N), OpenCV's definition; and the same per view.
- `stddev`: OpenCV's `stdDeviationsIntrinsics`, the square root of the diagonal of (JᵀJ)⁻¹ scaled by the residual variance
  Σ‖e‖² / (2N − parameters). It is the 1σ of each parameter **if the model is right and the corners' errors are independent**;
  a sheet that is not flat or a lens the model does not fit makes it optimistic. A fixed parameter has σ 0 (it is assumed).
- `coverage`: where in the image the used corners fall. Distortion is fitted where corners are and extrapolated elsewhere.
- `tiltDeg` per view: the angle between the board's normal and the optical axis. Fronto-parallel views alone leave the focal
  length and the board's distance confounded.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from cfcal import limit_opencv_threads
from cfcal.camera import Camera

limit_opencv_threads()

#: The parameters `stdDeviationsIntrinsics` lists first, in its order.
PARAMETERS = ('fx', 'fy', 'cx', 'cy', 'k1', 'k2', 'p1', 'p2', 'k3')
MIN_VIEWS = 4  # refused below this
RECOMMENDED_VIEWS = (15, 30)
#: A view whose RMS exceeds max(OUTLIER_FLOOR_PX, OUTLIER_FACTOR × the median view RMS) is dropped once and the fit repeated.
OUTLIER_FACTOR, OUTLIER_FLOOR_PX = 3.0, 1.0
#: Coverage: a grid of GRID_COLUMNS columns (rows by the aspect ratio); each image corner's box is CORNER_BOX of each side.
GRID_COLUMNS, CORNER_BOX = 8, 0.2
WARN = {
    'gridFraction': 0.6,  # fewer occupied grid cells than this: the corners are poorly spread
    'maxRadius': 0.85,  # the farthest corner, as a fraction of the half diagonal: the image's rim is extrapolated
    'tiltedDeg': 20.0, 'tiltedViews': 3,  # at least this many views tilted by at least this much
    'rmsPx': 1.0,
    'relativeFocalSigma': 0.005,  # σ(fx)/fx above 0.5 %
    'principalSigmaPx': 2.0,
}


@dataclass
class View:
    """One view of one board: a photo and one page of the layout."""
    image_id: str
    page: int
    marker_ids: list[int]
    object_points: np.ndarray  # (N, 3) mm, the sheet frame
    image_points: np.ndarray  # (N, 2) px


@dataclass
class Calibration:
    camera: Camera
    rms_px: float
    stddev: dict
    fixed: list[str]
    views: list[dict]  # per view: imageId, page, markers, points, rmsPx, tiltDeg, distanceMm, used
    coverage: dict
    warnings: list[str] = field(default_factory=list)
    iterations: int = 1


def _flags(fix_k3: bool, zero_tangential: bool, square_pixels: bool = False) -> tuple[int, list[str]]:
    flags, fixed = 0, []
    if square_pixels:
        # fx / fy held at the start's ratio, 1 (#216): one focal length, fx = fy.
        flags |= cv2.CALIB_FIX_ASPECT_RATIO
        fixed.append('fy/fx')
    if fix_k3:
        flags |= cv2.CALIB_FIX_K3
        fixed.append('k3')
    if zero_tangential:
        flags |= cv2.CALIB_ZERO_TANGENT_DIST
        fixed += ['p1', 'p2']
    return flags, fixed


def _fit(views: list[View], size: tuple[int, int], flags: int):
    criteria = (cv2.TERM_CRITERIA_COUNT + cv2.TERM_CRITERIA_EPS, 200, 1e-12)
    objects = [v.object_points.astype(np.float32) for v in views]
    images = [v.image_points.astype(np.float32).reshape(-1, 1, 2) for v in views]
    # float32 is what calibrateCamera takes; float32 holds a 4000 px coordinate to ~0.0002 px.
    start = np.eye(3) if flags & cv2.CALIB_FIX_ASPECT_RATIO else None  # its ratio fx / fy = 1 is what the flag holds
    rms, K, dist, rvecs, tvecs, std_intrinsics, _, per_view = cv2.calibrateCameraExtended(
        objects, images, size, start, None, flags=flags, criteria=criteria)
    return rms, K, dist.ravel(), rvecs, tvecs, std_intrinsics.ravel(), per_view.ravel()


def coverage(points: np.ndarray, width: int, height: int) -> dict:
    """Where the used corners (N, 2) fall: the fraction of grid cells hit, the points near each image corner, and the
    farthest point from the centre as a fraction of the half diagonal."""
    columns = GRID_COLUMNS
    rows = max(1, round(columns * height / width))
    if len(points) == 0:
        return {'grid': [columns, rows], 'gridFraction': 0.0, 'cornerBoxes': {k: 0 for k in ('topLeft', 'topRight', 'bottomRight', 'bottomLeft')},
                'maxRadius': 0.0, 'points': 0}
    u = np.clip(((points[:, 0] + 0.5) / width * columns).astype(int), 0, columns - 1)
    v = np.clip(((points[:, 1] + 0.5) / height * rows).astype(int), 0, rows - 1)
    hit = np.zeros((rows, columns), dtype=bool)
    hit[v, u] = True
    bw, bh = CORNER_BOX * width, CORNER_BOX * height
    left, right = points[:, 0] < bw, points[:, 0] > width - bw
    top, bottom = points[:, 1] < bh, points[:, 1] > height - bh
    centre = np.array([(width - 1) / 2, (height - 1) / 2])
    radius = np.linalg.norm(points - centre, axis=1).max() / math.hypot(width / 2, height / 2)
    return {'grid': [columns, rows], 'gridFraction': round(float(hit.mean()), 4),
            'cornerBoxes': {'topLeft': int((top & left).sum()), 'topRight': int((top & right).sum()),
                            'bottomRight': int((bottom & right).sum()), 'bottomLeft': int((bottom & left).sum())},
            'maxRadius': round(float(radius), 4), 'points': int(len(points))}


def calibrate(views: list[View], width: int, height: int, fix_k3: bool = False, zero_tangential: bool = False,
              drop_outliers: bool = True, square_pixels: bool = False) -> Calibration:
    """Calibrate from `views`. Raises ValueError when there are too few views to calibrate at all."""
    if len(views) < MIN_VIEWS:
        raise ValueError(f'{len(views)} usable board views; calibration needs at least {MIN_VIEWS} and should have '
                         f'{RECOMMENDED_VIEWS[0]}–{RECOMMENDED_VIEWS[1]}.')
    flags, fixed = _flags(fix_k3, zero_tangential, square_pixels)
    used = list(views)
    dropped: dict[int, float] = {}
    rms, K, dist, rvecs, tvecs, std, per_view = _fit(used, (width, height), flags)
    iterations = 1
    if drop_outliers:
        limit = max(OUTLIER_FLOOR_PX, OUTLIER_FACTOR * float(np.median(per_view)))
        bad = [i for i, e in enumerate(per_view) if e > limit]
        if bad and len(used) - len(bad) >= MIN_VIEWS:
            for i in bad:
                dropped[id(used[i])] = float(per_view[i])
            used = [v for i, v in enumerate(used) if i not in bad]
            rms, K, dist, rvecs, tvecs, std, per_view = _fit(used, (width, height), flags)
            iterations = 2

    camera = Camera(width, height, float(K[0, 0]), float(K[1, 1]), float(K[0, 2]), float(K[1, 2]), tuple(float(d) for d in dist[:5]))
    if square_pixels:  # OpenCV reports the tied fx as fixed (σ 0): it is fy, with fy's σ
        std = std.copy()
        std[0] = std[1]
    stddev = {'fx': float(std[0]), 'fy': float(std[1]), 'cx': float(std[2]), 'cy': float(std[3]),
              'distortion': [float(s) for s in std[4:9]]}
    per_view_of = {id(v): (float(e), r, t) for v, e, r, t in zip(used, per_view, rvecs, tvecs)}
    out_views = []
    for view in views:
        entry = {'imageId': view.image_id, 'page': view.page, 'markers': view.marker_ids, 'points': int(len(view.image_points))}
        if id(view) in per_view_of:
            error, rvec, tvec = per_view_of[id(view)]
            R, _ = cv2.Rodrigues(rvec)
            entry.update({'rmsPx': round(error, 4), 'tiltDeg': round(math.degrees(math.acos(min(1.0, abs(R[2, 2])))), 2),
                          'distanceMm': round(float(np.linalg.norm(tvec)), 2), 'used': True})
        else:
            entry.update({'rmsPx': round(dropped[id(view)], 4), 'used': False, 'reason': 'outlier'})
        out_views.append(entry)

    points = np.concatenate([v.image_points for v in used])
    cover = coverage(points, width, height)
    result = Calibration(camera, float(rms), stddev, fixed, out_views, cover, iterations=iterations)
    result.warnings = warnings(result, len(used))
    return result


def warnings(result: Calibration, used_views: int) -> list[str]:
    out = []
    c, s, camera = result.coverage, result.stddev, result.camera
    if used_views < RECOMMENDED_VIEWS[0]:
        out.append(f'Only {used_views} views were used; shoot {RECOMMENDED_VIEWS[0]}–{RECOMMENDED_VIEWS[1]}.')
    dropped = [v['imageId'] for v in result.views if not v['used']]
    if dropped:
        out.append(f'Dropped as outliers (view RMS far above the others): {", ".join(dropped)}. Check them for blur, a bent '
                   'sheet or a refocus.')
    if c['gridFraction'] < WARN['gridFraction']:
        out.append(f'The corners are poorly spread: they cover {c["gridFraction"]:.0%} of a {c["grid"][0]} × {c["grid"][1]} '
                   'grid over the image. Move the sheet into every part of the frame, edges and corners included.')
    empty = [k for k, n in c['cornerBoxes'].items() if n == 0]
    if empty:
        out.append(f'No corners near the image\'s {", ".join(empty)} corner(s): the distortion there is extrapolated, not measured.')
    if c['maxRadius'] < WARN['maxRadius']:
        out.append(f'The farthest corner is at {c["maxRadius"]:.0%} of the half diagonal: the image\'s rim is extrapolated.')
    tilted = sum(1 for v in result.views if v['used'] and v['tiltDeg'] >= WARN['tiltedDeg'])
    if tilted < WARN['tiltedViews']:
        out.append(f'Only {tilted} views are tilted by {WARN["tiltedDeg"]:g}° or more: near fronto-parallel views leave the '
                   'focal length poorly determined. Tilt the sheet (or the phone) by 20–45° in different directions.')
    if result.rms_px > WARN['rmsPx']:
        out.append(f'The RMS reprojection error is {result.rms_px:.2f} px: a sheet that is not flat, a refocus, motion blur or '
                   'a lens the model does not fit. A good calibration is well under 0.5 px.')
    if s['fx'] / camera.fx > WARN['relativeFocalSigma'] or s['fy'] / camera.fy > WARN['relativeFocalSigma']:
        out.append(f'The focal length is uncertain: σ(fx) = {s["fx"]:.2f} px ({s["fx"] / camera.fx:.2%}). More tilted views help.')
    if max(s['cx'], s['cy']) > WARN['principalSigmaPx']:
        out.append(f'The principal point is uncertain: σ(cx, cy) = ({s["cx"]:.2f}, {s["cy"]:.2f}) px.')
    return out
