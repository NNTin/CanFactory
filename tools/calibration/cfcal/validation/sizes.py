"""The mesh's size along a frame's axes, measured robustly (#209): planes fitted to the faces, not the extremes of the vertices.

A dense mesh's raw bounding box is set by its few most outlying vertices: one noisy vertex, a fin of the mesher, decides a
dimension. #194's rehearsal read the sides of a box 0.5–1.4 mm large that way, about 1 px of surface noise. So each side of
each axis is measured from the surface itself:

1. **A plane** (`plane`): the faces whose normals point that way (within `CONE_DEG` of the axis, outwards) are the candidates.
   The outermost cluster of them with at least `min_area_mm2` of surface is the side's face; a plane is fitted to it by
   area-weighted least squares, then refined on every candidate face within `CLIP_SIGMA` × its robust σ (an iterative,
   trimmed fit: a RANSAC-like consensus of the faces, deterministic). Nothing assumes a box: each of the six sides finds its
   own outermost face, which may be a box's side, an L-bracket's end, a plate's rim around a recess or a stud's end.
   A face that bulges outwards (a hinge's barrel, a rounded edge: a quadratic fitted to its faces rises `BULGE_MM` or more
   above the plane) is `curved`, and its extreme is the quadratic's peak.
2. **A trimmed percentile** (`percentile`) where a side has no such face (a sphere, a ridge whose faces are all steeper than
   the cone), or where the percentile itself lies beyond the fitted face by more than its noise (more than `PERCENTILE` % of
   the surface stands out beyond it, so it is not the extreme): the `PERCENTILE` / 100 − `PERCENTILE` % quantile of points
   spread over the surface by area. A feature with less surface than that and no outward face is below what is measured.

An axis's size is the difference of its two sides' positions along it (a plane's centroid, a curved face's peak, a
percentile), which a small turn of the frame barely moves (by its cosine). The raw extent of the
vertices is kept beside it for comparison. Nothing here is a tolerance: `cfcal validate`'s `bbox-*` checks judge the result.
"""
from __future__ import annotations

import numpy as np
import trimesh

#: A face is a candidate for a side when its normal is within this of the outward axis (degrees).
CONE_DEG = 25.0
#: The width of the band in which the outermost cluster of candidate faces is looked for (mm), and the starting band of the fit.
BAND_MM = 1.0
#: The fit keeps the candidate faces within this many robust σ of the plane.
CLIP_SIGMA = 2.5
#: The least σ the trimmed fit uses (mm): a face that is exactly flat must not shrink the band to nothing.
SIGMA_FLOOR_MM = 0.02
#: The least surface a side's face must have, absolute (mm²) and as a share of the mesh's area: below it, a few noisy faces that
#: happen to point outwards could pass for a face.
MIN_AREA_MM2 = 4.0
MIN_AREA_SHARE = 0.0005
#: A side's face that bulges outwards by at least this (mm) over the plane, by a quadratic fitted to its faces, is curved (a
#: hinge's barrel, a rounded edge): its extreme is the quadratic's peak, not the plane through it.
BULGE_MM = 0.05
#: The trimmed percentile for a side without a face (%, each end).
PERCENTILE = 0.5
#: How many points are spread over the surface for the percentile and the beyond-the-plane test.
SAMPLES = 200_000
ITERATIONS = 8


def _samples(mesh: trimesh.Trimesh, count: int, seed: int = 0) -> np.ndarray:
    """Points spread over the surface in proportion to area, from a fixed seed (the result is reproducible)."""
    area = mesh.area_faces
    total = area.sum()
    if total <= 0:
        return mesh.vertices.copy()
    rng = np.random.default_rng(seed)
    faces = rng.choice(len(area), size=count, p=area / total)
    u, v = rng.random(count), rng.random(count)
    flip = u + v > 1
    u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
    tri = mesh.vertices[mesh.faces[faces]]
    return tri[:, 0] + u[:, None] * (tri[:, 1] - tri[:, 0]) + v[:, None] * (tri[:, 2] - tri[:, 0])


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    cumulative = np.cumsum(weights[order])
    return float(values[order][np.searchsorted(cumulative, cumulative[-1] / 2)])


def _fit_plane(points: np.ndarray, weights: np.ndarray, outward: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The area-weighted least-squares plane (centroid, unit normal turned to `outward`)."""
    w = weights / weights.sum()
    centre = w @ points
    d = points - centre
    _, vectors = np.linalg.eigh((d * w[:, None]).T @ d)
    normal = vectors[:, 0]
    return centre, normal if normal @ outward >= 0 else -normal


def _side_plane(centroids, normals, areas, axis_vector, min_area):
    """The outermost face pointing along `axis_vector`, fitted as a plane; None when there is none."""
    cos = np.cos(np.radians(CONE_DEG))
    candidate = normals @ axis_vector >= cos
    if not candidate.any():
        return None
    pos = centroids[candidate] @ axis_vector
    area = areas[candidate]
    order = np.argsort(pos)
    pos_sorted, cumulative = pos[order], np.concatenate([[0.0], np.cumsum(area[order])])
    # The surface of candidate faces within ±BAND_MM / 2 of each candidate's position: the outermost with enough is the face.
    lo = np.searchsorted(pos_sorted, pos_sorted - BAND_MM / 2, side='left')
    hi = np.searchsorted(pos_sorted, pos_sorted + BAND_MM / 2, side='right')
    enough = np.nonzero(cumulative[hi] - cumulative[lo] >= min_area)[0]
    if len(enough) == 0:
        return None
    level = pos_sorted[enough[-1]]
    idx = np.nonzero(candidate)[0]
    members = idx[np.abs(pos - level) <= BAND_MM]
    centre, normal = _fit_plane(centroids[members], areas[members], axis_vector)
    for _ in range(ITERATIONS):
        # The robust σ of the current members, then every face whose normal agrees with the plane's (the plane may be turned
        # from the axis) within CLIP_SIGMA σ of it: the consensus set, refitted until it no longer changes.
        residual = (centroids[members] - centre) @ normal
        sigma = max(1.4826 * _weighted_median(np.abs(residual), areas[members]), SIGMA_FLOOR_MM)
        agree = np.nonzero(normals @ normal >= cos)[0]
        keep = agree[np.abs((centroids[agree] - centre) @ normal) <= CLIP_SIGMA * sigma]
        if areas[keep].sum() < min_area or np.array_equal(keep, members):
            break
        members = keep
        centre, normal = _fit_plane(centroids[members], areas[members], axis_vector)
    distance = (centroids[members] - centre) @ normal
    rms = float(np.sqrt(np.average(distance ** 2, weights=areas[members])))
    return {'centre': centre, 'normal': normal, 'sigma': sigma, 'rms': rms, 'areaMm2': float(areas[members].sum()),
            'faces': int(len(members)), 'bulge': _bulge(centroids[members] - centre, areas[members], normal)}


def _bulge(offsets: np.ndarray, weights: np.ndarray, normal: np.ndarray) -> float:
    """How far the face's surface rises above its fitted plane at most (mm): a quadratic d = f(u, v) fitted by weighted least
    squares to the faces' offsets from the plane, its highest value over the faces themselves (never extrapolated). About 0
    for a flat face, the sagitta for a curved one; never below 0."""
    if len(offsets) < 12:
        return 0.0
    e1 = np.cross(normal, [1.0, 0, 0] if abs(normal[0]) < 0.9 else [0, 1.0, 0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(normal, e1)
    u, v, d = offsets @ e1, offsets @ e2, offsets @ normal
    design = np.column_stack([np.ones_like(u), u, v, u * u, v * v, u * v])
    w = np.sqrt(weights / weights.sum())
    coefficients, *_ = np.linalg.lstsq(design * w[:, None], d * w, rcond=None)
    return max(float((design @ coefficients).max()), 0.0)


def measure(mesh: trimesh.Trimesh, axes: np.ndarray) -> dict:
    """The size along each of the frame's three axes (the rows of `axes`, unit vectors in the mesh's coordinates).

    Returns `sizeMm` (the robust size), `rawSizeMm` (the extremes of the vertices) and, per axis, how each side was measured."""
    axes = np.asarray(axes, float)
    centroids, normals, areas = mesh.triangles_center, mesh.face_normals, mesh.area_faces
    total = float(areas.sum())
    min_area = max(MIN_AREA_MM2, MIN_AREA_SHARE * total)
    samples = _samples(mesh, SAMPLES)
    raw = mesh.vertices @ axes.T
    out = {'method': 'planes fitted to the outermost faces of each side; a trimmed percentile where a side has none',
           'minFaceAreaMm2': min_area, 'coneDeg': CONE_DEG, 'percentile': PERCENTILE, 'axes': []}
    size, raw_size = [], raw.max(axis=0) - raw.min(axis=0)
    for k, axis in enumerate(axes):
        along = samples @ axis
        sides = {}
        for sign, name in ((1, 'max'), (-1, 'min')):
            vector = sign * axis
            plane = _side_plane(centroids, normals, areas, vector, min_area)
            quantile = float(np.percentile(along, 100 - PERCENTILE if sign > 0 else PERCENTILE))
            side = {'percentileMm': quantile, 'rawMm': float(raw[:, k].max() if sign > 0 else raw[:, k].min())}
            if plane is not None:
                # The trimmed percentile well beyond the plane (more than its noise and BAND_MM): more than PERCENTILE % of the
                # surface stands out beyond it (a pyramid, a ridge, a knob whose outer faces are all steeper than the cone), so
                # the plane is not this side's extreme and the percentile measures it. A protrusion with an outward face (a
                # stud's top, a barrel's crown) was already found as the outermost face; a few spikes move no percentile.
                beyond = sign * (quantile - plane['centre'] @ axis) - max(CLIP_SIGMA * plane['sigma'], BAND_MM)
                bulge = plane['bulge'] if plane['bulge'] >= BULGE_MM else 0.0
                side.update({'planeMm': float(plane['centre'] @ axis), 'planeRmsMm': plane['rms'],
                             'planeAreaMm2': plane['areaMm2'], 'planeFaces': plane['faces'],
                             'planeTiltDeg': float(np.degrees(np.arccos(np.clip(plane['normal'] @ vector, -1, 1)))),
                             'bulgeMm': plane['bulge'], 'percentileBeyondPlaneMm': float(sign * (quantile - plane['centre'] @ axis))})
                if beyond <= 0:
                    side['method'] = 'curved' if bulge else 'plane'
                    side['positionMm'], side['_plane'], side['_bulge'] = side['planeMm'] + sign * bulge, plane, bulge
                else:
                    side['method'], side['positionMm'] = 'percentile', quantile
            else:
                side['method'], side['positionMm'] = 'percentile', quantile
            sides[name] = side
        hi, lo = sides['max'], sides['min']
        # Each side's position along the axis (its plane's centroid, a curved side's peak): two small faces far apart, one
        # tilted a little by noise, would move a distance taken along their mean normal by the tilt times their offset.
        value = hi['positionMm'] - lo['positionMm']
        extra = {}
        if '_plane' in hi and '_plane' in lo:
            extra['parallelDeg'] = float(np.degrees(np.arccos(np.clip(-hi['_plane']['normal'] @ lo['_plane']['normal'], -1, 1))))
            how = 'plane-to-plane' if hi['method'] == lo['method'] == 'plane' else 'fitted'
        else:
            how = 'percentile' if hi['method'] == lo['method'] == 'percentile' else 'mixed'
        for side in (hi, lo):
            side.pop('_plane', None)
            side.pop('_bulge', None)
        size.append(value)
        out['axes'].append({'axis': 'xyz'[k], 'sizeMm': value, 'rawSizeMm': float(raw_size[k]), 'how': how, **extra,
                            'max': hi, 'min': lo})
    out['sizeMm'] = size
    out['rawSizeMm'] = [float(v) for v in raw_size]
    return out
