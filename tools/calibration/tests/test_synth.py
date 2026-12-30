"""cfcal synth: reproducible, schema-valid ground truth whose images show exactly what the ground truth says."""
from __future__ import annotations

import hashlib
import importlib
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
import trimesh

import cfcal
from cfcal.cli import main
from cfcal.session import read_session, validate
from cfcal.synth import resolve_spec
from cfcal.synth.scene import BLACK, WHITE, tag_bitmap
from cfcal.synth.spec import SpecError
from helpers import decode, generated, ground_truth_corners, measure_corners, session_camera, small_spec

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / 'fixtures'
LEVELS = (float(np.rint(BLACK * 255)), float(np.rint(WHITE * 255)))


def files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file()}


def probe_apriltags(paths: list[Path]) -> dict:
    result = subprocess.run([sys.executable, str(HERE / 'apriltag_probe.py'), *map(str, paths)], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


# --- reproducibility and validity -------------------------------------------------------------------------------------


def test_synth_is_reproducible_byte_for_byte(tmp_path):
    args = ['synth', '--seed', '1', '--width', '240', '--height', '180', '--focal', '210', '--images', '2', '--noise', '3',
            '--blur', '3', '--occlusion', '0.5']
    assert main([*args, '--out', str(tmp_path / 'a')]) == 0
    assert main([*args, '--out', str(tmp_path / 'b')]) == 0
    a, b = files(tmp_path / 'a'), files(tmp_path / 'b')
    assert sorted(a) == ['images/IMG_0000.png', 'images/IMG_0001.png', 'object.stl', 'session.json']
    assert a == b
    # The output directory is not part of the output.
    assert '--out' not in json.loads(a['session.json'])['provenance'][0]['args']
    # A different seed is a different scene.
    assert main([*args[:2], '2', *args[3:], '--out', str(tmp_path / 'c')]) == 0
    assert files(tmp_path / 'c')['session.json'] != a['session.json']


def test_ground_truth_sessions_validate_and_reference_their_files(tmp_path):
    for preset in ('ring', 'mixed', 'degraded'):
        out = tmp_path / preset
        assert main(['synth', '--preset', preset, '--seed', '4', '--width', '320', '--height', '240', '--focal', '280',
                     '--images', '3', '--supersample', '2', '--out', str(out)]) == 0
        doc = read_session(out / 'session.json')  # validates on input
        assert validate(doc) == []
        for image in doc['images']:
            assert hashlib.sha256((out / image['file']).read_bytes()).hexdigest() == image['sha256']
        mesh = doc['reconstruction']['mesh']
        assert hashlib.sha256((out / mesh['file']).read_bytes()).hexdigest() == mesh['sha256']
        solution = doc['solution']
        assert {p['imageId'] for p in solution['cameraPoses']} == {i for c in solution['components'] for i in c['imageIds']}
        assert doc['provenance'] == [{'tool': 'cfcal', 'version': cfcal.__version__, 'step': 'synth', 'args': doc['provenance'][0]['args']}]
        assert list(doc['extensions']) == ['cfcal.synth']  # namespaced
        assert solution['residuals']['maxPx'] <= 1e-4  # corners are rounded to 1e-4 px, nothing else


def test_refuses_a_non_empty_directory_unless_forced(tmp_path):
    (tmp_path / 'keep.txt').write_text('mine')
    args = ['synth', '--seed', '1', '--width', '160', '--height', '120', '--focal', '140', '--images', '1', '--supersample', '1']
    assert main([*args, '--out', str(tmp_path)]) == 2
    assert not (tmp_path / 'session.json').exists()
    assert main([*args, '--out', str(tmp_path), '--force']) == 0
    assert (tmp_path / 'keep.txt').read_text() == 'mine'


def test_spec_errors():
    with pytest.raises(SpecError, match='Unknown spec key'):
        resolve_spec('ring', {'camera': {'focal': 3}})
    with pytest.raises(SpecError, match='preset'):
        resolve_spec('nope')
    with pytest.raises(SpecError, match='ids'):
        resolve_spec('ring', {'ids': [1, 2]})
    with pytest.raises(SpecError, match='rays per image'):
        resolve_spec('ring', {'image': {'width': 8000, 'height': 6000}})
    with pytest.raises(SpecError, match='takes exactly'):
        resolve_spec('ring', {'markers': [{'layout': 'plane', 'count': 1, 'sizesMm': [50], 'radiusMm': [100, 200], 'heightMm': [0, 1]}]})


def test_explicit_ids_and_mixed_sizes():
    spec = small_spec(ids=[0, 1, 2, 586, 300, 42, 7, 8])
    doc = generated(spec, 1).session
    assert sorted(m['id'] for m in doc['markers']) == [0, 1, 2, 7, 8, 42, 300, 586]
    assert len({m['sizeMm'] for m in generated(small_spec(), 3).session['markers']}) > 1


def test_thread_budget():
    assert cfcal.THREADS <= 2
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        assert 1 <= int(os.environ[name]) <= 2
    importlib.import_module('cfcal.synth.generate')  # caps OpenCV's pool on import
    assert cv2.getNumThreads() <= 2


# --- the images show the ground truth -------------------------------------------------------------------------------


@pytest.fixture(scope='module')
def clean_scene():
    """Large tags flat on the support, a tiny proxy that hides nothing, lens distortion, no degradation, 8× supersampling."""
    spec = resolve_spec('ring', {'cameras': {'count': 3, 'radiusMm': 330, 'heightMm': 330}, 'object': {'sizeMm': [4, 4, 4]},
                                 'markers': [{'layout': 'plane', 'count': 5, 'sizesMm': [60], 'radiusMm': [60, 190]}],
                                 'render': {'supersample': 8}})
    return generated(spec, 2)


def large_observations(doc):
    for o in doc['observations']:
        gt = ground_truth_corners(doc, o['imageId'], o['markerId'])
        if np.linalg.norm(gt - np.roll(gt, -1, axis=0), axis=1).min() >= 40 and not o.get('flags'):
            yield o, gt


def test_projected_ground_truth_corners_match_the_rendered_corners(clean_scene):
    doc = clean_scene.session
    camera = session_camera(doc)
    assert any(camera.distortion)
    errors = []
    for o, gt in large_observations(doc):
        image = decode(clean_scene.images[f"images/{o['imageId']}.png"])
        errors.append(np.abs(measure_corners(image, camera, gt, LEVELS) - gt).max())
        # The session's corners are the same projection, rounded.
        assert np.abs(np.array(o['corners']) - gt).max() <= 5e-5 + 1e-9
    assert len(errors) >= 8
    assert max(errors) < 0.05, errors


def test_opencv_aruco_finds_every_large_tag_in_canonical_order(clean_scene):
    """OpenCV's DICT_APRILTAG_36h11 reads its own bitmaps back with the right ids, its corners in c0..c3 order (no permutation)."""
    doc = clean_scene.session
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11), params)
    found = 0
    for o, gt in large_observations(doc):
        corners, ids, _ = detector.detectMarkers(decode(clean_scene.images[f"images/{o['imageId']}.png"]))
        detected = {int(i): c.reshape(4, 2) for i, c in zip(ids.ravel(), corners)} if ids is not None else {}
        assert o['markerId'] in detected
        error = np.abs(detected[o['markerId']] - gt).max(axis=1)
        assert error.max() < 1.0, error
        found += 1
    assert found >= 8


def test_pupil_apriltags_corner_order_and_ids(clean_scene, tmp_path):
    """The asymmetric test that pins pupil-apriltags' corner order (docs/calibration.md, "Canonical corner order"): its corners
    are [c1, c0, c3, c2], at every in-plane rotation, so c_k = corners[PUPIL_TO_CANONICAL[k]]. #187 maps them with this."""
    PUPIL_TO_CANONICAL = (1, 0, 3, 2)
    doc = clean_scene.session
    paths = {}
    for image in doc['images']:
        path = tmp_path / Path(image['file']).name
        path.write_bytes(clean_scene.images[image['file']])
        paths[image['id']] = path
    detections = probe_apriltags(list(paths.values()))
    orders, rotations = set(), []
    for o, gt in large_observations(doc):
        tag = next(d for d in detections[str(paths[o['imageId']])] if d['id'] == o['markerId'])
        assert tag['hamming'] == 0
        corners = np.array(tag['corners'])
        order = min(itertools.permutations(range(4)), key=lambda p: np.abs(corners[list(p)] - gt).max())
        assert np.abs(corners[list(order)] - gt).max() < 1.0
        orders.add(order)
        rotations.append(np.degrees(np.arctan2(*(gt[1] - gt[0])[::-1])))
    assert orders == {PUPIL_TO_CANONICAL}
    # Asymmetric: the tags are seen at in-plane rotations all round, so no rotation-dependent order would pass.
    assert np.ptp(np.mod(rotations, 360)) > 180


def test_opencv_codebook_matches_the_apriltag_library(tmp_path):
    """All 587 tag36h11 bitmaps OpenCV draws decode to the same id, without corrections, in the AprilTag 3 library.

    One tag per image: on GitHub's runners, pupil-apriltags 1.0.4.post11 segfaults on a single 1800 × 1728 sheet of all 587
    tags (every run; never on the NUC): the teardown's use-after-free. See tools/calibration/README.md, "cfcal detect"."""
    cell, quiet = 8, 2
    side = (8 + 2 * quiet) * cell
    paths = []
    for tag_id in range(587):
        image = np.full((side, side), 255, np.uint8)
        image[quiet * cell:quiet * cell + 8 * cell, quiet * cell:quiet * cell + 8 * cell] = \
            np.kron(tag_bitmap(tag_id).astype(np.uint8) * 255, np.ones((cell, cell), np.uint8))
        path = tmp_path / f'tag-{tag_id:03d}.png'
        cv2.imwrite(str(path), image)
        paths.append(path)
    detections = probe_apriltags(paths)
    for tag_id, path in enumerate(paths):
        found = detections[str(path)]
        assert [(d['id'], d['hamming']) for d in found] == [(tag_id, 0)], f'tag {tag_id}: {found}'


# --- degradations, components and the mesh ---------------------------------------------------------------------------


def test_degradations_are_applied_and_recorded():
    spec = small_spec('degraded', disconnected={'images': 1, 'markers': 3}, degradations={'blur': {'lengthPx': 5, 'fraction': 1}},
                      cameras={'count': 3})
    result = generated(spec, 3)
    doc = result.session
    synth = doc['extensions']['cfcal.synth']
    assert all(i['blurLengthPx'] == 5 and i['noiseSigma'] == 6 for i in synth['images'])
    assert any(o['occludedFraction'] > 0.05 for o in synth['observations'])
    flags = {f for o in doc['observations'] for f in o.get('flags', [])}
    assert {'small', 'oblique'} <= flags
    # The disconnected group is its own component, reported and never merged.
    components = doc['solution']['components']
    assert len(components) == 2 and components[1]['imageIds'] == ['IMG_0003']
    assert any(i['code'] == 'disconnected-components' for i in doc['solution']['issues'])
    clean = generated(small_spec('degraded', degradations={'noiseSigma': 0, 'blur': {'lengthPx': 0, 'fraction': 0},
                                                           'occlusion': {'fraction': 0, 'coverage': [0.1, 0.2]}},
                                 disconnected={'images': 1, 'markers': 3}, cameras={'count': 3}), 3)
    # Same seed, same scene: only the pixels differ.
    assert clean.session['solution'] == doc['solution']
    noisy = decode(result.images['images/IMG_0000.png']).astype(float)
    plain = decode(clean.images['images/IMG_0000.png']).astype(float)
    assert 2 < np.abs(noisy - plain).mean() < 20


def test_each_component_is_in_its_anchor_frame_and_the_ground_is_declared():
    doc = generated(small_spec(), 2).session
    solution = doc['solution']
    anchors = {c['anchor']['markerId'] for c in solution['components']}
    for pose in solution['markerPoses']:
        if pose['markerId'] in anchors:
            assert pose['worldFromMarker'] == {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}
        else:
            # Plane markers lie on the support, which is the anchor's z = 0 with z up.
            assert abs(pose['worldFromMarker']['tMm'][2]) < 1e-9
    assert solution['gauge'] == {'kind': 'anchor-marker', 'ground': 'anchor-on-support'}
    # Cameras look down from above the support.
    assert all(p['worldFromCamera']['tMm'][2] > 100 for p in solution['cameraPoses'])


@pytest.mark.parametrize('shape', ['box', 'cylinder'])
def test_ground_truth_mesh(shape, tmp_path):
    spec = small_spec(object={'shape': shape, 'sizeMm': [60, 45, 50], 'radiusMm': 30, 'heightMm': 60, 'facets': 48})
    result = generated(spec, 1)
    path = tmp_path / 'object.stl'
    path.write_bytes(result.mesh)
    mesh = trimesh.load(path, force='mesh')
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
    expected = 60 * 45 * 50 if shape == 'box' else 0.5 * 48 * 30 ** 2 * np.sin(2 * np.pi / 48) * 60
    assert mesh.volume == pytest.approx(expected, rel=1e-5)
    stored = result.session['reconstruction']['mesh']
    assert stored['triangles'] == len(mesh.faces)
    assert np.allclose(mesh.bounds, [stored['bboxMm']['min'], stored['bboxMm']['max']], atol=1e-3)
    # The proxy stands on the support: its base is at world z = 0, its top at its height.
    top = 50 if shape == 'box' else 60
    assert mesh.bounds[0][2] == pytest.approx(0, abs=1e-3) and mesh.bounds[1][2] == pytest.approx(top, abs=1e-3)


# --- the checked-in fixtures ----------------------------------------------------------------------------------------


def test_fixtures_are_small():
    total = sum(p.stat().st_size for p in FIXTURES.rglob('*') if p.is_file())
    assert total < 2_000_000, f'fixtures are {total} bytes; generate larger scenes on demand'


@pytest.mark.parametrize('name', sorted(p.name for p in FIXTURES.iterdir() if p.is_dir()))
def test_fixture_is_what_its_recorded_command_generates(name, tmp_path):
    """Each fixture records the command that made it (provenance args); running it again gives the same scene. Compared
    with a tolerance, not byte for byte, so that another CPU's last-bit float differences don't fail CI."""
    fixture = FIXTURES / name
    expected = read_session(fixture / 'session.json')
    args = expected['provenance'][0]['args']
    assert main([*args, '--out', str(tmp_path)]) == 0
    actual = read_session(tmp_path / 'session.json')
    assert _close(_strip(actual), _strip(expected))
    for image in expected['images']:
        a = cv2.imread(str(tmp_path / image['file']), cv2.IMREAD_GRAYSCALE).astype(int)
        b = cv2.imread(str(fixture / image['file']), cv2.IMREAD_GRAYSCALE).astype(int)
        assert a.shape == b.shape
        diff = np.abs(a - b)
        assert diff.max() <= 1 and (diff > 0).mean() < 1e-3, f"{image['file']} differs"


def _strip(doc):
    """The session without the fields that hash or measure exact pixels."""
    doc = json.loads(json.dumps(doc))
    for image in doc['images']:
        image.pop('sha256')
        image.pop('quality')
    doc['reconstruction']['mesh'].pop('sha256')
    return doc


def _close(a, b, path='') -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        assert a.keys() == b.keys(), path
        return all(_close(a[k], b[k], f'{path}/{k}') for k in a)
    if isinstance(a, list) and isinstance(b, list):
        assert len(a) == len(b), path
        return all(_close(x, y, f'{path}/{i}') for i, (x, y) in enumerate(zip(a, b)))
    if isinstance(a, float) or isinstance(b, float):
        assert abs(a - b) <= 1e-6 * max(1, abs(b)), f'{path}: {a} != {b}'
        return True
    assert a == b, f'{path}: {a!r} != {b!r}'
    return True


@pytest.mark.parametrize('text', ['{"degradations": {"noiseSigma": NaN}}', '{"camera": {"focalPx": Infinity}}',
                                  '{"cameras": {"targetMm": [0, 0, NaN]}}', '{"image": {"width": 640'])
def test_spec_files_must_be_finite_json(text, tmp_path):
    spec = tmp_path / 'spec.json'
    spec.write_text(text)
    assert main(['synth', '--seed', '1', '--spec', str(spec), '--out', str(tmp_path / 'out')]) == 2
    assert not (tmp_path / 'out').exists()


def test_flags_must_be_finite(tmp_path):
    assert main(['synth', '--seed', '1', '--noise', 'nan', '--out', str(tmp_path / 'out')]) == 2
    with pytest.raises(SpecError, match='finite'):
        resolve_spec('ring', {'degradations': {'noiseSigma': float('nan')}})


@pytest.mark.parametrize('override', [{'image': 3}, {'degradations': {'blur': 5}}, {'camera': [1, 2]}, {'render': None}])
def test_an_object_cannot_be_replaced_by_a_non_object(override, tmp_path):
    with pytest.raises(SpecError, match='object of settings'):
        resolve_spec('ring', override)
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps(override))
    assert main(['synth', '--seed', '1', '--spec', str(spec), '--out', str(tmp_path / 'out')]) == 2
