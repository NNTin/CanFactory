"""A printed marker sheet as a known calibration board: the #184 sheet layout JSON (docs/calibration.md, "The sheet layout JSON").

The layout gives every tag's black-square corners c0..c3 in the **sheet frame** (origin at the paper's top-left corner, x
right, y down, mm at 100 % print scale). One flat page is one rigid board: its corners are the object points of
`cv2.calibrateCamera`, at z = 0 of the sheet frame. Pages of a multi-page layout are separate boards; nothing relates them.

A printer that scales the page uniformly changes nothing in the intrinsics (a planar board's scale only scales the board's
distance), but a sheet that is not flat, or a non-uniform scale, does: glue the page to something rigid.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from cfcal.session import parse

KIND = 'canfactory.marker-sheet-layout'
FAMILY = 'tag36h11'
#: The layout's bounds (packages/contracts CALIBRATION_LIMITS): ids 0–586, at most 587 tags.
MAX_ID, MAX_MARKERS, MAX_BYTES = 586, 587, 5_000_000


class LayoutError(ValueError):
    """The file is not a usable sheet layout."""


@dataclass(frozen=True)
class BoardMarker:
    id: int
    page: int
    size_mm: float
    corners: np.ndarray  # (4, 2): c0..c3 in the sheet frame (mm)


@dataclass(frozen=True)
class Board:
    path: str
    sha256: str
    paper: dict
    markers: dict[int, BoardMarker]

    @property
    def pages(self) -> list[int]:
        return sorted({m.page for m in self.markers.values()})

    def object_points(self, marker_id: int) -> np.ndarray:
        """The marker's four corners as 3D object points (z = 0 of the sheet frame)."""
        corners = self.markers[marker_id].corners
        return np.column_stack([corners, np.zeros(4)])

    def inventory(self) -> dict:
        """The board's markers as a marker inventory, for `cfcal detect`: the sizes the layout prints."""
        markers = [{'family': FAMILY, 'id': m.id, 'sizeMm': m.size_mm} for m in sorted(self.markers.values(), key=lambda m: m.id)]
        return {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
                'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}, 'markers': markers}

    def to_json(self) -> dict:
        return {'layout': self.path, 'sha256': self.sha256, 'paper': self.paper, 'pages': self.pages,
                'markers': [{'id': m.id, 'page': m.page, 'sizeMm': m.size_mm} for m in sorted(self.markers.values(), key=lambda m: m.id)]}


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LayoutError(f'{where} is not a finite number.')
    return float(value)


def load_board(path: Path | str, pages: list[int] | None = None) -> Board:
    """Read and check a sheet layout. `pages` keeps only those pages (by `index`)."""
    path = Path(path)
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise LayoutError(f'{path} is larger than {MAX_BYTES} bytes: not a sheet layout.')
    try:
        doc = parse(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as error:
        raise LayoutError(f'{path} is not JSON: {error}') from None
    if not isinstance(doc, dict) or doc.get('kind') != KIND:
        raise LayoutError(f'{path} is not a {KIND} (the "sheet layout JSON" the Calibration page downloads with a PDF).')
    for key, wanted in (('schemaVersion', 1), ('conventions', 'canfactory-calibration-v1'), ('units', 'mm')):
        if doc.get(key) != wanted:
            raise LayoutError(f'{path}: {key} is {doc.get(key)!r}, not {wanted!r}.')
    if not isinstance(doc.get('pages'), list):
        raise LayoutError(f'{path}: no pages.')
    markers: dict[int, BoardMarker] = {}
    for p, page in enumerate(doc['pages']):
        where = f'{path}: pages[{p}]'
        if not isinstance(page, dict) or not isinstance(page.get('markers'), list) or not isinstance(page.get('index'), int):
            raise LayoutError(f'{where} has no index or markers.')
        if pages is not None and page['index'] not in pages:
            continue
        for k, marker in enumerate(page['markers']):
            at = f'{where}.markers[{k}]'
            if not isinstance(marker, dict) or marker.get('family') != FAMILY:
                raise LayoutError(f'{at} is not a {FAMILY} marker.')
            marker_id = marker.get('id')
            if isinstance(marker_id, bool) or not isinstance(marker_id, int) or not 0 <= marker_id <= MAX_ID:
                raise LayoutError(f'{at}: id {marker_id!r} is not a tag36h11 id (0–{MAX_ID}).')
            if marker_id in markers:
                raise LayoutError(f'{at}: id {marker_id} appears twice in the layout; a board needs every id once.')
            size = _number(marker.get('sizeMm'), f'{at}.sizeMm')
            corners = marker.get('corners')
            if not isinstance(corners, list) or len(corners) != 4 or any(not isinstance(c, list) or len(c) != 2 for c in corners):
                raise LayoutError(f'{at}.corners is not four [x, y] points.')
            xy = np.array([[_number(v, f'{at}.corners') for v in c] for c in corners])
            edges = np.linalg.norm(xy - np.roll(xy, -1, axis=0), axis=1)
            if size <= 0 or np.abs(edges - size).max() > 1e-3 * size:
                raise LayoutError(f'{at}: the corners are not a square of {size:g} mm.')
            # c0..c3 = TL, TR, BR, BL as printed: clockwise on the page, which with y down is a positive shoelace area.
            area = 0.5 * float(np.sum(xy[:, 0] * np.roll(xy[:, 1], -1) - np.roll(xy[:, 0], -1) * xy[:, 1]))
            if area <= 0:
                raise LayoutError(f'{at}: the corners are not in the canonical order c0..c3 = TL, TR, BR, BL.')
            markers[marker_id] = BoardMarker(marker_id, page['index'], size, xy)
            if len(markers) > MAX_MARKERS:
                raise LayoutError(f'{path} has more than {MAX_MARKERS} markers.')
    if not markers:
        raise LayoutError(f'{path} has no markers' + (f' on page(s) {pages}.' if pages is not None else '.'))
    paper = doc.get('paper') if isinstance(doc.get('paper'), dict) else {}
    paper = {k: paper[k] for k in ('name', 'widthMm', 'heightMm') if k in paper}
    return Board(str(path), hashlib.sha256(data).hexdigest(), paper, markers)
