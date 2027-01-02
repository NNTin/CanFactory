"""cfcal preview: PNG previews of a `cfcal run` work directory (README.md, "cfcal preview"; #230).

    OUT/mesh-raw.png              the dense step's raw mesh from four sides (WORK/dense/mesh.stl)
    OUT/mesh-raw-near-object.png  the raw mesh within the cleaned object's box, grown by half (when both exist)
    OUT/mesh-cleaned.png          the cleaned object.stl from four sides
    OUT/detections.png            tight crops of marker detections: the corners c0..c3, and the colour says used inlier
                                  (green), rejected by the solve's χ² test (orange) or set aside in detect (red)
    OUT/preview.json              what was written, and each crop's box in its photo

**Crops only, never a full frame**: the photos can be private (cfcal/preview.py). The views of the meshes are up along the
fitted support plane's normal when mesh-clean found one, else along world z.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from cfcal import meshes, preview
from cfcal.images import load_gray
from cfcal.session import SessionError, read_session
from cfcal.transforms import Pose

NAME = 'preview'
HELP = ('Preview PNGs of a cfcal run work directory: the raw and cleaned meshes from four sides, and tight marker-detection crops '
        '(crops only, never a full frame; README.md, "cfcal preview").')
MAX_CROPS = 24
FILES = ('mesh-raw.png', 'mesh-raw-near-object.png', 'mesh-cleaned.png', 'detections.png', 'preview.json')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('work', type=Path, help='a cfcal run work directory')
    parser.add_argument('-o', '--out', type=Path, required=True, help='the preview directory (its earlier previews are replaced)')
    parser.add_argument('--max-crops', type=int, default=MAX_CROPS, help=f'at most this many detection crops (default {MAX_CROPS})')


def _read(path: Path) -> dict | None:
    try:
        return read_session(path) if path.is_file() else None
    except (OSError, SessionError, ValueError):
        return None


def _recon_dir(work: Path) -> Path:
    return work / 'dense' if (work / 'dense' / 'cleaned.json').is_file() or (work / 'dense').is_dir() else work


def _up(cleaned: dict | None) -> np.ndarray:
    support = ((cleaned or {}).get('solution') or {}).get('gauge', {}).get('support')
    if support and support.get('worldFromSupport'):
        return Pose.from_json(support['worldFromSupport']).R[:, 2]
    return np.array([0.0, 0, 1])


def _status(observation: dict) -> str:
    if observation.get('used'):
        return 'inlier'
    return 'outlier' if 'outlier' in observation.get('flags', []) else 'set-aside'


def select(doc: dict, limit: int) -> list[dict]:
    """Up to `limit` observations: round-robin over (marker size, status) groups, the largest in the frame first."""
    sizes = {m['id']: m.get('sizeMm') for m in doc.get('markers', [])}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for o in doc.get('observations', []):
        groups[(sizes.get(o['markerId']) or 0, _status(o))].append(o)
    for items in groups.values():
        items.sort(key=lambda o: -(o.get('edgePx') or 0))
    keys = sorted(groups, key=lambda k: (k[0], ['inlier', 'outlier', 'set-aside'].index(k[1])))
    chosen = []
    for rank in range(max((len(g) for g in groups.values()), default=0)):
        for key in keys:
            if rank < len(groups[key]) and len(chosen) < limit:
                chosen.append(groups[key][rank])
    return chosen


def detection_crops(session_path: Path, doc: dict, limit: int) -> tuple[list[preview.Crop], list[np.ndarray], int]:
    sizes = {m['id']: m.get('sizeMm') for m in doc.get('markers', [])}
    images = {i['id']: i for i in doc.get('images', [])}
    crops, tiles, left_out = [], [], 0
    cache: dict[str, np.ndarray] = {}
    for o in select(doc, limit):
        image = images.get(o['imageId'])
        if image is None:
            continue
        box = preview.crop_box(np.asarray(o['corners']), image['width'], image['height'])
        if box is None:
            left_out += 1
            continue
        if o['imageId'] not in cache:
            try:
                cache[o['imageId']] = load_gray(session_path.parent / image['file']).gray
            except (OSError, ValueError):
                left_out += 1
                continue
        pixels = cache[o['imageId']]
        if pixels.shape[:2] != (image['height'], image['width']):
            left_out += 1
            continue
        crop = preview.Crop(o['imageId'], o['markerId'], _status(o), [f for f in o.get('flags', []) if f != 'outlier'], box,
                            (image['width'], image['height']), np.asarray(o['corners'], float), sizes.get(o['markerId']))
        crops.append(crop)
        tiles.append(preview.tile(pixels, crop))
    return crops, tiles, left_out


def _mesh_view(path: Path, up: np.ndarray, title: str, near: tuple[np.ndarray, np.ndarray] | None = None) -> np.ndarray | None:
    try:
        mesh = meshes.load(path)
    except (OSError, ValueError):
        return None
    vertices, faces = np.asarray(mesh.vertices), np.asarray(mesh.faces)
    if near is not None:
        low, high = near
        centroids = vertices[faces].mean(axis=1)
        faces = faces[np.all((centroids >= low) & (centroids <= high), axis=1)]
        title += f' ({len(faces)} triangles within the object\'s box grown by half)'
    else:
        title += f' ({len(faces)} triangles)'
    return preview.four_sides(vertices, faces, up, title)


def run(args: argparse.Namespace, argv: list[str]) -> int:
    work = args.work
    if not work.is_dir():
        raise FileNotFoundError(f'{work}: no such work directory.')
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        (out / name).unlink(missing_ok=True)
    manifest: dict = {'tool': 'cfcal preview', 'note': 'Crops only, never a full frame: each crop is one marker and a margin of '
                      f'{preview.MARGIN:g} of its edge, at most {preview.MAX_CROP_FRACTION:g} of the photo on either axis.',
                      'files': [], 'crops': []}
    from cfcal.commands.report import _json, stale
    run_log = _json(work / 'run.json') or {}
    recon = _recon_dir(work)
    # After a stop, a mesh or session the stopped invocation did not write again is an earlier run's: not previewed.
    fresh = {path: not stale(work, run_log, path, step) for path, step in (
        (work / 'dense' / 'mesh.stl', 'dense'), (recon / 'object.stl', 'mesh-clean'), (recon / 'cleaned.json', 'mesh-clean'),
        (work / 'solve.json', 'solve'), (work / 'detect.json', 'detect'))}
    manifest['skippedStale'] = sorted(p.relative_to(work).as_posix() for p, ok in fresh.items() if not ok)
    cleaned = _read(recon / 'cleaned.json') if fresh[recon / 'cleaned.json'] else None
    up = _up(cleaned)
    object_stl = recon / 'object.stl'
    raw_stl = work / 'dense' / 'mesh.stl'
    if not fresh[object_stl]:
        object_stl = work / '.none'
    if not fresh[raw_stl]:
        raw_stl = work / '.none'
    if raw_stl.is_file():
        view = _mesh_view(raw_stl, up, 'raw dense mesh')
        if view is not None:
            cv2.imwrite(str(out / 'mesh-raw.png'), view)
            manifest['files'].append('mesh-raw.png')
    if object_stl.is_file():
        view = _mesh_view(object_stl, up, 'cleaned mesh, object.stl')
        if view is not None:
            cv2.imwrite(str(out / 'mesh-cleaned.png'), view)
            manifest['files'].append('mesh-cleaned.png')
        if raw_stl.is_file():
            try:
                v = np.asarray(meshes.load(object_stl).vertices)
                low, high = v.min(axis=0), v.max(axis=0)
                grow = (high - low) / 2
                view = _mesh_view(raw_stl, up, 'raw dense mesh near the object', (low - grow, high + grow))
            except (OSError, ValueError):
                view = None
            if view is not None:
                cv2.imwrite(str(out / 'mesh-raw-near-object.png'), view)
                manifest['files'].append('mesh-raw-near-object.png')
    session_path = next((p for p in (work / 'solve.json', work / 'detect.json') if p.is_file() and fresh[p]), None)
    doc = _read(session_path) if session_path else None
    if doc is not None:
        crops, tiles, left_out = detection_crops(session_path, doc, args.max_crops)
        if tiles:
            cv2.imwrite(str(out / 'detections.png'), preview.sheet(tiles))
            manifest['files'].append('detections.png')
        manifest['cropsFrom'] = session_path.name
        manifest['cropsLeftOut'] = left_out
        manifest['crops'] = [{'imageId': c.image_id, 'markerId': c.marker_id, 'status': c.status, 'flags': c.flags,
                              'box': list(c.box), 'frame': list(c.frame)} for c in crops]
    (out / 'preview.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    for name in manifest['files']:
        print(f'{out / name}: written')
    if doc is not None:
        print(f'{len(manifest["crops"])} marker crops from {session_path.name}'
              + (f' ({manifest["cropsLeftOut"]} left out: larger than {preview.MAX_CROP_FRACTION:g} of the photo, or unreadable)'
                 if manifest['cropsLeftOut'] else ''))
    if manifest['skippedStale']:
        print('left out, from an earlier invocation (this one stopped before writing them): '
              + ', '.join(manifest['skippedStale']))
    if not manifest['files']:
        print('nothing to preview yet (no mesh, no detections)')
    return 0
