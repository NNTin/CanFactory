"""cfcal intrinsics (#188): the board, the calibration and its uncertainty, profiles and their refusals, the EXIF fallback."""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np
import pytest

from cfcal import exif
from cfcal.camera import Camera
from cfcal.cli import main
from cfcal.intrinsics import profiles
from cfcal.intrinsics.board import LayoutError, load_board
from cfcal.intrinsics.calibrate import View, calibrate, coverage
from cfcal.intrinsics.estimate import estimate_camera
from cfcal.session import read_session, validate, write_session
from cfcal.synth.board import generate_board, write_board
from cfcal.transforms import Pose, look_at

ROOT = Path(__file__).resolve().parents[1]
LAYOUT = ROOT / 'tests' / 'data' / 'board' / 'a4-36mm-layout.json'
TEST_PROFILE = ROOT / 'tests' / 'data' / 'profiles' / 'synthetic-phone-main.json'
TRUE = Camera(640, 480, 560.0, 560.0, 323.8, 236.4, (-0.09, 0.12, 0.0006, -0.0004, 0.0))


# --- the board -------------------------------------------------------------------------------------------------------


def test_the_layout_is_a_board():
    board = load_board(LAYOUT)
    assert sorted(board.markers) == list(range(9)) and board.pages == [0]
    marker = board.markers[4]
    assert marker.size_mm == 36
    # c0..c3 = TL, TR, BR, BL as printed, in the sheet frame (y down): a 36 mm square.
    assert np.allclose(np.linalg.norm(marker.corners - np.roll(marker.corners, -1, axis=0), axis=1), 36)
    assert marker.corners[1][0] > marker.corners[0][0] and marker.corners[3][1] > marker.corners[0][1]
    assert board.object_points(4)[:, 2].tolist() == [0, 0, 0, 0]
    assert [m['sizeMm'] for m in board.inventory()['markers']] == [36] * 9
    assert validate(board.inventory()) == []


@pytest.mark.parametrize('change, message', [
    (lambda d: d.update(kind='canfactory.marker-inventory'), 'not a canfactory.marker-sheet-layout'),
    (lambda d: d['pages'][0]['markers'][1].update(id=0), 'appears twice'),
    (lambda d: d['pages'][0]['markers'][0]['corners'].reverse(), 'canonical order'),
    (lambda d: d['pages'][0]['markers'][0].update(sizeMm=40), 'not a square of 40 mm'),
    (lambda d: d.update(units='in'), 'units'),
])
def test_a_bad_layout_is_refused(tmp_path, change, message):
    doc = json.loads(LAYOUT.read_text())
    change(doc)
    path = tmp_path / 'layout.json'
    path.write_text(json.dumps(doc))
    with pytest.raises(LayoutError, match=message):
        load_board(path)


# --- the calibration on exact projections (no rendering) ---------------------------------------------------------------


def _views(board, camera: Camera, rng, count=20, noise_px=0.05, max_tilt_deg=45, offset=0.35, fill=(0.6, 1.1)):
    """Views of the board's corners projected through `camera`, with Gaussian corner noise."""
    corners = np.concatenate([m.corners for m in board.markers.values()])
    centre = (corners.min(axis=0) + corners.max(axis=0)) / 2
    extent = corners.max(axis=0) - corners.min(axis=0)
    scene_from_sheet = Pose(np.diag([1.0, -1.0, -1.0]), [-centre[0], centre[1], 0.0])
    views = []
    while len(views) < count:
        tilt, azimuth = math.radians(rng.uniform(0, max_tilt_deg)), rng.uniform(0, 2 * math.pi)
        distance = camera.fx * max(extent) / (rng.uniform(*fill) * camera.width)
        target = np.array([*(rng.uniform(-1, 1, 2) * offset * extent), 0.0])
        eye = target + distance * np.array([math.sin(tilt) * math.cos(azimuth), math.sin(tilt) * math.sin(azimuth), math.cos(tilt)])
        camera_from_sheet = look_at(eye, target, up=(0, 1, 0), roll_rad=rng.uniform(-math.pi, math.pi)).inverse() @ scene_from_sheet
        ids, objects, images = [], [], []
        for marker_id in sorted(board.markers):
            uv = camera.project(camera_from_sheet.apply(board.object_points(marker_id)))
            if np.all(uv >= 0) and np.all(uv[:, 0] <= camera.width - 1) and np.all(uv[:, 1] <= camera.height - 1):
                ids.append(marker_id)
                objects.append(board.object_points(marker_id))
                images.append(uv + rng.normal(0, noise_px, uv.shape))
        if len(ids) >= 3:
            views.append(View(f'V{len(views)}', 0, ids, np.concatenate(objects), np.concatenate(images)))
    return views


def test_the_calibration_recovers_k_and_distortion_within_its_sigma():
    board = load_board(LAYOUT)
    z = []
    for seed in range(6):
        result = calibrate(_views(board, TRUE, np.random.default_rng(seed)), 640, 480)
        cam, s = result.camera, result.stddev
        assert abs(cam.fx / TRUE.fx - 1) < 0.005 and abs(cam.fy / TRUE.fy - 1) < 0.005
        assert abs(cam.cx - TRUE.cx) < 2 and abs(cam.cy - TRUE.cy) < 2
        assert result.rms_px < 0.1  # 0.05 px per axis: an RMS of 2D errors ≈ 0.05·√2 ≈ 0.07
        for value, truth, sigma in zip([cam.fx, cam.fy, cam.cx, cam.cy, *cam.distortion], [*TRUE.K[[0, 1, 0, 1], [0, 1, 2, 2]], *TRUE.distortion],
                                       [s['fx'], s['fy'], s['cx'], s['cy'], *s['distortion']]):
            assert sigma > 0
            z.append((value - truth) / sigma)
        assert np.sign(cam.distortion[0]) == np.sign(TRUE.distortion[0]) and np.sign(cam.distortion[1]) == np.sign(TRUE.distortion[1])
    z = np.array(z)
    # The reported σ is honest: every error within 3σ, and the errors' spread is about one σ.
    assert np.abs(z).max() < 3.5
    assert 0.5 < z.std() < 1.6


def test_fixed_parameters_are_held_and_reported():
    board = load_board(LAYOUT)
    result = calibrate(_views(board, TRUE, np.random.default_rng(1)), 640, 480, fix_k3=True, zero_tangential=True)
    assert result.camera.distortion[2:] == (0.0, 0.0, 0.0)
    assert result.fixed == ['k3', 'p1', 'p2']
    assert result.stddev['distortion'][2:] == [0.0, 0.0, 0.0]


def test_square_pixels_tie_fx_and_fy_on_request_only():
    """#216: --square-pixels holds fx / fy at 1 (OpenCV's CALIB_FIX_ASPECT_RATIO); by default both stay free."""
    board = load_board(LAYOUT)
    views = _views(board, TRUE, np.random.default_rng(2))
    free = calibrate(views, 640, 480)
    tied = calibrate(views, 640, 480, square_pixels=True)
    assert free.camera.fx != free.camera.fy and 'fy/fx' not in free.fixed
    assert tied.camera.fx == tied.camera.fy and tied.fixed == ['fy/fx']
    assert tied.stddev['fx'] == tied.stddev['fy'] > 0
    assert abs(tied.camera.fx - TRUE.fx) <= 3 * tied.stddev['fx']


def test_poorly_spread_corners_and_flat_views_are_warned_about():
    board = load_board(LAYOUT)
    # The sheet small in the middle of the frame, always facing the camera.
    views = _views(board, TRUE, np.random.default_rng(2), count=8, max_tilt_deg=5, offset=0.0, fill=(0.3, 0.4))
    result = calibrate(views, 640, 480)
    text = ' '.join(result.warnings)
    assert 'poorly spread' in text and 'extrapolated' in text and 'tilted' in text and 'Only 8 views' in text
    assert result.coverage['gridFraction'] < 0.6


def test_an_outlier_view_is_dropped():
    board = load_board(LAYOUT)
    views = _views(board, TRUE, np.random.default_rng(3), count=16)
    views[5].image_points = views[5].image_points + np.random.default_rng(0).normal(0, 4, views[5].image_points.shape)
    result = calibrate(views, 640, 480)
    assert [v['imageId'] for v in result.views if not v['used']] == ['V5']
    assert abs(result.camera.fx / TRUE.fx - 1) < 0.005
    assert any('outliers' in w for w in result.warnings)


def test_too_few_views_are_refused():
    board = load_board(LAYOUT)
    with pytest.raises(ValueError, match='at least 4'):
        calibrate(_views(board, TRUE, np.random.default_rng(4), count=3), 640, 480)


def test_coverage():
    c = coverage(np.array([[0, 0], [639, 479], [639, 0], [0, 479], [320, 240]], dtype=float), 640, 480)
    assert c['cornerBoxes'] == {'topLeft': 1, 'topRight': 1, 'bottomRight': 1, 'bottomLeft': 1}
    assert c['maxRadius'] == pytest.approx(1.0, abs=0.01) and c['grid'] == [8, 6] and c['gridFraction'] == pytest.approx(5 / 48, abs=1e-3)


# --- end to end: rendered board views → detect → calibrate --------------------------------------------------------------


@pytest.fixture(scope='module')
def board_run(tmp_path_factory):
    """16 rendered views of the A4 sheet with known K and distortion, at the default noise (σ 2 grey levels), calibrated."""
    out = tmp_path_factory.mktemp('board')
    result = generate_board(load_board(LAYOUT), 7, args=['synth-board', '--seed', '7'])
    write_board(result, LAYOUT, out)
    images = sorted(str(p) for p in (out / 'images').glob('*.png'))
    assert main(['intrinsics', 'board', *images, '--layout', str(out / 'layout.json'), '-o', str(out / 'board.json')]) == 0
    return out, result


def test_board_calibration_of_rendered_views(board_run):
    out, result = board_run
    doc = read_session(out / 'board.json')  # validates against the schema
    assert validate(doc) == []
    camera = doc['cameras'][0]
    truth = result.camera
    assert camera['source'] == 'board' and camera['model'] == 'opencv' and len(camera['distortion']) == 5
    # Done when (#188): fx, fy within 0.5 %, cx, cy within 2 px, k1 and k2 with their signs and within the reported 3σ, RMS < 0.5 px.
    assert abs(camera['fx'] / truth.fx - 1) < 0.005 and abs(camera['fy'] / truth.fy - 1) < 0.005
    assert abs(camera['cx'] - truth.cx) < 2 and abs(camera['cy'] - truth.cy) < 2
    for k in (0, 1):
        assert np.sign(camera['distortion'][k]) == np.sign(truth.distortion[k])
        assert abs(camera['distortion'][k] - truth.distortion[k]) < 3 * camera['stddev']['distortion'][k]
    assert camera['rmsPx'] < 0.5
    assert all(i['cameraId'] == camera['id'] for i in doc['images'])
    ext = doc['extensions']['cfcal.intrinsics']['board']
    assert ext['coverage']['gridFraction'] >= 0.6 and not any('poorly spread' in w for w in ext['warnings'])
    assert all(v['used'] for v in ext['views'])
    assert [p['step'] for p in doc['provenance']] == ['detect', 'intrinsics-board']


def test_mixed_sizes_are_refused(board_run, tmp_path):
    out, _ = board_run
    images = sorted((out / 'images').glob('*.png'))[:5]
    for p in images:
        (tmp_path / p.name).write_bytes(p.read_bytes())
    rotated = cv2.rotate(cv2.imread(str(images[0]), cv2.IMREAD_GRAYSCALE), cv2.ROTATE_90_CLOCKWISE)
    cv2.imwrite(str(tmp_path / 'portrait.png'), rotated)
    args = ['intrinsics', 'board', *map(str, sorted(tmp_path.glob('*.png'))), '--layout', str(LAYOUT), '-o', str(tmp_path / 's.json')]
    assert main(args) == 2
    assert not (tmp_path / 's.json').exists()


# --- profiles ----------------------------------------------------------------------------------------------------------


@pytest.fixture()
def store(tmp_path, monkeypatch):
    directory = tmp_path / 'profiles'
    monkeypatch.setenv('CFCAL_PROFILE_DIR', str(directory))
    return directory


def test_profiles_save_list_apply(board_run, store, tmp_path, capsys):
    out, _ = board_run
    assert main(['intrinsics', 'save', str(out / 'board.json'), '--name', 'synth-640', '--lens', 'main-1x']) == 0
    profile = profiles.load(store / 'synth-640.json')
    camera = profile['cameras'][0]
    assert (camera['id'], camera['source'], camera['device']) == ('synth-640', 'profile', 'main-1x')
    ext = profile['extensions']['cfcal.profile']
    assert ext['fingerprint']['width'] == 640 and ext['lensId'] == 'main-1x' and ext['calibratedBy'] == 'board'
    assert main(['intrinsics', 'save', str(out / 'board.json'), '--name', 'synth-640']) == 2  # exists: --force

    assert main(['intrinsics', 'list', '--local']) == 0
    assert 'synth-640: 640 × 480 px' in capsys.readouterr().out

    # The board photos themselves (synthetic, no EXIF): the size matches, so it applies.
    assert main(['intrinsics', 'apply', 'synth-640', str(out / 'board.json'), '-o', str(out / 'applied.json')]) == 0
    applied = read_session(out / 'applied.json')
    assert [c['id'] for c in applied['cameras']] == ['synth-640'] and applied['cameras'][0]['source'] == 'profile'
    assert applied['extensions']['cfcal.intrinsics']['apply']['replaced'] == ['board-640x480']
    assert applied['provenance'][-1]['step'] == 'intrinsics-apply'


def test_an_estimate_is_never_saved_as_a_profile(store, tmp_path):
    session = _photo_session(tmp_path, [('a.png', (320, 240), _exif())])
    assert main(['intrinsics', 'save', str(session), '--name', 'nope', '--camera-id', 'guess']) == 2
    assert not store.exists() or not list(store.iterdir())


def _exif(focal=6.9, focal35=26, orientation=1, make='Synthetic', model='Phone 1', zoom=None, plane=None):
    ifd0 = {exif.MAKE: make, exif.MODEL: model, exif.ORIENTATION: orientation}
    sub = {exif.FOCAL_LENGTH: float(focal)}
    if focal35 is not None:
        sub[exif.FOCAL_LENGTH_35MM] = focal35
    if zoom is not None:
        sub[exif.DIGITAL_ZOOM_RATIO] = float(zoom)
    if plane is not None:  # (PixelXDimension, FocalPlaneXResolution per cm)
        sub[exif.PIXEL_X_DIMENSION], sub[exif.FOCAL_PLANE_X_RESOLUTION], sub[exif.FOCAL_PLANE_RESOLUTION_UNIT] = plane[0], float(plane[1]), 3
    return exif.build_tiff(ifd0, sub)


def _photo_session(folder: Path, photos, camera_source='exif-estimate') -> Path:
    """A minimal session over PNG photos written into `folder`: [(name, (w, h) upright, EXIF block or None)]."""
    images = []
    for name, (w, h), tiff in photos:
        pixels = np.full((h, w), 200, np.uint8)
        ok, png = cv2.imencode('.png', pixels)
        data = png.tobytes()
        if tiff is not None:
            data = exif.with_png_exif(data, tiff)
        (folder / name).write_bytes(data)
        images.append({'id': Path(name).stem, 'file': name, 'cameraId': 'guess', 'width': w, 'height': h})
    w, h = photos[0][1]
    doc = {'schemaVersion': 1, 'kind': 'canfactory.calibration-session', 'conventions': 'canfactory-calibration-v1',
           'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}, 'markers': [],
           'cameras': [{'id': 'guess', 'model': 'opencv', 'width': w, 'height': h, 'fx': 300, 'fy': 300, 'cx': (w - 1) / 2,
                        'cy': (h - 1) / 2, 'distortion': [0, 0, 0, 0, 0], 'source': camera_source}],
           'images': images}
    if len({size for _, size, _ in photos}) > 1:  # a camera per size, as detect writes them
        doc['cameras'] = [{**doc['cameras'][0], 'id': f'guess-{i}', 'width': sw, 'height': sh}
                          for i, (sw, sh) in enumerate(sorted({size for _, size, _ in photos}))]
        index = {size: f'guess-{i}' for i, size in enumerate(sorted({size for _, size, _ in photos}))}
        for image, (_, size, _) in zip(images, photos):
            image['cameraId'] = index[size]
    path = folder / 'session.json'
    write_session(path, doc)
    return path


def test_the_synthetic_test_profile_is_valid():
    profile = profiles.load(TEST_PROFILE)
    assert profile['cameras'][0]['source'] == 'profile'
    assert set(profile['extensions']['cfcal.profile']['fingerprint']) == set(profiles.FINGERPRINT_KEYS)


def test_a_matching_profile_applies(tmp_path):
    session = _photo_session(tmp_path, [('a.png', (320, 240), _exif()), ('b.png', (320, 240), _exif())])
    assert main(['intrinsics', 'apply', str(TEST_PROFILE), str(session), '-o', str(tmp_path / 'out.json')]) == 0
    assert read_session(tmp_path / 'out.json')['cameras'][0]['id'] == 'synthetic-phone-main'


@pytest.mark.parametrize('photo, message', [
    (((320, 200), _exif()), 'resolution'),
    (((240, 320), _exif()), 'orientation: the photo is portrait'),
    (((320, 240), _exif(orientation=3)), 'orientation: the photo\'s EXIF orientation is 3'),
    (((320, 240), _exif(focal=4.2, focal35=16)), 'focal length'),
    (((320, 240), _exif(zoom=2.0)), 'zoom'),
    (((320, 240), _exif(model='Phone 2')), 'device'),
    (((320, 240), None), 'cannot be checked'),
])
def test_a_profile_mismatch_is_refused(tmp_path, capsys, photo, message):
    size, tiff = photo
    session = _photo_session(tmp_path, [('ok.png', (320, 240), _exif()), ('bad.png', size, tiff)])
    assert main(['intrinsics', 'apply', str(TEST_PROFILE), str(session), '-o', str(tmp_path / 'out.json')]) == 2
    err = capsys.readouterr().err
    assert 'refused' in err and 'ok:' not in err
    assert any(line.strip().startswith('bad: ') and message in line for line in err.splitlines()), err
    assert not (tmp_path / 'out.json').exists()


def test_missing_exif_can_be_allowed_but_not_another_size(tmp_path):
    session = _photo_session(tmp_path, [('a.png', (320, 240), None)])
    assert main(['intrinsics', 'apply', str(TEST_PROFILE), str(session), '-o', str(tmp_path / 'out.json'), '--allow-missing-exif']) == 0
    session = _photo_session(tmp_path, [('a.png', (640, 480), None)])
    assert main(['intrinsics', 'apply', str(TEST_PROFILE), str(session), '-o', str(tmp_path / 'out2.json'), '--allow-missing-exif']) == 2


def test_detect_checks_a_profile_given_as_camera(tmp_path, capsys):
    session = _photo_session(tmp_path, [('a.png', (320, 240), _exif(focal=4.2, focal35=16))])
    inventory = tmp_path / 'inventory.json'
    write_session(inventory, {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
                              'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}, 'markers': [{'family': 'tag36h11', 'id': 0, 'sizeMm': 36}]})
    assert session.exists()
    args = ['detect', str(tmp_path / 'a.png'), '--inventory', str(inventory), '-o', str(tmp_path / 'd.json'), '--camera', str(TEST_PROFILE)]
    assert main(args) == 2
    assert 'does not hold for this photo' in capsys.readouterr().err


def test_profile_names_and_stores(tmp_path, store, monkeypatch):
    with pytest.raises(profiles.ProfileError, match='A profile name'):
        profiles.profile_doc('../evil', {'model': 'opencv', 'source': 'board'}, {}, None, None, {}, [])
    with pytest.raises(profiles.ProfileError, match='No profile named'):
        profiles.resolve('missing')
    monkeypatch.delenv('CFCAL_PROFILE_DIR')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    assert profiles.local_dir() == tmp_path / 'xdg' / 'canfactory' / 'calibration' / 'profiles'
    assert profiles.SHARED_DIR == ROOT / 'profiles'
    # The shared store holds no real profile: only its README (#188: profiles are local unless the owner shares them).
    assert not list(profiles.SHARED_DIR.glob('*.json'))


# --- the EXIF fallback -------------------------------------------------------------------------------------------------


def test_exif_reads_the_sensor_width_and_zoom():
    info = exif.parse_tiff(_exif(zoom=0.0, plane=(4000, 6250.0)))
    assert info.sensor_width_mm == pytest.approx(6.4) and info.digital_zoom == 1.0
    assert exif.parse_tiff(_exif(plane=(4000, 10.0))).sensor_width_mm is None  # 4 m wide: not believed
    assert exif.parse_tiff(_exif(zoom=2.5)).digital_zoom == 2.5


def test_the_estimate_prefers_focal_length_and_sensor_width():
    info = exif.parse_tiff(_exif(focal=6.9, plane=(4000, 6250.0)))
    camera, how = estimate_camera(4000, 3000, info, 'e')
    assert camera['fx'] == pytest.approx(6.9 / 6.4 * 4000, abs=1e-3) and how['focalFrom'] == 'exif-focal-length-and-sensor-width'
    assert (camera['cx'], camera['cy'], camera['distortion'], camera['source']) == (1999.5, 1499.5, [0.0] * 5, 'exif-estimate')
    assert how['confidence'] == 'low' and 'stddev' not in camera and 'rmsPx' not in camera
    # Portrait (orientation 6): the sensor's width runs along the upright image's height.
    info6 = exif.parse_tiff(_exif(focal=6.9, orientation=6, plane=(4000, 6250.0)))
    assert estimate_camera(3000, 4000, info6, 'e')[0]['fx'] == pytest.approx(6.9 / 6.4 * 4000, abs=1e-3)
    # A given sensor width wins; without one, the 35 mm equivalent; without that, 26 mm.
    assert estimate_camera(4000, 3000, info, 'e', sensor_width_mm=8.0)[1]['sensorWidthFrom'] == 'given'
    camera, how = estimate_camera(4000, 3000, exif.parse_tiff(_exif(focal35=24)), 'e')
    assert how['focalFrom'] == 'exif-35mm-equivalent' and camera['fx'] == pytest.approx(24 / exif.FULL_FRAME_DIAGONAL_MM * 5000, abs=1e-3)
    assert estimate_camera(4000, 3000, exif.Exif(), 'e')[1]['focalFrom'] == 'default-26mm-equivalent'


def test_estimate_command(tmp_path, capsys):
    session = _photo_session(tmp_path, [('a.png', (320, 240), _exif(plane=(320, 500.0))), ('b.png', (240, 320), None)])
    assert main(['intrinsics', 'estimate', str(session), '-o', str(tmp_path / 'e.json')]) == 0
    doc = read_session(tmp_path / 'e.json')
    assert {c['source'] for c in doc['cameras']} == {'exif-estimate'} and len(doc['cameras']) == 2
    ext = doc['extensions']['cfcal.intrinsics']['estimate']
    assert ext['confidence'] == 'low' and 'not a calibration' in ext['note']
    assert {c['focalFrom'] for c in ext['cameras']} == {'exif-focal-length-and-sensor-width', 'default-26mm-equivalent'}
    assert 'not a calibration' in capsys.readouterr().out
    # A calibrated camera is not replaced by a guess unless asked.
    calibrated = tmp_path / 'cal'
    calibrated.mkdir()
    session = _photo_session(calibrated, [('a.png', (320, 240), None)], camera_source='board')
    assert main(['intrinsics', 'estimate', str(session), '-o', str(calibrated / 'e.json')]) == 2
    assert main(['intrinsics', 'estimate', str(session), '-o', str(calibrated / 'e.json'), '--replace-calibrated']) == 0


def test_photos_at_different_focal_lengths_get_their_own_estimates(tmp_path):
    """A zoom lens on one body: EXIF has FocalLength and the focal plane resolution but no 35 mm equivalent (as Canon DSLRs
    write it). Each focal length is its own camera, in `detect` and in `estimate` alike (review of #203)."""
    photos = [('wide.png', (320, 240), _exif(focal=18, focal35=None, plane=(320, 500.0))),
              ('tele.png', (320, 240), _exif(focal=55, focal35=None, plane=(320, 500.0))),
              ('wide2.png', (320, 240), _exif(focal=18, focal35=None, plane=(320, 500.0)))]
    session = _photo_session(tmp_path, photos)
    expected = {'wide': 18 / 6.4 * 320, 'tele': 55 / 6.4 * 320, 'wide2': 18 / 6.4 * 320}  # 320 px / 500 px per cm = 6.4 mm

    def check(doc):
        cameras = {c['id']: c for c in doc['cameras']}
        assert len(cameras) == 2
        for image in doc['images']:
            assert cameras[image['cameraId']]['fx'] == pytest.approx(expected[image['id']], abs=1e-3)

    assert main(['intrinsics', 'estimate', str(session), '-o', str(tmp_path / 'e.json')]) == 0
    check(read_session(tmp_path / 'e.json'))
    inventory = tmp_path / 'inventory.json'
    write_session(inventory, {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
                              'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}, 'markers': [{'family': 'tag36h11', 'id': 0, 'sizeMm': 36}]})
    assert main(['detect', *(str(tmp_path / name) for name, _, _ in photos), '--inventory', str(inventory), '-o', str(tmp_path / 'd.json')]) == 0
    check(read_session(tmp_path / 'd.json'))


def test_board_photos_without_a_zoom_tag_and_with_zoom_1_are_one_camera(board_run, tmp_path):
    """No DigitalZoomRatio, 0 ("not used") and 1 all mean no digital zoom: not a mix (review of #203). A real 2× is."""
    out, _ = board_run
    images = sorted((out / 'images').glob('*.png'))[:6]

    def shoot(folder: Path, zooms) -> list[str]:
        folder.mkdir()
        for p, zoom in zip(images, zooms):
            (folder / p.name).write_bytes(exif.with_png_exif(p.read_bytes(), _exif(zoom=zoom)))
        return [str(folder / p.name) for p in images]

    same = shoot(tmp_path / 'same', [None, 0.0, 1.0, None, None, 1.0])
    assert main(['intrinsics', 'board', *same, '--layout', str(LAYOUT), '-o', str(tmp_path / 'same' / 's.json')]) == 0
    fp = read_session(tmp_path / 'same' / 's.json')['extensions']['cfcal.intrinsics']['board']['fingerprint']
    assert fp['digitalZoomRatio'] == 1.0 and fp['focalLengthMm'] == 6.9
    mixed = shoot(tmp_path / 'mixed', [None, 2.0, None, None, None, None])
    assert main(['intrinsics', 'board', *mixed, '--layout', str(LAYOUT), '-o', str(tmp_path / 'mixed' / 's.json')]) == 2
