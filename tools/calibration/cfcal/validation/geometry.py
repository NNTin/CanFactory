"""Geometry for the checks: triangulating points with fixed cameras, a marker's pose with fixed cameras, and bounding boxes."""
from __future__ import annotations

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import ConvexHull, QhullError

from cfcal.markers import card_corners, corner_model
from cfcal.transforms import Pose, rotvec_to_matrix

#: The least angle between two rays for a point to count as triangulated (degrees): below it, depth is not determined.
MIN_RAY_ANGLE_DEG = 2.0


def _residuals(points_world: np.ndarray, views) -> np.ndarray:
    out = []
    for (camera, world_from_camera, uv), p in zip(views, points_world):
        pc = world_from_camera.inverse().apply(p)
        if pc[2] <= 1e-6:
            out.append(np.full(2, 1e6))
            continue
        out.append(camera.normalized_to_pixel(camera.distort(pc[:2] / pc[2])) - uv)
    return np.concatenate(out)


def triangulate(views) -> np.ndarray | None:
    """One point from ≥ 2 views [(camera, worldFromCamera, uv)], cameras fixed: the least-squares ray intersection, refined on
    the pixel residual. None when the rays are too parallel (MIN_RAY_ANGLE_DEG) to fix its depth."""
    if len(views) < 2:
        return None
    centres, directions = [], []
    for camera, world_from_camera, uv in views:
        d = world_from_camera.R @ camera.ray(np.asarray(uv, float))
        centres.append(world_from_camera.t)
        directions.append(d / np.linalg.norm(d))
    directions = np.asarray(directions)
    cosines = np.clip(directions @ directions.T, -1, 1)
    if np.degrees(np.arccos(cosines.min())) < MIN_RAY_ANGLE_DEG:
        return None
    A, b = np.zeros((3, 3)), np.zeros(3)
    for c, d in zip(centres, directions):
        P = np.eye(3) - np.outer(d, d)
        A += P
        b += P @ c
    x0 = np.linalg.solve(A, b)
    fit = least_squares(lambda x: _residuals(np.repeat(x[None], len(views), axis=0), views), x0, method='lm')
    return fit.x


def kabsch(model: np.ndarray, measured: np.ndarray) -> Pose:
    """The rigid aFromB taking `model` (B) onto `measured` (A) in least squares."""
    cm, cs = model.mean(axis=0), measured.mean(axis=0)
    H = (model - cm).T @ (measured - cs)
    U, _, Vt = np.linalg.svd(H)
    D = np.diag([1, 1, np.sign(np.linalg.det(Vt.T @ U.T))])
    R = Vt.T @ D @ U.T
    return Pose(R, cs - R @ cm)


def fit_marker_pose(size_mm: float, observations, twist_prior_mm: float | None = None) -> Pose | None:
    """A marker's worldFromMarker from its corners in ≥ 2 views [(camera, worldFromCamera, corners 4 × 2)], the cameras held
    fixed, the marker a rigid square of the known edge: Gauss–Newton on the corner reprojection error from the triangulated
    corners. With `twist_prior_mm`, the card also twists, as in cfcal solve (#227; cfcal.markers.card_corners), with that
    prior σ (mm) around 0 (its residual in the reprojection's units: px per mm of the first view's scale). None when its
    corners cannot be triangulated."""
    corners = []
    for k in range(4):
        point = triangulate([(cam, pose, c[k]) for cam, pose, c in observations])
        if point is None:
            return None
        corners.append(point)
    model = corner_model(size_mm)
    start = kabsch(model, np.asarray(corners))

    # The prior's weight: its σ as the pixels it spans in the first view (a twist of σ moves a corner about that far).
    cam0, wfc0, _ = observations[0]
    depth = float(np.linalg.norm(start.t - wfc0.t))
    prior_w = (cam0.fx / depth / twist_prior_mm) if twist_prior_mm else 0.0

    def residuals(x):
        pose = Pose(rotvec_to_matrix(x[:3]) @ start.R, start.t + x[3:6])
        world = pose.apply(card_corners(size_mm, x[6]) if twist_prior_mm else model)
        rows = [_residuals(world, [(cam, wfc, c[k]) for k in range(4)]) for cam, wfc, c in observations]
        return np.concatenate(rows + ([[x[6] * prior_w]] if twist_prior_mm else []))

    fit = least_squares(residuals, np.zeros(7 if twist_prior_mm else 6), method='lm')
    return Pose(rotvec_to_matrix(fit.x[:3]) @ start.R, start.t + fit.x[3:6])


def bbox_world(vertices: np.ndarray) -> np.ndarray:
    """The axis-aligned size (x, y, z) in the world frame."""
    return vertices.max(axis=0) - vertices.min(axis=0)


def bbox_upright(vertices: np.ndarray) -> tuple[np.ndarray, float]:
    """The size of the smallest-area box upright in the world (turned only about z): x the longer horizontal side, y the
    shorter, z the height; and the turn (degrees) of its x axis from world x. The rectangle of least area has a side on the
    convex hull of the footprint (rotating calipers)."""
    xy = vertices[:, :2]
    try:
        hull = xy[ConvexHull(xy).vertices]
    except QhullError:
        hull = xy
    best = None
    for k in range(len(hull)):
        e = hull[(k + 1) % len(hull)] - hull[k]
        if np.linalg.norm(e) < 1e-12:
            continue
        angle = np.arctan2(e[1], e[0])
        c, s = np.cos(angle), np.sin(angle)
        local = xy @ np.array([[c, -s], [s, c]])
        extent = local.max(axis=0) - local.min(axis=0)
        area = extent[0] * extent[1]
        if best is None or area < best[0] - 1e-9:
            best = (area, extent, angle)
    if best is None:
        extent, angle = xy.max(axis=0) - xy.min(axis=0), 0.0
    else:
        _, extent, angle = best
    if extent[1] > extent[0]:
        extent, angle = extent[::-1], angle + np.pi / 2
    height = vertices[:, 2].max() - vertices[:, 2].min()
    return np.array([extent[0], extent[1], height]), float(np.degrees(angle) % 180)
