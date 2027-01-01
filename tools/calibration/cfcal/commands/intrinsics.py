"""cfcal intrinsics: camera intrinsics (README.md, "cfcal intrinsics").

    board     calibrate from photos of a printed marker sheet (its #184 layout JSON is the known board)
    save      keep a board calibration as a profile (locally, or --shared in tools/calibration/profiles/)
    list      list the profiles
    apply     put a profile's camera into a session, refusing photos it does not hold for
    estimate  the fallback without a profile: an exif-estimate camera, low confidence, never a calibration
"""
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from cfcal import exif as exif_module
from cfcal.intrinsics import profiles
from cfcal.intrinsics.board import LayoutError, load_board
from cfcal.intrinsics.calibrate import PARAMETERS, View, calibrate
from cfcal.intrinsics.estimate import NOTE as ESTIMATE_NOTE, camera_id, camera_key, estimate_camera
from cfcal.session import append_provenance, provenance_entry, read_session, write_session

NAME = 'intrinsics'
HELP = 'Camera intrinsics: board calibration, profiles (save, list, apply) and the EXIF fallback (README.md, "cfcal intrinsics").'
EXTENSION = 'cfcal.intrinsics'
CALIBRATED = ('board', 'profile', 'self')


def configure(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest='action', required=True, metavar='<action>')

    board = sub.add_parser('board', help='calibrate from photos of a printed marker sheet',
                           description='Calibrate the camera from 15–30 photos of a flat printed marker sheet, whose sheet layout '
                                       'JSON (from the Calibration page) gives every corner\'s position on the sheet.')
    board.add_argument('images', nargs='+', type=Path, help='the board photos (JPEG or PNG), all from one camera, lens, zoom and orientation')
    board.add_argument('--layout', type=Path, required=True, help='the sheet layout JSON of the printed sheet')
    board.add_argument('-o', '--out', type=Path, required=True, help='the session to write (the photos must be inside its folder)')
    board.add_argument('--page', type=int, action='append', help='use only this page of the layout (repeatable; default: all pages)')
    board.add_argument('--camera-id', help='the camera\'s id (default board-WIDTHxHEIGHT)')
    board.add_argument('--lens', help='which lens, e.g. main-1x (recorded with the device from EXIF)')
    board.add_argument('--fix-k3', action='store_true', help='hold k3 at 0 (fewer views, or a lens with little distortion)')
    board.add_argument('--zero-tangential', action='store_true', help='hold p1 = p2 = 0')
    board.add_argument('--square-pixels', action='store_true', help='tie fx = fy (default: both free)')
    board.add_argument('--keep-outliers', action='store_true', help='do not drop views whose RMS is far above the others')
    board.add_argument('--keep-edge-of-image', action='store_true',
                       help='also use tags flagged edge-of-image (a corner < 10 px from the border: possibly truncated, corners off)')
    board.add_argument('--min-markers', type=int, default=3, help='markers a view needs to be used (default 3)')
    board.add_argument('--timeout', type=float, default=300.0, help='seconds the detector may take on one image')
    board.add_argument('--force', action='store_true', help='replace an existing --out')

    save = sub.add_parser('save', help='save a board calibration as a profile')
    save.add_argument('session', type=Path, help='a session written by `cfcal intrinsics board`')
    save.add_argument('--name', required=True, help='the profile\'s name, e.g. pixel8-main-4080x3072')
    save.add_argument('--camera-id', help='which camera of the session (default: its board camera)')
    save.add_argument('--lens', help='which lens, if `board` was not told (--lens)')
    _store_options(save, choose=False)
    save.add_argument('--force', action='store_true', help='replace a profile of that name')

    listing = sub.add_parser('list', help='list the profiles')
    _store_options(listing, choose=True)

    apply = sub.add_parser('apply', help='put a profile\'s camera into a session, refusing any mismatch')
    apply.add_argument('profile', help='a profile name, or a profile file')
    apply.add_argument('session', type=Path, help='the session (e.g. from `cfcal detect`) whose photos the profile is for')
    apply.add_argument('-o', '--out', type=Path, required=True, help='the session to write, in the same folder as the input')
    _store_options(apply, choose=True)
    apply.add_argument('--allow-missing-exif', action='store_true',
                       help='accept photos without the EXIF the profile records (only the image size is then checked)')
    apply.add_argument('--force', action='store_true', help='replace an existing --out')

    estimate = sub.add_parser('estimate', help='the fallback: an exif-estimate camera (low confidence, not a calibration)')
    estimate.add_argument('session', type=Path, help='the session whose images need a camera')
    estimate.add_argument('-o', '--out', type=Path, required=True, help='the session to write, in the same folder as the input')
    estimate.add_argument('--sensor-width-mm', type=float, help='the sensor\'s width along the stored image\'s long side, if known')
    estimate.add_argument('--replace-calibrated', action='store_true', help='also replace board, profile or self cameras (a downgrade)')
    estimate.add_argument('--force', action='store_true', help='replace an existing --out')


def _store_options(parser: argparse.ArgumentParser, choose: bool) -> None:
    group = parser.add_mutually_exclusive_group()
    if choose:
        group.add_argument('--local', action='store_true', help='only the local store')
    group.add_argument('--shared', action='store_true', help='the shared store tools/calibration/profiles/ (committed only if the owner wants it)')
    group.add_argument('--store', type=Path, help='another profile directory')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    return {'board': run_board, 'save': run_save, 'list': run_list, 'apply': run_apply, 'estimate': run_estimate}[args.action](
        args, [a for a in argv if a != '--force'])


# --- helpers ---------------------------------------------------------------------------------------------------------


def _round(x: float, digits: int = 6) -> float:
    value = float(round(float(x), digits))
    return 0.0 if value == 0 else value


def _sig(x: float, digits: int = 6) -> float:
    """x to `digits` significant digits: small distortion coefficients and σ keep their precision."""
    x = float(x)
    return 0.0 if x == 0 or not math.isfinite(x) else float(f'{x:.{digits}g}')


def _check_out(out: Path, force: bool) -> None:
    if out.exists() and not force:
        raise FileExistsError(f'{out} exists; pass --force to replace it.')


def _same_folder(source: Path, out: Path) -> None:
    if source.resolve().parent != out.resolve().parent:
        raise ValueError(f'Write {out} in the folder of {source}: images[].file are relative to the session.')


def _image_path(session_path: Path, image: dict) -> Path:
    return session_path.resolve().parent / image['file']


def _extension(doc: dict) -> dict:
    return doc.setdefault('extensions', {}).setdefault(EXTENSION, {})


# --- board -----------------------------------------------------------------------------------------------------------


def run_board(args: argparse.Namespace, argv: list[str]) -> int:
    from cfcal.detect import Options, detect_session  # the detector (and its worker) only when needed

    _check_out(args.out, args.force)
    missing = [str(p) for p in args.images if not p.is_file()]
    if missing:
        raise FileNotFoundError(f'No such image: {", ".join(missing)}')
    try:
        board = load_board(args.layout, args.page)
    except LayoutError as error:
        raise ValueError(str(error)) from None

    # One camera: one size, orientation, lens and zoom. Check EXIF before detecting anything.
    fingerprints = {}
    for path in args.images:
        info = exif_module.read(path)
        fp = profiles.fingerprint(0, 0, info)
        fingerprints[path] = {**fp, 'digitalZoomRatio': profiles.zoom_ratio(fp)}  # no tag, 0 and 1 all mean no zoom
    keys = ('orientation', 'make', 'model', 'focalLengthMm', 'focalLength35mm', 'digitalZoomRatio')
    for key in keys:
        values = {fp[key] for fp in fingerprints.values()}
        if len(values) > 1:
            raise ValueError(f'The board photos mix {key} {sorted(values, key=str)}: one calibration is for one camera, lens, zoom '
                             'and orientation. Calibrate each separately.')

    result = detect_session(args.images, board.inventory(), args.out,
                            Options(timeout_s=args.timeout, args=argv))
    doc = result.doc
    sizes = {(i['width'], i['height']) for i in doc['images']}
    if len(sizes) != 1:
        raise ValueError(f'The board photos have {len(sizes)} sizes ({", ".join(f"{w} × {h}" for w, h in sorted(sizes))}): '
                         'portrait and landscape, or two resolutions, are different cameras. Calibrate each separately.')
    width, height = sizes.pop()

    per_view: dict[tuple[str, int], list[dict]] = defaultdict(list)
    edge_of_image = []
    for obs in doc['observations']:
        if not obs['used'] or obs['markerId'] not in board.markers:
            continue
        if 'edge-of-image' in obs.get('flags', []) and not args.keep_edge_of_image:
            edge_of_image.append({'imageId': obs['imageId'], 'markerId': obs['markerId']})
            continue
        per_view[(obs['imageId'], board.markers[obs['markerId']].page)].append(obs)
    views, skipped = [], []
    for image in doc['images']:
        for page in board.pages:
            seen = sorted(per_view.get((image['id'], page), []), key=lambda o: o['markerId'])
            if not seen:
                continue
            if len(seen) < args.min_markers:
                skipped.append({'imageId': image['id'], 'page': page, 'markers': [o['markerId'] for o in seen],
                                'reason': f'fewer than {args.min_markers} markers'})
                continue
            views.append(View(image['id'], page, [o['markerId'] for o in seen],
                              np.concatenate([board.object_points(o['markerId']) for o in seen]),
                              np.array([c for o in seen for c in o['corners']], dtype=float)))

    calibration = calibrate(views, width, height, fix_k3=args.fix_k3, zero_tangential=args.zero_tangential,
                            drop_outliers=not args.keep_outliers, square_pixels=args.square_pixels)
    first = next(iter(fingerprints.values()))
    fp = {**first, 'width': width, 'height': height}
    camera_id = args.camera_id or f'board-{width}x{height}'
    device = ' '.join(p for p in (first.get('make'), first.get('model')) if p) or None
    cam = calibration.camera
    s = calibration.stddev
    camera = {'id': camera_id, 'model': 'opencv', 'width': width, 'height': height, 'fx': _round(cam.fx), 'fy': _round(cam.fy),
              'cx': _round(cam.cx), 'cy': _round(cam.cy), 'distortion': [_sig(d, 9) for d in cam.distortion], 'source': 'board',
              'rmsPx': _round(calibration.rms_px), 'stddev': {'fx': _sig(s['fx']), 'fy': _sig(s['fy']), 'cx': _sig(s['cx']),
                                                              'cy': _sig(s['cy']), 'distortion': [_sig(d) for d in s['distortion']]}}
    label = ', '.join(p for p in (device, args.lens) if p)
    if label:
        camera['device'] = label[:128]
    doc['cameras'] = [camera]
    for image in doc['images']:
        image['cameraId'] = camera_id
    doc['extensions']['cfcal.detect']['cameras'] = []  # detect's EXIF estimates were replaced by the board camera
    ext = _extension(doc)
    ext['board'] = {'model': 'opencv', 'cameraId': camera_id, 'layout': {**board.to_json(), 'layout': Path(board.path).name},
                    'lensId': args.lens, 'device': device, 'fixed': calibration.fixed, 'minMarkersPerView': args.min_markers,
                    'fingerprint': fp, 'rmsPx': camera['rmsPx'],
                    'stddevMeaning': 'OpenCV stdDeviationsIntrinsics: 1σ from (JᵀJ)⁻¹ scaled by the residual variance; '
                                     'optimistic if the sheet is not flat or the model does not fit. Fixed parameters have σ 0.',
                    'views': calibration.views, 'skippedViews': skipped, 'leftOutEdgeOfImage': edge_of_image, 'coverage': calibration.coverage,
                    'warnings': calibration.warnings, 'fits': calibration.iterations}
    append_provenance(doc, provenance_entry('intrinsics-board', argv))
    write_session(args.out, doc)

    for line in result.summary[:1]:
        print(line)
    used = [v for v in calibration.views if v['used']]
    print(f'{len(used)} of {len(calibration.views)} views used ({len(skipped)} skipped), {calibration.coverage["points"]} corners '
          f'({len(edge_of_image)} edge-of-image tags left out), '
          f'RMS {calibration.rms_px:.3f} px')
    for name, value, sigma in zip(PARAMETERS, [cam.fx, cam.fy, cam.cx, cam.cy, *cam.distortion],
                                  [s['fx'], s['fy'], s['cx'], s['cy'], *s['distortion']]):
        print(f'  {name:>2} = {value:12.6g} ± {sigma:.3g}' + ('  (fixed)' if name in calibration.fixed else ''))
    c = calibration.coverage
    print(f'coverage: {c["gridFraction"]:.0%} of a {c["grid"][0]} × {c["grid"][1]} grid, corner boxes {c["cornerBoxes"]}, '
          f'max radius {c["maxRadius"]:.0%}')
    for warning in result.warnings + calibration.warnings:
        print(f'warning: {warning}', file=sys.stderr)
    print(f'{args.out}: written')
    return 0


# --- profiles --------------------------------------------------------------------------------------------------------


def run_save(args: argparse.Namespace, argv: list[str]) -> int:
    doc = read_session(args.session)
    board = doc.get('extensions', {}).get(EXTENSION, {}).get('board')
    camera_id = args.camera_id or (board or {}).get('cameraId')
    camera = next((c for c in doc.get('cameras', []) if c['id'] == camera_id), None)
    if camera is None:
        raise ValueError(f'{args.session} has no camera {camera_id or "from a board calibration"}.')
    if camera['source'] != 'board' or not board or board.get('cameraId') != camera['id']:
        raise ValueError(f'Camera {camera["id"]} is source "{camera["source"]}", not a board calibration by `cfcal intrinsics board`: '
                         'only those are saved as profiles. An exif-estimate is a guess and never becomes a profile.')
    directory = profiles.store_dir(args.shared, args.store)
    target = directory / f'{args.name}.json'
    _check_out(target, args.force)
    used = [v for v in board['views'] if v['used']]
    calibration = {'rmsPx': camera.get('rmsPx'), 'views': len(used), 'coverage': board['coverage'], 'warnings': board['warnings'],
                   'fixed': board['fixed'], 'layoutSha256': board['layout']['sha256'], 'sessionSha256': profiles.sha256(args.session)}
    profile = profiles.profile_doc(args.name, camera, board['fingerprint'], args.lens or board.get('lensId'), board.get('device'),
                                   calibration, [])
    append_provenance(profile, provenance_entry('intrinsics-save', argv))
    directory.mkdir(parents=True, exist_ok=True)
    write_session(target, profile)
    print(f'{target}: profile {args.name} saved ({"shared: commit it only if the owner wants shared profiles" if args.shared else "local"})')
    for warning in board['warnings']:
        print(f'warning: the calibration warned: {warning}', file=sys.stderr)
    return 0


def run_list(args: argparse.Namespace, argv: list[str]) -> int:
    places = [('store', profiles.store_dir(store=args.store))] if args.store else [('shared', profiles.SHARED_DIR)] if args.shared \
        else [('local', profiles.local_dir())] + ([] if args.local else [('shared', profiles.SHARED_DIR)])
    count = 0
    for where, directory in places:
        print(f'{where}: {directory}')
        for path in profiles.entries(directory):
            try:
                doc = profiles.load(path)
            except (ValueError, profiles.ProfileError) as error:
                print(f'  {path.name}: not a valid profile ({str(error).splitlines()[0]})')
                continue
            camera, ext = doc['cameras'][0], doc['extensions'][profiles.EXTENSION]
            fp = ext['fingerprint']
            focal = f'{fp["focalLengthMm"]} mm' if fp.get('focalLengthMm') else 'no EXIF focal length'
            saved = next((p.get('at') for p in reversed(doc.get('provenance', [])) if p.get('step') == 'intrinsics-save'), None)
            print(f'  {camera["id"]}: {camera["width"]} × {camera["height"]} px, {camera.get("device", "unknown device")}, {focal}, '
                  f'fx {camera["fx"]:.2f}, RMS {camera.get("rmsPx", float("nan")):.3f} px, {ext["calibration"].get("views")} views'
                  + (f', saved {saved}' if saved else ''))
            count += 1
    if not count:
        print('no profiles')
    return 0


def run_apply(args: argparse.Namespace, argv: list[str]) -> int:
    _check_out(args.out, args.force)
    _same_folder(args.session, args.out)
    try:
        path = profiles.resolve(args.profile, shared=True if args.shared else False if args.local else None, store=args.store)
        profile = profiles.load(path)
    except profiles.ProfileError as error:
        raise ValueError(str(error)) from None
    camera = profile['cameras'][0]
    fp = profile['extensions'][profiles.EXTENSION]['fingerprint']
    doc = read_session(args.session)
    if not doc.get('images'):
        raise ValueError(f'{args.session} has no images to apply a profile to.')
    refused, notes = [], set()
    for image in doc['images']:
        info = exif_module.read(_image_path(args.session, image))
        if info.error and 'cannot read the file' in info.error:
            refused.append(f'{image["id"]}: {info.error}; the profile cannot be checked against it')
            continue
        bad, warn = profiles.compare(fp, profiles.fingerprint(image['width'], image['height'], info), args.allow_missing_exif)
        refused += [f'{image["id"]}: {b}' for b in bad]
        notes.update(warn)
    if refused:
        raise ValueError(f'Profile {camera["id"]} does not hold for these photos, refused:\n  ' + '\n  '.join(refused[:50])
                         + ('\n  …' if len(refused) > 50 else '')
                         + '\nIntrinsics hold for one device, lens, zoom, orientation and resolution: calibrate this camera with a board.')
    others = {c['id'] for c in doc.get('cameras', [])} - {camera['id']}
    doc['cameras'] = [camera]
    for image in doc['images']:
        image['cameraId'] = camera['id']
    ext = _extension(doc)
    ext['apply'] = {'profile': camera['id'], 'file': path.name, 'sha256': profiles.sha256(path), 'replaced': sorted(others),
                    'allowMissingExif': args.allow_missing_exif, 'notes': sorted(notes)}
    append_provenance(doc, provenance_entry('intrinsics-apply', argv))
    write_session(args.out, doc)
    print(f'profile {camera["id"]} applied to {len(doc["images"])} images' + (f', replacing {", ".join(sorted(others))}' if others else ''))
    for note in sorted(notes):
        print(f'warning: {note}', file=sys.stderr)
    if doc.get('solution'):
        print('warning: the session has a solution computed with the earlier intrinsics; solve again.', file=sys.stderr)
    print(f'{args.out}: written')
    return 0


# --- the fallback ----------------------------------------------------------------------------------------------------


def run_estimate(args: argparse.Namespace, argv: list[str]) -> int:
    _check_out(args.out, args.force)
    _same_folder(args.session, args.out)
    if args.sensor_width_mm is not None and not 1 <= args.sensor_width_mm <= 60:
        raise ValueError('--sensor-width-mm is 1–60 mm.')
    doc = read_session(args.session)
    by_id = {c['id']: c for c in doc.get('cameras', [])}
    calibrated = sorted({i['cameraId'] for i in doc.get('images', []) if by_id.get(i['cameraId'], {}).get('source') in CALIBRATED})
    if calibrated and not args.replace_calibrated:
        raise ValueError(f'Camera(s) {", ".join(calibrated)} are calibrated; an EXIF estimate would replace them with a guess. '
                         'Pass --replace-calibrated if that is really wanted.')
    cameras, notes, key_to_id = [], [], {}
    for image in doc.get('images', []):
        info = exif_module.read(_image_path(args.session, image))
        key = camera_key(image['width'], image['height'], info, args.sensor_width_mm)
        if key not in key_to_id:
            camera, how = estimate_camera(image['width'], image['height'], info, camera_id(key), args.sensor_width_mm)
            cameras.append(camera)
            notes.append(how)
            key_to_id[key] = camera['id']
        image['cameraId'] = key_to_id[key]
    if len(cameras) > 16:
        raise ValueError('The images need more than 16 cameras (sizes × focal lengths).')
    doc['cameras'] = cameras
    ext = _extension(doc)
    ext['estimate'] = {'confidence': 'low', 'note': ESTIMATE_NOTE, 'cameras': notes}
    append_provenance(doc, provenance_entry('intrinsics-estimate', argv))
    write_session(args.out, doc)
    for camera, how in zip(cameras, notes):
        print(f'{camera["id"]}: fx = fy = {camera["fx"]:.1f} px from {how["focalFrom"]}, principal point at the centre, '
              'no distortion (exif-estimate, low confidence: not a calibration)')
    print(f'{args.out}: written')
    return 0

