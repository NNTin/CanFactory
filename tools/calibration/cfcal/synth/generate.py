"""Generate a synthetic scene's images, its ground-truth session and the proxy's ground-truth mesh.

Deterministic: the same spec, seed and package versions give the same bytes. Randomness comes only from numpy Generators
seeded from the seed (the scene from `seed`, image i's degradations from `[seed, i]`), the output has no timestamps, and
every number is rounded before it is written.
"""
from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import brentq

from cfcal import __version__, limit_opencv_threads
from cfcal.camera import Camera
from cfcal.markers import corner_model, signed_area
from cfcal.session import dumps, provenance_entry, validate, SessionError
from cfcal.synth.render import Frame, Rays, render
from cfcal.synth.scene import Scene, build_scene
from cfcal.synth.spec import DETECT_REF_EDGE_PX, PlacementError, SpecError, option
from cfcal.transforms import Pose, _clean

limit_opencv_threads()

FAMILY = 'tag36h11'
CAMERA_ID = 'synth'
SESSION_FILE = 'session.json'
MESH_FILE = 'object.stl'
#: The dense stand-in (spec.sceneMesh.write): the whole scene as one mesh in the object's world frame.
SCENE_MESH_FILE = 'scene.stl'
IMAGE_DIR = 'images'

#: Observation rules: a marker counts as observed when it faces the camera, its four corners are in the image, at least
#: this fraction of its black square is visible (not hidden by other surfaces) and its mean edge is at least MIN_EDGE_PX.
MIN_VISIBLE = 0.5
MIN_EDGE_PX = 8.0
#: Flags (docs/calibration.md, observations[].flags).
SMALL_EDGE_PX = 20.0
OBLIQUE_DEG = 60.0
EDGE_OF_IMAGE_PX = 10.0


@dataclass
class Result:
    session: dict
    images: dict[str, bytes] = field(default_factory=dict)  # relative path → PNG
    mesh: bytes = b''
    scene_mesh: bytes = b''


def generate(spec: dict, seed: int, preset: str = 'custom', args: list[str] | None = None) -> Result:
    if not isinstance(seed, int) or seed < 0:
        raise SpecError('The seed is a non-negative integer.')
    scene, attempt = _layout(spec, seed)
    width, height = spec['image']['width'], spec['image']['height']
    offset = spec['camera']['principalOffsetPx']
    camera = Camera(width, height, spec['camera']['focalPx'], spec['camera']['focalPx'],
                    (width - 1) / 2 + offset[0], (height - 1) / 2 + offset[1], tuple(spec['camera']['distortion']))
    options = option(spec, 'observations')
    errors = option(spec, 'cornerErrors')
    rendered = options['render']
    perturbed = options['cornerNoisePx'] > 0 or options['outliers']['fraction'] > 0 or errors['floorPx'] > 0
    # spec.cornerErrors.warpMm: each marker's twist (mm), from its own stream so that the layout's and the noise's draws stay as they were.
    warp = {}
    if errors['warpMm'] > 0:
        warp_rng = np.random.default_rng([seed, 212])
        warp = {m.id: float(warp_rng.uniform(-errors['warpMm'], errors['warpMm'])) for m in sorted(scene.markers, key=lambda m: m.id)}
    # spec.cornerErrors.bendMm: each card bent as a cylinder (#227), its sag up or down, uniform in ±bendMm, about an axis at a
    # uniform angle, from a stream of its own.
    bend = {}
    if errors['bendMm'] > 0:
        bend_rng = np.random.default_rng([seed, 227])
        bend = {m.id: (float(bend_rng.uniform(-errors['bendMm'], errors['bendMm'])), float(bend_rng.uniform(0, 180)))
                for m in sorted(scene.markers, key=lambda m: m.id)}
    cards = {k: (warp.get(k, 0.0), *bend.get(k, (0.0, 0.0))) for k in {*warp, *bend}}
    rays = Rays(camera, spec['render']['supersample']) if rendered else None
    deg = spec['degradations']

    result = Result(session={})
    images, observations, synth_images, synth_observations = [], [], [], []
    for i, (scene_from_camera, cluster) in enumerate(scene.cameras):
        image_id = f'IMG_{i:04d}'
        image_rng = np.random.default_rng([seed, i])
        if not rendered:
            seen = _observe_geometric(scene, camera, scene_from_camera, image_id, options['maxDistanceMm'], cards)
            if perturbed:
                seen = _perturb(seen, np.random.default_rng([seed, i, 1]), options, errors)
            images.append({'id': image_id, 'file': f'{IMAGE_DIR}/{image_id}.png', 'cameraId': CAMERA_ID, 'width': width, 'height': height})
            synth_images.append({'imageId': image_id, 'cluster': cluster, 'sceneFromCamera': scene_from_camera.to_json(), 'rendered': False})
            for obs in seen:
                observations.append(obs['session'])
                synth_observations.append({'imageId': image_id, 'markerId': obs['marker'].id, 'visibleFraction': _clean(obs['visible'], 6),
                                           'viewAngleDeg': _clean(obs['viewAngle'], 6), 'outlierShiftPx': _clean(obs.get('outlierShiftPx', 0.0), 6)})
            continue
        frame = render(scene, scene_from_camera, rays)
        seen = _observe(scene, frame, camera, scene_from_camera, image_id, options['maxDistanceMm'])
        if perturbed:
            seen = _perturb(seen, np.random.default_rng([seed, i, 1]), options)
        picture = frame.image * 255.0
        # Degradations, in the order a camera adds them: something in front of a tag, motion during exposure, then sensor noise.
        for obs in seen:
            obs['occludedFraction'] = 0.0
            if image_rng.random() < deg['occlusion']['fraction']:
                obs['occludedFraction'] = _occlude(picture, frame, obs, image_rng, deg['occlusion']['coverage'], rays)
        blur_length, blur_angle = 0.0, 0.0
        if deg['blur']['lengthPx'] > 0 and image_rng.random() < deg['blur']['fraction']:
            blur_length, blur_angle = float(deg['blur']['lengthPx']), float(image_rng.uniform(0, 180))
            picture = cv2.filter2D(picture, -1, _blur_kernel(blur_length, blur_angle), borderType=cv2.BORDER_REFLECT)
        if deg['noiseSigma'] > 0:
            picture = picture + image_rng.normal(0.0, deg['noiseSigma'], picture.shape)
        realism = option(spec, 'realism')
        if realism['sharpenAmount'] > 0:
            # A phone's sharpening: an unsharp mask, which leaves a halo either side of every edge.
            soft = cv2.GaussianBlur(picture, (0, 0), realism['sharpenSigmaPx'], borderType=cv2.BORDER_REFLECT)
            picture = picture + realism['sharpenAmount'] * (picture - soft)
        pixels = np.clip(np.rint(picture), 0, 255).astype(np.uint8)
        if realism['jpegQuality'] > 0:
            # Saved as a phone saves (or a messenger resends) it: the PNG holds the JPEG's decoded pixels, ringing and blocks.
            ok, jpeg = cv2.imencode('.jpg', pixels, [cv2.IMWRITE_JPEG_QUALITY, int(realism['jpegQuality'])])
            if not ok:
                raise RuntimeError('OpenCV could not encode a JPEG.')
            pixels = cv2.imdecode(jpeg, cv2.IMREAD_GRAYSCALE)
        ok, png = cv2.imencode('.png', pixels, [cv2.IMWRITE_PNG_COMPRESSION, 9])
        if not ok:
            raise RuntimeError('OpenCV could not encode a PNG.')
        png = png.tobytes()
        file = f'{IMAGE_DIR}/{image_id}.png'
        result.images[file] = png
        laplacian = cv2.Laplacian(pixels, cv2.CV_64F)
        images.append({'id': image_id, 'file': file, 'sha256': hashlib.sha256(png).hexdigest(), 'cameraId': CAMERA_ID,
                       'width': width, 'height': height,
                       'quality': {'sharpness': _clean(laplacian.var(), 3), 'meanLuma': _clean(pixels.mean(), 3)}})
        synth_images.append({'imageId': image_id, 'cluster': cluster, 'sceneFromCamera': scene_from_camera.to_json(),
                             'blurLengthPx': blur_length, 'blurAngleDeg': _clean(blur_angle, 6), 'noiseSigma': deg['noiseSigma']})
        for obs in seen:
            observations.append(obs['session'])
            entry = {'imageId': image_id, 'markerId': obs['marker'].id, 'visibleFraction': _clean(obs['visible'], 6),
                     'occludedFraction': _clean(obs['occludedFraction'], 6), 'viewAngleDeg': _clean(obs['viewAngle'], 6)}
            if perturbed:
                entry['outlierShiftPx'] = _clean(obs['outlierShiftPx'], 6)
            synth_observations.append(entry)

    result.session = _session(spec, seed, preset, args, scene, camera, images, observations, synth_images, synth_observations, result,
                              cards)
    result.session['extensions']['cfcal.synth']['layoutAttempt'] = attempt
    settings = option(spec, 'sceneMesh')
    if settings['write']:
        from cfcal import meshes
        from cfcal.synth.scenemesh import scene_mesh
        synth = result.session['extensions']['cfcal.synth']
        component = synth['object']['componentId']
        w_from_s = Pose.from_json(next(w['worldFromScene'] for w in synth['worldFromScene'] if w['componentId'] == component))
        mesh = scene_mesh(scene, settings, np.random.default_rng([seed, 226]), spec['render']['quietCells'])
        mesh.vertices = w_from_s.apply(mesh.vertices)
        result.scene_mesh = meshes.to_stl(mesh, 'cfcal synth dense stand-in, mm, world frame')
        synth['sceneMesh'] = {'file': SCENE_MESH_FILE, 'sha256': hashlib.sha256(result.scene_mesh).hexdigest(),
                              'triangles': int(len(mesh.faces))}
    issues = validate(result.session)
    if issues:
        raise SessionError('The generated ground truth', issues)
    return result


def write(result: Result, out: Path, force: bool = False) -> None:
    """Write session.json, object.stl and images/ into `out`, which must be empty (or `force`: earlier synth output is replaced)."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        if not force:
            raise FileExistsError(f'{out} is not empty; choose an empty directory, or pass --force to replace earlier cfcal synth output.')
        for stale in (out / IMAGE_DIR).glob('IMG_*.png'):
            stale.unlink()
    (out / IMAGE_DIR).mkdir(parents=True, exist_ok=True)
    for file, data in result.images.items():
        (out / file).write_bytes(data)
    (out / MESH_FILE).write_bytes(result.mesh)
    if result.scene_mesh:
        (out / SCENE_MESH_FILE).write_bytes(result.scene_mesh)
    (out / SESSION_FILE).write_text(dumps(result.session), encoding='utf-8')


#: How many layouts to try before giving up on a crowded spec.
LAYOUT_ATTEMPTS = 50


def _layout(spec: dict, seed: int) -> tuple[Scene, int]:
    """The scene of `seed`. Rejection sampling can paint itself into a corner when markers fill most of their ring; then the
    layout is drawn again from the seed [seed, attempt], deterministically, and the attempt is recorded."""
    for attempt in range(LAYOUT_ATTEMPTS):
        try:
            return build_scene(spec, np.random.default_rng(seed if attempt == 0 else [seed, 1_000_000 + attempt])), attempt
        except PlacementError as error:
            last = error
    raise SpecError(f'{last} ({LAYOUT_ATTEMPTS} layouts tried)')


# --- observations ----------------------------------------------------------------------------------------------------


def _observe(scene: Scene, frame: Frame, camera: Camera, scene_from_camera: Pose, image_id: str, max_distance: float = 0) -> list[dict]:
    """The ground-truth observations of one image: the exact projections of the markers it sees (see MIN_VISIBLE)."""
    visible = np.bincount(frame.surface[frame.black].ravel(), minlength=len(scene.surfaces))
    out = []
    for index, surface in enumerate(scene.surfaces):
        if surface.kind != 'marker' or frame.black_total[index] == 0:
            continue
        obs = _observation(scene, index, visible[index] / frame.black_total[index], camera, scene_from_camera, image_id, max_distance)
        if obs:
            out.append(obs)
    out.sort(key=lambda o: o['marker'].id)
    return out


#: Observations without rendering: the points of a VISIBILITY_GRID × VISIBILITY_GRID grid on the black square that are hidden.
VISIBILITY_GRID = 6


def _observe_geometric(scene: Scene, camera: Camera, scene_from_camera: Pose, image_id: str, max_distance: float = 0,
                       cards: dict | None = None) -> list[dict]:
    """The observations of one image without rendering it (spec.observations.render false): the same rules as `_observe`,
    with the visible fraction from rays cast to a grid of points on each black square, through the renderer's own surfaces,
    back faces and coplanar rule."""
    eye = scene_from_camera.t
    cells = (np.arange(VISIBILITY_GRID) + 0.5) / VISIBILITY_GRID - 0.5
    grid = np.array([[a, b, 0.0] for b in cells for a in cells])
    out = []
    for index, surface in enumerate(scene.surfaces):
        if surface.kind != 'marker' or surface.pose.inverse().apply(eye)[2] <= 0:
            continue
        marker = scene.markers[surface.marker]
        points = marker.scene_from_marker.apply(grid * marker.size_mm)
        hidden = np.zeros(len(points), dtype=bool)
        for other_index, other in enumerate(scene.surfaces):
            if other_index == index:
                continue
            to_surface = other.pose.inverse()
            e = to_surface.apply(eye)
            if e[2] <= 0:
                continue  # a back face, which the renderer does not draw
            p = to_surface.apply(points)
            with np.errstate(divide='ignore', invalid='ignore'):
                t = e[2] / (e[2] - p[:, 2])  # where the ray from the eye to each point crosses the surface's plane
            hit = (p[:, 2] < e[2]) & (t > 0) & (t < 1 - 1e-7)
            if hit.any():
                at = e + t[:, None] * (p - e)
                hit &= other.inside(at[:, 0], at[:, 1])
            hidden |= hit
        obs = _observation(scene, index, 1 - hidden.mean(), camera, scene_from_camera, image_id, max_distance,
                           (cards or {}).get(marker.id, FLAT))
        if obs:
            out.append(obs)
    out.sort(key=lambda o: o['marker'].id)
    return out


def _observation(scene: Scene, index: int, fraction: float, camera: Camera, scene_from_camera: Pose, image_id: str,
                 max_distance: float = 0, card: tuple = (0.0, 0.0, 0.0)) -> dict | None:
    """Marker surface `index`'s observation in an image, if the image sees it (MIN_VISIBLE, the corners in the image,
    MIN_EDGE_PX, facing the camera, and within max_distance when that is > 0). `card` (twist, bend, bend axis) deforms the card
    (spec.cornerErrors, `warped_corners`)."""
    marker = scene.markers[scene.surfaces[index].marker]
    if max_distance > 0 and np.linalg.norm(scene_from_camera.t - marker.scene_from_marker.t) > max_distance:
        return None
    points = scene_from_camera.inverse().apply(marker.scene_from_marker.apply(warped_corners(marker.size_mm, *card)))
    if fraction < MIN_VISIBLE or np.any(points[:, 2] <= 0):
        return None
    corners = camera.project(points)
    if np.any(corners < 0) or np.any(corners[:, 0] > camera.width - 1) or np.any(corners[:, 1] > camera.height - 1):
        return None
    edge = float(np.mean(np.linalg.norm(corners - np.roll(corners, -1, axis=0), axis=1)))
    if edge < MIN_EDGE_PX or signed_area(corners) <= 0:
        return None
    to_camera = scene_from_camera.t - marker.scene_from_marker.t
    normal = marker.scene_from_marker.R[:, 2]
    angle = math.degrees(math.acos(np.clip(normal @ to_camera / np.linalg.norm(to_camera), -1, 1)))
    margin = min(corners[:, 0].min(), corners[:, 1].min(), camera.width - 1 - corners[:, 0].max(), camera.height - 1 - corners[:, 1].max())
    flags = [flag for flag, on in (('small', edge < SMALL_EDGE_PX), ('oblique', angle > OBLIQUE_DEG),
                                    ('edge-of-image', margin < EDGE_OF_IMAGE_PX)) if on]
    session = {'imageId': image_id, 'family': FAMILY, 'markerId': marker.id,
               'corners': [[_clean(u, 4), _clean(v, 4)] for u, v in corners], 'edgePx': _clean(edge, 3)}
    if flags:
        session['flags'] = flags
    session['used'] = True
    return {'session': session, 'marker': marker, 'surface': index, 'corners': corners, 'visible': float(fraction), 'viewAngle': angle}


#: A flat card: no twist, no bend (spec.cornerErrors).
FLAT = (0.0, 0.0, 0.0)


def warped_corners(size_mm: float, warp_mm: float = 0.0, bend_mm: float = 0.0, bend_axis_deg: float = 0.0) -> np.ndarray:
    """The corner model of a card that is not flat (spec.cornerErrors). `warp_mm` twists it: c0 and c2 lifted by it, c1 and c3
    lowered. `bend_mm` bends it as a cylinder, as paper bends (#227): about an axis through the centre at `bend_axis_deg` from
    the marker's x axis, the corners farthest from the axis `bend_mm` above (below, when negative) it, the paper's length
    across the axis kept (so the corners draw in by the arc's excess over its chord). The corners are then given relative to
    their mean plane, the frame a solve sees: a bend along an edge leaves them coplanar but draws the square in across the axis
    (by 8·d²/(3·s²) of s for a sag d over the edge s); a bend along a diagonal also twists them."""
    X = corner_model(size_mm)
    if warp_mm:
        X = X + np.outer([1, -1, 1, -1], [0, 0, warp_mm])
    if bend_mm:
        a = math.radians(bend_axis_deg)
        n = np.array([-math.sin(a), math.cos(a), 0.0])  # across the axis: the direction the card curves in
        s = X @ n
        far = float(np.abs(s).max())
        d = abs(bend_mm)
        # The arc of half-length `far` that rises by d: θ = far / R with (1 − cos θ) / θ = d / far (increasing up to θ ≈ 2.33).
        if d / far >= 0.72:
            raise SpecError(f'cornerErrors.bendMm {d:g} is more than a {2 * far:g} mm card can sag.')
        theta = brentq(lambda t: (1 - math.cos(t)) / t - d / far, 1e-12, 2.33, xtol=1e-15)
        R = far / theta
        lifted = X - np.outer(s, n) + np.outer(R * np.sin(s / R), n)
        lifted[:, 2] += math.copysign(1.0, bend_mm) * R * (1 - np.cos(s / R))
        X = lifted
        X[:, 2] -= X[:, 2].mean()
    return X


def _perturb(seen: list[dict], rng: np.random.Generator, options: dict, errors: dict | None = None) -> list[dict]:
    """spec.observations: Gaussian noise of cornerNoisePx on every corner (spec.cornerErrors 'detect': of cornerNoisePx ×
    √(30 px / edge), detect's σ model), then a fraction made outliers (one corner moved by shiftPx). Recorded per observation;
    the inlier σ becomes cornerSigmaPx. spec.cornerErrors.floorPx adds noise that cornerSigmaPx does not state. A nearly edge-on tag
    whose corners the noise turns anticlockwise is dropped, as no detector would decode it."""
    errors = errors or {'statedSigma': 'noise', 'floorPx': 0, 'warpMm': 0, 'bendMm': 0}
    kept = []
    for obs in seen:
        sigma = options['cornerNoisePx']
        if errors['statedSigma'] == 'detect' and sigma > 0:
            edge = float(np.mean(np.linalg.norm(obs['corners'] - np.roll(obs['corners'], -1, axis=0), axis=1)))
            sigma = sigma * math.sqrt(DETECT_REF_EDGE_PX / edge)
        corners = obs['corners'].copy()
        if sigma > 0:
            corners = corners + rng.normal(0.0, sigma, corners.shape)
        if errors['floorPx'] > 0:
            corners = corners + rng.normal(0.0, errors['floorPx'], corners.shape)
        obs['outlierShiftPx'] = 0.0
        if options['outliers']['fraction'] > 0 and rng.random() < options['outliers']['fraction']:
            shift = rng.uniform(*options['outliers']['shiftPx'])
            direction = rng.uniform(0, 2 * math.pi)
            corners[int(rng.integers(4))] += shift * np.array([math.cos(direction), math.sin(direction)])
            obs['outlierShiftPx'] = shift
        obs['session']['corners'] = [[_clean(u, 4), _clean(v, 4)] for u, v in corners]
        if signed_area(np.asarray(obs['session']['corners'])) <= 0:
            continue
        kept.append(obs)
        if sigma > 0:
            obs['session'] = {**{k: v for k, v in obs['session'].items() if k not in ('used', 'edgePx', 'flags')},
                              'cornerSigmaPx': _clean(sigma, 6),
                              **{k: obs['session'][k] for k in ('edgePx', 'flags', 'used') if k in obs['session']}}
    return kept


def _occlude(picture: np.ndarray, frame: Frame, obs: dict, rng: np.random.Generator, coverage, rays: Rays) -> float:
    """Draw a disc of uniform grey over one corner of a tag, sized to cover about `coverage` of its black square. Returns the
    fraction of the visible black square it covers, from the render's own rays."""
    corners = obs['corners']
    target = rng.uniform(*coverage)
    k = int(rng.integers(4))
    centroid = corners.mean(axis=0)
    centre = corners[k] + (centroid - corners[k]) * rng.uniform(0.15, 0.4)
    radius = math.sqrt(target * abs(signed_area(corners)) / math.pi)
    grey = rng.uniform(0.2, 0.8) * 255
    h, w = picture.shape
    r0, r1 = max(int(centre[1] - radius) - 1, 0), min(int(centre[1] + radius) + 2, h)
    c0, c1 = max(int(centre[0] - radius) - 1, 0), min(int(centre[0] + radius) + 2, w)
    u = np.arange(c0, c1, dtype=float)[None, :, None] + rays.du[r0:r1, c0:c1]
    v = np.arange(r0, r1, dtype=float)[:, None, None] + rays.dv[r0:r1, c0:c1]
    inside = (u - centre[0]) ** 2 + (v - centre[1]) ** 2 <= radius ** 2  # (rows, cols, S²): the render's own rays
    cover = inside.mean(axis=-1)
    picture[r0:r1, c0:c1] = picture[r0:r1, c0:c1] * (1 - cover) + grey * cover
    mine = (frame.surface == obs['surface']) & frame.black
    total = int(mine.sum())
    return float((mine[r0:r1, c0:c1] & inside).sum() / total) if total else 0.0


def _blur_kernel(length: float, angle_deg: float) -> np.ndarray:
    """A normalised line of `length` px at `angle_deg`, antialiased by supersampling."""
    size = int(math.ceil(length)) | 1
    size += 2
    kernel = np.zeros((size, size))
    c = (size - 1) / 2
    direction = np.array([math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))])
    for t in np.linspace(-length / 2, length / 2, int(length * 16) + 1):
        x, y = c + t * direction
        i, j = int(math.floor(y)), int(math.floor(x))
        fy, fx = y - i, x - j
        for di, dj, wgt in ((0, 0, (1 - fy) * (1 - fx)), (0, 1, (1 - fy) * fx), (1, 0, fy * (1 - fx)), (1, 1, fy * fx)):
            if 0 <= i + di < size and 0 <= j + dj < size:
                kernel[i + di, j + dj] += wgt
    return kernel / kernel.sum()


# --- the ground-truth session ----------------------------------------------------------------------------------------


def _components(scene: Scene, observations: list[dict]) -> list[dict]:
    """Connected parts of the image–marker graph, ordered by their first image; anchors prefer a marker flat on the support."""
    parent: dict = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for o in observations:
        parent[find(('i', o['imageId']))] = find(('m', o['markerId']))
    groups: dict = {}
    for node in list(parent):
        groups.setdefault(find(node), []).append(node)
    by_id = {m.id: m for m in scene.markers}
    components = []
    for nodes in groups.values():
        image_ids = sorted(n[1] for n in nodes if n[0] == 'i')
        marker_ids = sorted(n[1] for n in nodes if n[0] == 'm')
        flat = [m for m in marker_ids if by_id[m].layout == 'plane']
        anchor = min(flat) if flat else min(marker_ids)
        components.append({'imageIds': image_ids, 'markerIds': marker_ids, 'anchor': anchor, 'flat': bool(flat)})
    components.sort(key=lambda c: c['imageIds'][0])
    return components


def _stl(vertices: np.ndarray, triangles: np.ndarray) -> bytes:
    header = b'cfcal synth ground-truth proxy, mm, world frame'.ljust(80, b' ')
    out = [header, struct.pack('<I', len(triangles))]
    for tri in triangles:
        a, b, c = vertices[tri]
        n = np.cross(b - a, c - a)
        n = n / np.linalg.norm(n)
        out.append(struct.pack('<12fH', *n, *a, *b, *c, 0))
    return b''.join(out)


def spec_warp(spec) -> bool:
    return option(spec, 'cornerErrors')['warpMm'] > 0


def spec_bend(spec) -> bool:
    return option(spec, 'cornerErrors')['bendMm'] > 0


def _session(spec, seed, preset, args, scene: Scene, camera: Camera, images, observations, synth_images, synth_observations,
             result: Result, cards: dict | None = None) -> dict:
    if not observations:
        raise SpecError('No image observes any marker: move the cameras closer or use larger markers.')
    components = _components(scene, observations)
    by_id = {m.id: m for m in scene.markers}
    # The unrounded camera poses: re-reading the rounded sceneFromCamera would shift the ground truth by ~1e-12.
    scene_cameras = {f'IMG_{i:04d}': pose for i, (pose, _) in enumerate(scene.cameras)}
    solution_components, camera_poses, marker_poses, world_from_scene = [], [], [], []
    for cid, component in enumerate(components):
        anchor = by_id[component['anchor']]
        w_from_s = anchor.scene_from_marker.inverse()
        world_from_scene.append({'componentId': cid, 'worldFromScene': w_from_s.to_json()})
        component['worldFromScene'] = w_from_s
        solution_components.append({'id': cid, 'anchor': {'family': FAMILY, 'markerId': anchor.id}, 'imageIds': component['imageIds'],
                                    'markers': [{'family': FAMILY, 'markerId': m} for m in component['markerIds']]})
        for image_id in component['imageIds']:
            camera_poses.append({'imageId': image_id, 'componentId': cid, 'worldFromCamera': (w_from_s @ scene_cameras[image_id]).to_json()})
        for m in component['markerIds']:
            pose = {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]} if m == anchor.id else (w_from_s @ by_id[m].scene_from_marker).to_json()
            marker_poses.append({'family': FAMILY, 'markerId': m, 'componentId': cid, 'worldFromMarker': pose, 'scaleFactor': 1})
    camera_poses.sort(key=lambda p: p['imageId'])
    marker_poses.sort(key=lambda p: p['markerId'])

    # How far the rounded corners are from the exact projections: the ground truth's own residual.
    exact = []
    image_component = {i: c for c, comp in enumerate(components) for i in comp['imageIds']}
    for o in observations:
        w_from_s = components[image_component[o['imageId']]]['worldFromScene']
        marker = by_id[o['markerId']]
        world_from_camera = w_from_s @ scene_cameras[o['imageId']]
        world_from_marker = w_from_s @ marker.scene_from_marker
        projected = camera.project_world(world_from_camera, world_from_marker.apply(warped_corners(marker.size_mm, *(cards or {}).get(marker.id, FLAT))))
        exact.append(np.linalg.norm(projected - np.asarray(o['corners']), axis=1))
    residuals = np.concatenate(exact)

    issues = []
    if len(components) > 1:
        issues.append({'code': 'disconnected-components', 'severity': 'warning',
                       'message': f'The images and markers form {len(components)} groups that share nothing; each is in its own world frame.'})
    observed_images = {o['imageId'] for o in observations}
    for image in images:
        if image['id'] not in observed_images:
            issues.append({'code': 'image-not-connected', 'severity': 'warning', 'message': 'No marker is observed in this image.', 'imageId': image['id']})
    observed_markers = {o['markerId'] for o in observations}
    for marker in sorted(scene.markers, key=lambda m: m.id):
        if marker.id not in observed_markers:
            issues.append({'code': 'marker-not-observed', 'severity': 'info', 'message': 'No image observes this marker.',
                           'marker': {'family': FAMILY, 'markerId': marker.id}})

    # The object proxy is in the component that holds most of the main group's markers.
    main = {m.id for m in scene.markers if m.cluster == 0}
    object_component = max(range(len(components)), key=lambda c: (len(main & set(components[c]['markerIds'])), -c))
    w_from_s = components[object_component]['worldFromScene']
    vertices = w_from_s.apply(scene.mesh_vertices)
    result.mesh = _stl(vertices, scene.mesh_triangles)
    stored = vertices.astype(np.float32)

    ground = 'anchor-on-support' if all(c['flat'] for c in components) else 'none'
    doc = {
        'schemaVersion': 1, 'kind': 'canfactory.calibration-session', 'conventions': 'canfactory-calibration-v1',
        'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'},
        'session': {'id': f'synth-{preset}-{seed}', 'title': f'cfcal synth: {preset}, seed {seed}',
                    'subject': f"Synthetic {scene.object['shape']} proxy (ground truth)",
                    'notes': 'Generated by cfcal synth. solution, reconstruction.mesh and extensions["cfcal.synth"] are the ground truth.'},
        'markers': [{'family': FAMILY, 'id': m.id, 'sizeMm': m.inventory_mm} for m in sorted(scene.markers, key=lambda m: m.id)],
        'cameras': [camera.to_json(CAMERA_ID, 'profile', device='cfcal synth')],
        'images': images,
        'observations': observations,
        'solution': {
            'solver': {'tool': 'cfcal synth', 'version': __version__},
            'gauge': {'kind': 'anchor-marker', 'ground': ground},
            'components': solution_components,
            'cameraPoses': camera_poses,
            'markerPoses': marker_poses,
            'residuals': {'rmsPx': _clean(float(np.sqrt(np.mean(residuals ** 2))), 6), 'maxPx': _clean(float(residuals.max()), 6),
                          'count': int(residuals.size)},
            'issues': issues,
        },
        'reconstruction': {
            'componentId': object_component,
            'pipeline': [{'tool': 'cfcal synth', 'version': __version__, 'args': ['ground-truth-proxy']}],
            'mesh': {'file': MESH_FILE, 'sha256': hashlib.sha256(result.mesh).hexdigest(), 'frame': 'world', 'units': 'mm',
                     'triangles': int(len(scene.mesh_triangles)),
                     'bboxMm': {'min': [_clean(v, 4) for v in stored.min(axis=0)], 'max': [_clean(v, 4) for v in stored.max(axis=0)]}},
        },
        'provenance': [provenance_entry('synth', list(args or []), at=None)],
        'extensions': {'cfcal.synth': {
            'seed': seed, 'preset': preset, 'spec': spec,
            'sceneFrame': 'z up, z = 0 the support surface, the object at the origin; worldFromScene maps it into each component’s world frame.',
            'worldFromScene': world_from_scene,
            'object': {**scene.object, 'componentId': object_component},
            'markers': [{'markerId': m.id, 'layout': m.layout, 'cluster': m.cluster, 'sceneFromMarker': m.scene_from_marker.to_json(),
                         **({'printedMm': m.size_mm} if m.registered_mm is not None else {}),
                         **({'warpMm': _clean(cards[m.id][0], 6)} if spec_warp(spec) else {}),
                         **({'bendMm': _clean(cards[m.id][1], 6), 'bendAxisDeg': _clean(cards[m.id][2], 6)} if spec_bend(spec) else {})}
                        for m in sorted(scene.markers, key=lambda m: m.id)],
            'images': synth_images,
            'observations': synth_observations,
            'rules': {'minVisibleFraction': MIN_VISIBLE, 'minEdgePx': MIN_EDGE_PX, 'smallEdgePx': SMALL_EDGE_PX,
                      'obliqueDeg': OBLIQUE_DEG, 'edgeOfImagePx': EDGE_OF_IMAGE_PX},
        }},
    }
    return doc
