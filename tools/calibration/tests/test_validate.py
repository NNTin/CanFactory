"""cfcal validate -o: the metric checks on #186's ground truth (#192, "Done when")."""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import numpy as np
import pytest
import trimesh

from cfcal import meshes
from cfcal.camera import Camera
from cfcal.cli import main
from cfcal.session import REPO_ROOT, read_session, validate
from cfcal.transforms import look_at
from cfcal.validation import REQUIRED, Expect, verdict
from cfcal.validation import gate as gate_module
from cfcal.validation.frames import View
from cfcal.validation.geometry import bbox_upright
from cfcal.validation.tolerances import Tolerances, length_tolerance_mm
from cfcal.validation.visibility import completeness
from dense_helpers import fake_dense, fixture, with_holes

#: CI installs Node and the repository's node_modules and sets this, so that mesh-integrity is really run there, never skipped.
REQUIRE_GATE = os.environ.get('CFCAL_REQUIRE_MESH_GATE') == '1'
GATE_AVAILABLE = shutil.which('npm') is not None and (REPO_ROOT / 'node_modules').is_dir()
needs_gate = pytest.mark.skipif(not GATE_AVAILABLE and not REQUIRE_GATE,
                                reason='CanFactory’s mesh gate needs npm and node_modules (npm ci)')

#: ring-seed-1's proxy is a 60 × 45 × 50 mm box, turned about z: its upright box.
RING_DIMENSIONS = ['x=60', 'y=45', 'z=50']


def run(session, out, *extra) -> tuple[int, dict, dict]:
    code = main(['validate', str(session), '-o', str(out), '--holdout', '2', *extra])
    doc = read_session(out)
    return code, {c['id']: c for c in doc['validation']['checks']}, doc


def statuses(checks: dict) -> dict:
    return {k: c['status'] for k, c in checks.items()}


# --- Done when ------------------------------------------------------------------------------------------------------


@needs_gate
def test_an_exact_mesh_passes(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    code, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--bbox-frame', 'upright', *[
        a for d in RING_DIMENSIONS for a in ('--expect', d)])
    assert code == 0, statuses(checks)
    assert doc['extensions']['cfcal.validate']['verdict'] == 'pass'
    for check in REQUIRED + ('bbox', 'bbox-x', 'bbox-y', 'bbox-z'):
        assert checks[check]['status'] == 'pass', checks[check]
    assert checks['reprojection-dense']['status'] == 'not_checked'  # #190 has not run: never a pass
    assert abs(checks['marker-edge-length']['value']) < 1e-3
    assert checks['alignment']['value'] < 1e-3
    # The report is beside the JSON, says PASS and lists every check.
    report = (tmp_path / 'out.validation.md').read_text()
    assert report.splitlines()[2].startswith('**PASS')
    assert all(f'`{c}`' in report for c in checks)


@pytest.mark.parametrize('with_id', [True, False])
def test_the_report_names_the_model_directory_and_the_session(tmp_path, with_id):
    """COLMAP's models are directories called 0, 1, ...: the report names the model by its path in the session's directory,
    and says plainly when the session has no id (a handover inventory has no `session` block) instead of `?` (#194)."""
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    colmap = tmp_path / 'colmap' / 'sparse-txt' / '0'
    colmap.parent.mkdir(parents=True)
    model.rename(colmap)
    doc = json.loads(session.read_text())
    if not with_id:
        del doc['session']
    session.write_text(json.dumps(doc))
    run(session, tmp_path / 'out.json', '--model', str(colmap), '--no-mesh-gate')
    report = (tmp_path / 'out.validation.md').read_text()
    assert 'Measured in: the dense model colmap/sparse-txt/0 aligned by' in report
    assert 'dense model of 0' not in report and '`?`' not in report
    if with_id:
        assert f"- Session: `{doc['session']['id']}`;" in report
    else:
        assert '- Session: no id (the marker inventory has no `session` block' in report


@needs_gate
def test_a_mesh_scaled_by_one_percent_fails_marker_edges_and_bbox(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path), scale_error=0.01)
    code, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--bbox-frame', 'upright', *[
        a for d in RING_DIMENSIONS for a in ('--expect', d)])
    assert code == 1
    assert checks['marker-edge-length']['status'] == 'fail'
    assert checks['marker-edge-length']['value'] == pytest.approx(1.0, abs=1e-3)  # +1 %, the scale error
    assert checks['bbox']['status'] == 'fail'
    assert {checks[f'bbox-{a}']['status'] for a in 'xyz'} == {'fail'}
    assert checks['bbox-x']['value'] == pytest.approx(0.6, abs=1e-3)
    assert checks['alignment']['status'] == 'fail'
    # Independent of the mesh: still pass. The mesh is closed, only scaled.
    assert checks['holdout-marker-distance']['status'] == 'pass'
    assert checks['mesh-integrity']['status'] == 'pass'
    assert doc['extensions']['cfcal.validate']['verdict'] == 'fail'
    assert '**FAIL' in (tmp_path / 'out.validation.md').read_text()


@needs_gate
def test_a_mesh_with_holes_fails_mesh_integrity(tmp_path):
    session = with_holes(fixture('mixed-seed-3', tmp_path), faces=3)
    code, checks, _ = run(session, tmp_path / 'out.json')
    assert code == 1
    assert checks['mesh-integrity']['status'] == 'fail'
    assert 'not a closed, consistently wound solid' in checks['mesh-integrity']['message']
    assert gate_module.CALL_PATH in checks['mesh-integrity']['message']
    assert checks['completeness']['message'].count('open boundary loop')  # the holes are reported
    assert json.loads(json.dumps(read_session(tmp_path / 'out.json')['extensions']['cfcal.validate']['completeness']))['holes']['count'] > 0


@needs_gate
def test_no_reference_dimensions_reports_bbox_not_checked(tmp_path):
    code, checks, doc = run(fixture('degraded-seed-2', tmp_path), tmp_path / 'out.json')
    assert checks['bbox']['status'] == 'not_checked'
    assert not any(k.startswith('bbox-') for k in checks)
    # No dense step either: the alignment is not checked, so the verdict cannot be pass.
    assert checks['alignment']['status'] == 'not_checked'
    # And only 4 cameras, 90° apart, reach this component: the facets that face one camera are seen by it alone (the next is
    # 90° off, past VIEW_ANGLE_DEG), about 22 % of the side. Measured, so it fails.
    assert checks['completeness']['status'] == 'fail'
    assert checks['completeness']['value'] == pytest.approx(0.74, abs=0.03)
    assert doc['extensions']['cfcal.validate']['verdict'] == 'fail'
    assert code == 1


@needs_gate
def test_without_a_dense_step_the_verdict_is_incomplete(tmp_path):
    code, checks, doc = run(fixture('ring-seed-1', tmp_path), tmp_path / 'out.json')
    assert [k for k, c in checks.items() if c['status'] != 'pass'] == ['reprojection-dense', 'alignment', 'bbox']
    assert doc['extensions']['cfcal.validate']['verdict'] == 'incomplete'
    assert code == 3
    assert '**INCOMPLETE' in (tmp_path / 'out.validation.md').read_text()


@needs_gate
def test_the_output_session_validates_against_the_schema(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path), scale_error=0.01)
    run(session, tmp_path / 'out.json', '--model', str(model), '--expect', 'x=60')
    doc = json.loads((tmp_path / 'out.json').read_text())
    assert validate(doc) == []
    assert main(['validate', str(tmp_path / 'out.json')]) == 0
    assert doc['provenance'][-1]['step'] == 'validate'
    statuses_ = {c['status'] for c in doc['validation']['checks']}
    assert statuses_ <= {'pass', 'fail', 'not_checked'}
    for c in doc['validation']['checks']:
        if c['status'] != 'not_checked':
            assert {'value', 'tolerance', 'unit'} <= set(c), c


@pytest.mark.skipif(not GATE_AVAILABLE, reason='needs node_modules (npm ci) for the TypeScript validator')
def test_the_output_session_validates_with_the_browsers_validator(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate')
    script = ("import { readFileSync } from 'node:fs';"
              "import { validateCalibrationSession } from './packages/contracts/src/calibration/validate.ts';"
              "console.log(JSON.stringify(validateCalibrationSession(JSON.parse(readFileSync(process.argv[1], 'utf8')))));")
    done = subprocess.run(['node', '--import', 'tsx', '--input-type=module', '-e', script, str(tmp_path / 'out.json')],
                          cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == []


# --- the mesh gate is CanFactory's -------------------------------------------------------------------------------


@needs_gate
def test_mesh_integrity_is_the_stl_scad_inspect_gate(tmp_path):
    """The check reads `npm run stl-scad -- inspect`'s "gate", the worker's inspectStl verdict; nothing is reimplemented."""
    closed = trimesh.creation.box((10, 20, 30))
    (tmp_path / 'closed.stl').write_bytes(meshes.to_stl(closed))
    info, why = gate_module.inspect(tmp_path / 'closed.stl')
    assert why == ''
    assert info['gate'] == {'pass': True, 'triangles': 12, 'volume': 6000, 'dimensions': {'x': 10, 'y': 20, 'z': 30}, 'meshRepairs': 0}
    two = trimesh.util.concatenate([closed, trimesh.creation.box((1, 1, 1)).apply_translation((50, 0, 0))])
    (tmp_path / 'two.stl').write_bytes(meshes.to_stl(two))
    assert gate_module.inspect(tmp_path / 'two.stl')[0]['gate'] == {'pass': False, 'error': 'The mesh contains disconnected pieces.'}


def test_mesh_integrity_without_node_is_not_checked(tmp_path, monkeypatch):
    session = fixture('ring-seed-1', tmp_path)
    monkeypatch.setenv('CFCAL_NPM', str(tmp_path / 'no-such-npm'))
    code, checks, doc = run(session, tmp_path / 'out.json')
    assert checks['mesh-integrity']['status'] == 'not_checked'
    assert doc['extensions']['cfcal.validate']['verdict'] == 'incomplete'


# --- honesty ------------------------------------------------------------------------------------------------------


def test_an_alignment_without_the_model_does_not_check_marker_edges_in_the_mesh_frame(tmp_path):
    session, _ = fake_dense(fixture('ring-seed-1', tmp_path), scale_error=0.01)
    code, checks, doc = run(session, tmp_path / 'out.json', '--no-mesh-gate')
    # The solve's frame is fine, but it is not the mesh's: not_checked, never pass.
    assert checks['marker-edge-length']['status'] == 'not_checked'
    assert checks['marker-edge-length-max']['status'] == 'not_checked'
    assert 'For information only' in checks['marker-edge-length']['message']
    assert checks['completeness']['status'] == 'not_checked'
    # The recorded alignment RMS (1 % of the cameras' distance from the model origin) is judged as recorded.
    assert checks['alignment']['status'] == 'fail'
    assert 'not recomputed' in checks['alignment']['message']
    assert doc['extensions']['cfcal.validate']['verdict'] == 'fail'


def test_a_looser_tolerance_is_never_silent(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path), scale_error=0.01)
    code, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate',
                            '--tolerance', 'marker-edge-length=2', '--expect', 'x=60±1')
    assert checks['marker-edge-length']['status'] == 'pass'
    assert checks['marker-edge-length']['tolerance'] == 2
    assert 'LOOSER THAN THE DEFAULT' in checks['marker-edge-length']['message']
    assert 'LOOSER THAN THE DEFAULT' in checks['bbox-x']['message']
    assert doc['extensions']['cfcal.validate']['tolerances']['overrides'] == {'marker-edge-length': 2}
    assert 'Tolerances overridden' in (tmp_path / 'out.validation.md').read_text()


def test_the_recorded_mesh_must_be_the_one_validated(tmp_path):
    session = fixture('ring-seed-1', tmp_path)
    other = tmp_path / 'other.stl'
    other.write_bytes(meshes.to_stl(trimesh.creation.box((1, 1, 1))))
    assert main(['validate', str(session), '-o', str(tmp_path / 'out.json'), '--mesh', str(other)]) == 2
    assert not (tmp_path / 'out.json').exists()


def test_metric_flags_need_out(tmp_path):
    assert main(['validate', str(fixture('ring-seed-1', tmp_path)), '--expect', 'x=60']) == 2


def test_the_holdout_finds_a_wrong_marker_pose(tmp_path):
    """A solution whose marker pose is 3 mm off: the re-solve without it predicts where its corners really are. (1 mm would pass:
    the marker is 365 mm from the anchor, and ±0.5 % of that is ±1.8 mm.)"""
    session = fixture('ring-seed-1', tmp_path)
    doc = json.loads(session.read_text())
    anchor = doc['solution']['components'][0]['anchor']['markerId']
    counts = {}
    for o in doc['observations']:
        counts[o['markerId']] = counts.get(o['markerId'], 0) + 1
    target = max((m for m in counts if m != anchor), key=lambda m: (counts[m], -m))
    for p in doc['solution']['markerPoses']:
        if p['markerId'] == target:
            p['worldFromMarker']['tMm'][0] += 3.0
    session.write_text(json.dumps(doc))
    code, checks, out = run(session, tmp_path / 'out.json', '--no-mesh-gate')
    assert checks['holdout-marker-distance']['status'] == 'fail'
    assert checks['holdout-marker-distance']['value'] == pytest.approx(3.0, abs=0.01)
    assert checks['holdout-marker-distance']['tolerance'] == pytest.approx(0.005 * 365.07, abs=0.01)


# --- pieces -------------------------------------------------------------------------------------------------------


def test_the_length_rule_is_the_owners_target():
    assert length_tolerance_mm(10) == 0.3
    assert length_tolerance_mm(49.9) == 0.3
    assert length_tolerance_mm(50) == pytest.approx(0.25)
    assert length_tolerance_mm(200) == pytest.approx(1.0)
    assert Tolerances().fixed('marker-edge-length') == (0.5, '%', 'max', False)
    assert Tolerances({'completeness': 0.5}).fixed('completeness')[3] is True  # a lower minimum is looser


def test_expect_parsing():
    assert Expect.parse('x=34±0.3') == Expect('x', 34.0, 0.3)
    assert Expect.parse('z = 12.5 +- 0.1 mm') == Expect('z', 12.5, 0.1)
    assert Expect.parse('y=50') == Expect('y', 50.0, None)
    with pytest.raises(ValueError):
        Expect.parse('w=3')


def test_verdict():
    passing = [{'id': r, 'status': 'pass'} for r in REQUIRED]
    assert verdict(passing + [{'id': 'bbox', 'status': 'not_checked'}]) == 'pass'
    assert verdict(passing[1:] + [{'id': REQUIRED[0], 'status': 'not_checked'}]) == 'incomplete'
    assert verdict(passing + [{'id': 'bbox', 'status': 'fail'}]) == 'fail'


def test_bbox_upright_finds_a_turned_box():
    box = trimesh.creation.box((60, 45, 50))
    turn = trimesh.transformations.rotation_matrix(np.radians(33), [0, 0, 1])
    size, angle = bbox_upright(box.apply_transform(turn).vertices)
    assert size == pytest.approx([60, 45, 50], abs=1e-9)
    assert angle == pytest.approx(33, abs=1e-6)


def test_completeness_sees_through_nothing():
    """Two cameras side by side see only the faces turned towards them, and not the box hidden behind the near one."""
    camera = Camera(640, 480, 500, 500, 319.5, 239.5)
    views = [View(f'c{k}', camera, look_at([dx, -500, 0], [0, 0, 0])) for k, dx in enumerate((-10, 10))]
    near = trimesh.creation.box((40, 40, 40))
    far = trimesh.creation.box((20, 20, 20)).apply_translation((0, 60, 0))
    alone = completeness(far, views, None, None)
    assert alone['seen2'] == pytest.approx(1 / 6, abs=0.03)  # its front face
    both = completeness(trimesh.util.concatenate([near, far]), views, None, None)
    assert both['seen2'] == pytest.approx(1600 / 12000, abs=0.02)  # the near box's front face only


# --- review of #205: no silent loosening, report directory, the holdout's solve options ---------------------------


@pytest.mark.parametrize('scale_error, override, axis_status, looser', [
    (0.01, 1.0, 'pass', True),   # +0.6 mm on 60 mm passes only because ±1 mm is looser than the rule's ±0.3 mm
    (0.0, 0.1, 'pass', False),   # tighter: recorded as an override, not flagged looser
])
def test_a_bbox_tolerance_override_is_judged_against_the_rule(tmp_path, scale_error, override, axis_status, looser):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path), scale_error=scale_error)
    code, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate', '--bbox-frame', 'upright',
                            '--expect', 'x=60', '--tolerance', f'bbox={override:g}')
    x = checks['bbox-x']
    assert x['status'] == axis_status and x['tolerance'] == override
    assert ('LOOSER THAN THE DEFAULT' in x['message']) is looser
    assert ('LOOSER THAN THE DEFAULT' in checks['bbox']['message']) is looser
    assert f'by --tolerance bbox' in x['message'] and 'by the default rule' not in x['message']
    if not looser:
        assert 'TOLERANCE OVERRIDDEN to 0.1 mm (the default is 0.3 mm)' in x['message']
    expect = doc['extensions']['cfcal.validate']['bbox']['expect'][0]
    assert expect['looser'] is looser and expect['defaultToleranceMm'] == 0.3 and expect['toleranceMm'] == override
    report = (tmp_path / 'out.validation.md').read_text()
    assert ('Looser than the default tolerance:** `bbox`, `bbox-x`' in report) is looser
    assert '`bbox` = ' in report  # listed among the overrides either way


def test_a_tighter_bbox_override_fails_what_the_rule_passes(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    args = ('--model', str(model), '--no-mesh-gate', '--bbox-frame', 'upright', '--expect', 'x=60.2')
    _, checks, _ = run(session, tmp_path / 'a.json', *args)
    assert checks['bbox-x']['status'] == 'pass'  # −0.2 mm against the rule's ±0.3 mm
    _, checks, _ = run(session, tmp_path / 'b.json', *args, '--tolerance', 'bbox=0.1')
    assert checks['bbox-x']['status'] == 'fail' and 'LOOSER' not in checks['bbox-x']['message']


def test_an_expect_tolerance_wins_over_tolerance_bbox_and_is_flagged_against_the_rule(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path), scale_error=0.01)
    _, checks, _ = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate', '--bbox-frame', 'upright',
                       '--expect', 'x=60±0.8', '--tolerance', 'bbox=0.1')
    assert checks['bbox-x']['tolerance'] == 0.8 and 'as given in --expect' in checks['bbox-x']['message']
    assert 'IS LOOSER THAN THE DEFAULT 0.3 mm' in checks['bbox-x']['message']


@pytest.mark.parametrize('check, value, looser', [
    ('marker-edge-length', 2, True), ('marker-edge-length', 0.1, False),
    ('marker-edge-length-max', 5, True), ('marker-edge-length-max', 0.01, False),
    ('holdout-marker-distance', 50, True), ('holdout-marker-distance', 0.01, False),
    ('reprojection', 3, True), ('reprojection', 0.5, False),
    ('alignment', 100, True), ('alignment', 0.01, False),
    ('completeness', 0.5, True), ('completeness', 0.95, False),
])
def test_every_override_path_says_when_it_is_looser(tmp_path, check, value, looser):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    _, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate', '--holdout', '1',
                         '--tolerance', f'{check}={value:g}')
    message = checks[check]['message']
    assert 'TOLERANCE OVERRIDDEN' in message
    assert ('LOOSER THAN THE DEFAULT' in message) is looser
    assert checks[check]['tolerance'] == value
    assert doc['extensions']['cfcal.validate']['tolerances']['overrides'] == {check: value}
    if check in ('marker-edge-length-max', 'holdout-marker-distance'):
        assert f'--tolerance {check}={value:g} replaces the rule' in message
    assert ('`' + check + '`' in (tmp_path / 'out.validation.md').read_text().split('| Check |')[0]) is True


def test_the_report_directory_is_created_before_anything_is_written(tmp_path):
    session = fixture('ring-seed-1', tmp_path)
    report = tmp_path / 'reports' / 'deep' / 'r.md'
    assert main(['validate', str(session), '-o', str(tmp_path / 'out.json'), '--holdout', '0', '--no-mesh-gate',
                 '--report', str(report)]) == 3
    assert report.read_text().startswith('# Validation')
    (tmp_path / 'a-file').write_text('')
    assert main(['validate', str(session), '-o', str(tmp_path / 'out2.json'), '--holdout', '0', '--no-mesh-gate',
                 '--report', str(tmp_path / 'a-file' / 'r.md')]) == 2
    assert not (tmp_path / 'out2.json').exists()  # no session without its report


@pytest.mark.parametrize('flags, refine, ground, square, rigid', [
    (['--refine-intrinsics', '--ground-anchor'], True, True, True, False),
    (['--refine-intrinsics', '--free-aspect'], True, False, False, False),
    ([], False, False, True, False),
    (['--rigid-cards'], False, False, True, True),
])
def test_the_holdout_resolves_with_the_original_solve_options(tmp_path, monkeypatch, flags, refine, ground, square, rigid):
    import cfcal.validation as validation

    session = fixture('ring-seed-1', tmp_path)
    assert main(['solve', str(session), '-o', str(session), *flags]) == 0
    seen = []
    real = validation.solve

    def spy(doc, options):
        seen.append(options)
        return real(doc, options)

    monkeypatch.setattr(validation, 'solve', spy)
    _, checks, doc = run(session, tmp_path / 'out.json', '--no-mesh-gate')
    assert len(seen) == 2
    assert all(o.refine_intrinsics is refine and o.ground is ground and o.square_pixels is square for o in seen)
    assert all(o.rigid_cards is rigid for o in seen)
    used = doc['extensions']['cfcal.validate']['holdout']['solveOptions']
    assert used['refineIntrinsics'] is refine and used['groundAnchor'] is ground and 'provenance' in used['source']
    assert used['squarePixels'] is square and used['rigidCards'] is rigid
    assert f'intrinsics refined {"yes" if refine else "no"}' in checks['holdout-marker-distance']['message']


def test_a_session_solved_before_card_twists_is_re_solved_with_rigid_cards(tmp_path, monkeypatch):
    """A session cfcal solve wrote before #227: its settings have no rigidCards and its provenance no --rigid-cards (the flag
    did not exist), and it has no cards. Its cards were held flat, so the holdout re-solves hold them flat too."""
    import cfcal.validation as validation

    session = fixture('ring-seed-1', tmp_path)
    assert main(['solve', str(session), '-o', str(session), '--rigid-cards']) == 0
    doc = json.loads(session.read_text())
    ext = doc['extensions']['cfcal.solve']
    assert 'cards' not in ext
    del ext['settings']['rigidCards']
    entry = next(e for e in reversed(doc['provenance']) if e.get('step') == 'solve')
    entry['args'] = [a for a in entry['args'] if a != '--rigid-cards']
    session.write_text(json.dumps(doc))
    assert validation.original_solve_options(doc)['rigidCards'] is True
    seen = []
    real = validation.solve

    def spy(doc, options):
        seen.append(options)
        return real(doc, options)

    monkeypatch.setattr(validation, 'solve', spy)
    _, _, out = run(session, tmp_path / 'out.json', '--no-mesh-gate')
    assert seen and all(o.rigid_cards for o in seen)
    assert out['extensions']['cfcal.validate']['holdout']['solveOptions']['rigidCards'] is True


def test_a_solution_from_another_solver_is_noted():
    from cfcal.validation import original_solve_options
    doc = json.loads((REPO_ROOT / 'tools/calibration/fixtures/ring-seed-1/session.json').read_text())
    used = original_solve_options(doc)  # cfcal synth's ground truth
    assert used['groundAnchor'] is True and used['refineIntrinsics'] is False
    assert "not cfcal solve" in used['note']


# --- reprojection-dense (#194: reads what #190 records) ------------------------------------------------------------


def _with_dense_sparse(session, sparse: dict | None):
    doc = json.loads(session.read_text())
    if sparse is not None:
        doc.setdefault('extensions', {})['cfcal.dense'] = {'mode': 'sfm-sim3', 'sparse': sparse}
    session.write_text(json.dumps(doc))
    return session


@pytest.mark.parametrize('error_px, status', [(0.35, 'pass'), (1.8, 'fail')])
def test_reprojection_dense_reads_the_dense_steps_mean_error(tmp_path, error_px, status):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    _with_dense_sparse(session, {'registeredImages': 6, 'images': 6, 'points': 7057, 'meanReprojectionErrorPx': error_px,
                                 'unregistered': []})
    code, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate', '--holdout', '1')
    check = checks['reprojection-dense']
    assert check['status'] == status
    assert check['value'] == error_px and check['tolerance'] == 1 and check['unit'] == 'px'
    assert '7057 triangulated feature points of 6 of 6 registered images' in check['message']
    # Optional: a failed reprojection-dense still fails the verdict (any fail does), a missing one never blocks a pass.
    if status == 'fail':
        assert doc['extensions']['cfcal.validate']['verdict'] == 'fail' and code == 1


@pytest.mark.parametrize('sparse', [None, {'points': 0, 'meanReprojectionErrorPx': 0.0}, {'points': 10}])
def test_reprojection_dense_is_not_checked_without_a_recorded_error(tmp_path, sparse):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    _with_dense_sparse(session, sparse)
    _, checks, _ = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate', '--holdout', '1')
    assert checks['reprojection-dense']['status'] == 'not_checked'
    assert 'value' not in checks['reprojection-dense']


def test_a_looser_reprojection_dense_tolerance_is_flagged(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    _with_dense_sparse(session, {'points': 100, 'meanReprojectionErrorPx': 1.5})
    _, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model), '--no-mesh-gate', '--holdout', '1',
                         '--tolerance', 'reprojection-dense=2')
    check = checks['reprojection-dense']
    assert check['status'] == 'pass' and check['tolerance'] == 2
    assert 'LOOSER THAN THE DEFAULT' in check['message']
    assert doc['extensions']['cfcal.validate']['tolerances']['overrides'] == {'reprojection-dense': 2}


# --- dimensions without a reference (#194) ---------------------------------------------------------------------------


@needs_gate
def test_without_expect_a_pass_says_the_dimensions_are_unverified(tmp_path, capsys):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    code, checks, doc = run(session, tmp_path / 'out.json', '--model', str(model))
    assert code == 0 and checks['bbox']['status'] == 'not_checked'
    status = doc['extensions']['cfcal.validate']['dimensions']
    assert status['verified'] is False and status['axes'] == [] and status['unverifiedAxes'] == ['x', 'y', 'z']
    assert 'DIMENSIONS UNVERIFIED' in capsys.readouterr().out
    report = (tmp_path / 'out.validation.md').read_text().splitlines()
    assert report[2].startswith('**PASS') and report[4].startswith('**DIMENSIONS UNVERIFIED')
    assert 'no dimension read from this mesh may be marked measured' in report[4]


def test_the_dimension_status_follows_the_bbox_checks():
    from cfcal.validation import dimensions
    checks = lambda **s: [{'id': f'bbox-{a}', 'status': v} for a, v in s.items()]
    assert dimensions(checks(x='pass', y='pass', z='pass'))['verified'] is True
    partial = dimensions(checks(x='pass', y='fail', z='not_checked'))
    assert partial['axes'] == ['x'] and partial['unverifiedAxes'] == ['y', 'z'] and 'UNVERIFIED' in partial['message']
    assert dimensions([{'id': 'marker-edge-length', 'status': 'pass'}])['verified'] is False  # scale checks never verify a size
