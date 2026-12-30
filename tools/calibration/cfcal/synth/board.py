"""Synthetic views of a printed marker sheet with known intrinsics: the test data of `cfcal intrinsics board` (#188).

A page of a #184 sheet layout lies flat on a dark table; cameras look at it from random tilts (0–50°), turns, distances and
offsets, so that the sheet fills the frame in some views and only part of it, towards the image's edges and corners, in
others. It is rendered with #186's ray caster (`cfcal.synth.render`), through the exact `opencv` camera model, so the images
show each corner where the true K and distortion put it. Deterministic for a seed.

Output (`write_board`): `images/IMG_0000.png …`, `layout.json` (the layout used) and `truth.json`, a valid calibration session
with the true camera, exact corner projections as observations, and each view's pose under extensions["cfcal.synth-board"].
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from cfcal import limit_opencv_threads
from cfcal.camera import Camera
from cfcal.intrinsics.board import Board
from cfcal.session import dumps, provenance_entry, validate, SessionError
from cfcal.synth.render import Rays, render
from cfcal.synth.scene import Marker, Scene, Surface, marker_surface, rect, rect_outline
from cfcal.transforms import Pose, _clean, look_at

limit_opencv_threads()

CAMERA_ID = 'synth-board'
EXTENSION = 'cfcal.synth-board'
PAPER, TABLE = 0.9, 0.3  # grey levels: white paper on a dark table
DEFAULTS = {'views': 16, 'width': 640, 'height': 480, 'focalPx': 560.0, 'principalOffsetPx': [4.3, -3.1],
            # A phone main lens' mild barrel distortion: k1, k2, p1, p2, k3.
            'distortion': [-0.09, 0.12, 0.0006, -0.0004, 0.0], 'noiseSigma': 2.0, 'supersample': 4,
            'maxTiltDeg': 50.0, 'fill': [0.55, 1.1], 'offset': 0.35, 'minMarkers': 4}
MAX_ATTEMPTS = 200


@dataclass
class BoardResult:
    truth: dict
    camera: Camera
    images: dict[str, bytes] = field(default_factory=dict)


def _scene(board: Board, page: int, quiet_cells: int, paper: dict) -> tuple[Scene, Pose, np.ndarray]:
    """The page on a table, in a scene frame z up, with the tags' centre at the origin. Returns (scene, sceneFromSheet, extent)."""
    markers = [m for m in board.markers.values() if m.page == page]
    corners = np.concatenate([m.corners for m in markers])
    lo, hi = corners.min(axis=0), corners.max(axis=0)
    centre = (lo + hi) / 2
    # The sheet frame (x right, y down, z into the paper) maps to the scene by a half turn about x.
    scene_from_sheet = Pose(np.diag([1.0, -1.0, -1.0]), [-centre[0], centre[1], 0.0])
    scene = Scene()
    scene.surfaces.append(Surface(Pose(np.eye(3), [0, 0, -2.0]), lambda a, b: np.ones(np.shape(a), dtype=bool),
                                  lambda a, b: np.full(np.shape(a), TABLE), None, 'ground'))
    w, h = float(paper.get('widthMm', 210)), float(paper.get('heightMm', 297))
    paper_pose = Pose(np.eye(3), scene_from_sheet.apply([w / 2, h / 2, 0]))
    scene.surfaces.append(Surface(paper_pose, rect(w / 2, h / 2), lambda a, b: np.full(np.shape(a), PAPER),
                                  rect_outline(paper_pose, w / 2, h / 2), 'support'))
    for m in sorted(markers, key=lambda m: m.id):
        # The marker frame: x the printed right (sheet +x), y the printed top (sheet −y), z out of the face: scene axes.
        marker = Marker(m.id, m.size_mm, Pose(np.eye(3), scene_from_sheet.apply([*m.corners.mean(axis=0), 0])), 'board', 0, 0)
        scene.markers.append(marker)
        scene.surfaces.append(marker_surface(marker, len(scene.markers) - 1, quiet_cells))
    return scene, scene_from_sheet, hi - lo


def _seen(board: Board, page: int, camera: Camera, camera_from_sheet: Pose, margin: float = 3.0) -> list[tuple[int, np.ndarray]]:
    out = []
    for m in sorted((m for m in board.markers.values() if m.page == page), key=lambda m: m.id):
        points = camera_from_sheet.apply(board.object_points(m.id))
        if np.any(points[:, 2] <= 0):
            continue
        uv = camera.project(points)
        if np.all(uv >= margin) and np.all(uv[:, 0] <= camera.width - 1 - margin) and np.all(uv[:, 1] <= camera.height - 1 - margin):
            out.append((m.id, uv))
    return out


def generate_board(board: Board, seed: int, page: int | None = None, quiet_cells: int = 2, args: list[str] | None = None,
                   **options) -> BoardResult:
    o = {**DEFAULTS, **{k: v for k, v in options.items() if v is not None}}
    unknown = set(options) - set(DEFAULTS)
    if unknown:
        raise ValueError(f'Unknown board options: {", ".join(sorted(unknown))}.')
    page = board.pages[0] if page is None else page
    if page not in board.pages:
        raise ValueError(f'The layout has no page {page}.')
    width, height = int(o['width']), int(o['height'])
    if width * height * o['supersample'] ** 2 > 24_000_000:
        raise ValueError('More than 24 million rays per image: lower the size or the supersampling.')
    camera = Camera(width, height, o['focalPx'], o['focalPx'], (width - 1) / 2 + o['principalOffsetPx'][0],
                    (height - 1) / 2 + o['principalOffsetPx'][1], tuple(o['distortion']))
    scene, scene_from_sheet, extent = _scene(board, page, quiet_cells, board.paper)
    rays = Rays(camera, int(o['supersample']))
    rng = np.random.default_rng(seed)
    size = float(max(extent))

    result = BoardResult({}, camera)
    images, observations, views = [], [], []
    for i in range(int(o['views'])):
        for _ in range(MAX_ATTEMPTS):
            tilt = math.radians(rng.uniform(0, o['maxTiltDeg']))
            azimuth = rng.uniform(0, 2 * math.pi)
            distance = camera.fx * size / (rng.uniform(*o['fill']) * width)
            target = np.array([rng.uniform(-1, 1) * o['offset'] * extent[0], rng.uniform(-1, 1) * o['offset'] * extent[1], 0.0])
            eye = target + distance * np.array([math.sin(tilt) * math.cos(azimuth), math.sin(tilt) * math.sin(azimuth), math.cos(tilt)])
            scene_from_camera = look_at(eye, target, up=(0.0, 1.0, 0.0), roll_rad=rng.uniform(-math.pi, math.pi))
            camera_from_sheet = scene_from_camera.inverse() @ scene_from_sheet
            seen = _seen(board, page, camera, camera_from_sheet)
            if len(seen) >= o['minMarkers']:
                break
        else:
            raise ValueError(f'No view with {o["minMarkers"]} markers in frame after {MAX_ATTEMPTS} tries.')
        image_id = f'IMG_{i:04d}'
        picture = render(scene, scene_from_camera, rays).image * 255.0
        if o['noiseSigma'] > 0:
            picture = picture + np.random.default_rng([seed, i]).normal(0.0, o['noiseSigma'], picture.shape)
        pixels = np.clip(np.rint(picture), 0, 255).astype(np.uint8)
        ok, png = cv2.imencode('.png', pixels, [cv2.IMWRITE_PNG_COMPRESSION, 9])
        if not ok:
            raise RuntimeError('OpenCV could not encode a PNG.')
        png = png.tobytes()
        file = f'images/{image_id}.png'
        result.images[file] = png
        images.append({'id': image_id, 'file': file, 'sha256': hashlib.sha256(png).hexdigest(), 'cameraId': CAMERA_ID,
                       'width': width, 'height': height})
        for marker_id, uv in seen:
            observations.append({'imageId': image_id, 'family': 'tag36h11', 'markerId': marker_id,
                                 'corners': [[_clean(u, 4), _clean(v, 4)] for u, v in uv], 'used': True})
        sheet_normal = camera_from_sheet.R[:, 2]
        views.append({'imageId': image_id, 'cameraFromSheet': camera_from_sheet.to_json(), 'markers': [m for m, _ in seen],
                      'tiltDeg': _clean(math.degrees(math.acos(min(1.0, abs(sheet_normal[2])))), 3)})

    truth = {'schemaVersion': 1, 'kind': 'canfactory.calibration-session', 'conventions': 'canfactory-calibration-v1',
             'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'},
             'markers': [{'family': 'tag36h11', 'id': m.id, 'sizeMm': m.size_mm} for m in sorted(board.markers.values(), key=lambda m: m.id) if m.page == page],
             'cameras': [camera.to_json(CAMERA_ID, 'profile')], 'images': images, 'observations': observations,
             'provenance': [provenance_entry('synth-board', args, at=None)],
             'extensions': {EXTENSION: {'seed': seed, 'page': page, 'layoutSha256': board.sha256, 'options': o, 'views': views}}}
    issues = validate(truth)
    if issues:
        raise SessionError('The generated board ground truth', issues)
    result.truth = truth
    return result


def write_board(result: BoardResult, layout: Path, out: Path, force: bool = False) -> None:
    out = Path(out)
    if out.exists() and any(out.iterdir()) and not force:
        raise FileExistsError(f'{out} is not empty; choose an empty directory, or pass --force.')
    (out / 'images').mkdir(parents=True, exist_ok=True)
    for stale in (out / 'images').glob('IMG_*.png'):
        stale.unlink()
    for file, data in result.images.items():
        (out / file).write_bytes(data)
    (out / 'layout.json').write_bytes(Path(layout).read_bytes())
    (out / 'truth.json').write_text(dumps(result.truth), encoding='utf-8')

