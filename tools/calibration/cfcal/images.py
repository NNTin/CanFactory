"""Loading photos for the calibration tools: 8-bit grey, with the EXIF orientation applied by cfcal itself.

OpenCV reads the pixels as stored (`IMREAD_IGNORE_ORIENTATION`) and `apply_orientation` turns them the way EXIF says, so
every tool sees the same upright image, whatever OpenCV's own defaults for a format are. `images[].width` and `height`, and
every pixel coordinate in the session, are in that upright frame (docs/calibration.md, `images[]`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from cfcal import exif as exif_module, limit_opencv_threads

limit_opencv_threads()


def apply_orientation(pixels: np.ndarray, orientation: int) -> np.ndarray:
    """The stored pixels turned upright, for EXIF orientation 1–8 (TIFF 6.0: where row 0 and column 0 are)."""
    if orientation == 2:
        return pixels[:, ::-1]
    if orientation == 3:
        return pixels[::-1, ::-1]
    if orientation == 4:
        return pixels[::-1, :]
    if orientation == 5:
        return pixels.transpose(1, 0, *range(2, pixels.ndim))
    if orientation == 6:
        return np.rot90(pixels, -1)
    if orientation == 7:
        return pixels.transpose(1, 0, *range(2, pixels.ndim))[::-1, ::-1]  # transverse
    if orientation == 8:
        return np.rot90(pixels, 1)
    return pixels


def stored_from_upright(pixels: np.ndarray, orientation: int) -> np.ndarray:
    """The inverse of apply_orientation: what to store so that EXIF `orientation` shows `pixels` (for tests)."""
    inverse = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 8, 7: 7, 8: 6}[orientation]
    return apply_orientation(pixels, inverse)


@dataclass
class LoadedImage:
    path: Path
    gray: np.ndarray  # upright
    exif: exif_module.Exif
    stored_size: tuple[int, int]  # (width, height) as stored, before the orientation


def load_gray(path: Path | str) -> LoadedImage:
    path = Path(path)
    data = np.fromfile(str(path), np.uint8)
    stored = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION) if data.size else None
    if stored is None:
        raise ValueError(f'{path}: OpenCV cannot read this image.')
    info = exif_module.read(path)
    upright = np.ascontiguousarray(apply_orientation(stored, info.orientation))
    return LoadedImage(path, upright, info, (stored.shape[1], stored.shape[0]))
