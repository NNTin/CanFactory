"""Preview images of a calibration run (#230): the meshes from four sides and tight crops of the marker detections.

**Crops only, never a full frame.** The photos can be private (a user's home), so nothing here writes a photo, a downscaled
photo or any region of one larger than a marker and a thin margin. Each crop is the marker's quad, grown by `MARGIN` of its
edge on every side, and it is refused (left out, and counted) when that box would be more than `MAX_CROP_FRACTION` of the
photo's width or height. The mesh renders show the reconstruction only.

The mesh renderer is a small software z-buffer (numpy only, no GPU, no display): every triangle is sampled on a barycentric
grid fine enough to cover its pixels, and the nearest sample per pixel wins. Shading is by the face normal's angle to the
view, two-sided: front faces grey, back faces (seen through a hole in an open mesh) tinted red, so holes show.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from cfcal import limit_opencv_threads

limit_opencv_threads()

#: The crop round a marker: its quad's bounding box grown by this fraction of the marker's edge on each side.
MARGIN = 0.35
#: A crop is never wider or taller than this fraction of the photo (else it is left out): a crop, never a frame.
MAX_CROP_FRACTION = 0.5
TILE = 192
#: The colours (BGR) of the detection crops: used inlier, rejected by the solve's χ² test, set aside in detect.
COLOURS = {'inlier': (60, 180, 60), 'outlier': (0, 140, 255), 'set-aside': (40, 40, 220)}
VIEW_PX = 360
#: Four sides, 90° apart round the up axis, seen from 20° above the horizon.
AZIMUTHS_DEG = (0, 90, 180, 270)
ELEVATION_DEG = 20.0


# --- meshes -----------------------------------------------------------------------------------------------------------


def _basis(up: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    up = up / np.linalg.norm(up)
    helper = np.array([1.0, 0, 0]) if abs(up[0]) < 0.9 else np.array([0, 1.0, 0])
    e1 = np.cross(up, helper)
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(up, e1)
    return e1, e2, up


def render(vertices: np.ndarray, faces: np.ndarray, azimuth_deg: float, up=(0, 0, 1.0), size: int = VIEW_PX,
           centre: np.ndarray | None = None, radius: float | None = None) -> np.ndarray:
    """An orthographic BGR view of the mesh from `azimuth_deg` round `up`, ELEVATION_DEG above the horizon."""
    v = np.asarray(vertices, float)
    f = np.asarray(faces, np.int64)
    image = np.full((size, size, 3), 255, np.uint8)
    if len(f) == 0:
        return image
    e1, e2, u = _basis(np.asarray(up, float))
    a, el = np.radians(azimuth_deg), np.radians(ELEVATION_DEG)
    towards_viewer = np.cos(el) * (np.cos(a) * e1 + np.sin(a) * e2) + np.sin(el) * u
    right = np.cross(u, towards_viewer)
    right /= np.linalg.norm(right)
    screen_up = np.cross(towards_viewer, right)
    centre = v.mean(axis=0) if centre is None else centre
    radius = float(np.max(np.linalg.norm(v - centre, axis=1))) if radius is None else radius
    scale = 0.46 * size / max(radius, 1e-9)
    rel = v - centre
    x = size / 2 + scale * (rel @ right)
    y = size / 2 - scale * (rel @ screen_up)
    depth = rel @ towards_viewer  # larger is nearer
    tri = np.stack([x, y], axis=1)[f]  # (n, 3, 2)
    normals = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    lengths = np.linalg.norm(normals, axis=1)
    normals = normals / np.where(lengths > 0, lengths, 1)[:, None]
    facing = normals @ towards_viewer
    shade = 0.3 + 0.7 * np.abs(facing)
    colour = np.where((facing >= 0)[:, None], shade[:, None] * np.array([215.0, 215, 215]),
                      shade[:, None] * np.array([120.0, 120, 235]))
    # Samples along each edge at under a pixel apart, so a long thin triangle is covered too.
    longest = np.max(np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2), axis=1)
    steps = np.clip(np.ceil(1.5 * longest).astype(int), 1, 2 * size)
    zbuf = np.full(size * size, -np.inf)
    cbuf = np.zeros((size * size, 3))
    fd = depth[f]
    for k in np.unique(steps):
        chosen = np.nonzero(steps == k)[0]
        if k == 1:
            bary = np.array([[1 / 3, 1 / 3, 1 / 3]])
        else:
            i, j = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing='ij')
            keep = i + j <= k
            i, j = i[keep] / k, j[keep] / k
            bary = np.stack([1 - i - j, i, j], axis=1)
        for start in range(0, len(chosen), max(1, 2_000_000 // len(bary))):
            part = chosen[start:start + max(1, 2_000_000 // len(bary))]
            px = bary @ tri[part, :, 0].T  # (m, n)
            py = bary @ tri[part, :, 1].T
            pz = bary @ fd[part].T
            col = np.rint(px).astype(np.int64)
            row = np.rint(py).astype(np.int64)
            inside = (col >= 0) & (col < size) & (row >= 0) & (row < size)
            index = (row * size + col)[inside]
            z = pz[inside]
            who = np.broadcast_to(part[None, :], px.shape)[inside]
            order = np.lexsort((-z, index))
            index, z, who = index[order], z[order], who[order]
            first = np.concatenate([[True], index[1:] != index[:-1]])
            index, z, who = index[first], z[first], who[first]
            nearer = z > zbuf[index]
            zbuf[index[nearer]] = z[nearer]
            cbuf[index[nearer]] = colour[who[nearer]]
    hit = np.isfinite(zbuf)
    flat = image.reshape(-1, 3)
    flat[hit] = np.clip(cbuf[hit], 0, 255).astype(np.uint8)
    return image


def four_sides(vertices: np.ndarray, faces: np.ndarray, up, title: str) -> np.ndarray:
    """The mesh from four sides 90° apart, side by side, at one scale, each labelled with its azimuth."""
    v = np.asarray(vertices, float)
    centre = (v.min(axis=0) + v.max(axis=0)) / 2 if len(v) else np.zeros(3)
    radius = float(np.max(np.linalg.norm(v - centre, axis=1))) if len(v) else 1.0
    views = []
    for azimuth in AZIMUTHS_DEG:
        view = render(v, faces, azimuth, up, centre=centre, radius=radius)
        cv2.putText(view, f'{azimuth} deg', (8, VIEW_PX - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (90, 90, 90), 1, cv2.LINE_AA)
        views.append(view)
    strip = np.concatenate(views, axis=1)
    band = np.full((28, strip.shape[1], 3), 255, np.uint8)
    cv2.putText(band, title[:120], (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (40, 40, 40), 1, cv2.LINE_AA)
    return np.concatenate([band, strip], axis=0)


# --- detection crops --------------------------------------------------------------------------------------------------


@dataclass
class Crop:
    image_id: str
    marker_id: int
    status: str  # inlier, outlier, set-aside
    flags: list[str]
    box: tuple[int, int, int, int]  # x0, y0, x1, y1 in the upright photo (exclusive end)
    frame: tuple[int, int]  # the photo's (width, height)
    corners: np.ndarray  # (4, 2), c0..c3, in the photo
    size_mm: float | None = None


def crop_box(corners: np.ndarray, width: int, height: int) -> tuple[int, int, int, int] | None:
    """The tight box round one marker (MARGIN of its edge on each side), clipped to the photo; None when it would be more than
    MAX_CROP_FRACTION of the photo's width or height (a marker that fills the frame is never written)."""
    c = np.asarray(corners, float)
    edge = float(np.mean(np.linalg.norm(c - np.roll(c, 1, axis=0), axis=1)))
    pad = MARGIN * edge
    x0, y0 = np.floor(c.min(axis=0) - pad).astype(int)
    x1, y1 = np.ceil(c.max(axis=0) + pad).astype(int) + 1
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(width, x1), min(height, y1)
    if x1 <= x0 or y1 <= y0:
        return None
    if x1 - x0 > MAX_CROP_FRACTION * width or y1 - y0 > MAX_CROP_FRACTION * height:
        return None
    return int(x0), int(y0), int(x1), int(y1)


def tile(pixels: np.ndarray, crop: Crop) -> np.ndarray:
    """One crop, scaled to TILE × TILE, with the corners c0..c3 (c0 ringed) and the status colour as a frame, captioned."""
    x0, y0, x1, y1 = crop.box
    patch = pixels[y0:y1, x0:x1]
    if patch.ndim == 2:
        patch = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
    h, w = patch.shape[:2]
    s = (TILE - 8) / max(w, h)
    patch = cv2.resize(patch, (max(1, round(w * s)), max(1, round(h * s))),
                       interpolation=cv2.INTER_NEAREST if s >= 2 else cv2.INTER_AREA)
    out = np.full((TILE + 30, TILE, 3), 255, np.uint8)
    colour = COLOURS[crop.status]
    out[:TILE, :] = colour
    oy, ox = (TILE - patch.shape[0]) // 2, (TILE - patch.shape[1]) // 2
    out[oy:oy + patch.shape[0], ox:ox + patch.shape[1]] = patch
    points = (crop.corners - [x0, y0] + 0.5) * s + [ox - 0.5, oy - 0.5]
    cv2.polylines(out, [np.rint(points * 4).astype(np.int32)], True, colour, 1, cv2.LINE_AA, shift=2)
    for k, (px, py) in enumerate(points):
        centre = (int(round(px)), int(round(py)))
        cv2.circle(out, centre, 5 if k == 0 else 3, colour, 2 if k == 0 else -1, cv2.LINE_AA)
        cv2.putText(out, f'c{k}', (centre[0] + 4, centre[1] - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35, colour, 1, cv2.LINE_AA)
    size = f' {crop.size_mm:g}mm' if crop.size_mm else ''
    cv2.putText(out, f'{crop.image_id[:14]} #{crop.marker_id}{size}', (4, TILE + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.36,
                (30, 30, 30), 1, cv2.LINE_AA)
    cv2.putText(out, f'{crop.status} {",".join(crop.flags)[:22]}', (4, TILE + 25), cv2.FONT_HERSHEY_SIMPLEX, 0.34, colour, 1,
                cv2.LINE_AA)
    return out


def sheet(tiles: list[np.ndarray], columns: int = 6) -> np.ndarray:
    rows = [tiles[i:i + columns] for i in range(0, len(tiles), columns)]
    h, w = tiles[0].shape[:2]
    out = np.full((len(rows) * (h + 4), columns * (w + 4), 3), 255, np.uint8)
    for r, row in enumerate(rows):
        for c, t in enumerate(row):
            out[r * (h + 4):r * (h + 4) + h, c * (w + 4):c * (w + 4) + w] = t
    return out
