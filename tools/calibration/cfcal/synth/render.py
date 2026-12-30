"""Ray-cast rendering of a Scene through the `opencv` camera model.

Each pixel is the mean of supersample² rays (a box filter), placed by stratified jitter: one ray at a random point of each
of the pixel's supersample × supersample cells, from a fixed generator (`PATTERN_SEED`), so that the output stays deterministic.
Unlike a regular grid or a lattice, which quantise edges coarsely in some directions (axis-aligned for a grid) and so bias
corners along those edges by up to 1/(2·supersample) px, jitter leaves an independent error per pixel that averages out along
an edge. A ray is the exact inverse of the projection, `Camera.undistort` of the pixel, so that what the image shows at a pixel
is what `Camera.project` puts there: the rendered corners and the projected ground-truth corners agree by construction. Pixel coordinates are the session's (the
origin at the centre of the top-left pixel).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from cfcal.camera import Camera
from cfcal.synth.scene import SKY, Scene
from cfcal.transforms import Pose

#: A marker lies exactly on the surface it is printed on, so on equal depth it wins: its depth is scaled by this before the test.
COPLANAR_BIAS = 1 - 1e-7
NEAR_MM = 1.0


#: The seed of the sub-pixel ray pattern: fixed, so that the scene's seed alone decides the output.
PATTERN_SEED = 0x5EED


def sample_offsets(height: int, width: int, supersample: int) -> tuple[np.ndarray, np.ndarray]:
    """The sub-pixel offsets (du, dv), (height, width, supersample²) in [−0.5, 0.5), of every pixel's rays: stratified jitter."""
    rng = np.random.default_rng(PATTERN_SEED)
    cells = (np.arange(supersample * supersample) % supersample, np.arange(supersample * supersample) // supersample)
    jitter = rng.random((2, height, width, supersample * supersample))
    du = (cells[0] + jitter[0]) / supersample - 0.5
    dv = (cells[1] + jitter[1]) / supersample - 0.5
    return du, dv


class Rays:
    """The undistorted rays of a camera: `x`, `y` (H, W, S²) at the sub-pixel samples `du`, `dv`, and `cx`, `cy` (H, W) at
    pixel centres."""

    def __init__(self, camera: Camera, supersample: int):
        self.camera, self.s = camera, supersample
        self.du, self.dv = sample_offsets(camera.height, camera.width, supersample)
        u = np.arange(camera.width, dtype=float)[None, :, None] + self.du
        v = np.arange(camera.height, dtype=float)[:, None, None] + self.dv
        xy = camera.undistort(camera.pixel_to_normalized(np.stack([u, v], axis=-1)))
        self.x, self.y = xy[..., 0], xy[..., 1]
        uc, vc = np.meshgrid(np.arange(camera.width, dtype=float), np.arange(camera.height, dtype=float))
        centre = camera.undistort(camera.pixel_to_normalized(np.stack([uc, vc], axis=-1)))
        self.cx, self.cy = centre[..., 0], centre[..., 1]


@dataclass
class Frame:
    image: np.ndarray  # (H, W) float, 0–1
    surface: np.ndarray  # (H, W, S²) the index of the surface each ray hit (−1: none)
    black: np.ndarray  # (H, W, S²) whether that hit is inside a marker's black square
    black_total: np.ndarray  # per surface: rays that hit its black square, hidden or not


def render(scene: Scene, scene_from_camera: Pose, rays: Rays) -> Frame:
    camera_from_scene = scene_from_camera.inverse()
    h, w, n = rays.x.shape
    depth = np.full((h, w, n), np.inf)
    value = np.full((h, w, n), SKY)
    surface_of = np.full((h, w, n), -1, dtype=np.int32)
    black = np.zeros((h, w, n), dtype=bool)
    black_total = np.zeros(len(scene.surfaces), dtype=np.int64)
    eye = scene_from_camera.t

    for index, surface in enumerate(scene.surfaces):
        # Back faces are not drawn: the camera must be on the surface's +z side.
        if (surface.pose.inverse().apply(eye))[2] <= 0:
            continue
        window = _window(surface.outline, camera_from_scene, rays)
        if window is None:
            continue
        r0, r1, c0, c1 = window
        x, y = rays.x[r0:r1, c0:c1], rays.y[r0:r1, c0:c1]
        # The plane (a, b, 1) maps to the ray Z·(x, y, 1) by H = [r1 r2 t] of cameraFromSurface, so H⁻¹·(x, y, 1) = (a, b, 1)/Z.
        pose = camera_from_scene @ surface.pose
        hinv = np.linalg.inv(np.column_stack([pose.R[:, 0], pose.R[:, 1], pose.t]))
        wz = hinv[2, 0] * x + hinv[2, 1] * y + hinv[2, 2]
        ahead = wz > 0
        with np.errstate(divide='ignore', invalid='ignore'):
            z = np.where(ahead, 1 / wz, np.inf)
            a = (hinv[0, 0] * x + hinv[0, 1] * y + hinv[0, 2]) * z
            b = (hinv[1, 0] * x + hinv[1, 1] * y + hinv[1, 2]) * z
        hit = ahead & surface.inside(a, b)
        if not hit.any():
            continue
        in_black = hit & surface.black(a, b) if surface.black is not None else None
        if in_black is not None:
            black_total[index] = int(in_black.sum())
        test = z * COPLANAR_BIAS if surface.kind == 'marker' else z
        win = hit & (test < depth[r0:r1, c0:c1])
        if not win.any():
            continue
        depth[r0:r1, c0:c1][win] = z[win]
        value[r0:r1, c0:c1][win] = surface.shade(a[win], b[win])
        surface_of[r0:r1, c0:c1][win] = index
        black[r0:r1, c0:c1][win] = in_black[win] if in_black is not None else False
    return Frame(value.mean(axis=-1), surface_of, black, black_total)


def _window(outline, camera_from_scene: Pose, rays: Rays):
    """The rows and columns (r0, r1, c0, c1) a convex surface can cover, or None when it is out of view; the whole image when
    it reaches behind the camera or has no outline (the ground)."""
    h, w = rays.cx.shape
    if outline is None:
        return 0, h, 0, w
    p = camera_from_scene.apply(outline)
    if np.any(p[:, 2] <= NEAR_MM):
        return (0, h, 0, w) if np.any(p[:, 2] > 0) else None
    # Undistorted projection is perspective, so a convex polygon's image is the hull of its vertices' images.
    x, y = p[:, 0] / p[:, 2], p[:, 1] / p[:, 2]
    covered = (rays.cx >= x.min()) & (rays.cx <= x.max()) & (rays.cy >= y.min()) & (rays.cy <= y.max())
    rows = np.flatnonzero(covered.any(axis=1))
    cols = np.flatnonzero(covered.any(axis=0))
    if rows.size == 0:
        # No pixel centre inside: out of view, or smaller than a pixel. Test the pixels round its centre when it is in view.
        cx, cy = x.mean(), y.mean()
        if not (rays.cx.min() <= cx <= rays.cx.max() and rays.cy.min() <= cy <= rays.cy.max()):
            return None
        r, c = np.unravel_index(np.argmin((rays.cx - cx) ** 2 + (rays.cy - cy) ** 2), rays.cx.shape)
        rows, cols = np.array([r]), np.array([c])
    return max(rows[0] - 2, 0), min(rows[-1] + 3, h), max(cols[0] - 2, 0), min(cols[-1] + 3, w)
