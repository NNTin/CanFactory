"""Harmonising a photo folder of mixed sizes (#230): one frame at several scales becomes one size, so one camera.

`cfcal detect` makes one camera per image size (and focal length). A folder that mixes, say, 22 photos at 1200×1600 and 3
"HD" ones at 3000×4000 of the same phone (a messenger's two qualities) then has two cameras, and the one in 3 images is too
few to self-calibrate. When every size is **the same frame scaled** (the same upright aspect ratio exactly, so one factor on
both axes, and the same lens as far as EXIF says), the larger photos are downscaled to the smallest size by that exact factor
with area interpolation (`cv2.INTER_AREA`) and written as lossless PNG in the work directory. The originals are never
touched. Photos already at the smallest size are linked, not copied.

A re-saved photo keeps its stored orientation and its EXIF block unchanged (the TIFF block is copied into the PNG's `eXIf`
chunk), so the orientation, the focal length and the device still read as before, and it gets the same camera as the photos
that were that size to begin with. The sensor width EXIF gives (PixelXDimension / FocalPlaneXResolution) is a physical size
and stays right. What is re-saved, and by what factor, is recorded (a re-save is never silent).

Sizes that are not one frame scaled are refused with the workflow's advice: another aspect ratio (a crop, another camera
mode), portrait mixed with landscape, or another lens. Never rescale across a crop.
"""
from __future__ import annotations

import hashlib
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from cfcal import exif as exif_module, limit_opencv_threads
from cfcal.intrinsics import profiles

limit_opencv_threads()

#: EXIF fields that say which lens took a photo: two sizes that differ in one of them are not one frame scaled.
LENS_FIELDS = ('make', 'model', 'focalLengthMm', 'focalLength35mm', 'digitalZoomRatio')
INTERPOLATION = 'INTER_AREA'
ADVICE = ('docs/calibration-workflow.md, "Mixed resolutions": drop the minority (or treat it as a second camera with its own '
          'profile) and run again, or pass --no-harmonise to go on with one camera per size. Never rescale across a crop.')


class HarmoniseError(ValueError):
    """The sizes are not one frame scaled."""


@dataclass
class Photo:
    path: Path
    upright: tuple[int, int]  # (width, height) after the EXIF orientation
    stored: tuple[int, int]
    fingerprint: dict


def _size(path: Path) -> tuple[tuple[int, int], tuple[int, int], exif_module.Exif]:
    data = np.fromfile(str(path), np.uint8)
    pixels = cv2.imdecode(data, cv2.IMREAD_UNCHANGED | cv2.IMREAD_IGNORE_ORIENTATION) if data.size else None
    if pixels is None:
        raise HarmoniseError(f'{path}: OpenCV cannot read this image.')
    info = exif_module.read(path)
    stored = (pixels.shape[1], pixels.shape[0])
    upright = (stored[1], stored[0]) if info.orientation in (5, 6, 7, 8) else stored
    return upright, stored, info


def _word(w: int, h: int) -> str:
    return 'landscape' if w > h else 'portrait' if h > w else 'square'


def plan(paths: list[Path]) -> tuple[tuple[int, int], list[Photo]]:
    """(the target size, every photo); raises HarmoniseError when the sizes are not one frame scaled."""
    photos = []
    for path in paths:
        upright, stored, info = _size(path)
        photos.append(Photo(path, upright, stored, profiles.fingerprint(*upright, info)))
    sizes = Counter(p.upright for p in photos)
    target = min(sizes, key=lambda s: (s[0] * s[1], s))
    tw, th = target
    if len(sizes) == 1:
        return target, photos
    listing = ', '.join(f'{w}×{h} ({n} photo{"s" if n != 1 else ""})' for (w, h), n in sorted(sizes.items()))
    for (w, h) in sizes:
        if w * th != h * tw:
            if _word(w, h) != _word(tw, th):
                why = f'{_word(w, h)} and {_word(tw, th)} photos are mixed (the orientation differs)'
            else:
                why = f'{w}×{h} and {tw}×{th} are not the same aspect ratio (a crop or another camera mode)'
            raise HarmoniseError(f'The photos have {len(sizes)} sizes, {listing}, and they are not one frame scaled: {why}. '
                                 + ADVICE)
    for key in LENS_FIELDS:
        values = {profiles.zoom_ratio(p.fingerprint) if key == 'digitalZoomRatio' else p.fingerprint.get(key) for p in photos}
        values.discard(None)
        if len(values) > 1:
            raise HarmoniseError(f'The photos have {len(sizes)} sizes, {listing}, and EXIF says they mix {key} '
                                 f'{sorted(values, key=str)}: another lens or device, not one frame scaled. ' + ADVICE)
    return target, photos


def _raw_exif(path: Path) -> bytes | None:
    data = path.read_bytes()
    try:
        if data[:2] == b'\xff\xd8':
            return exif_module._jpeg_exif(data)
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            return exif_module._png_exif(data)
    except Exception:  # noqa: BLE001: damaged metadata is dropped, never guessed
        return None
    return None


def _resaved_name(path: Path, taken: set[str]) -> str:
    """The PNG's name: the original's stem (so the image id stays the file's), made unique against the other files."""
    name, n = f'{path.stem}.png', 2
    while name in taken:
        name, n = f'{path.stem}-{n}.png', n + 1
    taken.add(name)
    return name


def write(paths: list[Path], out: Path) -> dict:
    """Harmonise `paths` into the directory `out` (created; must be empty or absent); return the record. With one size,
    nothing is written and the record says so."""
    target, photos = plan(paths)
    sizes = Counter(p.upright for p in photos)
    record: dict = {'interpolation': INTERPOLATION, 'format': 'png (lossless)', 'targetSize': list(target),
                    'sizes': [{'size': list(s), 'photos': n} for s, n in sorted(sizes.items())], 'resaved': [],
                    'harmonised': len(sizes) > 1}
    if len(sizes) == 1:
        return record
    out.mkdir(parents=True, exist_ok=True)
    taken = {p.path.name for p in photos if p.upright == target}
    for photo in photos:
        if photo.upright == target:
            link = out / photo.path.name
            link.symlink_to(os.path.abspath(photo.path))
            continue
        factor = target[0] / photo.upright[0]
        data = np.fromfile(str(photo.path), np.uint8)
        pixels = cv2.imdecode(data, cv2.IMREAD_UNCHANGED | cv2.IMREAD_IGNORE_ORIENTATION)
        # The stored frame, scaled by the same factor on both axes: the EXIF orientation still applies to it unchanged.
        stored_size = (round(photo.stored[0] * factor), round(photo.stored[1] * factor))
        resized = cv2.resize(pixels, stored_size, interpolation=cv2.INTER_AREA)
        ok, png = cv2.imencode('.png', resized)
        if not ok:
            raise HarmoniseError(f'{photo.path}: the downscaled copy could not be encoded as PNG.')
        png = png.tobytes()
        block = _raw_exif(photo.path)
        if block:
            png = exif_module.with_png_exif(png, block)
        name = _resaved_name(photo.path, taken)
        (out / name).write_bytes(png)
        record['resaved'].append({'file': photo.path.name, 'fromSize': list(photo.upright), 'toSize': list(target),
                                  'factor': round(factor, 9), 'as': name, 'exifCopied': bool(block),
                                  'sha256': hashlib.sha256(png).hexdigest()})
    return record


def summary(record: dict) -> str:
    if not record['harmonised']:
        return f'one image size ({record["targetSize"][0]}×{record["targetSize"][1]}): nothing to harmonise'
    w, h = record['targetSize']
    by_size = Counter(tuple(r['fromSize']) for r in record['resaved'])
    parts = ', '.join(f'{n} at {fw}×{fh} (×{fw and w / fw:.4g})' for (fw, fh), n in sorted(by_size.items()))
    return (f'RE-SAVED {len(record["resaved"])} photo(s) to {w}×{h}: {parts}, {INTERPOLATION} to lossless PNG in the work '
            'directory (the originals are untouched); one camera for every photo. Say so in the report.')
