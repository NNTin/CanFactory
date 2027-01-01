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


def test_handover_is_the_users_inputs_and_nothing_of_the_truth(tmp_path):
    args = ['synth', '--seed', '1', '--width', '160', '--height', '120', '--focal', '140', '--images', '2', '--supersample', '1']
    assert main([*args, '--out', str(tmp_path / 'plain')]) == 0
    assert main([*args, '--out', str(tmp_path / 'scene'), '--handover', str(tmp_path / 'handover')]) == 0
    # The truth does not depend on the handover, and the handover holds only the photos, the inventory and the camera.
    assert files(tmp_path / 'plain') == files(tmp_path / 'scene')
    handover = tmp_path / 'handover'
    assert sorted(p.name for p in handover.iterdir()) == ['camera.json', 'inventory.json', 'photos']
    truth = read_session(tmp_path / 'scene' / 'session.json')
    for image in truth['images']:
        assert (handover / 'photos' / Path(image['file']).name).read_bytes() == (tmp_path / 'scene' / image['file']).read_bytes()
    inventory = read_session(handover / 'inventory.json')
    assert inventory['kind'] == 'canfactory.marker-inventory' and inventory['markers'] == truth['markers']
    assert set(inventory) == {'schemaVersion', 'kind', 'conventions', 'units', 'markers'}
    assert json.loads((handover / 'camera.json').read_text()) == truth['cameras'][0]
    # Never inside the truth, nor the truth inside it; not over earlier files without --force.
    assert main([*args, '--out', str(tmp_path / 'x'), '--handover', str(tmp_path / 'x' / 'h')]) == 2
    assert main([*args, '--out', str(tmp_path / 'y'), '--handover', str(handover)]) == 2
    assert main([*args, '--out', str(tmp_path / 'y'), '--handover', str(handover), '--force']) == 0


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


# --- the solve's scenes (#189): observations only, corner noise, outliers, misprints, distance ---------------------------


def test_the_original_presets_leave_the_optional_keys_out():
    """The optional keys (observations, misprinted) are absent from ring, mixed and degraded, so their scenes, the fixtures
    and their recorded specs are what they were; a spec that leaves them out gets their defaults."""
    from cfcal.synth.spec import OPTIONAL, PRESETS, option
    for name in ('ring', 'mixed', 'degraded'):
        assert not set(OPTIONAL) & set(PRESETS[name])
        spec = resolve_spec(name)
        assert option(spec, 'observations') == OPTIONAL['observations'] and option(spec, 'misprinted') == []
        assert option(spec, 'realism') == OPTIONAL['realism'] and option(spec, 'cornerErrors') == OPTIONAL['cornerErrors']
    for name in ('metric', 'metric-mixed', 'ippe-trap', 'large'):
        assert resolve_spec(name)['observations']['render'] is False


def test_observations_only_scenes_are_reproducible_and_valid():
    a = generated(resolve_spec('metric', {'cameras': {'count': 6}}), 4)
    b = generated(resolve_spec('metric', {'cameras': {'count': 6}}), 4)
    assert a.images == {} and a.session == b.session
    assert not validate(a.session)
    assert all(o['cornerSigmaPx'] == 0.25 for o in a.session['observations'])
    assert all('sha256' not in i for i in a.session['images'])
    assert all(i['rendered'] is False for i in a.session['extensions']['cfcal.synth']['images'])


def test_corner_noise_and_outliers_are_what_the_spec_says():
    spec = resolve_spec('metric', {'observations': {'render': False, 'cornerNoisePx': 0.5, 'maxDistanceMm': 0,
                                                    'outliers': {'fraction': 0.3, 'shiftPx': [2, 4]}}})
    noisy = generated(spec, 2).session
    clean = generated(resolve_spec('metric', {'observations': {**spec['observations'], 'cornerNoisePx': 0, 'outliers': {'fraction': 0, 'shiftPx': [2, 4]}}}), 2).session
    exact = {(o['imageId'], o['markerId']): np.array(o['corners']) for o in clean['observations']}
    shifts = {(o['imageId'], o['markerId']): o['outlierShiftPx'] for o in noisy['extensions']['cfcal.synth']['observations']}
    inlier_errors, outlier_max = [], []
    for o in noisy['observations']:
        d = np.array(o['corners']) - exact[(o['imageId'], o['markerId'])]
        if shifts[(o['imageId'], o['markerId'])]:
            outlier_max.append(np.linalg.norm(d, axis=1).max())
        else:
            inlier_errors.append(d.ravel())
    assert 0.47 < np.concatenate(inlier_errors).std() < 0.53
    assert 0.2 < len(outlier_max) / len(noisy['observations']) < 0.4
    assert all(1.0 < m < 4 + 4 * 0.5 for m in outlier_max)


def test_corner_errors_state_detects_sigma_add_an_unstated_floor_and_twist_the_cards():
    """spec.cornerErrors (#212): 'detect' states σ ∝ 1/√edge and draws each tag's noise with it; floorPx is noise cornerSigmaPx
    does not state; warpMm moves c0, c2 out of the card's plane by +h and c1, c3 by −h."""
    from cfcal.markers import corner_model
    from cfcal.synth.generate import warped_corners
    base = {'render': False, 'cornerNoisePx': 0, 'maxDistanceMm': 0, 'outliers': {'fraction': 0, 'shiftPx': [1, 7]}}
    none = {'statedSigma': 'noise', 'floorPx': 0, 'warpMm': 0}

    def session(obs, errors):
        return generated(resolve_spec('metric', {'observations': {**base, **obs}, 'cornerErrors': errors}), 3).session

    clean = session({}, none)
    exact = {(o['imageId'], o['markerId']): np.array(o['corners']) for o in clean['observations']}
    stated = session({'cornerNoisePx': 0.1}, {**none, 'statedSigma': 'detect'})
    z = []
    for o in stated['observations']:
        assert o['cornerSigmaPx'] == pytest.approx(0.1 * np.sqrt(30 / o['edgePx']), rel=2e-3)
        z.append((np.array(o['corners']) - exact[(o['imageId'], o['markerId'])]).ravel() / o['cornerSigmaPx'])
    assert 0.93 < np.concatenate(z).std() < 1.07
    floor = session({}, {**none, 'floorPx': 0.3})
    d = np.concatenate([(np.array(o['corners']) - exact[(o['imageId'], o['markerId'])]).ravel() for o in floor['observations']])
    assert 0.28 < d.std() < 0.32 and all('cornerSigmaPx' not in o for o in floor['observations'])
    twisted = session({}, {**none, 'warpMm': 2.0})
    warps = [m['warpMm'] for m in twisted['extensions']['cfcal.synth']['markers']]
    assert all(abs(w) <= 2.0 for w in warps) and np.std(warps) > 0.3
    assert 'warpMm' not in clean['extensions']['cfcal.synth']['markers'][0]
    moved = max(np.abs(np.array(o['corners']) - exact[(o['imageId'], o['markerId'])]).max() for o in twisted['observations'])
    assert moved > 0.5
    assert np.allclose(warped_corners(50, 1.5) - corner_model(50), [[0, 0, 1.5], [0, 0, -1.5], [0, 0, 1.5], [0, 0, -1.5]])
    assert not validate(twisted)


def test_bent_cards_keep_the_papers_length_and_are_given_in_their_corners_mean_plane():
    """spec.cornerErrors.bendMm (#227): a card bent as a cylinder. Along an edge the corners stay coplanar and the square draws in
    across the axis by 8·d²/(3·s²) of s; along a diagonal the corners twist by d / 2; the corners' mean plane is the marker's."""
    from cfcal.markers import corner_model
    from cfcal.synth.generate import warped_corners
    flat = corner_model(50)
    edge = warped_corners(50, 0, 2.0, 0)  # axis along x: the card curves along y
    assert np.allclose(edge[:, 2], 0) and np.allclose(edge[:, 0], flat[:, 0])
    assert np.linalg.norm(edge[0] - edge[3]) == pytest.approx(50 * (1 - 8 * 2.0 ** 2 / (3 * 50 ** 2)), rel=2e-4)
    diagonal = warped_corners(50, 0, 2.0, 45)
    assert np.allclose(diagonal[:, 2], [1, -1, 1, -1], atol=1e-9) and abs(diagonal[:, 2].mean()) < 1e-12
    assert np.allclose(warped_corners(50, 0, -2.0, 45)[:, 2], [-1, 1, -1, 1], atol=1e-9)
    assert np.allclose(warped_corners(50, 0.5, 0, 0), warped_corners(50, 0.5))
    with pytest.raises(SpecError, match='bendMm'):
        warped_corners(50, 0, 30, 0)
    base = {'render': False, 'cornerNoisePx': 0, 'maxDistanceMm': 0, 'outliers': {'fraction': 0, 'shiftPx': [1, 7]}}
    bent = generated(resolve_spec('metric', {'observations': base, 'cornerErrors': {'bendMm': 2.0}}), 3).session
    cards = bent['extensions']['cfcal.synth']['markers']
    assert all(abs(m['bendMm']) <= 2.0 and 0 <= m['bendAxisDeg'] <= 180 for m in cards) and 'warpMm' not in cards[0]
    assert bent['solution']['residuals']['maxPx'] < 1e-3 and not validate(bent)


def test_corner_errors_are_for_the_observations_only_mode():
    with pytest.raises(SpecError, match='observations-only'):
        resolve_spec('ring', {'cornerErrors': {'statedSigma': 'noise', 'floorPx': 0.1, 'warpMm': 0, 'bendMm': 0}})
    with pytest.raises(SpecError, match='statedSigma'):
        resolve_spec('metric', {'cornerErrors': {'statedSigma': 'exact', 'floorPx': 0, 'warpMm': 0, 'bendMm': 0}})
    with pytest.raises(SpecError, match='cornerErrors.floorPx'):
        resolve_spec('metric', {'cornerErrors': {'floorPx': -1}})
    assert resolve_spec('metric', {'cornerErrors': {'floorPx': 0.2}})['cornerErrors'] == {'statedSigma': 'noise', 'floorPx': 0.2, 'warpMm': 0,
                                                                                         'bendMm': 0}
    with pytest.raises(SpecError, match='cornerErrors.bendMm'):
        resolve_spec('metric', {'cornerErrors': {'bendMm': -1}})


def test_geometric_visibility_agrees_with_the_renderer():
    """The observations-only mode decides what each camera sees from rays to a grid on each black square; on a rendered
    scene it must find the same observations as the renderer's per-pixel visibility, but for tags at the 50 % threshold."""
    from cfcal.camera import Camera
    from cfcal.synth.generate import _layout, _observe, _observe_geometric
    from cfcal.synth.render import Rays, render
    spec = small_spec('mixed', cameras={'count': 4})
    scene, _ = _layout(spec, 5)
    w, h = spec['image']['width'], spec['image']['height']
    camera = Camera(w, h, spec['camera']['focalPx'], spec['camera']['focalPx'], (w - 1) / 2, (h - 1) / 2, tuple(spec['camera']['distortion']))
    rays = Rays(camera, spec['render']['supersample'])
    agree = total = 0
    for i, (pose, _) in enumerate(scene.cameras):
        rendered = {o['marker'].id: o['visible'] for o in _observe(scene, render(scene, pose, rays), camera, pose, 'IMG')}
        geometric = {o['marker'].id: o['visible'] for o in _observe_geometric(scene, camera, pose, 'IMG')}
        for m in set(rendered) | set(geometric):
            total += 1
            near_threshold = abs(rendered.get(m, geometric.get(m)) - 0.5) < 0.15
            agree += (m in rendered) == (m in geometric) or near_threshold
            if m in rendered and m in geometric:
                assert abs(rendered[m] - geometric[m]) < 0.15
    assert total > 10 and agree == total


def test_a_misprinted_marker_keeps_its_registered_size():
    spec = resolve_spec('metric', {'cameras': {'count': 6}, 'misprinted': [{'marker': 1, 'printedMm': 97}],
                                   'observations': {'render': False, 'cornerNoisePx': 0, 'maxDistanceMm': 0, 'outliers': {'fraction': 0, 'shiftPx': [1, 7]}}})
    doc = generated(spec, 3).session
    (printed,) = [m for m in doc['extensions']['cfcal.synth']['markers'] if 'printedMm' in m]
    assert printed['printedMm'] == 97
    assert next(m for m in doc['markers'] if m['id'] == printed['markerId'])['sizeMm'] == 100
    # The ground truth is projected at the printed size: its own residual stays at rounding.
    assert doc['solution']['residuals']['maxPx'] < 1e-3
    with pytest.raises(SpecError, match='marker'):
        resolve_spec('metric', {'misprinted': [{'marker': 99, 'printedMm': 97}]})
    with pytest.raises(SpecError, match='takes exactly'):
        resolve_spec('metric', {'misprinted': [{'marker': 1}]})


def test_max_distance_hides_far_markers_and_camera_ranges():
    near = resolve_spec('metric', {'observations': {'render': False, 'cornerNoisePx': 0.25, 'maxDistanceMm': 900,
                                                    'outliers': {'fraction': 0, 'shiftPx': [1, 7]}}})
    doc = generated(near, 1).session
    syn = doc['extensions']['cfcal.synth']
    from cfcal.transforms import Pose
    markers = {m['markerId']: Pose.from_json(m['sceneFromMarker']) for m in syn['markers']}
    cameras = {i['imageId']: Pose.from_json(i['sceneFromCamera']) for i in syn['images']}
    assert all(np.linalg.norm(cameras[o['imageId']].t - markers[o['markerId']].t) <= 900 for o in doc['observations'])
    radii = [np.hypot(*p.t[:2]) for p in cameras.values()]
    assert 380 <= min(radii) and max(radii) <= 1000 and max(radii) - min(radii) > 200
    with pytest.raises(SpecError, match='cameras.radiusMm'):
        resolve_spec('metric', {'cameras': {'radiusMm': [900, 400]}})
    assert resolve_spec('ring', {'observations': {'render': False}})['observations']['cornerNoisePx'] == 0  # merged over the default
    with pytest.raises(SpecError, match='Unknown spec key'):
        resolve_spec('ring', {'observations': {'rendr': False}})
