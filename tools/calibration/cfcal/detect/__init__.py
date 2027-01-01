"""cfcal detect: photos → a session with tag36h11 observations in the canonical corner order (README.md, "cfcal detect").

`detect_session` does the work; `cfcal.commands.detect` is its command line. Size comes from the inventory only: a detected
id that is not in it is kept under extensions["cfcal.detect"].rejected with `used: false`, never given a guessed size.
"""
from __future__ import annotations

import hashlib
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from cfcal import __version__
from cfcal.detect import crosscheck
from cfcal.detect.apriltag import PIXEL_OFFSET_PX, PUPIL_TO_CANONICAL, AprilTagWorker, DetectorFailed, to_canonical
from cfcal.detect.quality import FIT_CELL_PX, SIGMA_MODEL, THRESHOLDS, corner_sigma, measure, template_fit
from cfcal.detect.refine import METHODS as REFINEMENTS, refine_corners
from cfcal.images import load_gray
from cfcal.intrinsics import profiles
from cfcal.intrinsics.estimate import DEFAULT_FOCAL_35MM, camera_id as camera_id_for, camera_key, estimate_camera  # noqa: F401 (re-exported)
from cfcal.markers import signed_area
from cfcal.session import append_provenance, provenance_entry

EXTENSION = 'cfcal.detect'
FAMILY = 'tag36h11'
#: The observation flags the schema holds (CALIBRATION_OBSERVATION_FLAGS), so an observation says why it is doubtful or,
#: with `occluded`, why it is `used: false` (#215). `unknown-id` and `duplicate-in-image` never reach observations[]: they
#: are the `reason` of extensions["cfcal.detect"].rejected[].
SCHEMA_FLAGS = ('blurry', 'small', 'oblique', 'edge-of-image', 'low-margin', 'hamming', 'outlier', 'occluded',
                'cross-check-disagrees')
CROSS_CHECK_TOLERANCE_PX = 0.5
ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$')
MAX_CAMERAS = 16


@dataclass
class Options:
    cross_check: bool = False
    camera: dict | None = None  # a known camera; else one is estimated from EXIF per image size
    fingerprint: dict | None = None  # the camera's profile fingerprint: every photo is checked against it (#188)
    allow_missing_exif: bool = False
    refine: str = 'area-edges'  # REFINEMENTS: cfcal's area-based edge refinement, or AprilTag's corners as they are
    thresholds: dict = field(default_factory=lambda: dict(THRESHOLDS))
    detector: dict = field(default_factory=dict)  # worker params: quadDecimate, quadSigma, refineEdges, decodeSharpening
    args: list[str] | None = None  # for provenance
    timeout_s: float = 300.0


@dataclass
class Result:
    doc: dict
    summary: list[str]
    warnings: list[str]


def _round(x, digits=4):
    return float(round(float(x), digits))


def _image_id(path: Path, taken: set[str]) -> str:
    """The file's stem as a schema id (`^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$`), made unique with `-2`, `-3`, …; the stem is
    shortened so that the id stays within 64 characters however many files share it."""
    base = re.sub(r'[^A-Za-z0-9_.+-]', '_', path.stem).lstrip('_.+-')[:64] or 'image'
    candidate, n = base, 2
    while candidate in taken:
        suffix = f'-{n}'
        candidate, n = base[:64 - len(suffix)] + suffix, n + 1
    taken.add(candidate)
    return candidate


def _escapes(rel: str) -> bool:
    parts = Path(rel).parts
    return os.path.isabs(rel) or bool(parts and parts[0] == '..')


def _relative_file(path: Path, base: Path) -> str:
    rel = os.path.relpath(path.resolve(), base.resolve())
    if _escapes(rel):
        # A photo reached through a link inside the session's folder (cfcal run's `photos/`, cfcal dense's `images/`): the
        # path as given, without resolving the link, is inside it, and the session reads it through the same link.
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(base))
    if _escapes(rel):
        raise ValueError(f'{path} is not inside {base}: images[].file must be relative to the session, without "..". '
                         'Write the session (-o) in the photos\' folder or a parent of it.')
    return Path(rel).as_posix()


def refined(gray: np.ndarray, corners: np.ndarray, marker_id: int, method: str) -> tuple[np.ndarray, str, dict | None]:
    """(corners, the refinement actually used, the template fit if one was made). `area-edges` fits the tag once, refines
    with the fitted levels, and falls back to the detector's corners when it cannot refine. The fit is passed on to
    `measure`, so each detection is fitted once."""
    fit = None
    if method == 'area-edges':
        fit = template_fit(gray, corners, marker_id)
        levels = (fit['black'], fit['black'] + fit['contrast']) if fit is not None and fit['contrast'] > 10 else None
        better = refine_corners(gray, corners, levels)
        if better is not None:
            return better, 'area-edges' if levels is not None else 'area-edges-profile-levels', fit
    return corners, 'apriltag-refine-edges', fit


def detect_session(image_paths: list[Path], inventory: dict, out_path: Path, options: Options | None = None) -> Result:
    options = options or Options()
    thresholds = options.thresholds
    base = Path(out_path).resolve().parent
    markers = [dict(m) for m in inventory.get('markers', [])]
    known = {m['id']: m for m in markers if m['family'] == FAMILY}
    warnings: list[str] = []

    taken: set[str] = set()
    images, cameras, camera_notes, ext_images, observations, ext_observations, rejected = [], [], [], [], [], [], []
    camera_by_key: dict[tuple, str] = {}
    aruco = crosscheck.detector() if options.cross_check else None
    disagreements = []

    with AprilTagWorker(options.detector, timeout_s=options.timeout_s) as worker:
        for path in image_paths:
            path = Path(path)
            loaded = load_gray(path)
            gray = loaded.gray
            height, width = gray.shape
            image_id = _image_id(path, taken)
            file = _relative_file(path, base)

            if options.camera is not None:
                camera = options.camera
                if (camera['width'], camera['height']) != (width, height):
                    raise ValueError(f'{path} is {width} × {height} px (upright), but camera {camera["id"]} is '
                                     f'{camera["width"]} × {camera["height"]} px.')
                if options.fingerprint is not None:
                    bad, _ = profiles.compare(options.fingerprint, profiles.fingerprint(width, height, loaded.exif),
                                              options.allow_missing_exif)
                    if bad:
                        raise ValueError(f'{path}: profile {camera["id"]} does not hold for this photo: {"; ".join(bad)}.')
                if not cameras:
                    cameras.append(camera)
                camera_id = camera['id']
            else:
                key = camera_key(width, height, loaded.exif)
                if key not in camera_by_key:
                    if len(cameras) >= MAX_CAMERAS:
                        raise ValueError(f'The photos need more than {MAX_CAMERAS} cameras (image size × focal length).')
                    camera, note = estimate_camera(width, height, loaded.exif, camera_id_for(key))
                    cameras.append(camera)
                    camera_notes.append(note)
                    camera_by_key[key] = camera['id']
                camera_id = camera_by_key[key]

            laplacian = cv2.Laplacian(gray, cv2.CV_64F)
            image = {'id': image_id, 'file': file, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'cameraId': camera_id,
                     'width': width, 'height': height}
            if loaded.exif.captured_at():
                image['capturedAt'] = loaded.exif.captured_at()
            image['quality'] = {'sharpness': _round(min(laplacian.var(), 1e9), 3), 'meanLuma': _round(gray.mean(), 3)}
            if loaded.exif.error:
                warnings.append(f'{image_id}: {loaded.exif.error}; its EXIF is ignored (orientation 1, no focal length).')
            ext_image = {'imageId': image_id, 'orientation': loaded.exif.orientation,
                         'storedSize': list(loaded.stored_size), 'exif': loaded.exif.to_json() if loaded.exif.found else None}
            if loaded.exif.error:
                ext_image['exifError'] = loaded.exif.error
            images.append(image)
            ext_images.append(ext_image)

            try:
                raw = worker.detect(gray)
            except DetectorFailed as error:
                image['used'] = False
                ext_image['error'] = str(error)[:500]
                warnings.append(f'{image_id}: the detector failed ({error}); the image is kept with used: false.')
                continue

            candidates = crosscheck.detect(aruco, gray) if aruco is not None else None
            per_id = Counter(d['id'] for d in raw)
            ext_image['detections'] = len(raw)
            for d in raw:
                raw_corners = to_canonical(d['corners'])
                corners, refinement, fit = refined(gray, raw_corners, d['id'], options.refine)
                m = measure(gray, corners, d['id'], d['margin'], d['hamming'], thresholds, fit=fit)
                flags = list(m.flags)
                reason = None
                if d['id'] not in known:
                    flags.append('unknown-id')
                    reason = 'unknown-id'
                if per_id[d['id']] > 1:
                    flags.append('duplicate-in-image')
                    reason = reason or 'duplicate-in-image'
                if signed_area(corners) <= 0:  # cannot happen for a tag seen from its face; never store one
                    reason = reason or 'not-clockwise'
                agree = raw_agree = None
                if candidates is not None:
                    raw_agree = crosscheck.agreement(raw_corners, candidates, d['id'])
                    mine = [(i, refined(gray, c, i, options.refine)[0]) for i, c in candidates if i == d['id']]
                    agree = crosscheck.agreement(corners, mine, d['id'])
                if agree is not None and agree > CROSS_CHECK_TOLERANCE_PX:
                    flags.append('cross-check-disagrees')
                    disagreements.append((image_id, d['id'], agree))
                sigma = corner_sigma(m.edge_px, m.blur_sigma_px, d['margin'])
                # A large tag AprilTag decoded with more corrected bits than maxHammingUsed is still used when the template
                # fit, at FIT_CELL_PX a cell, reads every cell of its code right (#211): the bits were misread from single
                # samples on the print's texture, not a wrong id (a wrong tag36h11 id differs in at least 11 cells).
                code_read = m.fit_scale < 1 and m.code_mismatch_cells == 0
                used = reason is None and 'occluded' not in flags and (d['hamming'] <= thresholds['maxHammingUsed'] or code_read)
                obs = {'imageId': image_id, 'family': FAMILY, 'markerId': int(d['id']),
                       'corners': [[_round(u), _round(v)] for u, v in corners], 'cornerSigmaPx': _round(sigma),
                       'decisionMargin': _round(min(max(d['margin'], 0), 1000), 3), 'hamming': int(d['hamming']),
                       'edgePx': _round(m.edge_px, 3)}
                schema_flags = [f for f in SCHEMA_FLAGS if f in flags]
                if schema_flags:
                    obs['flags'] = schema_flags
                obs['used'] = bool(used)
                if refinement == 'apriltag-refine-edges' and not worker.params.get('refineEdges', 1):
                    refinement = 'none'
                ext = {'imageId': image_id, 'markerId': int(d['id']), 'refinement': refinement,
                       'refinementShiftPx': _round(np.linalg.norm(corners - raw_corners, axis=1).max()),
                       'sharpness': _round(m.sharpness, 3), 'blurSigmaPx': None if m.blur_sigma_px is None else _round(m.blur_sigma_px),
                       'fitScale': _round(m.fit_scale), 'codeMismatchCells': m.code_mismatch_cells,
                       'occludedFraction': None if m.occluded_fraction is None else _round(m.occluded_fraction),
                       'contrast': None if m.contrast is None else _round(m.contrast, 2), 'aspect': _round(m.aspect),
                       'skewDeg': _round(m.skew_deg, 3), 'flags': flags}
                if candidates is not None:
                    ext['crossCheckPx'] = None if agree is None else _round(agree)
                    ext['crossCheckRawPx'] = None if raw_agree is None else _round(raw_agree)
                if reason is None:
                    observations.append(obs)
                    ext_observations.append(ext)
                else:
                    rejected.append({**obs, 'used': False, 'reason': reason, 'flags': flags,
                                     **{k: v for k, v in ext.items() if k not in ('imageId', 'markerId', 'flags')}})
            if candidates is not None:
                found = {d['id'] for d in raw}
                ext_image['crossCheckOnly'] = sorted({i for i, _ in candidates if i not in found})
        detector_info = {'name': 'pupil-apriltags', 'version': worker.info.get('version'), 'library': 'AprilTag 3',
                         'settings': worker.info.get('settings'), 'cornerOrder': list(PUPIL_TO_CANONICAL),
                         'pixelOffsetPx': PIXEL_OFFSET_PX, 'isolation': 'worker process', 'workerRestarts': worker.restarts}

    doc = {'schemaVersion': 1, 'kind': 'canfactory.calibration-session', 'conventions': 'canfactory-calibration-v1',
           'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}}
    if inventory.get('session'):
        doc['session'] = inventory['session']
    doc.update({'markers': markers, 'cameras': cameras, 'images': images, 'observations': observations})
    if inventory.get('provenance'):
        doc['provenance'] = list(inventory['provenance'])
    extension = {'detector': detector_info, 'refinement': options.refine, 'thresholds': thresholds, 'sigmaModel': SIGMA_MODEL,
                 'templateFit': {'maxCellPx': FIT_CELL_PX}, 'cameras': camera_notes,
                 'images': ext_images, 'observations': ext_observations, 'rejected': rejected}
    if aruco is not None:
        extension['crossCheck'] = {'name': 'opencv-aruco', 'version': cv2.__version__, 'dictionary': 'DICT_APRILTAG_36h11',
                                   'refinement': crosscheck.REFINEMENT, 'pixelOffsetPx': crosscheck.PIXEL_OFFSET_PX,
                                   'thenRefined': options.refine, 'tolerancePx': CROSS_CHECK_TOLERANCE_PX,
                                   'compares': 'crossCheckPx: the final corners against ArUco\'s, both refined the same way; '
                                               'crossCheckRawPx: each library\'s own corners, before refinement'}
    doc['extensions'] = {EXTENSION: extension}
    append_provenance(doc, provenance_entry('detect', options.args))

    summary, more = summarise(doc, extension, disagreements, options.cross_check)
    return Result(doc, summary, warnings + more)


def set_aside_reasons(detections: list[dict], ext_by_key: dict) -> str:
    """Flag counts over detections none of which is used (#214), most frequent first: "occluded 21, blurry 3". Each
    detection counts its full detect flags (extensions["cfcal.detect"]) and, when rejected, its `reason`."""
    counts = Counter()
    for d in detections:
        flags = ext_by_key.get((d['imageId'], d['markerId']), {}).get('flags', d.get('flags', []))
        counts.update(flags)
        if d.get('reason') and d['reason'] not in flags:
            counts[d['reason']] += 1
    return ', '.join(f'{k} {v}' for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))) or 'no flag'


def summarise(doc: dict, extension: dict, disagreements: list, cross_check: bool) -> tuple[list[str], list[str]]:
    """The printed summary (markers per image, images per marker, flag counts) and its warnings."""
    lines, warnings = [], []
    obs, rejected = doc['observations'], extension['rejected']
    ext_by_key = {(e['imageId'], e['markerId']): e for e in extension['observations']}
    used_per_image = defaultdict(int)
    for o in obs:
        if o['used']:
            used_per_image[o['imageId']] += 1
    lines.append(f"{len(doc['images'])} images, {len(obs)} observations ({sum(o['used'] for o in obs)} used), "
                 f"{len(rejected)} rejected, {len(doc['markers'])} markers in the inventory")
    per_camera = Counter(image['cameraId'] for image in doc['images'])
    lines.append(f"cameras: {len(doc['cameras'])} (" + ', '.join(
        f"{c['id']}: {c['width']}×{c['height']}, {per_camera[c['id']]} image{'s' if per_camera[c['id']] != 1 else ''}"
        for c in doc['cameras']) + ')')
    from cfcal.solve import MIN_INTRINSICS_IMAGES  # late: detect does not need the solver otherwise
    if len(doc['cameras']) > 1:  # #217: a folder of mixed sizes
        warnings.append(f"The photos need {len(doc['cameras'])} cameras (one per image size and focal length): "
                        'downscale them to one size or drop the minority (docs/calibration-workflow.md, "Mixed resolutions").')
    for c in doc['cameras']:
        if per_camera[c['id']] < MIN_INTRINSICS_IMAGES:
            warnings.append(f"Camera {c['id']} is in {per_camera[c['id']]} image{'s' if per_camera[c['id']] != 1 else ''}, "
                            f"under {MIN_INTRINSICS_IMAGES}: cfcal solve --refine-intrinsics will not self-calibrate it "
                            '(intrinsics-not-refined).')
    lines.append('markers per image (used / detected):')
    for image in doc['images']:
        detected = sum(1 for o in obs if o['imageId'] == image['id'])
        note = ' (detector failed)' if image.get('used') is False else ''
        lines.append(f"  {image['id']}: {used_per_image[image['id']]} / {detected}{note}")
        if used_per_image[image['id']] < 1:
            set_aside = [o for o in obs if o['imageId'] == image['id']] + [r for r in rejected if r['imageId'] == image['id']]
            if set_aside:
                warnings.append(f"{image['id']} has no usable marker: {len(set_aside)} detected, none used "
                                f"({set_aside_reasons(set_aside, ext_by_key)}).")
            else:
                warnings.append(f"{image['id']} has no usable marker.")
    lines.append('images per marker (used / detected):')
    used_in, seen_in = defaultdict(set), defaultdict(set)
    for o in obs:
        seen_in[o['markerId']].add(o['imageId'])
        if o['used']:
            used_in[o['markerId']].add(o['imageId'])
    for r in rejected:  # a duplicate-in-image marker was detected there too, though it has no observation
        seen_in[r['markerId']].add(r['imageId'])
    for marker in doc['markers']:
        mid = marker['id']
        lines.append(f"  {marker['family']}:{mid}: {len(used_in[mid])} / {len(seen_in[mid])}")
        if used_in[mid]:
            continue
        set_aside = [o for o in obs if o['markerId'] == mid] + [r for r in rejected if r['markerId'] == mid]
        if not set_aside:
            warnings.append(f"Marker {marker['family']}:{mid} is in no image: it was never detected.")
        else:
            warnings.append(f"Marker {marker['family']}:{mid} was detected {len(set_aside)} "
                            f"time{'s' if len(set_aside) != 1 else ''}, none used: {set_aside_reasons(set_aside, ext_by_key)}.")
    counts = Counter(f for o in extension['observations'] for f in o['flags'])
    counts.update(f for r in rejected for f in r['flags'])
    lines.append('flags: ' + (', '.join(f'{k} {v}' for k, v in sorted(counts.items())) or 'none'))
    for r in rejected:
        if r['reason'] == 'unknown-id':
            warnings.append(f"{r['imageId']}: tag {r['markerId']} is not in the inventory; kept unused, with no size.")
        elif r['reason'] == 'duplicate-in-image':
            warnings.append(f"{r['imageId']}: tag {r['markerId']} appears more than once: two physical markers share an id.")
    if cross_check:
        values = [o['crossCheckPx'] for o in extension['observations'] if o.get('crossCheckPx') is not None]
        missing = sum(1 for o in extension['observations'] if o.get('crossCheckPx') is None)
        if values:
            lines.append(f'cross-check (OpenCV ArUco): median {np.median(values):.3f} px, max {max(values):.3f} px over {len(values)} '
                         f'observations; {missing} not found by ArUco')
        for image_id, marker_id, d in disagreements:
            warnings.append(f'{image_id}: tag {marker_id}: AprilTag and ArUco corners differ by {d:.2f} px.')
    return lines, warnings
