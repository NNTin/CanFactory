"""Camera profiles: a board calibration kept for reuse, and the checks that refuse it where it does not hold.

A profile is a valid `canfactory.calibration-session` holding one camera (the schema's `cameras[]` entry, `source:
"profile"`, its id the profile's name) and no observations, so `cfcal validate` checks it and `cfcal detect --camera` reads
it. What the schema has no field for is under `extensions["cfcal.profile"]`:

- `lensId` and `device`: which lens of which device (e.g. `main-1x`, "Google Pixel 8");
- `fingerprint`: the image size, the EXIF orientation, make, model, focal length (mm and 35 mm equivalent) and digital zoom
  of the board photos;
- `calibration`: the board calibration it came from (RMS, views, coverage, the layout's sha256).

**Where profiles live.** Locally by default, outside the repository: `$CFCAL_PROFILE_DIR`, else
`$XDG_CONFIG_HOME/canfactory/calibration/profiles`, else `~/.config/canfactory/calibration/profiles`. Shared profiles,
committed only if the owner wants them, live in `tools/calibration/profiles/` (`--shared`).

**When a profile holds.** Intrinsics hold for one device, lens, zoom, focus and resolution. `check` compares a photo with
the fingerprint and returns every mismatch: a different image size, a portrait photo for a landscape profile (or the reverse),
a different EXIF orientation (the principal point and the tangential terms turn with the sensor), another focal length (a
different lens), digital zoom, another make or model. A fingerprint field the profile has but the photo lacks is a mismatch
too, unless the caller allows missing EXIF; one the profile lacks is not checked.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from cfcal.exif import Exif
from cfcal.session import read_session

EXTENSION = 'cfcal.profile'
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$')
SHARED_DIR = Path(__file__).resolve().parents[2] / 'profiles'
#: Relative tolerance on the EXIF focal length (mm): EXIF stores it as a rational, written alike for one lens.
FOCAL_TOLERANCE = 0.005
ZOOM_TOLERANCE = 0.01
FINGERPRINT_KEYS = ('width', 'height', 'orientation', 'make', 'model', 'focalLengthMm', 'focalLength35mm', 'digitalZoomRatio')
INVALIDATED_BY = ('another lens (wide, tele) or any zoom, optical or digital', 'another resolution or aspect ratio, or the '
                  'other orientation', 'focus at a very different distance (focus breathing changes f)', 'digital or '
                  'electronic stabilisation, and phone processing that crops or warps (lens correction on or off)')


class ProfileError(ValueError):
    """A profile that cannot be saved, found or applied."""


def local_dir() -> Path:
    if os.environ.get('CFCAL_PROFILE_DIR'):
        return Path(os.environ['CFCAL_PROFILE_DIR'])
    base = Path(os.environ['XDG_CONFIG_HOME']) if os.environ.get('XDG_CONFIG_HOME') else Path.home() / '.config'
    return base / 'canfactory' / 'calibration' / 'profiles'


def store_dir(shared: bool = False, store: Path | None = None) -> Path:
    return Path(store) if store else SHARED_DIR if shared else local_dir()


def fingerprint(width: int, height: int, exif: Exif | None) -> dict:
    """The fingerprint of one photo: its upright size and what EXIF says about the lens. Fields EXIF lacks are None."""
    found = exif is not None and exif.found
    return {'width': width, 'height': height,
            'orientation': exif.orientation if found else None,
            'make': exif.make if found else None, 'model': exif.model if found else None,
            'focalLengthMm': exif.focal_mm if found else None, 'focalLength35mm': exif.focal_35mm if found else None,
            'digitalZoomRatio': exif.digital_zoom if found else None}


def _orientation_word(width: int, height: int) -> str:
    return 'landscape' if width > height else 'portrait' if height > width else 'square'


def zoom_ratio(fp: dict) -> float | None:
    """A fingerprint's digital zoom, normalised: a photo with EXIF but no DigitalZoomRatio was not zoomed digitally (1; EXIF's
    0, "not used", is read as 1 already). None only without EXIF. Every zoom comparison goes through this."""
    zoom = fp.get('digitalZoomRatio')
    return 1.0 if zoom is None and fp.get('orientation') is not None else zoom


def compare(profile: dict, photo: dict, allow_missing_exif: bool = False) -> tuple[list[str], list[str]]:
    """(mismatches, warnings) between a profile's fingerprint and a photo's."""
    bad, notes = [], []
    pw, ph, w, h = profile['width'], profile['height'], photo['width'], photo['height']
    if (w, h) != (pw, ph):
        if (w, h) == (ph, pw):
            bad.append(f'orientation: the photo is {_orientation_word(w, h)} ({w} × {h} px), the profile '
                       f'{_orientation_word(pw, ph)} ({pw} × {ph} px)')
        else:
            bad.append(f'resolution: the photo is {w} × {h} px, the profile {pw} × {ph} px')
    for key, what in (('orientation', 'EXIF orientation'), ('make', 'make'), ('model', 'model'),
                      ('focalLengthMm', 'focal length (mm)'), ('focalLength35mm', '35 mm-equivalent focal length'),
                      ('digitalZoomRatio', 'digital zoom')):
        want, have = (zoom_ratio(profile), zoom_ratio(photo)) if key == 'digitalZoomRatio' else (profile.get(key), photo.get(key))
        if want is None:
            if have is not None:
                notes.append(f'the profile has no {what}; the photo\'s ({have}) is not checked')
            continue
        if have is None:
            if not allow_missing_exif:
                bad.append(f'{what}: the photo has none, the profile {want}; it cannot be checked (--allow-missing-exif to accept)')
            continue
        if key == 'focalLengthMm':
            same = abs(have - want) <= FOCAL_TOLERANCE * want
        elif key == 'digitalZoomRatio':
            same = abs(have - want) <= ZOOM_TOLERANCE * want
        elif key == 'focalLength35mm':
            same = abs(have - want) < 0.5
        else:
            same = have == want
        if not same:
            label = 'orientation' if key == 'orientation' else 'focal length' if key.startswith('focal') else \
                'zoom' if key == 'digitalZoomRatio' else 'device'
            bad.append(f'{label}: the photo\'s {what} is {have}, the profile\'s {want}')
    return bad, notes


def profile_doc(name: str, camera: dict, fp: dict, lens_id: str | None, device: str | None, calibration: dict, provenance: list) -> dict:
    if not NAME.match(name):
        raise ProfileError(f'A profile name is 1–64 letters, digits and _ . + - (starting with a letter or digit), not {name!r}.')
    if camera.get('model') != 'opencv':
        raise ProfileError('Only the opencv model has profiles in v1.')
    profiled = {**camera, 'id': name, 'source': 'profile'}
    label = ', '.join(p for p in (device, lens_id) if p)
    if label:
        profiled['device'] = label[:128]
    ext = {'name': name, 'lensId': lens_id, 'device': device, 'calibratedBy': camera['source'],
           'fingerprint': {k: fp.get(k) for k in FINGERPRINT_KEYS}, 'calibration': calibration,
           'invalidatedBy': list(INVALIDATED_BY)}
    return {'schemaVersion': 1, 'kind': 'canfactory.calibration-session', 'conventions': 'canfactory-calibration-v1',
            'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}, 'markers': [], 'cameras': [profiled],
            'provenance': list(provenance), 'extensions': {EXTENSION: ext}}


def load(path: Path | str) -> dict:
    """A profile file, validated; raises ProfileError if it is a session but not a profile."""
    doc = read_session(path)
    ext = doc.get('extensions', {}).get(EXTENSION)
    cameras = doc.get('cameras', [])
    if not isinstance(ext, dict) or len(cameras) != 1 or not isinstance(ext.get('fingerprint'), dict):
        raise ProfileError(f'{path} is not a cfcal profile (one camera and extensions["{EXTENSION}"] with a fingerprint).')
    fp = ext['fingerprint']
    if not all(isinstance(fp.get(k), int) for k in ('width', 'height')) or (fp['width'], fp['height']) != (cameras[0]['width'], cameras[0]['height']):
        raise ProfileError(f'{path}: the fingerprint\'s size does not match the camera\'s.')
    return doc


def sha256(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def entries(directory: Path) -> list[Path]:
    return sorted(directory.glob('*.json')) if directory.is_dir() else []


def resolve(ref: str, shared: bool | None = None, store: Path | None = None) -> Path:
    """A profile by path, or by name in the store(s): the local store, then the shared one. A name in both is ambiguous."""
    path = Path(ref)
    if path.suffix == '.json' and path.is_file():
        return path
    if not NAME.match(ref):
        raise ProfileError(f'No profile file {ref}.')
    places = [store_dir(store=store)] if store else [store_dir(shared=True)] if shared else \
        [local_dir()] if shared is False else [local_dir(), SHARED_DIR]
    found = [d / f'{ref}.json' for d in places if (d / f'{ref}.json').is_file()]
    if not found:
        raise ProfileError(f'No profile named {ref} in {" or ".join(str(d) for d in places)}.')
    if len(found) > 1:
        raise ProfileError(f'Profile {ref} is both local and shared ({found[0]}, {found[1]}): pass --local, --shared or a path.')
    return found[0]
