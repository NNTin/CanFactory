"""cfcal detect (#187): corner order, accuracy and detection rate on the #186 fixtures, flags, false ids, duplicates, the
ArUco cross-check, the detector's isolation, EXIF and the session it writes."""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from cfcal import exif
from cfcal.cli import main
from cfcal.detect import Options, detect_session, estimate_camera
from cfcal.detect.apriltag import PIXEL_OFFSET_PX, PUPIL_TO_CANONICAL, WORKER, AprilTagWorker, DetectorFailed, to_canonical
from cfcal.detect.quality import THRESHOLDS
from cfcal.images import apply_orientation, load_gray, stored_from_upright
from cfcal.session import read_session, validate
from cfcal.synth import resolve_spec
from cfcal.synth.scene import tag_bitmap
from helpers import decode, generated, ground_truth_corners

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / 'fixtures'
FIXTURE_NAMES = ('ring-seed-1', 'mixed-seed-3', 'degraded-seed-2')


def inventory(ids_sizes: dict[int, float]) -> dict:
    return {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
            'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'},
            'markers': [{'family': 'tag36h11', 'id': i, 'sizeMm': s} for i, s in ids_sizes.items()]}


def card(tag_id: int, cell: int) -> np.ndarray:
    """A printed tag: the black square of 8 cells and a 2-cell white margin, `cell` px a cell."""
    image = np.full((12 * cell, 12 * cell), 230, np.uint8)
    bits = np.kron(tag_bitmap(tag_id).astype(np.uint8), np.ones((cell, cell), np.uint8))
    image[2 * cell:10 * cell, 2 * cell:10 * cell] = np.where(bits > 0, 230, 25)
    return image


@pytest.fixture(scope='module')
def fixture_runs():
    """detect (with the cross-check) on each #186 fixture, against the fixture's own markers as the inventory."""
    runs = {}
    for name in FIXTURE_NAMES:
        root = FIXTURES / name
        truth = read_session(root / 'session.json')
        result = detect_session(sorted((root / 'images').glob('*.png')), truth, root / 'detected.json', Options(cross_check=True))
        runs[name] = (truth, result)
    return runs


def synth_extension(truth: dict):
    ext = truth['extensions']['cfcal.synth']
    return ({(o['imageId'], o['markerId']): o for o in ext['observations']},
            {i['imageId']: i for i in ext['images']})


def unoccluded_eligible(truth: dict):
    """The done-when's population: tags of 20 px or more that nothing hides (no occluder disc, no scene geometry), in images
    without motion blur. (In the 7 px motion-blurred images, tags of ~20–30 px are not decodable by AprilTag 3 or ArUco;
    those that are found carry `blurry`.)"""
    observations, images = synth_extension(truth)
    for o in truth['observations']:
        e = observations[(o['imageId'], o['markerId'])]
        if o['edgePx'] >= 20 and e['occludedFraction'] == 0 and e['visibleFraction'] == 1 and not images[o['imageId']]['blurLengthPx']:
            yield o


# --- the detector and its isolation -----------------------------------------------------------------------------------


def test_worker_restores_decode_sharpening_and_reads_the_struct_layout():
    with AprilTagWorker() as worker:
        settings = worker.info['settings']
    # pupil-apriltags writes int(0.25) = 0; the worker writes the double itself.
    assert settings['decodeSharpening'] == 0.25
    assert settings['quadDecimate'] == 1.0 and settings['refineEdges'] == 1
    # AprilTag 3.1's quad-threshold defaults, read through the extended struct: the layout is right.
    qtp = settings['qtp']
    assert (qtp['min_cluster_pixels'], qtp['max_nmaxima'], qtp['max_line_fit_mse'], qtp['min_white_black_diff'], qtp['deglitch']) == (5, 10, 10, 5, 0)
    assert qtp['cos_critical_rad'] == pytest.approx(np.cos(np.radians(10)), abs=1e-6)


TEARDOWN_SCRIPT = '''
import sys, numpy as np
sys.path.insert(0, sys.argv[2])
from apriltag_worker import SafeDetector
image = np.load(sys.argv[3])
for _ in range(10):
    detector = SafeDetector({})
    assert len(detector.detect(image)) == 1
    detector.close()
    del detector
print('ok')
'''


def _teardown(tmp_path, mode):
    np.save(tmp_path / 'tag.npy', card(5, 10))
    script = tmp_path / 'teardown.py'
    script.write_text(TEARDOWN_SCRIPT)
    env = {**os.environ, 'MALLOC_PERTURB_': '165', 'OMP_NUM_THREADS': '1'}
    return subprocess.run([sys.executable, '-I', str(script), mode, str(WORKER.parent), str(tmp_path / 'tag.npy')],
                          capture_output=True, text=True, env=env, timeout=300)


def test_the_worker_teardown_survives_a_poisoned_heap(tmp_path):
    """glibc's MALLOC_PERTURB_ fills freed memory, so a use-after-free reads garbage. The worker's teardown (detector, then
    family) survives ten detector lifetimes per process, every time."""
    for _ in range(3):
        safe = _teardown(tmp_path, 'safe')
        assert safe.returncode == 0 and safe.stdout.strip() == 'ok', safe.stderr


POISON_SCRIPT = '''
import ctypes, os, sys, numpy as np, pupil_apriltags
image = np.load(sys.argv[2])
d = pupil_apriltags.Detector(families='tag36h11', nthreads=1)
assert len(d.detect(image)) == 1
family = d.tag_families['tag36h11']
size = ctypes.sizeof(family.contents) + ctypes.sizeof(ctypes.c_void_p)  # the binding's struct omits AprilTag's trailing `impl`
d.libc.apriltag_detector_destroy.restype = None
if sys.argv[1] == 'family-first':  # Detector.__del__'s order; the memset is what free() with MALLOC_PERTURB_ leaves
    ctypes.memset(ctypes.addressof(family.contents), 0xA5, size)
    d.libc.apriltag_detector_destroy(d.tag_detector_ptr)
else:  # the worker's order
    d.libc.apriltag_detector_destroy(d.tag_detector_ptr)
    ctypes.memset(ctypes.addressof(family.contents), 0xA5, size)
d.tag_detector_ptr = None
print('ok', flush=True)
os._exit(0)  # the family is poisoned, not freed: leave it
'''


def test_apriltag_detector_destroy_reads_the_family(tmp_path):
    """Why pupil-apriltags corrupts the heap (#186): `Detector.__del__` frees the tag family, then calls
    `apriltag_detector_destroy`, which still reads it. Deterministically: overwrite the family as a poisoned free() would,
    and destroying the detector dies on a signal; in the worker's order (detector first) the family is never touched."""
    np.save(tmp_path / 'tag.npy', card(5, 10))
    script = tmp_path / 'poison.py'
    script.write_text(POISON_SCRIPT)

    def run(order):
        return subprocess.run([sys.executable, '-I', str(script), order, str(tmp_path / 'tag.npy')], capture_output=True, text=True,
                              timeout=120)

    stock = run('family-first')
    assert stock.returncode < 0 or stock.returncode > 128, (stock.returncode, stock.stderr)
    assert 'ok' not in stock.stdout
    safe = run('detector-first')
    assert safe.returncode == 0 and safe.stdout.strip() == 'ok', safe.stderr


def test_the_587_tag_sheet_runs_in_the_worker(monkeypatch):
    """The sheet that segfaulted on GitHub's runners in #186 (in a process whose teardown was the stock one), with
    MALLOC_PERTURB_ on: every id, once, with no correction, and a clean exit."""
    monkeypatch.setenv('MALLOC_PERTURB_', '165')
    cell, quiet = 8, 2
    side = (8 + 2 * quiet) * cell
    cols = 18
    rows = -(-587 // cols)
    sheet = np.full((rows * side, cols * side), 255, np.uint8)
    for tag_id in range(587):
        r, c = divmod(tag_id, cols)
        y, x = r * side + quiet * cell, c * side + quiet * cell
        sheet[y:y + 8 * cell, x:x + 8 * cell] = np.kron(tag_bitmap(tag_id).astype(np.uint8) * 255, np.ones((cell, cell), np.uint8))
    worker = AprilTagWorker()
    with worker:
        found = worker.detect(sheet)
        process = worker.process
    assert sorted((d['id'], d['hamming']) for d in found) == [(i, 0) for i in range(587)]
    assert process.returncode == 0 and worker.restarts == 0


def test_a_crashing_detector_fails_one_image_not_the_run(tmp_path):
    crash_value = 3  # the worker's test hook: die like a native crash on an image whose first pixel is this
    good = card(5, 10)
    bad = good.copy()
    bad[0, 0] = crash_value
    with AprilTagWorker({'testCrashOnPixel': crash_value}) as worker:
        assert [d['id'] for d in worker.detect(good)] == [5]
        with pytest.raises(DetectorFailed, match='signal'):
            worker.detect(bad)
        assert [d['id'] for d in worker.detect(good)] == [5]  # a fresh worker
        assert worker.restarts == 1

    cv2.imwrite(str(tmp_path / 'a.png'), good)
    cv2.imwrite(str(tmp_path / 'b.png'), bad)
    result = detect_session([tmp_path / 'a.png', tmp_path / 'b.png'], inventory({5: 40}), tmp_path / 's.json',
                            Options(detector={'testCrashOnPixel': crash_value}))
    assert validate(result.doc) == []
    images = {i['id']: i for i in result.doc['images']}
    assert images['b']['used'] is False and 'used' not in images['a']
    ext = {i['imageId']: i for i in result.doc['extensions']['cfcal.detect']['images']}
    assert 'signal' in ext['b']['error']
    assert [o['imageId'] for o in result.doc['observations']] == ['a']
    assert any('detector failed' in w for w in result.warnings)


def test_a_hanging_detector_times_out():
    worker = AprilTagWorker(timeout_s=0.5)  # per image; starting (and restarting) gets STARTUP_TIMEOUT_S
    worker.start()
    try:
        os.kill(worker.process.pid, 19)  # SIGSTOP: it neither answers nor exits
        with pytest.raises(DetectorFailed, match='did not answer'):
            worker.detect(card(5, 10))
        assert worker.restarts == 1  # restarted within the short per-image timeout
        worker.timeout_s = 60
        assert [d['id'] for d in worker.detect(card(5, 10))] == [5]
    finally:
        worker.close()


# --- the corner order -------------------------------------------------------------------------------------------------


@pytest.fixture(scope='module')
def rolled_scene():
    """An asymmetric scene whose tags are seen at in-plane rotations all round (camera roll up to 180°)."""
    spec = resolve_spec('ring', {'image': {'width': 320, 'height': 240}, 'camera': {'focalPx': 280},
                                 'cameras': {'count': 4, 'radiusMm': 330, 'heightMm': 330, 'rollDeg': 180},
                                 'object': {'sizeMm': [4, 4, 4]},
                                 'markers': [{'layout': 'plane', 'count': 5, 'sizesMm': [60], 'radiusMm': [60, 190]}]})
    return generated(spec, 4)


def test_corner_order_on_rotated_and_mirrored_views(rolled_scene, tmp_path):
    """Canonical corners equal the ground truth's c0..c3 for tags at every in-plane rotation, and for every EXIF orientation
    of the stored file, the mirrored ones (2, 4, 5, 7) included: the stored pixels are turned or mirrored, and the
    orientation the tool applies brings them back."""
    doc = rolled_scene.session
    paths, truth = [], {}
    for image in doc['images']:
        upright = decode(rolled_scene.images[image['file']])
        for orientation in range(1, 9):
            stored = np.ascontiguousarray(stored_from_upright(upright, orientation))
            ok, png = cv2.imencode('.png', stored)
            path = tmp_path / f"{image['id']}-o{orientation}.png"
            path.write_bytes(exif.with_png_exif(png.tobytes(), exif.build_tiff({exif.ORIENTATION: orientation})))
            paths.append(path)
            truth[path.stem] = image['id']
    result = detect_session(paths, doc, tmp_path / 'session.json')
    assert validate(result.doc) == []
    gt = {(o['imageId'], o['markerId']): np.array(o['corners']) for o in doc['observations']}
    rotations, checked = [], 0
    for o in result.doc['observations']:
        expected = gt.get((truth[o['imageId']], o['markerId']))
        if expected is None or o['edgePx'] < 20:
            continue
        corners = np.array(o['corners'])
        assert np.linalg.norm(corners - expected, axis=1).max() < 0.3, (o['imageId'], o['markerId'])
        rotations.append(np.degrees(np.arctan2(*(expected[1] - expected[0])[::-1])))
        checked += 1
    assert checked >= 8 * 6
    assert np.ptp(np.mod(rotations, 360)) > 270
    # Each orientation found as many tags as the upright file did.
    per_file = {}
    for o in result.doc['observations']:
        per_file[o['imageId']] = per_file.get(o['imageId'], 0) + 1
    for image in doc['images']:
        counts = {per_file.get(f"{image['id']}-o{k}", 0) for k in range(1, 9)}
        assert len(counts) == 1, (image['id'], counts)


def test_pupil_mapping_constants():
    """The two conversions, in one place: pupil's [c1, c0, c3, c2] and its pixel-corner origin."""
    assert PUPIL_TO_CANONICAL == (1, 0, 3, 2) and PIXEL_OFFSET_PX == -0.5
    raw = [[1.5, 0.5], [0.5, 0.5], [0.5, 1.5], [1.5, 1.5]]  # c1, c0, c3, c2 of the unit square at (0..1) + 0.5
    assert to_canonical(raw).tolist() == [[0, 0], [1, 0], [1, 1], [0, 1]]


# --- the #186 fixtures ------------------------------------------------------------------------------------------------


def test_fixture_detection_rate_and_corner_accuracy(fixture_runs):
    eligible = found = 0
    errors = []
    for name, (truth, result) in fixture_runs.items():
        detected = {(o['imageId'], o['markerId']): np.array(o['corners']) for o in result.doc['observations']}
        for o in unoccluded_eligible(truth):
            eligible += 1
            corners = detected.get((o['imageId'], o['markerId']))
            if corners is not None:
                found += 1
                errors += list(np.linalg.norm(corners - np.array(o['corners']), axis=1))
    assert eligible >= 70
    assert found / eligible >= 0.99, (found, eligible)
    assert np.median(errors) < 0.3
    assert np.median(errors) < 0.1 and max(errors) < 0.3  # what the refinement actually gives (README.md)


def test_fixtures_have_no_false_ids(fixture_runs):
    """Every detection is a marker of the scene, where the scene puts it: hidden-in-part tags the ground truth leaves out
    are checked against the projection of their pose."""
    for name, (truth, result) in fixture_runs.items():
        ids = {m['id'] for m in truth['markers']}
        component_of_image = {i: c['id'] for c in truth['solution']['components'] for i in c['imageIds']}
        component_of_marker = {m['markerId']: c['id'] for c in truth['solution']['components'] for m in c['markers']}
        detections = result.doc['observations'] + result.doc['extensions']['cfcal.detect']['rejected']
        assert detections
        for o in detections:
            assert o['markerId'] in ids, (name, o['imageId'], o['markerId'])
            assert component_of_image[o['imageId']] == component_of_marker[o['markerId']]
            expected = ground_truth_corners(truth, o['imageId'], o['markerId'])
            assert np.linalg.norm(np.array(o['corners']) - expected, axis=1).max() < 3, (name, o['imageId'], o['markerId'])
        assert not any(r['reason'] == 'unknown-id' for r in result.doc['extensions']['cfcal.detect']['rejected'])


def test_degraded_fixture_flags_blur_occlusion_and_truncation(fixture_runs):
    truth, result = fixture_runs['degraded-seed-2']
    _, images = synth_extension(truth)
    ext = {(o['imageId'], o['markerId']): o for o in result.doc['extensions']['cfcal.detect']['observations']}
    blurred = [o for o in result.doc['observations'] if images[o['imageId']]['blurLengthPx']]
    sharp = [o for o in result.doc['observations'] if not images[o['imageId']]['blurLengthPx']]
    assert len([o for o in blurred if 'blurry' in o.get('flags', [])]) >= len(blurred) // 2 >= 2
    assert not any('blurry' in o.get('flags', []) for o in sharp)
    # The occluder disc on tag 239 in IMG_0001 (15 % of it, ground truth), and nothing else.
    occluded = {k for k, e in ext.items() if 'occluded' in e['flags']}
    assert occluded == {('IMG_0001', 239)}
    tag = next(o for o in result.doc['observations'] if (o['imageId'], o['markerId']) == ('IMG_0001', 239))
    assert tag['used'] is False and 'occluded' in tag['flags']  # the reason is on the session's observation (#215)
    assert any('edge-of-image' in o.get('flags', []) for o in result.doc['observations'])


def test_flags_match_the_ground_truths_where_both_define_them(fixture_runs):
    """`small` and `edge-of-image` are defined like the ground truth's (edge < 20 px, a corner < 10 px from the border), so
    they agree; `oblique` is judged from the quad's shape, not the true view angle, so it only mostly agrees."""
    agree = total = 0
    for name, (truth, result) in fixture_runs.items():
        gt = {(o['imageId'], o['markerId']): set(o.get('flags', [])) for o in truth['observations']}
        for o in result.doc['observations']:
            expected = gt.get((o['imageId'], o['markerId']))
            if expected is None:
                continue
            mine = set(o.get('flags', []))
            for flag in ('small', 'edge-of-image'):
                edge = o['edgePx']
                if flag == 'small' and abs(edge - THRESHOLDS['smallEdgePx']) < 0.5:
                    continue  # the two edge estimates differ by ~0.1 px
                assert (flag in mine) == (flag in expected), (name, o['imageId'], o['markerId'], flag)
            total += 1
            agree += ('oblique' in mine) == ('oblique' in expected)
    assert agree / total > 0.75


def test_occlusion_is_flagged_on_a_scene_with_every_tag_covered():
    spec = resolve_spec('degraded', {'image': {'width': 400, 'height': 300}, 'camera': {'focalPx': 350}, 'cameras': {'count': 3},
                                     'degradations': {'noiseSigma': 2, 'blur': {'lengthPx': 0, 'fraction': 0},
                                                      'occlusion': {'fraction': 1}}, 'disconnected': {'images': 0, 'markers': 0}})
    scene = generated(spec, 5)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for file, png in scene.images.items():
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            (root / file).write_bytes(png)
        result = detect_session(sorted((root / 'images').glob('*.png')), scene.session, root / 'session.json')
    observations, _ = synth_extension(scene.session)
    ext = {(o['imageId'], o['markerId']): o for o in result.doc['extensions']['cfcal.detect']['observations']}
    covered = [k for k in ext if k in observations and observations[k]['occludedFraction'] > 0.05]
    clear = [k for k in ext if k in observations and observations[k]['occludedFraction'] == 0 and observations[k]['visibleFraction'] == 1]
    assert covered
    assert sum('occluded' in ext[k]['flags'] for k in covered) >= 0.8 * len(covered)
    assert not any('occluded' in ext[k]['flags'] for k in clear)


#: #211: a print and a phone as the first real-photo trial saw them (print grain, a 150 lpi halftone, the phone's sharpening
#: halo, JPEG at quality 60), at a narrow field of view so that tags span 100–200 px as at a phone's full resolution.
PHONE_PRINT = {'image': {'width': 1280, 'height': 960}, 'camera': {'focalPx': 2200},
               'markers': [{'layout': 'plane', 'count': 8, 'sizesMm': [40, 50, 60], 'radiusMm': [75, 190]}],
               'cameras': {'count': 3, 'radiusMm': 650, 'heightMm': 480, 'jitterMm': 20, 'rollDeg': 8, 'arcDeg': 360, 'targetMm': [0, 0, 0]},
               'degradations': {'noiseSigma': 3, 'blur': {'lengthPx': 0, 'fraction': 0}, 'occlusion': {'fraction': 0, 'coverage': [0.15, 0.35]}},
               'render': {'supersample': 2, 'quietCells': 2},
               'realism': {'printGrain': 0.15, 'grainMm': 0.08, 'halftonePitchMm': 0.17, 'inkCoverage': 0.9, 'sharpenAmount': 0.8,
                           'sharpenSigmaPx': 1.0, 'jpegQuality': 60}}
DOWNSCALE = 0.4


def _detect_native_and_downscaled(spec: dict, seed: int, tmp_path: Path):
    """detect on the scene's images as rendered and shrunk ×0.4 (INTER_AREA), as a user might have downscaled them."""
    scene = generated(spec, seed)
    runs = {}
    for name, factor in (('native', 1.0), ('downscaled', DOWNSCALE)):
        root = tmp_path / name
        (root / 'images').mkdir(parents=True)
        for file, png in scene.images.items():
            gray = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
            if factor != 1:
                gray = cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
            cv2.imwrite(str(root / file), gray)
        runs[name] = detect_session(sorted((root / 'images').glob('*.png')), scene.session, root / 'session.json')
    return scene, runs


def _worst_corner_errors(scene, result, factor: float, clear: set) -> list[float]:
    """Each clear tag's worst corner against the ground truth, in the native image's pixels."""
    gt = {(o['imageId'], o['markerId']): np.array(o['corners']) for o in scene.session['observations']}
    errors = []
    for o in result.doc['observations']:
        key = (o['imageId'], o['markerId'])
        if key in clear:
            corners = (np.array(o['corners']) + 0.5) / factor - 0.5
            errors.append(float(np.linalg.norm(corners - gt[key], axis=1).max()))
    return errors


def test_full_resolution_print_texture_is_not_occlusion(tmp_path):
    """#211: at full resolution the print's grain and halftone, the sharpening halo and JPEG ringing are finer than a cell;
    the template fit, at most FIT_CELL_PX a cell, does not count them as occlusion or blur. The same tags are as usable as
    when downscaled ×0.4, and their corners are no worse."""
    scene, runs = _detect_native_and_downscaled(resolve_spec('ring', PHONE_PRINT), 11, tmp_path)
    observations, _ = synth_extension(scene.session)
    clear = {k for k, o in observations.items() if o['visibleFraction'] == 1}
    native, small = runs['native'].doc, runs['downscaled'].doc
    assert np.median([o['edgePx'] for o in native['observations']]) > 100  # a full-resolution phone photo's tags
    used = {name: {(o['imageId'], o['markerId']) for o in r.doc['observations'] if o['used']} for name, r in runs.items()}
    assert len(used['downscaled']) >= 15
    assert len(used['native']) >= len(used['downscaled']) - 1, used
    ext = native['extensions']['cfcal.detect']['observations']
    assert not any('occluded' in e['flags'] or 'blurry' in e['flags'] for e in ext if (e['imageId'], e['markerId']) in clear)
    assert all(e['fitScale'] < 1 for e in ext)
    native_errors = _worst_corner_errors(scene, runs['native'], 1.0, clear)
    small_errors = _worst_corner_errors(scene, runs['downscaled'], DOWNSCALE, clear)
    assert np.median(native_errors) <= np.median(small_errors) * 1.1, (np.median(native_errors), np.median(small_errors))


def test_real_occlusion_is_still_flagged_at_full_resolution(tmp_path):
    """#211: an occluder disc on the full-resolution, textured print is still `occluded`, as often as on the downscaled copy,
    and no clear tag is. (The discs cover 4–12 % of the black square: larger ones over a corner break the quad, and AprilTag
    does not find the tag at all. A disc as dark as the ink hides in the black cells at either resolution.)"""
    spec = resolve_spec('ring', {**PHONE_PRINT, 'cameras': {**PHONE_PRINT['cameras'], 'count': 4},
                                 'degradations': {**PHONE_PRINT['degradations'], 'occlusion': {'fraction': 0.5, 'coverage': [0.04, 0.12]}}})
    scene, runs = _detect_native_and_downscaled(spec, 11, tmp_path)
    observations, _ = synth_extension(scene.session)
    share = {}
    for name, result in runs.items():
        ext = {(o['imageId'], o['markerId']): o for o in result.doc['extensions']['cfcal.detect']['observations']}
        covered = [k for k in ext if k in observations and observations[k]['occludedFraction'] > 0.05]
        clear = [k for k in ext if k in observations and observations[k]['occludedFraction'] == 0 and observations[k]['visibleFraction'] == 1]
        assert len(covered) >= 5 and clear, name
        share[name] = sum('occluded' in ext[k]['flags'] for k in covered) / len(covered)
        assert not any('occluded' in ext[k]['flags'] for k in clear), name
    assert share['native'] >= 0.8, share
    assert share['native'] >= share['downscaled'] - 0.1, share


def test_corner_sigma_is_calibrated_on_the_fixtures(fixture_runs):
    """cornerSigmaPx is a per-axis 1σ: for 2D Gaussian errors, half the corners fall within 1.18σ and 95 % within 2.45σ."""
    z = []
    for name, (truth, result) in fixture_runs.items():
        gt = {(o['imageId'], o['markerId']): np.array(o['corners']) for o in truth['observations']}
        for o in result.doc['observations']:
            if o['used'] and (o['imageId'], o['markerId']) in gt:
                z += list(np.linalg.norm(np.array(o['corners']) - gt[(o['imageId'], o['markerId'])], axis=1) / o['cornerSigmaPx'])
    z = np.array(z)
    assert 0.35 < np.mean(z < 1.1774) < 0.8
    assert np.mean(z < 2.4477) > 0.85


def test_cross_check_agrees_on_clean_renders(fixture_runs):
    agreements, raw = [], []
    for name in ('ring-seed-1', 'mixed-seed-3'):
        truth, result = fixture_runs[name]
        ext = {(o['imageId'], o['markerId']): o for o in result.doc['extensions']['cfcal.detect']['observations']}
        for o in unoccluded_eligible(truth):
            e = ext.get((o['imageId'], o['markerId']))
            if e is not None and e['crossCheckPx'] is not None:
                agreements.append(e['crossCheckPx'])
                raw.append(e['crossCheckRawPx'])
    assert len(agreements) >= 60
    assert max(agreements) < 0.5
    # Each library's own corners, before cfcal's refinement, agree less well (README.md, "The cross-check").
    assert np.median(raw) < 0.5


# --- duplicates and unknown ids ----------------------------------------------------------------------------------------


def test_duplicate_and_unknown_ids(tmp_path):
    canvas = np.full((360, 640), 200, np.uint8)
    for tag_id, (x, y) in ((5, (20, 20)), (5, (250, 20)), (7, (480, 20)), (9, (250, 200))):
        tile = card(tag_id, 12)
        canvas[y:y + tile.shape[0], x:x + tile.shape[1]] = tile[:min(tile.shape[0], 360 - y), :min(tile.shape[1], 640 - x)]
    cv2.imwrite(str(tmp_path / 'dup.png'), canvas)
    result = detect_session([tmp_path / 'dup.png'], inventory({5: 40, 7: 40}), tmp_path / 'session.json')
    assert validate(result.doc) == []
    assert [(o['markerId'], o['used']) for o in result.doc['observations']] == [(7, True)]
    rejected = result.doc['extensions']['cfcal.detect']['rejected']
    assert sorted((r['markerId'], r['reason'], r['used']) for r in rejected) == [
        (5, 'duplicate-in-image', False), (5, 'duplicate-in-image', False), (9, 'unknown-id', False)]
    assert all('sizeMm' not in r for r in rejected)
    assert {m['id'] for m in result.doc['markers']} == {5, 7}  # no marker invented for id 9
    assert any('more than once' in w for w in result.warnings)
    assert any('not in the inventory' in w for w in result.warnings)
    # "images per marker (used / detected)" counts the images a rejected detection is in, as the warning does (#217).
    assert '  tag36h11:5: 0 / 1' in result.summary
    assert 'Marker tag36h11:5 was detected 2 times, none used: duplicate-in-image 2.' in result.warnings


def copies(folder, path, n):
    out = []
    for k in range(n):
        out.append(folder / f'COPY_{k}.png')
        out[-1].write_bytes(path.read_bytes())
    return out


def test_mixed_image_sizes_are_named_in_the_summary(tmp_path):
    """#217: detect makes one camera per image size; the summary counts them and warns when there are several."""
    paths = []
    for k, (w, h) in enumerate(((480, 300), (480, 300), (960, 600))):
        canvas = np.full((h, w), 200, np.uint8)
        tile = card(7, 14)
        canvas[20:20 + tile.shape[0], 20:20 + tile.shape[1]] = tile
        paths.append(tmp_path / f'IMG_{k}.png')
        cv2.imwrite(str(paths[-1]), canvas)
    one = detect_session(paths[:2], inventory({7: 40}), tmp_path / 'one.json')
    assert any(line.startswith('cameras: 1 (') and '480×300, 2 images' in line for line in one.summary)
    assert not any('cameras (one per image size' in w for w in one.warnings)
    assert any(w.startswith('Camera ') and 'is in 2 images, under 5' in w for w in one.warnings)  # MIN_INTRINSICS_IMAGES
    mixed = detect_session(paths, inventory({7: 40}), tmp_path / 'mixed.json')
    assert validate(mixed.doc) == [] and len(mixed.doc['cameras']) == 2
    line = next(line for line in mixed.summary if line.startswith('cameras: 2 ('))
    assert '480×300, 2 images' in line and '960×600, 1 image)' in line
    assert any(w.startswith('The photos need 2 cameras (one per image size') and 'Mixed resolutions' in w for w in mixed.warnings)
    assert sum('will not self-calibrate it' in w for w in mixed.warnings) == 2
    assert any('is in 1 image, under 5' in w for w in mixed.warnings)
    enough = detect_session(paths[:2] + copies(tmp_path, paths[0], 3), inventory({7: 40}), tmp_path / 'enough.json')
    assert any(line.startswith('cameras: 1 (') and '5 images' in line for line in enough.summary)
    assert not any('will not self-calibrate' in w for w in enough.warnings)


def test_set_aside_detections_are_told_apart_from_markers_never_detected(tmp_path):
    """#214: a marker detected every time but never used is not "in no image"; the warning counts its detections and their
    flags. #215: the reason (`occluded`) is on the session's observation itself, and the session is valid."""
    paths = []
    for k in range(4):
        canvas = np.full((300, 480), 200, np.uint8)
        for tag_id, x in ((5, 20), (7, 250)) if k < 3 else ((5, 20),):
            tile = card(tag_id, 14).copy()
            if tag_id == 5:  # a smudge over the black square: still decoded, but it does not fit the code
                cv2.circle(tile, (49, 49), 13, 120, -1)
            canvas[20:20 + tile.shape[0], x:x + tile.shape[1]] = tile
        paths.append(tmp_path / f'IMG_{k}.png')
        cv2.imwrite(str(paths[-1]), canvas)
    result = detect_session(paths, inventory({5: 40, 7: 40, 9: 40}), tmp_path / 'session.json')
    assert validate(result.doc) == []
    fives = [o for o in result.doc['observations'] if o['markerId'] == 5]
    assert len(fives) == 4 and all(not o['used'] and 'occluded' in o['flags'] for o in fives)
    assert all(o['used'] and 'occluded' not in o.get('flags', []) for o in result.doc['observations'] if o['markerId'] == 7)
    assert '  tag36h11:5: 0 / 4' in result.summary and '  tag36h11:9: 0 / 0' in result.summary
    five = [w for w in result.warnings if w.startswith('Marker tag36h11:5 ')]
    assert len(five) == 1 and five[0].startswith('Marker tag36h11:5 was detected 4 times, none used: ') and 'occluded 4' in five[0]
    assert 'Marker tag36h11:9 is in no image: it was never detected.' in result.warnings
    assert not any(w.startswith('Marker tag36h11:7 ') for w in result.warnings)
    assert any(w.startswith('IMG_3 has no usable marker: 1 detected, none used (') and 'occluded 1' in w for w in result.warnings)


# --- EXIF, orientation and the camera ----------------------------------------------------------------------------------


def test_orientation_semantics():
    stored = np.arange(12).reshape(3, 4)
    for orientation in range(1, 9):
        upright = apply_orientation(stored, orientation)
        assert np.array_equal(apply_orientation(stored_from_upright(upright, orientation), orientation), upright)
        assert np.array_equal(stored_from_upright(upright, orientation), stored)
    # 6: stored row 0 is the visual right side, stored column 0 the visual top.
    assert np.array_equal(apply_orientation(stored, 6)[:, -1], stored[0])
    # 8: stored row 0 is the visual left side, stored column 0 the visual bottom.
    assert np.array_equal(apply_orientation(stored, 8)[::-1, 0], stored[0])
    # 2: mirrored left–right; 7: transverse.
    assert np.array_equal(apply_orientation(stored, 2), stored[:, ::-1])
    assert np.array_equal(apply_orientation(stored, 7), stored.T[::-1, ::-1])


def test_exif_in_jpeg_and_png(tmp_path):
    tiff = exif.build_tiff({exif.ORIENTATION: 6, exif.MAKE: 'Google', exif.MODEL: 'Pixel 8'},
                           {exif.FOCAL_LENGTH: 6.9, exif.FOCAL_LENGTH_35MM: 25, exif.DATETIME_ORIGINAL: '2026:12:30 14:05:00',
                            exif.OFFSET_TIME_ORIGINAL: '+01:00'})
    image = np.zeros((30, 40), np.uint8)
    image[:, :20] = 255
    jpeg = cv2.imencode('.jpg', image)[1].tobytes()
    png = cv2.imencode('.png', image)[1].tobytes()
    (tmp_path / 'a.jpg').write_bytes(exif.with_jpeg_exif(jpeg, tiff))
    (tmp_path / 'a.png').write_bytes(exif.with_png_exif(png, tiff))
    for name in ('a.jpg', 'a.png'):
        info = exif.read(tmp_path / name)
        assert (info.orientation, info.focal_mm, info.focal_35mm) == (6, 6.9, 25.0)
        assert info.captured_at() == '2026-12-30T14:05:00+01:00'
        assert info.device() == 'Google Pixel 8'
        loaded = load_gray(tmp_path / name)
        assert loaded.gray.shape == (40, 30) and loaded.stored_size == (40, 30)
        # Stored: white on the left; turned 90° clockwise: white on top.
        assert loaded.gray[:5].mean() > 200 and loaded.gray[-5:].mean() < 50
    # No EXIF, a damaged block: orientation 1, nothing guessed.
    (tmp_path / 'b.png').write_bytes(png)
    (tmp_path / 'c.jpg').write_bytes(exif.with_jpeg_exif(jpeg, b'II*\x00\xff\xff\xff\x7f'))
    for name in ('b.png', 'c.jpg'):
        info = exif.read(tmp_path / name)
        assert info.orientation == 1 and info.focal_35mm is None and info.captured_at() is None
    # An ExifIFD pointer with two values (a tuple, not an offset) or of type BYTE: ignored, never an exception.
    for kind, count, payload in ((4, 2, b'\x10\x00\x00\x00\x20\x00\x00\x00'), (1, 3, b'\x01\x02\x03\x00')):
        entry = struct.pack('<HHI', exif.EXIF_IFD, kind, count)
        if len(payload) > 4:
            block = b'II*\x00' + struct.pack('<IH', 8, 2) + entry + struct.pack('<I', 38) + \
                struct.pack('<HHIHH', exif.ORIENTATION, 3, 1, 3, 0) + struct.pack('<I', 0) + payload
        else:
            block = b'II*\x00' + struct.pack('<IH', 8, 2) + entry + payload + struct.pack('<HHIHH', exif.ORIENTATION, 3, 1, 3, 0) + struct.pack('<I', 0)
        assert exif.parse_tiff(block).orientation == 3
        (tmp_path / 'd.png').write_bytes(exif.with_png_exif(png, block))
        assert exif.read(tmp_path / 'd.png').orientation == 3
        assert load_gray(tmp_path / 'd.png').gray.shape == (30, 40)  # 180°: same shape
    # A time without its offset is not turned into an RFC 3339 time.
    assert exif.parse_tiff(exif.build_tiff({}, {exif.DATETIME_ORIGINAL: '2026:12:30 14:05:00'})).captured_at() is None


def _ifd(entries: list[tuple[int, int, int, bytes]], next_ifd: int = 0) -> bytes:
    """A raw little-endian IFD: (tag, type, count, 4-byte value-or-offset) entries, unvalidated."""
    return struct.pack('<H', len(entries)) + b''.join(struct.pack('<HHI', t, k, n) + v for t, k, n, v in entries) + struct.pack('<I', next_ifd)


def _tiff(*ifd_bytes: bytes) -> bytes:
    return b'II*\x00' + struct.pack('<I', 8) + b''.join(ifd_bytes)


ORIENT_3 = (exif.ORIENTATION, 3, 1, struct.pack('<HH', 3, 0))
MALFORMED = {
    'pointer with two LONGs': (_tiff(_ifd([(exif.EXIF_IFD, 4, 2, struct.pack('<I', 38)), ORIENT_3]), b'\x10\x00\x00\x00\x20\x00\x00\x00'), 3),
    'pointer as BYTEs': (_tiff(_ifd([(exif.EXIF_IFD, 1, 3, b'\x01\x02\x03\x00'), ORIENT_3])), 3),
    'pointer as ASCII': (_tiff(_ifd([(exif.EXIF_IFD, 2, 4, b'abc\x00'), ORIENT_3])), 3),
    'pointer as RATIONAL': (_tiff(_ifd([(exif.EXIF_IFD, 5, 1, struct.pack('<I', 38)), ORIENT_3]), struct.pack('<II', 8, 0)), 3),
    'pointer to itself': (_tiff(_ifd([(exif.EXIF_IFD, 4, 1, struct.pack('<I', 8)), ORIENT_3])), 3),
    'pointer out of range': (_tiff(_ifd([(exif.EXIF_IFD, 4, 1, struct.pack('<I', 0xFFFFFFF0)), ORIENT_3])), 3),
    'pointer into the header': (_tiff(_ifd([(exif.EXIF_IFD, 4, 1, struct.pack('<I', 2)), ORIENT_3])), 3),
    'value offset out of range': (_tiff(_ifd([(exif.MAKE, 2, 40, struct.pack('<I', 0x7FFFFFFF)), ORIENT_3])), 3),
    'huge count': (_tiff(_ifd([(exif.MODEL, 2, 0xFFFFFFFF, struct.pack('<I', 8)), ORIENT_3])), 3),
    'unknown type': (_tiff(_ifd([(exif.FOCAL_LENGTH, 99, 1, b'\x00' * 4), ORIENT_3])), 3),
    'zero count': (_tiff(_ifd([(exif.FOCAL_LENGTH_35MM, 3, 0, b'\x00' * 4), ORIENT_3])), 3),
    'rational 0/0': (_tiff(_ifd([(exif.FOCAL_LENGTH, 5, 1, struct.pack('<I', 38)), ORIENT_3]), struct.pack('<II', 0, 0)), 3),
    'orientation out of range': (_tiff(_ifd([(exif.ORIENTATION, 3, 1, struct.pack('<HH', 99, 0))])), 1),
    'orientation as a string': (_tiff(_ifd([(exif.ORIENTATION, 2, 2, b'6\x00\x00\x00')])), 1),
    'IFD count beyond the block': (_tiff(struct.pack('<H', 400) + struct.pack('<HHI', *ORIENT_3[:3]) + ORIENT_3[3]), 3),
    'IFD offset past the end': (b'II*\x00' + struct.pack('<I', 4000), 1),
    'IFD offset zero': (b'II*\x00' + struct.pack('<I', 0), 1),
    'header only': (b'II*\x00', 1),
    'bad byte order': (b'XX*\x00' + struct.pack('<I', 8), 1),
    'not 42': (b'II+\x00' + struct.pack('<I', 8), 1),
    'empty': (b'', 1),
}


@pytest.mark.parametrize('name', sorted(MALFORMED))
def test_malformed_exif_never_raises(name, tmp_path):
    """Each malformed block: `read` returns (never raises), the good entry next to the bad one (orientation 3) is still
    read, and a photo carrying it still loads and still detects."""
    block, expected = MALFORMED[name]
    image = card(5, 10)
    png = cv2.imencode('.png', image)[1].tobytes()
    jpeg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 98])[1].tobytes()
    (tmp_path / 'a.png').write_bytes(exif.with_png_exif(png, block))
    (tmp_path / 'a.jpg').write_bytes(exif.with_jpeg_exif(jpeg, block))
    for file in ('a.png', 'a.jpg'):
        assert exif.read(tmp_path / file).orientation == expected, file
        assert load_gray(tmp_path / file).gray.size
    result = detect_session([tmp_path / 'a.png'], inventory({5: 40}), tmp_path / 's.json')
    assert validate(result.doc) == []
    assert [o['markerId'] for o in result.doc['observations']] == [5]  # upright or turned 180°, the tag is found


def test_exif_fuzz_never_raises():
    """Random byte flips, truncations and insertions in a valid block (fixed seed): `parse_tiff` may refuse a broken header
    (ValueError, or struct.error when it is too short), but never raises anything else, and `read` never raises at all."""
    valid = exif.build_tiff({exif.ORIENTATION: 6, exif.MAKE: 'Google', exif.MODEL: 'Pixel 8'},
                            {exif.FOCAL_LENGTH: 6.9, exif.FOCAL_LENGTH_35MM: 25, exif.DATETIME_ORIGINAL: '2026:12:30 14:05:00'})
    png = cv2.imencode('.png', card(5, 4))[1].tobytes()
    rng = np.random.default_rng(187)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'f.png'
        for trial in range(1500):
            block = bytearray(valid)
            for _ in range(int(rng.integers(1, 6))):
                op = rng.integers(0, 3)
                at = int(rng.integers(0, len(block))) if block else 0
                if op == 0 and block:
                    block[at] = int(rng.integers(0, 256))
                elif op == 1:
                    del block[at:]
                else:
                    block[at:at] = rng.integers(0, 256, int(rng.integers(1, 8)), dtype=np.uint8).tobytes()
            try:
                info = exif.parse_tiff(bytes(block))
                assert 1 <= info.orientation <= 8
            except ValueError as error:
                assert 'TIFF header' in str(error)
            except struct.error:
                assert len(block) < 8  # a header too short to hold the IFD0 offset; `read` turns it into `error`
            path.write_bytes(exif.with_png_exif(png, bytes(block)))
            info = exif.read(path)
            assert 1 <= info.orientation <= 8


def test_damaged_exif_is_warned_about_and_the_run_goes_on(tmp_path):
    png = cv2.imencode('.png', card(5, 10))[1].tobytes()
    (tmp_path / 'bad.png').write_bytes(exif.with_png_exif(png, b'II*\x00\x08'))  # a header cut short
    (tmp_path / 'good.png').write_bytes(png)
    result = detect_session([tmp_path / 'bad.png', tmp_path / 'good.png'], inventory({5: 40}), tmp_path / 's.json')
    assert sorted(o['imageId'] for o in result.doc['observations']) == ['bad', 'good']
    assert any(w.startswith('bad: damaged EXIF') for w in result.warnings)
    assert 'damaged EXIF' in next(i for i in result.doc['extensions']['cfcal.detect']['images'] if i['imageId'] == 'bad')['exifError']


def test_image_ids_stay_within_the_schema_pattern():
    from cfcal.detect import ID_PATTERN, _image_id
    taken: set[str] = set()
    ids = [_image_id(Path(f'/x/{"A" * 80}.jpg'), taken) for _ in range(1200)]
    ids += [_image_id(Path('/x/__ +odd name!.jpg'), taken) for _ in range(3)] + [_image_id(Path('/x/___.png'), taken)]
    assert len(set(ids)) == len(ids)
    assert all(ID_PATTERN.match(i) for i in ids), [i for i in ids if not ID_PATTERN.match(i)][:3]
    assert ids[0] == 'A' * 64 and ids[1] == 'A' * 62 + '-2' and ids[1199] == 'A' * 59 + '-1200'
    assert ids[-1] == 'image'


def test_a_crash_after_a_hang_is_reported_as_a_crash():
    crash_value = 3
    bad = card(5, 10)
    bad[0, 0] = crash_value
    worker = AprilTagWorker({'testCrashOnPixel': crash_value}, timeout_s=0.5)
    worker.start()
    try:
        os.kill(worker.process.pid, 19)  # SIGSTOP
        with pytest.raises(DetectorFailed, match='did not answer'):
            worker.detect(card(5, 10))
        worker.timeout_s = 60
        with pytest.raises(DetectorFailed, match='signal'):
            worker.detect(bad)
    finally:
        worker.close()


def test_camera_estimate_from_exif():
    info = exif.Exif(focal_35mm=26.0, make='Google', model='Pixel 8')
    camera, how = estimate_camera(4000, 3000, info, 'exif-4000x3000-26mm')
    assert camera['fx'] == pytest.approx(26 / exif.FULL_FRAME_DIAGONAL_MM * 5000, abs=1e-3)
    assert (camera['cx'], camera['cy'], camera['source'], camera['device']) == (1999.5, 1499.5, 'exif-estimate', 'Google Pixel 8')
    assert how['focalFrom'] == 'exif-35mm-equivalent'
    _, how = estimate_camera(4000, 3000, exif.Exif(), 'x')
    assert how['focalFrom'] == 'default-26mm-equivalent'


# --- the command --------------------------------------------------------------------------------------------------------


def test_cli_writes_a_valid_session(tmp_path, capsys):
    root = tmp_path / 'shoot'
    shutil.copytree(FIXTURES / 'ring-seed-1' / 'images', root / 'photos')
    truth = read_session(FIXTURES / 'ring-seed-1' / 'session.json')
    (root / 'inventory.json').write_text(json.dumps(inventory({m['id']: m['sizeMm'] for m in truth['markers']})))
    images = sorted(str(p) for p in (root / 'photos').glob('*.png'))
    out = root / 'session.json'
    assert main(['detect', *images, '--inventory', str(root / 'inventory.json'), '-o', str(out), '--cross-check']) == 0
    printed = capsys.readouterr()
    assert 'markers per image' in printed.out and 'images per marker' in printed.out and 'flags:' in printed.out
    assert 'cross-check (OpenCV ArUco)' in printed.out
    doc = read_session(out)
    assert doc['provenance'][-1]['step'] == 'detect'
    assert doc['images'][0]['file'] == 'photos/IMG_0000.png'
    assert doc['cameras'][0]['source'] == 'exif-estimate'
    assert len(doc['observations']) >= 40
    assert main(['validate', str(out)]) == 0
    # Refuses to overwrite, and refuses photos outside the session's folder.
    assert main(['detect', *images, '--inventory', str(root / 'inventory.json'), '-o', str(out)]) == 2
    assert main(['detect', images[0], '--inventory', str(root / 'inventory.json'), '-o', str(root / 'photos' / 'deeper' / 's.json')]) == 2
    # A known camera instead of the estimate.
    assert main(['detect', images[0], '--inventory', str(root / 'inventory.json'), '-o', str(out), '--force',
                 '--camera', str(FIXTURES / 'ring-seed-1' / 'session.json')]) == 0
    assert read_session(out)['cameras'][0]['source'] == 'profile'


def test_an_image_with_no_usable_marker_is_warned_about(tmp_path, capsys):
    cv2.imwrite(str(tmp_path / 'empty.png'), np.full((120, 160), 128, np.uint8))
    (tmp_path / 'inventory.json').write_text(json.dumps(inventory({5: 40})))
    assert main(['detect', str(tmp_path / 'empty.png'), '--inventory', str(tmp_path / 'inventory.json'), '-o', str(tmp_path / 's.json')]) == 0
    err = capsys.readouterr().err
    assert 'empty has no usable marker' in err
    assert read_session(tmp_path / 's.json')['observations'] == []


def test_an_invalid_inventory_exits_1_and_writes_nothing(tmp_path, capsys):
    """The skill's exit codes: 1 when the inventory is not a valid document, before any detection."""
    cv2.imwrite(str(tmp_path / 'empty.png'), np.full((120, 160), 128, np.uint8))
    bad = inventory({5: 40})
    bad['markers'].append(dict(bad['markers'][0]))  # a duplicate (family, id): invalid
    (tmp_path / 'inventory.json').write_text(json.dumps(bad))
    assert main(['detect', str(tmp_path / 'empty.png'), '--inventory', str(tmp_path / 'inventory.json'), '-o', str(tmp_path / 's.json')]) == 1
    assert not (tmp_path / 's.json').exists()
    assert main(['detect', str(tmp_path / 'missing.png'), '--inventory', str(tmp_path / 'inventory.json'), '-o', str(tmp_path / 's.json')]) == 2
