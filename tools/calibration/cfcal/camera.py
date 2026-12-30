"""The `opencv` camera model of v1: pinhole projection with OpenCV's radial-tangential distortion [k1, k2, p1, p2, k3]
(docs/calibration.md, "cameras[]"). Pixel coordinates are in the session's image frame: the origin is the centre of the
top-left pixel, u right, v down.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from cfcal.transforms import Pose

DISTORTION_LENGTH = 5


@dataclass(frozen=True)
class Camera:
    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float
    distortion: tuple = field(default=(0.0, 0.0, 0.0, 0.0, 0.0))

    def __post_init__(self):
        d = tuple(float(c) for c in self.distortion)
        if len(d) != DISTORTION_LENGTH:
            raise ValueError(f'The opencv model has {DISTORTION_LENGTH} distortion coefficients [k1, k2, p1, p2, k3], not {len(d)}.')
        object.__setattr__(self, 'distortion', d)

    @staticmethod
    def from_json(camera: dict) -> 'Camera':
        if camera.get('model', 'opencv') != 'opencv':
            raise ValueError(f"Camera model {camera.get('model')!r} is not supported: v1 has only 'opencv'.")
        return Camera(camera['width'], camera['height'], camera['fx'], camera['fy'], camera['cx'], camera['cy'],
                      tuple(camera['distortion']))

    def to_json(self, id: str, source: str, **extra) -> dict:
        return {'id': id, 'model': 'opencv', 'width': self.width, 'height': self.height, 'fx': self.fx, 'fy': self.fy,
                'cx': self.cx, 'cy': self.cy, 'distortion': list(self.distortion), 'source': source, **extra}

    @property
    def K(self) -> np.ndarray:
        return np.array([[self.fx, 0, self.cx], [0, self.fy, self.cy], [0, 0, 1.0]])

    @property
    def has_distortion(self) -> bool:
        return any(self.distortion)

    # --- normalised image plane ---------------------------------------------------------------------------------------

    def distort(self, xy) -> np.ndarray:
        """Undistorted normalised coordinates (X/Z, Y/Z), (…, 2), to distorted ones: OpenCV's model."""
        k1, k2, p1, p2, k3 = self.distortion
        xy = np.asarray(xy, dtype=float)
        x, y = xy[..., 0], xy[..., 1]
        r2 = x * x + y * y
        radial = 1 + r2 * (k1 + r2 * (k2 + r2 * k3))
        xd = x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)
        yd = y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y
        return np.stack([xd, yd], axis=-1)

    def undistort(self, xy_distorted, iterations: int = 20) -> np.ndarray:
        """The inverse of `distort`, by Newton's method from the distorted point; it converges quadratically, to ~1e-15, for
        the mild distortion of a phone's main lens. Raises if it does not converge, rather than return a wrong ray."""
        target = np.asarray(xy_distorted, dtype=float)
        if not self.has_distortion:
            return target.copy()
        k1, k2, p1, p2, k3 = self.distortion
        xy = target.copy()
        for _ in range(iterations):
            x, y = xy[..., 0], xy[..., 1]
            r2 = x * x + y * y
            radial = 1 + r2 * (k1 + r2 * (k2 + r2 * k3))
            dradial = k1 + r2 * (2 * k2 + 3 * k3 * r2)  # d radial / d r2
            residual = self.distort(xy) - target
            if np.abs(residual).max(initial=0) < 1e-14:
                break
            # The Jacobian of distort at xy.
            j00 = radial + 2 * x * x * dradial + 2 * p1 * y + 6 * p2 * x
            j01 = 2 * x * y * dradial + 2 * p1 * x + 2 * p2 * y
            j11 = radial + 2 * y * y * dradial + 6 * p1 * y + 2 * p2 * x
            det = j00 * j11 - j01 * j01
            xy = xy - np.stack([(j11 * residual[..., 0] - j01 * residual[..., 1]) / det,
                                (j00 * residual[..., 1] - j01 * residual[..., 0]) / det], axis=-1)
        error = np.abs(self.distort(xy) - target)
        if not np.all(np.isfinite(error)) or error.max(initial=0) > 1e-10:
            raise ValueError('Undistortion did not converge: the distortion is too strong for this part of the image.')
        return xy

    # --- pixels -------------------------------------------------------------------------------------------------------

    def normalized_to_pixel(self, xy) -> np.ndarray:
        xy = np.asarray(xy, dtype=float)
        return np.stack([self.fx * xy[..., 0] + self.cx, self.fy * xy[..., 1] + self.cy], axis=-1)

    def pixel_to_normalized(self, uv) -> np.ndarray:
        uv = np.asarray(uv, dtype=float)
        return np.stack([(uv[..., 0] - self.cx) / self.fx, (uv[..., 1] - self.cy) / self.fy], axis=-1)

    def project(self, points_camera) -> np.ndarray:
        """Camera-frame points (…, 3) to pixels (…, 2). Points must be in front of the camera (z > 0)."""
        p = np.asarray(points_camera, dtype=float)
        if np.any(p[..., 2] <= 0):
            raise ValueError('A point is behind the camera (z ≤ 0).')
        return self.normalized_to_pixel(self.distort(p[..., :2] / p[..., 2:3]))

    def project_world(self, world_from_camera: Pose, points_world) -> np.ndarray:
        """World points to pixels, for a camera stored as worldFromCamera."""
        return self.project(world_from_camera.inverse().apply(points_world))

    def ray(self, uv) -> np.ndarray:
        """The undistorted normalised ray (x, y, 1) of each pixel (…, 2)."""
        xy = self.undistort(self.pixel_to_normalized(uv))
        return np.concatenate([xy, np.ones(xy.shape[:-1] + (1,))], axis=-1)
