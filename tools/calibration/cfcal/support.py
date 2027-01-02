"""The support plane from the reconstructed geometry (#226), not from a marker lying flat on it.

The markers stand round the object at mixed heights and angles (the Calibration page asks for it), so none of them can be
assumed to lie on the support, and the world frame (the anchor marker's) says nothing about which way is up. The support is
found in the dense mesh instead:

1. **Evidence of up.** Every camera looked down at the scene from above the support (no photo is taken through the table),
   and the point the cameras look at (their optical axes' least-squares meeting point) is the object, above it. A candidate
   plane must have every camera at least `CAMERA_CLEARANCE_MM` above it and the look-at point above it. Without camera poses
   the surface above the plane must outweigh the surface below it.
2. **RANSAC.** Points spread over the surface by area (a fixed seed, so the result is reproducible); planes through three of
   them; the score is the surface within `RANSAC_BAND_MM` of the plane, facing up out of it (within `NORMAL_CONE_DEG`), within
   `radius_mm` of the look-at point (the largest
   plane under the object, not the floor under the table nor a far wall). A marker card, a block's top or the object's own top
   cannot win: cameras stand on both sides of a tilted card, and a block's or the object's top has most of the surface below
   it.
3. **A robust refit.** On the winner's points near the look-at point whose faces are within `NORMAL_CONE_DEG` of its normal
   (the object's walls are left out), a least-squares plane, iterated with the points within `CLIP_SIGMA` robust σ (so a
   carpet's pile and waviness average out, and a skirt or a speck is trimmed).
4. **What it says about itself.** The RMS of the kept points about the plane, the share of the surface near the object that
   lies on it, and its spread: the plane refitted on each quarter round the object, the largest change in height under the
   object and in tilt. The RMS is over every point of the support within `RANSAC_BAND_MM`, the pile included. A support
   that is not planar within `PLANAR_RMS_MM` (a carpet, a cloth) is flagged, and so is one that
   is a small share of the surface. Marker cards that lie on the plane are reported as evidence, never required.

The support frame: z along the plane's normal (towards the cameras), z = 0 on the plane, the origin under the look-at point,
x the world x turned into the plane. Nothing here is a tolerance of the result: `cfcal validate` judges the mesh.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import trimesh

from cfcal.markers import marker_key
from cfcal.transforms import Pose

#: Points spread over the surface for the fit.
SAMPLES = 60_000
RANSAC_ITERATIONS = 400
#: A point is on a RANSAC candidate within this of it (mm): wide enough for a carpet's pile.
RANSAC_BAND_MM = 3.0
#: Every camera stands at least this far above the support (mm).
CAMERA_CLEARANCE_MM = 20.0
#: Only the surface this close to the look-at point, along the plane, is scored and fitted (mm).
RADIUS_MM = 300.0
#: The refit keeps faces within this of the plane's normal (degrees) and points within CLIP_SIGMA robust σ of it.
NORMAL_CONE_DEG = 60.0
CLIP_SIGMA = 2.5
SIGMA_FLOOR_MM = 0.05
ITERATIONS = 10
#: The least share of the surface near the object on the plane: a support under the object is most of what is round it.
MIN_SHARE = 0.2
#: Flagged: a support that is not planar within this RMS (mm), or whose share of the surface near the object is below LOW_SHARE.
#: A hard table's dense surface is noisy by about 1 px on the object (≈ 0.35 mm, README.md, "cfcal dense"); a carpet's pile
#: and waviness are more.
PLANAR_RMS_MM = 0.5
LOW_SHARE = 0.35
#: A marker card lies on the plane when its centre is within this of it (mm) and its normal within COPLANAR_DEG.
COPLANAR_MM = 1.5
COPLANAR_DEG = 2.0


class SupportError(ValueError):
    pass


@dataclass
class Support:
    """The support plane in a component's world frame. `world_from_support` maps the support frame (z up, z = 0 the plane)
    into the world."""
    world_from_support: Pose
    method: str  # fitted-support-plane, anchor-on-support or support-z
    details: dict = field(default_factory=dict)
    warnings: list[dict] = field(default_factory=list)

    @property
    def normal(self) -> np.ndarray:
        return self.world_from_support.R[:, 2]

    def height(self, points: np.ndarray) -> np.ndarray:
        """The signed height of world points above the plane (mm)."""
        return (np.asarray(points, float) - self.world_from_support.t) @ self.normal

    def gauge(self, component: int) -> dict:
        """The record in solution.gauge.support (docs/calibration.md)."""
        d = self.details
        record = {'method': 'ransac-dense-mesh', 'componentId': component,
                'worldFromSupport': self.world_from_support.to_json(),
                'rmsMm': _num(d['rmsMm']), 'inlierFraction': _num(d['inlierFraction']), 'radiusMm': _num(d['radiusMm']),
                'tiltFromWorldZDeg': _num(d['tiltFromWorldZDeg']), 'spreadMm': _num(d['spreadMm']),
                'spreadDeg': _num(d['spreadDeg']), 'planar': bool(d['planar'])}
        return {k: v for k, v in record.items() if v is not None}


def from_world_z(z: float, method: str) -> Support:
    """The plane z = const of the world frame (the anchor declared on the support, or --support-z)."""
    return Support(Pose(np.eye(3), [0.0, 0.0, float(z)]), method, {'supportZMm': float(z)})


def solve_ground(doc: dict) -> str:
    """What the solve declared about the ground (none or anchor-on-support), also after a fit replaced it in the gauge."""
    gauge = (doc.get('solution') or {}).get('gauge') or {}
    if gauge.get('ground') == 'fitted-support-plane':
        return (gauge.get('support') or {}).get('solveGround', 'none')
    return gauge.get('ground', 'none')


def from_gauge(doc: dict, component: int) -> Support | None:
    """The fitted plane recorded in the session's gauge, if any (for this component)."""
    gauge = (doc.get('solution') or {}).get('gauge') or {}
    record = gauge.get('support')
    if gauge.get('ground') != 'fitted-support-plane' or not record or record.get('componentId') != component:
        return None
    return Support(Pose.from_json(record['worldFromSupport']), 'fitted-support-plane', dict(record))


def _cameras(doc: dict, component: int) -> tuple[np.ndarray, np.ndarray]:
    """The component's camera centres and optical axes (world)."""
    poses = [Pose.from_json(p['worldFromCamera']) for p in (doc.get('solution') or {}).get('cameraPoses', [])
             if p['componentId'] == component]
    if not poses:
        return np.zeros((0, 3)), np.zeros((0, 3))
    return np.array([p.t for p in poses]), np.array([p.R[:, 2] for p in poses])


def look_at_point(centres: np.ndarray, axes: np.ndarray) -> np.ndarray | None:
    """The point closest, in least squares, to every camera's optical axis: what the photos are of."""
    if len(centres) < 2:
        return None
    A, b = np.zeros((3, 3)), np.zeros(3)
    for c, d in zip(centres, axes):
        P = np.eye(3) - np.outer(d, d)
        A += P
        b += P @ c
    if np.linalg.cond(A) > 1e8:
        return None
    return np.linalg.solve(A, b)


def _samples(mesh: trimesh.Trimesh, count: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    area = mesh.area_faces
    faces = rng.choice(len(area), size=count, p=area / area.sum())
    u, v = rng.random(count), rng.random(count)
    flip = u + v > 1
    u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
    tri = mesh.vertices[mesh.faces[faces]]
    points = tri[:, 0] + u[:, None] * (tri[:, 1] - tri[:, 0]) + v[:, None] * (tri[:, 2] - tri[:, 0])
    return points, mesh.face_normals[faces]


def _fit(points: np.ndarray, towards: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    centre = points.mean(axis=0)
    _, vectors = np.linalg.eigh((points - centre).T @ (points - centre))
    normal = vectors[:, 0]
    return centre, normal if normal @ towards >= 0 else -normal


def _robust(points: np.ndarray, centre: np.ndarray, normal: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """The iterated, trimmed least-squares plane; returns centre, normal, the kept mask and the robust σ."""
    keep = np.ones(len(points), dtype=bool)
    sigma = RANSAC_BAND_MM
    for _ in range(ITERATIONS):
        r = (points - centre) @ normal
        mad = np.median(np.abs(r[keep] - np.median(r[keep])))
        sigma = max(1.4826 * mad, SIGMA_FLOOR_MM)
        new = np.abs(r) <= CLIP_SIGMA * sigma
        if new.sum() < 3:
            break
        centre, normal = _fit(points[new], normal)
        if np.array_equal(new, keep):
            break
        keep = new
    return centre, normal, keep, sigma


def fit(mesh: trimesh.Trimesh, doc: dict, component: int, radius_mm: float = RADIUS_MM, seed: int = 0) -> Support:
    """The support plane of `mesh` (world frame, mm), from the geometry and the component's cameras."""
    if len(mesh.faces) == 0 or mesh.area <= 0:
        raise SupportError('The mesh has no surface to find the support plane in.')
    rng = np.random.default_rng(seed)
    points, normals = _samples(mesh, SAMPLES, rng)
    centres, axes = _cameras(doc, component)
    target = look_at_point(centres, axes)
    if target is None:
        target = np.median(points, axis=0)
    up_hint = (centres.mean(axis=0) - target) if len(centres) else None

    best, best_score = None, 0.0
    for _ in range(RANSAC_ITERATIONS):
        a, b, c = points[rng.choice(len(points), 3, replace=False)]
        n = np.cross(b - a, c - a)
        if np.linalg.norm(n) < 1e-6 * max(np.linalg.norm(b - a) * np.linalg.norm(c - a), 1e-12):
            continue
        n = n / np.linalg.norm(n)
        if up_hint is not None:
            n = n if n @ up_hint >= 0 else -n
            if np.min((centres - a) @ n) < CAMERA_CLEARANCE_MM or (target - a) @ n <= 0:
                continue
        r = (points - a) @ n
        if up_hint is None:
            above, below = np.count_nonzero(r > RANSAC_BAND_MM), np.count_nonzero(r < -RANSAC_BAND_MM)
            if below > above:
                n, r = -n, -r
            if np.count_nonzero(r < -RANSAC_BAND_MM) > np.count_nonzero(r > RANSAC_BAND_MM):
                continue
        elif np.count_nonzero(r < -RANSAC_BAND_MM) > np.count_nonzero(r > RANSAC_BAND_MM):
            continue  # most of the surface below: the top of a block or of the object
        along = (points - a) - np.outer(r, n)
        foot = (target - a) - ((target - a) @ n) * n
        near = np.linalg.norm(along - foot, axis=1) <= radius_mm
        # Only surface facing up out of the plane counts: the support is seen from above (a slab's underside is not it).
        facing = normals @ n >= np.cos(np.radians(NORMAL_CONE_DEG))
        score = float(np.count_nonzero(near & facing & (np.abs(r) <= RANSAC_BAND_MM)))
        if score > best_score:
            best, best_score = (a, n), score
    if best is None:
        raise SupportError('No plane has every camera above it and the scene’s centre over it: the support is not in the mesh '
                           '(a mesh of the object alone?). Give the plane with --support-z, or solve with --ground-anchor '
                           'if the anchor lies on the support.')
    a, n = best

    def near_of(centre, normal):
        r = (points - centre) @ normal
        foot = target - ((target - centre) @ normal) * normal
        along = points - np.outer(r, normal) - foot
        return np.linalg.norm(along - (along @ normal)[:, None] * normal, axis=1) <= radius_mm, r

    near, r = near_of(a, n)
    facing = normals @ n >= np.cos(np.radians(NORMAL_CONE_DEG))
    candidates = near & (np.abs(r) <= RANSAC_BAND_MM) & facing
    if candidates.sum() < 100:
        raise SupportError(f'Too little of the surface near the object lies on any plane ({int(candidates.sum())} of '
                           f'{len(points)} points): give the plane with --support-z.')
    centre, normal = _fit(points[candidates], n)
    centre, normal, kept, sigma = _robust(points[candidates], centre, normal)
    on = points[candidates][kept]
    near, r = near_of(centre, normal)
    # The RMS over every point of the support near the object within the band, not only the trimmed ones: a carpet's pile
    # is part of how uneven the support is.
    band = near & (np.abs(r) <= RANSAC_BAND_MM) & (normals @ normal >= np.cos(np.radians(NORMAL_CONE_DEG)))
    rms = float(np.sqrt(np.mean(r[band] ** 2)))
    share = float(len(on) / max(int(near.sum()), 1))
    if share < MIN_SHARE:
        raise SupportError(f'The largest plane under the object is only {share:.0%} of the surface within {radius_mm:g} mm of '
                           'it: no support round the object is in the mesh. Give the plane with --support-z.')

    # The frame: z the normal, the origin under the look-at point, x the world x turned into the plane.
    origin = target - ((target - centre) @ normal) * normal
    x = np.array([1.0, 0, 0]) - normal[0] * normal
    if np.linalg.norm(x) < 0.3:
        x = np.array([0.0, 1, 0]) - normal[1] * normal
    x = x / np.linalg.norm(x)
    frame = Pose(np.column_stack([x, np.cross(normal, x), normal]), origin)

    # The spread: the plane refitted on each quarter round the origin.
    local = (on - origin) @ frame.R
    quarter = (np.arctan2(local[:, 1], local[:, 0]) // (np.pi / 2)).astype(int)
    heights, tilts = [], []
    for q in range(-2, 2):
        part = on[quarter == q]
        if len(part) < 50:
            continue
        c, m = _fit(part, normal)
        heights.append(float((c - origin) @ m / max(m @ normal, 1e-9)))
        tilts.append(float(np.degrees(np.arccos(np.clip(m @ normal, -1, 1)))))
    spread = max((abs(h) for h in heights), default=float('nan'))
    spread_deg = max(tilts, default=float('nan'))

    details = {'rmsMm': rms, 'robustSigmaMm': float(sigma), 'inlierFraction': share, 'radiusMm': float(radius_mm),
               'points': int(len(on)), 'samples': int(len(points)),
               'tiltFromWorldZDeg': float(np.degrees(np.arccos(np.clip(normal[2], -1, 1)))),
               'spreadMm': spread, 'spreadDeg': spread_deg, 'quarters': len(heights),
               'cameras': int(len(centres)), 'lookAtMm': [float(v) for v in target],
               'lowestCameraMm': float(np.min((centres - origin) @ normal)) if len(centres) else None,
               'planar': rms <= PLANAR_RMS_MM, 'markers': _markers(doc, component, frame)}
    warnings = []
    if rms > PLANAR_RMS_MM:
        warnings.append({'code': 'support-not-planar', 'severity': 'warning',
                         'message': f'The support is not planar within {PLANAR_RMS_MM:g} mm: its surface deviates from the fitted '
                                    f'plane by {rms:.2f} mm RMS (a soft or uneven support, such as a carpet). The plane is its '
                                    'mean surface; where the object meets it is uncertain by about that much.'})
    if share < LOW_SHARE:
        warnings.append({'code': 'support-small', 'severity': 'warning',
                         'message': f'Only {share:.0%} of the surface within {radius_mm:g} mm of the object lies on the support '
                                    'plane: check that the plane found is the support.'})
    return Support(frame, 'fitted-support-plane', details, warnings)


def _markers(doc: dict, component: int, frame: Pose) -> list[dict]:
    """Each marker's height above the plane and tilt from it: the cards lying on it are evidence for it, and the rest say how
    far from flat the markers stand (a marker is never assumed to lie on the support)."""
    out = []
    inverse = frame.inverse()
    for p in (doc.get('solution') or {}).get('markerPoses', []):
        if p['componentId'] != component:
            continue
        local = inverse @ Pose.from_json(p['worldFromMarker'])
        tilt = float(np.degrees(np.arccos(np.clip(abs(local.R[2, 2]), -1, 1))))
        height = float(local.t[2])
        out.append({'marker': marker_key(p), 'heightMm': _num(height, 3), 'tiltDeg': _num(tilt, 3),
                    'onPlane': abs(height) <= COPLANAR_MM and tilt <= COPLANAR_DEG})
    return out


def _num(value, digits: int = 4):
    if value is None:
        return None
    value = float(value)
    if not np.isfinite(value):
        return None
    rounded = round(value, digits)
    return int(rounded) if rounded.is_integer() else rounded
