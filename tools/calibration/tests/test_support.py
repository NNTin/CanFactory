"""The support plane from the geometry (#226): markers at mixed heights and angles round the object, none on the support.

Each scene is `cfcal synth`'s, with its dense stand-in (spec.sceneMesh): the support fused with the object as a dense mesh is,
the blocks and the cards as their own bodies, on a hard table or a carpet-like uneven support. The solution is the ground
truth's, so its world frame is the anchor's: a propped or raised card, tilted or lifted off the support. Nothing here gives
the support's height or a crop box.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

from cfcal import meshes, support as supports
from cfcal.cli import main
from cfcal.session import read_session, validate
from cfcal.synth import generate, resolve_spec, write
from cfcal.transforms import Pose
from cfcal.validation import Expect, Options, bbox
from cfcal.validation.tolerances import Tolerances, length_tolerance_mm
from dense_helpers import fake_dense
from solve_helpers import strip
from test_validate import needs_gate

#: Markers round the object at mixed heights and angles: propped at 10–40° on the support, raised on 20–60 mm blocks (up to 15°
#: on a wedge). None lies on the support.
MIXED_HEIGHTS = [{'layout': 'propped', 'count': 6, 'sizesMm': [50, 100], 'radiusMm': [180, 380], 'tiltDeg': [10, 40]},
                 {'layout': 'raised', 'count': 3, 'sizesMm': [50], 'radiusMm': [200, 380], 'heightMm': [20, 60], 'maxTiltDeg': 15}]
#: A carpet: a pile of σ 0.5 mm per 2 mm cell on an undulation of ±1 mm.
CARPET = {'pileMm': 0.5, 'waveMm': 1.0}
SHAPE_SIZE = [120.0, 90.0, 100.0]


def scene(tmp_path, shape: str = 'box', carpet: bool = False, seed: int = 1):
    override = {'markers': MIXED_HEIGHTS, 'object': {'shape': shape, 'sizeMm': SHAPE_SIZE},
                'cameras': {'count': 16}, 'sceneMesh': {'write': True, **(CARPET if carpet else {})}}
    spec = resolve_spec('metric', override)
    result = generate(spec, seed, 'metric', ['synth', '--seed', str(seed)])
    write(result, tmp_path)
    doc = result.session
    doc['reconstruction'].pop('mesh')
    (tmp_path / 'session.json').write_text(json.dumps(doc))
    return tmp_path / 'session.json', doc


def truth_plane(doc: dict) -> supports.Support:
    """The scene's support (scene z = 0) in the object's world frame."""
    synth = doc['extensions']['cfcal.synth']
    component = synth['object']['componentId']
    w_from_s = Pose.from_json(next(w['worldFromScene'] for w in synth['worldFromScene'] if w['componentId'] == component))
    return supports.Support(w_from_s, 'truth')


def clean(tmp_path, session, *extra) -> int:
    # What cfcal run passes (README.md, "cfcal run"): no --support-z, no crop.
    return main(['mesh-clean', str(session), '-o', str(tmp_path / 'clean.json'), '--stl', str(tmp_path / 'object.clean.stl'),
                 '--mesh', str(tmp_path / 'scene.stl'), '--remove-markers', '--remove-support', '--remove-skirt',
                 '--cap-support', *extra])


def test_the_mixed_heights_scene_puts_no_marker_on_the_support(tmp_path):
    _, doc = scene(tmp_path)
    assert doc['solution']['gauge']['ground'] == 'none'
    markers = doc['extensions']['cfcal.synth']['markers']
    assert {m['layout'] for m in markers} == {'propped', 'raised'}
    for m in markers:
        pose = Pose.from_json(m['sceneFromMarker'])
        tilt = np.degrees(np.arccos(pose.R[2, 2]))
        assert pose.t[2] > 15 or tilt >= 10, m  # lifted off the support, or tilted on it
    # The anchor is one of them: the world frame is tilted or lifted off the support.
    plane = truth_plane(doc)
    assert abs(plane.world_from_support.t[2]) > 15 or np.degrees(np.arccos(plane.normal[2])) >= 10


@pytest.mark.parametrize('carpet', [False, True], ids=['table', 'carpet'])
@pytest.mark.parametrize('shape', ['box', 'stepped'])
def test_the_chain_finds_the_support_and_cleans_a_closed_object_within_tolerance(tmp_path, shape, carpet):
    session, doc = scene(tmp_path, shape, carpet)
    assert clean(tmp_path, session) == 0
    out = read_session(tmp_path / 'clean.json')
    assert validate(out) == []
    gauge = out['solution']['gauge']
    assert gauge['ground'] == 'fitted-support-plane' and gauge['support']['solveGround'] == 'none'
    fitted = supports.from_gauge(out, out['reconstruction']['componentId'])

    # The plane against the truth: its tilt and its height under the object.
    truth = truth_plane(doc)
    angle = np.degrees(np.arccos(np.clip(fitted.normal @ truth.normal, -1, 1)))
    offset = float(truth.height(fitted.world_from_support.t[None])[0])
    assert angle < (0.1 if carpet else 0.02) and abs(offset) < (0.1 if carpet else 0.02), (angle, offset)
    # Its RMS: a hard table is flat, a carpet is flagged.
    codes = {i['code'] for i in out['solution']['issues']}
    if carpet:
        assert gauge['support']['rmsMm'] > supports.PLANAR_RMS_MM and not gauge['support']['planar']
        assert 'support-not-planar' in codes
    else:
        # (the band also holds the lowest millimetres of the propped cards)
        assert gauge['support']['rmsMm'] < 0.2 and gauge['support']['planar'] and 'support-not-planar' not in codes
    ops = {op['op']: op for op in out['extensions']['cfcal.mesh-clean']['operations']}
    assert list(ops)[0] == 'support-plane' and ops['support-plane']['method'] == 'fitted-support-plane'
    # No card lies on the support, and the log says where each stands.
    assert not any(m['onPlane'] for m in ops['support-plane']['markers'])

    # A closed, skirt-free body, standing on the plane.
    mesh = meshes.load(tmp_path / 'object.clean.stl')
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
    assert int(meshes.face_components(mesh).max()) == 0
    assert abs(fitted.height(mesh.vertices).min()) < 1e-3
    assert ops['fill-holes']['capped'] >= 1 and ops['fill-holes']['cappedFan'] == 0

    # Its size, upright on the fitted support, within the owner's tolerance.
    x, y, z = SHAPE_SIZE
    expect = [Expect('x', max(x, y), None), Expect('y', min(x, y), None), Expect('z', z, None)]
    checks, details = bbox(mesh, Options(expect=expect, bbox_frame='upright'), Tolerances(), fitted)
    assert checks[0]['status'] == 'pass', [c['message'] for c in checks]
    for c, e in zip(checks[1:], expect):
        assert abs(c['value']) <= length_tolerance_mm(e.value), c['message']


def test_a_mesh_with_no_support_round_the_object_is_refused(tmp_path):
    session, _ = scene(tmp_path)
    (tmp_path / 'scene.stl').write_bytes((tmp_path / 'object.stl').read_bytes())  # the object alone
    assert clean(tmp_path, session) == 2


def test_the_fit_agrees_with_an_anchor_that_does_lie_on_the_support(tmp_path):
    """On #186's ring scene the anchor lies flat on the table: the fitted plane is z = 0 of its frame."""
    from test_mesh_clean import dirty
    session, _ = dirty(tmp_path)
    doc = json.loads(session.read_text())
    mesh = meshes.load(tmp_path / 'dense.stl')
    fitted = supports.fit(mesh, doc, 0)
    assert np.degrees(np.arccos(fitted.normal[2])) < 0.01 and abs(fitted.world_from_support.t[2]) < 0.01
    # Declared on the support, the anchor is used unless the fit is asked for.
    assert main(['mesh-clean', str(session), '-o', str(tmp_path / 'c.json'), '--stl', str(tmp_path / 'c.stl'), '--mesh',
                 str(tmp_path / 'dense.stl'), '--remove-support', '--fit-support']) == 0
    out = read_session(tmp_path / 'c.json')
    assert out['solution']['gauge']['ground'] == 'fitted-support-plane'
    assert out['solution']['gauge']['support']['solveGround'] == 'anchor-on-support'
    # An explicit plane afterwards puts the solve's declaration back.
    assert main(['mesh-clean', str(tmp_path / 'c.json'), '-o', str(tmp_path / 'd.json'), '--stl', str(tmp_path / 'd.stl'),
                 '--mesh', str(tmp_path / 'dense.stl'), '--remove-support']) == 0
    gauge = read_session(tmp_path / 'd.json')['solution']['gauge']
    assert gauge == {'kind': 'anchor-marker', 'ground': 'anchor-on-support'}


@needs_gate
def test_bent_and_twisted_cards_at_mixed_heights_still_give_the_support_and_a_pass(tmp_path):
    """#226 with #227: the cards propped and raised round the object, none on the support, each twisted and bent by up to
    ±1 mm. cfcal solve fits each card's twist (not --rigid-cards), without --ground-anchor; the dense stand-in is the whole
    scene; mesh-clean finds the support from the geometry with no --support-z and no crop; validate passes, the size
    within the owner's tolerance."""
    override = {'markers': MIXED_HEIGHTS, 'object': {'shape': 'box', 'sizeMm': SHAPE_SIZE}, 'cameras': {'count': 16},
                'cornerErrors': {'statedSigma': 'detect', 'floorPx': 0.0, 'warpMm': 1.0, 'bendMm': 1.0},
                'sceneMesh': {'write': True}}
    result = generate(resolve_spec('metric', override), 2, 'metric', ['synth', '--seed', '2'])
    write(result, tmp_path / 'scene')
    truth = result.session
    cards = truth['extensions']['cfcal.synth']['markers']
    assert max(abs(m['warpMm']) for m in cards) > 0.3 and max(abs(m['bendMm']) for m in cards) > 0.3
    assert truth['solution']['gauge']['ground'] == 'none'
    anchor = truth['solution']['components'][0]['anchor']['markerId']
    (tmp_path / 'observed.json').write_text(json.dumps(strip(truth)))
    assert main(['solve', str(tmp_path / 'observed.json'), '-o', str(tmp_path / 'solve.json'), '--anchor', str(anchor)]) == 0
    solved = read_session(tmp_path / 'solve.json')
    assert solved['solution']['gauge']['ground'] == 'none'
    assert not solved['extensions']['cfcal.solve']['settings'].get('rigidCards', False)
    assert 'cards' in solved['extensions']['cfcal.solve']  # each card's twist fitted (#227)

    dense = tmp_path / 'dense'
    dense.mkdir()
    doc = json.loads((tmp_path / 'solve.json').read_text())
    doc['reconstruction'] = {'componentId': 0, 'pipeline': []}
    (dense / 'object.stl').write_bytes((tmp_path / 'scene' / 'scene.stl').read_bytes())  # what the dense step returns
    (dense / 'session.json').write_text(json.dumps(doc))
    fake_dense(dense / 'session.json')
    (dense / 'object.stl').unlink()
    assert main(['mesh-clean', str(dense / 'session.json'), '-o', str(dense / 'cleaned.json'), '--stl', str(dense / 'object.stl'),
                 '--remove-markers', '--remove-support', '--remove-skirt', '--cap-support']) == 0
    cleaned = read_session(dense / 'cleaned.json')
    assert cleaned['solution']['gauge']['ground'] == 'fitted-support-plane' and cleaned['solution']['gauge']['support']['planar']
    assert meshes.load(dense / 'object.stl').is_watertight

    x, y, z = SHAPE_SIZE
    code = main(['validate', str(dense / 'cleaned.json'), '-o', str(dense / 'validated.json'), '--model', str(dense / 'model'),
                 '--expect', f'x={max(x, y)}', '--expect', f'y={min(x, y)}', '--expect', f'z={z}', '--bbox-frame', 'upright',
                 '--holdout', '2'])
    validated = read_session(dense / 'validated.json')
    checks = {c['id']: c for c in validated['validation']['checks']}
    assert code == 0 and validated['extensions']['cfcal.validate']['verdict'] == 'pass', \
        {k: (c['status'], c.get('value')) for k, c in checks.items() if c['status'] != 'pass'}
    for check in ('bbox', 'bbox-x', 'bbox-y', 'bbox-z', 'mesh-integrity', 'completeness', 'holdout-marker-distance'):
        assert checks[check]['status'] == 'pass', checks[check]
