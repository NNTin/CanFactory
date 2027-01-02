"""#230: one command from a photo folder to a model. Synthetic only (CI), without the engines.

- mixed sizes: harmonised when they are one frame scaled (the EXIF kept, the originals untouched), refused otherwise, and the
  opt-out;
- `--camera auto`, each branch: a saved profile that holds, a board calibration of --board-photos, the EXIF estimate (this
  one also in test_run.py's end-to-end cases, which run with no camera or size flag);
- each step's start, end and seconds in run.json;
- `cfcal preview`: crops only, never a full frame;
- `cfcal report` on a PASS and on a FAIL session, and --compare.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
from pathlib import Path

import cv2
import numpy as np
import pytest

from cfcal import exif, harmonise, preview
from cfcal.cli import main
from cfcal.images import load_gray
from cfcal.intrinsics import profiles
from cfcal.session import read_session, write_session
from test_run import Scene, stand_in_dense
from test_validate import needs_gate

LAYOUT = Path(__file__).resolve().parent / 'data' / 'board' / 'a4-36mm-layout.json'


@pytest.fixture(autouse=True)
def profile_store(tmp_path, monkeypatch) -> Path:
    """An empty local profile store for each test, whatever the machine's own holds."""
    store = tmp_path / 'profiles'
    monkeypatch.setenv('CFCAL_PROFILE_DIR', str(store))
    return store


@pytest.fixture(scope='module')
def scene(tmp_path_factory) -> Scene:
    return Scene(tmp_path_factory.mktemp('auto'), 'varied-viewpoints')


def _run(scene: Scene, photos: Path, work: Path, *extra: str) -> int:
    return main(['run', str(photos), '--inventory', str(scene.inventory), '-o', str(work), '--anchor', str(scene.anchor),
                 '--ground-anchor', '--holdout', '2', *extra])


def _copy(scene: Scene, to: Path) -> Path:
    shutil.copytree(scene.photos, to)
    return to


def _log(work: Path) -> dict:
    return json.loads((work / 'run.json').read_text())


# --- mixed sizes ------------------------------------------------------------------------------------------------------


def test_one_frame_at_two_scales_is_harmonised_keeping_exif_and_the_originals(tmp_path):
    """A JPEG stored landscape with EXIF orientation 6 (so portrait upright) at 2.5 × the size of the others: downscaled by the
    exact factor to lossless PNG, the stored orientation and the EXIF block kept, the original untouched."""
    rng = np.random.default_rng(1)
    small = (rng.random((160, 120)) * 255).astype(np.uint8)  # upright 120 × 160
    tiff = exif.build_tiff({exif.ORIENTATION: 1, exif.MAKE: 'Acme', exif.MODEL: 'P1'}, {exif.FOCAL_LENGTH: 4.2,
                                                                                       exif.FOCAL_LENGTH_35MM: 26})
    tiff6 = exif.build_tiff({exif.ORIENTATION: 6, exif.MAKE: 'Acme', exif.MODEL: 'P1'}, {exif.FOCAL_LENGTH: 4.2,
                                                                                        exif.FOCAL_LENGTH_35MM: 26})
    photos = tmp_path / 'photos'
    photos.mkdir()
    for k in range(3):
        (photos / f'a{k}.png').write_bytes(exif.with_png_exif(cv2.imencode('.png', small)[1].tobytes(), tiff))
    big_upright = cv2.resize(small, (300, 400), interpolation=cv2.INTER_CUBIC)
    stored = np.rot90(big_upright, 1)  # orientation 6 shows it turned 90° clockwise: store it turned back
    (photos / 'hd.jpg').write_bytes(exif.with_jpeg_exif(cv2.imencode('.jpg', np.ascontiguousarray(stored))[1].tobytes(), tiff6))
    before = hashlib.sha256((photos / 'hd.jpg').read_bytes()).hexdigest()

    out = tmp_path / 'harmonised'
    record = harmonise.write(sorted(photos.iterdir()), out)
    assert record['harmonised'] and record['targetSize'] == [120, 160]
    [resaved] = record['resaved']
    assert resaved['file'] == 'hd.jpg' and resaved['as'] == 'hd.png' and resaved['factor'] == 0.4 and resaved['exifCopied']
    assert hashlib.sha256((photos / 'hd.jpg').read_bytes()).hexdigest() == before  # the original untouched
    assert sorted(p.name for p in out.iterdir()) == ['a0.png', 'a1.png', 'a2.png', 'hd.png']
    assert all((out / f'a{k}.png').is_symlink() for k in range(3))
    copy = load_gray(out / 'hd.png')
    assert copy.gray.shape == (160, 120) and copy.stored_size == (160, 120)  # stored landscape, upright portrait
    info = exif.read(out / 'hd.png')
    assert (info.orientation, info.make, info.focal_mm, info.focal_35mm) == (6, 'Acme', 4.2, 26.0)
    # The same camera as the photos that were that size: detect's camera key reads the same.
    from cfcal.intrinsics.estimate import camera_key
    keys = {camera_key(*load_gray(p).gray.shape[::-1], exif.read(p)) for p in out.iterdir()}
    assert len(keys) == 1
    # What the copy shows is the original, area-averaged (up to JPEG noise).
    expected = cv2.resize(big_upright, (120, 160), interpolation=cv2.INTER_AREA).astype(float)
    assert np.abs(copy.gray.astype(float) - expected).mean() < 4


@pytest.mark.parametrize('case', ['aspect', 'orientation', 'lens'])
def test_sizes_that_are_not_one_frame_scaled_are_refused(tmp_path, case):
    photos = tmp_path / 'photos'
    photos.mkdir()
    base = np.full((160, 120), 128, np.uint8)
    for k in range(3):
        cv2.imwrite(str(photos / f'a{k}.png'), base)
    if case == 'aspect':
        cv2.imwrite(str(photos / 'b.png'), np.full((300, 240), 128, np.uint8))  # a crop: 4:5, not 3:4
        message = 'not the same aspect ratio'
    elif case == 'orientation':
        cv2.imwrite(str(photos / 'b.png'), np.full((240, 320), 128, np.uint8))  # landscape
        message = 'landscape and portrait photos are mixed'
    else:
        png = cv2.imencode('.png', np.full((320, 240), 128, np.uint8))[1].tobytes()
        (photos / 'b.png').write_bytes(exif.with_png_exif(png, exif.build_tiff({exif.ORIENTATION: 1}, {exif.FOCAL_LENGTH: 6.9})))
        (photos / 'a0.png').write_bytes(exif.with_png_exif(cv2.imencode('.png', base)[1].tobytes(),
                                                           exif.build_tiff({exif.ORIENTATION: 1}, {exif.FOCAL_LENGTH: 4.2})))
        message = 'focalLengthMm'
    with pytest.raises(harmonise.HarmoniseError) as error:
        harmonise.plan(sorted(photos.iterdir()))
    assert message in str(error.value) and 'Mixed resolutions' in str(error.value)


def test_run_refuses_mixed_aspect_ratios_before_detect_and_the_opt_out_goes_on(scene, tmp_path, capsys):
    photos = _copy(scene, tmp_path / 'photos')
    first = sorted(photos.iterdir())[0]
    pixels = cv2.imread(str(first), cv2.IMREAD_UNCHANGED)
    cv2.imwrite(str(first), pixels[:320])  # 480 × 320: a crop, not the frame scaled
    work = tmp_path / 'work'
    assert _run(scene, photos, work, '--until', 'detect') == 4
    err = capsys.readouterr().err
    assert 'STOPPED at detect: Mixed image sizes' in err and 'Mixed resolutions' in err and '--no-harmonise' in err
    assert not (work / 'detect.json').exists() and not (work / 'harmonised').exists()
    # --no-harmonise: detect makes one camera per size, as before #230.
    assert _run(scene, photos, work, '--until', 'detect', '--no-harmonise') == 0
    assert len(read_session(work / 'detect.json')['cameras']) == 2
    assert [s['step'] for s in _log(work)['steps']] == ['detect']


# --- the camera -------------------------------------------------------------------------------------------------------


def _save_profile(store: Path, name: str, camera: dict) -> Path:
    doc = profiles.profile_doc(name, {**camera, 'source': 'board'}, {'width': camera['width'], 'height': camera['height']},
                               None, None, {'rmsPx': 0.05, 'views': 16}, [])
    store.mkdir(parents=True, exist_ok=True)
    write_session(store / f'{name}.json', doc)
    return store / f'{name}.json'


def test_auto_uses_a_saved_profile_that_holds(scene, tmp_path, profile_store, capsys):
    camera = json.loads(scene.camera.read_text())
    path = _save_profile(profile_store, 'synthetic-480x360', camera)
    _save_profile(profile_store, 'other-640x480', {**camera, 'width': 640, 'height': 480})  # does not hold: refused
    work = tmp_path / 'work'
    assert _run(scene, scene.photos, work, '--until', 'solve') == 0, capsys.readouterr().err
    log = _log(work)
    assert log['camera']['mode'] == 'profile' and log['camera']['how'] == 'auto'
    assert 'the saved profile synthetic-480x360 holds for all 10 photos' in log['camera']['reason']
    assert [s['step'] for s in log['steps']] == ['detect', 'intrinsics', 'solve']
    assert log['steps'][1]['argv'][:3] == ['intrinsics', 'apply', str(path)]
    solve = log['steps'][2]['argv']
    assert solve[1] == str((work / 'intrinsics.json').resolve()) and '--refine-intrinsics' not in solve
    assert [c['source'] for c in read_session(work / 'solve.json')['cameras']] == ['profile']
    # Refined in the solve, the profile's camera becomes source `self`; the report must still call it calibrated (PR #237).
    assert _run(scene, scene.photos, work, '--from', 'solve', '--until', 'solve', '--refine-intrinsics') == 0
    assert [c['source'] for c in read_session(work / 'solve.json')['cameras']] == ['self']
    assert main(['report', str(work)]) == 0
    text = (work / 'report.md').read_text()
    assert '**calibrated (profile synthetic-480x360), refined in the solve**' in text and 'not calibrated' not in text
    # An explicit flag still wins.
    assert _run(scene, scene.photos, work, '--until', 'detect', '--exif-estimate', '--force') == 0
    assert _log(work)['camera'] == {'mode': 'exif-estimate', 'how': 'explicit', 'calibrated': False,
                                    'refineIntrinsics': False, 'reason': '--exif-estimate was given: not calibrated'}
    # Two profiles that both hold: auto does not guess.
    _save_profile(profile_store, 'synthetic-copy', camera)
    capsys.readouterr()
    assert _run(scene, scene.photos, work, '--until', 'detect', '--force') == 4
    assert '2 saved profiles hold for these photos' in capsys.readouterr().err


def test_auto_without_a_profile_calibrates_the_board_photos(scene, tmp_path, capsys):
    board = tmp_path / 'board'
    assert main(['synth-board', '--layout', str(LAYOUT), '--seed', '7', '--out', str(board), '--width', '480', '--height', '360',
                 '--focal', '420', '--supersample', '2']) == 0
    work = tmp_path / 'work'
    code = _run(scene, scene.photos, work, '--until', 'detect', '--board-photos', str(board / 'images'), '--board-layout',
                str(board / 'layout.json'))
    assert code == 0, capsys.readouterr().err
    log = _log(work)
    assert log['camera']['mode'] == 'board' and 'calibrated from the board photos: no saved profile' in log['camera']['reason']
    assert [s['step'] for s in log['steps']] == ['intrinsics', 'detect']
    assert log['steps'][0]['argv'][:2] == ['intrinsics', 'board']
    detect = log['steps'][1]['argv']
    assert detect[detect.index('--camera') + 1] == str(work.resolve() / 'board' / 'board.json')
    detected = read_session(work / 'detect.json')
    assert [c['source'] for c in detected['cameras']] == ['board']
    assert detected['extensions']['cfcal.run']['camera']['mode'] == 'board'


# --- durations --------------------------------------------------------------------------------------------------------


def test_run_json_records_each_steps_start_end_and_seconds(scene, tmp_path):
    work = tmp_path / 'work'
    assert _run(scene, scene.photos, work, '--until', 'solve') == 0
    log = _log(work)
    parse = lambda t: dt.datetime.fromisoformat(t.replace('Z', '+00:00'))  # noqa: E731
    previous = parse(log['startedAt'])
    for step in log['steps']:
        start, end = parse(step['startedAt']), parse(step['endedAt'])
        assert previous <= start <= end and step['seconds'] >= 0
        assert abs((end - start).total_seconds() - step['seconds']) < 0.05
        previous = end
    assert log['seconds'] >= sum(s['seconds'] for s in log['steps'])
    assert parse(log['endedAt']) >= previous


# --- previews ---------------------------------------------------------------------------------------------------------


def test_previews_hold_crops_only_never_a_full_frame(scene, tmp_path):
    work = tmp_path / 'work'
    assert _run(scene, scene.photos, work, '--until', 'solve') == 0
    # One observation blown up to fill most of its photo: its crop would be a frame, so it must be left out.
    doc = read_session(work / 'solve.json')
    big = doc['observations'][0]
    big['corners'] = [[20.0, 20.0], [460.0, 20.0], [460.0, 340.0], [20.0, 340.0]]
    big['edgePx'] = 99999.0  # the largest first: it is always chosen
    write_session(work / 'solve.json', doc)
    assert main(['preview', str(work), '-o', str(work / 'preview')]) == 0
    manifest = json.loads((work / 'preview' / 'preview.json').read_text())
    assert sorted(p.name for p in (work / 'preview').iterdir()) == ['detections.png', 'preview.json']
    assert manifest['files'] == ['detections.png'] and manifest['cropsLeftOut'] >= 1
    assert 0 < len(manifest['crops']) <= 24
    assert {c['status'] for c in manifest['crops']} >= {'inlier'}
    edges = {(o['imageId'], o['markerId']): o for o in doc['observations']}
    for crop in manifest['crops']:
        x0, y0, x1, y1 = crop['box']
        width, height = crop['frame']
        assert (x1 - x0) <= preview.MAX_CROP_FRACTION * width and (y1 - y0) <= preview.MAX_CROP_FRACTION * height
        corners = np.asarray(edges[(crop['imageId'], crop['markerId'])]['corners'])
        span = corners.max(axis=0) - corners.min(axis=0)
        edge = np.mean(np.linalg.norm(corners - np.roll(corners, 1, axis=0), axis=1))
        assert (x1 - x0) <= span[0] + 2 * preview.MARGIN * edge + 3 and (y1 - y0) <= span[1] + 2 * preview.MARGIN * edge + 3
    # The sheet is made of tiles, one per crop, and no larger: nothing else of a photo is in it.
    sheet = cv2.imread(str(work / 'preview' / 'detections.png'))
    rows = -(-len(manifest['crops']) // 6)
    assert sheet.shape[0] == rows * (preview.TILE + 30 + 4)
    assert preview.crop_box(np.array([[0, 0], [400, 0], [400, 300], [0, 300]]), 480, 360) is None


def test_mesh_previews_from_four_sides(tmp_path):
    import trimesh
    box = trimesh.creation.box((60, 45, 50))
    image = preview.four_sides(box.vertices, box.faces, (0, 0, 1), 'box')
    assert image.shape == (28 + preview.VIEW_PX, 4 * preview.VIEW_PX, 3)
    views = [image[28:, k * preview.VIEW_PX:(k + 1) * preview.VIEW_PX] for k in range(4)]
    covered = [np.mean(np.any(v < 250, axis=2)) for v in views]
    assert all(0.1 < c < 0.9 for c in covered)  # the box is there, and not the whole view
    # A closed box shows no back face from outside (back faces are tinted red: red above green and blue).
    red = [np.mean((v[..., 2].astype(int) - v[..., 1] > 40)) for v in views]
    assert max(red) < 0.01


# --- the report -------------------------------------------------------------------------------------------------------


@pytest.fixture(scope='module')
def solved(scene, tmp_path_factory) -> Path:
    work = tmp_path_factory.mktemp('solved') / 'work'
    assert _run(scene, scene.photos, work, '--until', 'solve') == 0
    return work


def _validated(scene: Scene, solved: Path, work: Path, scale_error: float) -> int:
    shutil.copytree(solved, work, symlinks=True)
    stand_in_dense(scene, work, scale_error=scale_error)
    return _run(scene, scene.photos, work, '--from', 'mesh-clean', *scene.expect(), '--no-preview')


@needs_gate
def test_report_on_a_pass_and_on_a_fail_and_compared(scene, solved, tmp_path):
    passed, failed = tmp_path / 'pass', tmp_path / 'fail'
    assert _validated(scene, solved, passed, 0.0) == 0
    assert _validated(scene, solved, failed, 0.01) == 1
    good = (passed / 'report.md').read_text()
    assert '**Verdict: PASS**' in good and '**not calibrated: EXIF estimate, self-calibrated in the solve**' in good
    assert '| `marker-edge-length` | pass |' in good and 'verified**: `bbox` passed' in good
    assert '[validated.validation.md](dense/validated.validation.md)' in good and '## Steps' in good
    bad = (failed / 'report.md').read_text()
    assert '**Verdict: FAIL**' in bad and '> Stopped at **validate** (exit 1)' in bad
    assert '| `marker-edge-length` | fail |' in bad and 'Failed:' in bad and 'Do not use the mesh as measured' in bad
    assert '**UNVERIFIED** (`bbox` fail)' in bad
    # --compare: the other run's status and value beside each check.
    assert main(['report', str(failed), '-o', str(tmp_path / 'compared.md'), '--compare', str(passed)]) == 0
    compared = (tmp_path / 'compared.md').read_text()
    assert '| Before: status | Before: value | Change |' in compared
    row = next(line for line in compared.splitlines() if line.startswith('| `marker-edge-length` |'))
    assert '| fail |' in row and '| pass |' in row
    # A stop before validate: a validated.json left by an earlier invocation is not reported.
    # A later invocation that stopped at mesh-clean (an empty crop, say) before writing its outputs again: the earlier
    # cleaned mesh, validation and their previews are not this run's and are not reported (PR #237 review).
    log = _log(failed)
    log['startedAt'] = dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00', 'Z')
    log['stopped'] = {'step': 'mesh-clean', 'exit': 2, 'reason': 'test', 'next': ''}
    (failed / 'run.json').write_text(json.dumps(log))
    assert main(['report', str(failed)]) == 0
    text = (failed / 'report.md').read_text()
    assert '**Verdict: STOPPED at mesh-clean**' in text and '## Checks' not in text and '## Mesh-clean' not in text
    assert 'not reported: `dense/cleaned.json`, `dense/validated.json`' in text
    assert '## Solve' in text and '## Dense' in text  # the steps before the stop are kept: a resumed run reads them
    assert main(['preview', str(failed), '-o', str(failed / 'preview')]) == 0
    manifest = json.loads((failed / 'preview' / 'preview.json').read_text())
    assert 'mesh-cleaned.png' not in manifest['files'] and 'dense/object.stl' in manifest['skippedStale']
    assert 'detections.png' in manifest['files']  # solve.json is before the stop


def test_report_links_the_previews_relatively(solved, tmp_path):
    work = tmp_path / 'work'
    shutil.copytree(solved, work, symlinks=True)
    assert main(['preview', str(work), '-o', str(work / 'preview')]) == 0
    assert main(['report', str(work), '-o', str(work / 'out' / 'r.md')]) == 0
    text = (work / 'out' / 'r.md').read_text()
    assert '](../preview/detections.png)' in text and '**Verdict: NOT VALIDATED**' in text
    assert 'No size: the run did not reach validate. **UNVERIFIED.**' in text


def test_doctor_reports_without_installing(capsys):
    code = main(['doctor', '--no-engines'])
    out = capsys.readouterr().out
    assert 'python 3.12' in out and 'numpy' in out and 'engine colmap' in out
    assert code in (0, 1) and ('ready' in out) == (code == 0)


def test_report_points_to_manual_cleanup_when_the_support_is_kept_or_the_footprint_open(tmp_path):
    """A soft support (a carpet): mesh-clean keeps pile, the footprint stays open. The report says so and gives the manual
    path (a crop box, or a hand-edited mesh), which is validated as before: not a dead end (owner, #230)."""
    from cfcal.commands import report
    work = tmp_path / 'work'
    (work / 'dense').mkdir(parents=True)
    info = report.gather(work)
    info['cleaned'] = {
        'solution': {'issues': [{'code': 'support-not-planar', 'severity': 'warning', 'message': 'RMS 1.14 mm'},
                                {'code': 'crop-cuts-footprint', 'severity': 'warning', 'message': 'open at the crop walls'}]},
        'reconstruction': {'mesh': {'bboxMm': {'min': [100, -170, -30], 'max': [300, 40, 440]}}},
        'extensions': {'cfcal.mesh-clean': {'operations': [
            {'op': 'fill-holes', 'summary': '…', 'leftOpen': [122.0, 1051.0], 'strayBoundaryEdges': 9844}]}}}
    info['latest'] = info['cleaned']
    text = report.markdown(info, work / 'report.md')
    section = text[text.index('## Mesh cleanup'):text.index('## Warnings')]
    assert '`crop-cuts-footprint`' in section  # #231's warning (PR #236)
    assert '`support-not-planar`' in section and 'fill-holes left 2 hole(s) open (largest 1051 mm' in section
    assert 'manual cleanup is an accepted path' in section and '--from mesh-clean --force --crop=' in section
    assert '--mesh EDITED.stl' in section and '--from validate' in section and '100, -170, -30 … 300, 40, 440' in section
    # A clean result has no such section.
    info['cleaned'] = {'solution': {'issues': []}, 'extensions': {}}
    assert '## Mesh cleanup' not in report.markdown(info, work / 'report.md')


def test_report_sections_take_a_later_section_in_place(tmp_path, monkeypatch):
    """#235 adds "Markers to reprint" as a section: the report is an ordered list of sections with a hook to insert one."""
    from cfcal.commands import report
    monkeypatch.setattr(report, 'SECTIONS', list(report.SECTIONS))
    report.add_section('markers', lambda ctx: ['## Markers to reprint', '', '- none', ''], after='warnings')
    names = [n for n, _ in report.SECTIONS]
    assert names.index('markers') == names.index('warnings') + 1
    (tmp_path / 'w').mkdir()
    text = report.markdown(report.gather(tmp_path / 'w'), tmp_path / 'w' / 'report.md')
    assert text.index('## Warnings') < text.index('## Markers to reprint') < text.index('## Size')


def test_report_camera_headline_comes_from_the_cameras_before_the_solve(tmp_path):
    """The solve marks every refined camera `self`: board and EXIF origins are told apart by the cameras it started from."""
    from cfcal.commands import report
    (tmp_path / 'w').mkdir()
    info = report.gather(tmp_path / 'w')
    refined = {'cameras': [{'id': 'c', 'source': 'self', 'width': 4, 'height': 3, 'fx': 1.0, 'fy': 1.0, 'cx': 1.0, 'cy': 1.0}]}
    for source, choice, head in (('board', {'mode': 'board'}, 'calibrated (board), refined in the solve'),
                                 ('exif-estimate', {'mode': 'exif-estimate'}, 'not calibrated: EXIF estimate, self-calibrated in the solve'),
                                 ('board', None, 'calibrated (board), refined in the solve')):
        info.update(detect={'cameras': [{'id': 'c', 'source': source}]}, intrinsics=None, solve=refined,
                    run={'camera': choice} if choice else {})
        assert report.camera(info)[0] == head
