"""#194's end-to-end regression, marker-only part (in CI): synthetic scene → `cfcal run` → bundle, every validation check
asserted against the ground truth, and every gate of `cfcal run` exercised.

The four cases of #194: mixed marker sizes, varied viewpoints, noisy and partially occluded observations, one disconnected
group. Each scene is rendered by `cfcal synth` and handed over as a user would: the photos and a marker inventory (markers only),
nothing else of the truth. Since #230 the run is given **no camera and no size flag**: `--camera auto` finds no saved profile
(the profile store is an empty directory here) and no board photos, so it takes the EXIF estimate and the solve
self-calibrates it; in the mixed-sizes case two photos are the same frame at twice the size, and `cfcal run` harmonises them
itself. `cfcal run` detects and solves; the dense step needs COLMAP and OpenMVS, which
CI does not have (#181, question 3), so it is replaced by `dense_helpers.fake_dense`: the true proxy put through an arbitrary
Sim3, with the solve's cameras as the dense model. Then `cfcal run --from mesh-clean` cleans, validates and bundles. The dense
part with the real engines is `test_run_integration.py` (opt-in).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from cfcal import meshes
from cfcal.cli import main
from cfcal.session import read_session, validate
from cfcal.transforms import Pose
from cfcal.validation import REQUIRED
from cfcal.validation.geometry import bbox_upright
from dense_helpers import fake_dense
from test_validate import needs_gate

COMMON = ['--width', '480', '--height', '360', '--focal', '420', '--supersample', '3']
#: Cameras on a wide band of distances and heights, rolled: the varied-viewpoints case.
VIEWPOINTS = {'cameras': {'count': 10, 'radiusMm': [220, 480], 'heightMm': [60, 420], 'rollDeg': 25, 'arcDeg': 360}}
CASES = {
    # Plane, box and scattered markers of 30–70 mm round a cylinder.
    'mixed-sizes': ['--preset', 'mixed', '--seed', '3', '--images', '8'],
    'varied-viewpoints': ['--preset', 'ring', '--seed', '5', '--spec', 'VIEWPOINTS'],
    # σ 6 grey levels of noise, 30 % of the tags partly covered, 3 px motion blur.
    'noisy-occluded': ['--preset', 'ring', '--seed', '11', '--images', '10', '--noise', '6', '--occlusion', '0.3', '--blur', '3'],
    # A group of 2 images and 3 markers 6 m away, sharing nothing with the rest.
    'disconnected': ['--preset', 'ring', '--seed', '13', '--images', '8', '--disconnected', '2'],
}
#: The solve against the truth, in the object's component (frames coincide: the same anchor). Loose enough for 480 × 360
#: renders of 30–70 mm tags; the metric thresholds of #189 are test_solve.py's.
MARKER_MM = 1.0
#: A marker the solve reports as `marker-single-view`.
SINGLE_VIEW_MM = 5.0
CAMERA_MM = 3.0


class Scene:
    def __init__(self, base: Path, name: str):
        self.dir = base / name
        args = [a if a != 'VIEWPOINTS' else str(_write(base / 'viewpoints.json', VIEWPOINTS)) for a in CASES[name]]
        assert main(['synth', *args, *COMMON, '--out', str(self.dir / 'scene'), '--handover', str(self.dir / 'handover')]) == 0
        self.truth = read_session(self.dir / 'scene' / 'session.json')
        # The handover (cfcal synth --handover): photos, an inventory and the camera. Nothing else of the truth goes in.
        self.photos = self.dir / 'handover' / 'photos'
        self.inventory = self.dir / 'handover' / 'inventory.json'
        self.camera = self.dir / 'handover' / 'camera.json'
        component = self.truth['reconstruction']['componentId']
        self.component = next(c for c in self.truth['solution']['components'] if c['id'] == component)
        self.anchor = self.component['anchor']['markerId']
        self.stl = self.dir / 'scene' / 'object.stl'
        self.dimensions = bbox_upright(meshes.load(self.stl).vertices)[0]

    def run(self, work: Path, *extra: str) -> int:
        """`cfcal run` as the one command of #230: no camera flag (auto), no size flag."""
        return main(['run', str(self.photos), '--inventory', str(self.inventory), '-o', str(work),
                     '--anchor', str(self.anchor), '--ground-anchor', '--holdout', '2', *extra])

    def expect(self) -> list[str]:
        return [a for axis, size in zip('xyz', self.dimensions) for a in ('--expect', f'{axis}={size:.4f}')] + \
               ['--bbox-frame', 'upright']


def _write(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2))
    return path


def stand_in_dense(scene: Scene, work: Path, scale_error: float = 0.0) -> Path:
    """WORK/dense/ as `cfcal dense` leaves it, from the solved session, without the engines: the true proxy as the mesh, the
    solve's cameras as the dense model, and an alignment (optionally with a scale error). README.md, "cfcal run", says so."""
    dense = work / 'dense'
    dense.mkdir()
    (dense / 'photos').symlink_to(work / 'photos', target_is_directory=True)  # cfcal dense links the photos the same way
    doc = read_session(work / 'solve.json')
    component = next(c['id'] for c in doc['solution']['components'] if c['anchor']['markerId'] == scene.anchor)
    doc['reconstruction'] = {'componentId': component, 'pipeline': []}
    shutil.copy(scene.stl, dense / 'object.stl')
    _write(dense / 'session.json', doc)
    fake_dense(dense / 'session.json', scale_error=scale_error)
    doc = json.loads((dense / 'session.json').read_text())
    doc.setdefault('extensions', {})['cfcal.dense'] = {'mode': 'stand-in', 'validateModel': 'model'}
    (dense / 'object.stl').unlink()  # mesh-clean writes the cleaned object here
    _write(dense / 'session.json', doc)
    return dense


def solve_errors(scene: Scene, solved: dict) -> dict:
    """The solve's marker positions and camera centres against the truth, in the object's component."""
    truth = scene.truth['solution']
    tid = scene.component['id']
    sid = next(c['id'] for c in solved['solution']['components'] if c['anchor']['markerId'] == scene.anchor)
    true_markers = {p['markerId']: Pose.from_json(p['worldFromMarker']).t for p in truth['markerPoses'] if p['componentId'] == tid}
    true_cams = {p['imageId']: Pose.from_json(p['worldFromCamera']).t for p in truth['cameraPoses'] if p['componentId'] == tid}
    markers = {p['markerId']: np.linalg.norm(Pose.from_json(p['worldFromMarker']).t - true_markers[p['markerId']])
               for p in solved['solution']['markerPoses'] if p['componentId'] == sid and p['markerId'] in true_markers}
    cams = {p['imageId']: np.linalg.norm(Pose.from_json(p['worldFromCamera']).t - true_cams[p['imageId']])
            for p in solved['solution']['cameraPoses'] if p['componentId'] == sid and p['imageId'] in true_cams}
    return {'markers': markers, 'cameras': cams, 'trueMarkers': set(true_markers), 'trueImages': set(true_cams)}


#: In the mixed-sizes case, these photos are handed over at twice the size (the same frame scaled, as a messenger's "HD"
#: photos are): nearest-neighbour ×2, which INTER_AREA ×0.5 undoes exactly.
DOUBLED = ('IMG_0002.png', 'IMG_0005.png')


def double(path: Path) -> None:
    import cv2
    pixels = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    cv2.imwrite(str(path), cv2.resize(pixels, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))


@pytest.fixture(autouse=True)
def no_saved_profiles(tmp_path, monkeypatch):
    """--camera auto looks for saved profiles: none here, whatever the machine's own store holds."""
    monkeypatch.setenv('CFCAL_PROFILE_DIR', str(tmp_path / 'no-profiles'))


@pytest.fixture(scope='module')
def scenes(tmp_path_factory):
    base = tmp_path_factory.mktemp('run')
    out = {name: Scene(base, name) for name in CASES}
    for name in DOUBLED:
        double(out['mixed-sizes'].photos / name)
    return out


# --- the chain, case by case ------------------------------------------------------------------------------------------


@needs_gate
@pytest.mark.parametrize('case', list(CASES))
def test_synthetic_scene_through_cfcal_run_to_a_bundle(scenes, tmp_path, capsys, case):
    scene = scenes[case]
    work = tmp_path / 'work'
    extra = ['--allow-disconnected'] if case == 'disconnected' else []

    # detect → solve, with every gate on, and no camera or size flag.
    assert scene.run(work, '--until', 'solve', *extra) == 0, capsys.readouterr().err
    detected, solved = read_session(work / 'detect.json'), read_session(work / 'solve.json')
    assert validate(detected) == [] and validate(solved) == []
    # --camera auto: no profile, no board, so the EXIF estimate, self-calibrated in the solve, and said so.
    log = json.loads((work / 'run.json').read_text())
    assert log['camera']['mode'] == 'exif-estimate' and log['camera']['how'] == 'auto'
    assert 'not calibrated: EXIF estimate' in log['camera']['reason']
    assert '--refine-intrinsics' in next(s for s in log['steps'] if s['step'] == 'solve')['argv']
    assert [c['source'] for c in solved['cameras']] == ['self']
    assert len(detected['cameras']) == 1  # one camera for every photo, the doubled ones too
    if case == 'mixed-sizes':
        resaved = log['harmonised']['resaved']
        assert sorted(r['file'] for r in resaved) == sorted(DOUBLED) and all(r['factor'] == 0.5 for r in resaved)
        assert detected['extensions']['cfcal.run']['harmonised']['resaved'] == resaved
        assert all(i['file'].startswith('harmonised/') for i in detected['images'])
    else:
        assert log['harmonised'] is None and [s['step'] for s in log['steps']] == ['detect', 'solve']
    errors = solve_errors(scene, solved)
    # Every marker and image of the object's component is posed, and close to the truth.
    assert set(errors['markers']) == errors['trueMarkers']
    assert set(errors['cameras']) == errors['trueImages']
    # A marker seen in one image only rests on that view: the solve must say so, and it is held to a looser bound.
    single = {i['marker']['markerId'] for i in solved['solution']['issues'] if i['code'] == 'marker-single-view'}
    assert max(e for m, e in errors['markers'].items() if m not in single) < MARKER_MM, errors['markers']
    assert all(errors['markers'][m] < SINGLE_VIEW_MM for m in single), errors['markers']
    assert max(errors['cameras'].values()) < CAMERA_MM, errors['cameras']
    if case == 'mixed-sizes':
        assert len({m['sizeMm'] for m in scene.truth['markers']}) >= 3
    if case == 'noisy-occluded':
        flags = [f for o in detected['extensions']['cfcal.detect']['observations'] for f in o['flags']]
        assert 'occluded' in flags  # covered tags are found and set aside, not trusted
    if case == 'disconnected':
        assert len(solved['solution']['components']) == 2
        assert any(i['code'] == 'disconnected-components' for i in solved['solution']['issues'])

    # The dense step's stand-in, then mesh-clean → validate → bundle.
    stand_in_dense(scene, work)
    bundle = tmp_path / 'bundle'
    code = scene.run(work, '--from', 'mesh-clean', *scene.expect(), '--name', f'synthetic-{case}', '--bundle-out', str(bundle))
    out = capsys.readouterr()
    assert code == 0, out.err
    validated = read_session(work / 'dense' / 'validated.json')
    checks = {c['id']: c for c in validated['validation']['checks']}
    assert validated['extensions']['cfcal.validate']['verdict'] == 'pass'
    for check in REQUIRED + ('bbox', 'bbox-x', 'bbox-y', 'bbox-z'):
        assert checks[check]['status'] == 'pass', checks[check]
    # Against the truth: the scale is the markers' (no Sim3 scale error), the size is the true proxy's, the alignment exact.
    assert abs(checks['marker-edge-length']['value']) < 0.1  # %
    assert checks['bbox']['value'] < 0.01  # mm
    assert checks['alignment']['value'] < 1e-3
    # The stand-in triangulated no feature tracks, so the dense model's own reprojection is honestly unknown.
    assert checks['reprojection-dense']['status'] == 'not_checked'
    # The bundle: the validated STL byte for byte, the reduced session (no observations), the report.
    files = sorted(p.name for p in bundle.iterdir())
    name = f'synthetic-{case}'
    assert files == [f'{name}.calibration.json', f'{name}.stl', f'{name}.validation.md']
    assert (bundle / f'{name}.stl').read_bytes() == (work / 'dense' / 'object.stl').read_bytes()
    reduced = read_session(bundle / f'{name}.calibration.json')
    assert 'observations' not in reduced and reduced['provenance'][-1]['step'] == 'bundle'
    assert [p['step'] for p in reduced['provenance']][-5:] == ['detect', 'solve', 'mesh-clean', 'validate', 'bundle']
    assert '**PASS' in (bundle / f'{name}.validation.md').read_text()
    log = json.loads((work / 'run.json').read_text())
    assert [s['step'] for s in log['steps']] == ['mesh-clean', 'validate', 'bundle', 'markers', 'preview', 'report']
    assert log['stopped'] is None
    report = (work / 'report.md').read_text()
    assert '**Verdict: PASS**' in report and 'not calibrated: EXIF estimate' in report
    assert ('**Re-saved**: 2 photo(s)' in report) == (case == 'mixed-sizes')
    # #235: the per-tag summary, in the session (solve.json), in run.json and in the report.
    summary = read_session(work / 'solve.json')['extensions']['cfcal.markers']
    assert summary['source'] == 'solve' and summary['markers']
    assert log['markers']['counts'] == summary['counts'] and log['markers']['session'] == 'solve.json'
    assert '## Markers to reprint' in report


# --- the gates --------------------------------------------------------------------------------------------------------


def test_disconnected_components_stop_the_run(scenes, tmp_path, capsys):
    scene = scenes['disconnected']
    work = tmp_path / 'work'
    assert scene.run(work) == 4
    err = capsys.readouterr().err
    assert 'STOPPED at solve: Disconnected components' in err and '--allow-disconnected' in err
    log = json.loads((work / 'run.json').read_text())
    assert [s['step'] for s in log['steps']] == ['detect', 'solve', 'markers', 'preview', 'report'] and log['stopped']['step'] == 'solve'
    assert not (work / 'dense').exists()
    assert '**Verdict: STOPPED at solve**' in (work / 'report.md').read_text()
    # The per-tag summary is written after a stop too, from the solve that stopped (#235).
    assert 'cfcal run: markers:' in err and '## Markers to reprint' in (work / 'report.md').read_text()
    assert read_session(work / 'solve.json')['extensions']['cfcal.markers']['source'] == 'solve'


@needs_gate
def test_a_scale_error_stops_at_validate_and_nothing_is_bundled(scenes, tmp_path, capsys):
    scene = scenes['varied-viewpoints']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'solve') == 0
    stand_in_dense(scene, work, scale_error=0.01)
    bundle = tmp_path / 'bundle'
    code = scene.run(work, '--from', 'mesh-clean', *scene.expect(), '--name', 'synthetic-scaled', '--bundle-out', str(bundle))
    err = capsys.readouterr().err
    assert code == 1
    assert 'STOPPED at validate: Validation FAILED' in err
    for check in ('marker-edge-length', 'bbox', 'alignment'):
        assert check in err.split('FAILED')[1].split('Report')[0]
    assert not bundle.exists()
    checks = {c['id']: c for c in read_session(work / 'dense' / 'validated.json')['validation']['checks']}
    assert checks['marker-edge-length']['value'] == pytest.approx(1.0, abs=0.1)  # the +1 % put in


@needs_gate
def test_without_a_dense_step_the_run_stops_incomplete(scenes, tmp_path, capsys):
    scene = scenes['mixed-sizes']
    work = tmp_path / 'work'
    code = scene.run(work, '--mesh', str(scene.stl), *scene.expect(), '--name', 'never', '--bundle-out', str(tmp_path / 'b'))
    err = capsys.readouterr().err
    assert code == 3
    assert 'STOPPED at validate: Validation INCOMPLETE: required checks not_checked: alignment' in err
    assert not (tmp_path / 'b').exists()
    checks = {c['id']: c['status'] for c in read_session(work / 'validated.json')['validation']['checks']}
    # Everything that can be measured without a dense model passes against the truth; the alignment cannot be.
    assert checks['alignment'] == 'not_checked'
    assert all(checks[c] == 'pass' for c in REQUIRED if c != 'alignment'), checks


def test_one_camera_choice_at_most(scenes, tmp_path, capsys):
    """--camera auto is the default (#230); an explicit choice still wins, and two explicit choices are refused."""
    scene = scenes['varied-viewpoints']
    work = tmp_path / 'work'
    argv = ['run', str(scene.photos), '--inventory', str(scene.inventory), '-o', str(work)]
    assert main([*argv, '--camera', str(scene.camera), '--exif-estimate']) == 2
    assert 'choose one camera' in capsys.readouterr().err
    assert main([*argv, '--profile', 'x', '--board-photos', str(tmp_path), '--board-layout', str(tmp_path)]) == 2
    assert main([*argv, '--board-photos', str(tmp_path)]) == 2
    assert '--board-layout' in capsys.readouterr().err
    # Detected without a camera (an EXIF estimate); an explicit --camera at a resumed run cannot be had from that session.
    assert main([*argv, '--until', 'detect']) == 0
    capsys.readouterr()
    assert main([*argv, '--from', 'intrinsics', '--camera', str(scene.camera)]) == 4
    err = capsys.readouterr().err
    assert 'STOPPED at intrinsics: The camera is only an EXIF estimate, but --camera' in err and '--exif-estimate' in err
    # Resumed with auto, it is the EXIF estimate again, and the solve self-calibrates it.
    assert main([*argv, '--from', 'solve', '--until', 'solve']) == 0
    log = json.loads((work / 'run.json').read_text())
    assert log['camera']['mode'] == 'exif-estimate' and '--refine-intrinsics' in log['steps'][0]['argv']


def test_run_refuses_to_overwrite_without_force(scenes, tmp_path, capsys):
    scene = scenes['mixed-sizes']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'detect') == 0
    assert scene.run(work, '--until', 'detect') == 2
    assert 'STOPPED at detect' in capsys.readouterr().err
    assert scene.run(work, '--until', 'detect', '--force') == 0


@pytest.mark.parametrize('bad', [['--expect', 'x=thirty'], ['--tolerance', 'reprojection=-1'], ['--crop', '0,0,0,1,1']])
def test_bad_subcommand_values_are_refused_before_anything_runs(scenes, tmp_path, capsys, bad):
    """--expect, --tolerance and --crop are checked by the subcommands' own parsers when `run` starts: a typo must not stop the
    chain after the dense step (PR #208 review)."""
    scene = scenes['mixed-sizes']
    work = tmp_path / 'work'
    with pytest.raises(SystemExit) as error:
        scene.run(work, *bad)
    assert error.value.code == 2
    assert bad[0] in capsys.readouterr().err
    assert not (work / 'detect.json').exists() and not (work / 'run.json').exists()


def test_valid_subcommand_values_are_passed_on_unchanged():
    from cfcal.cli import parser
    args = parser().parse_args(['run', 'p', '--inventory', 'i', '-o', 'w', '--expect', 'x=34±0.2', '--expect', 'z=50',
                                '--tolerance', 'reprojection=2', '--crop=-50,-50,-1,50,50,80'])
    assert args.expect == ['x=34±0.2', 'z=50'] and args.tolerance == ['reprojection=2'] and args.crop == '-50,-50,-1,50,50,80'


def test_a_crop_box_starting_with_a_minus_parses_in_both_forms():
    """`--crop -50,…` (two tokens) reads as `--crop=-50,…`: argparse alone would take the box for an option (#194 review)."""
    from cfcal.cli import join_number_lists, parser
    box = '-50,-50,-1,50,50,80'
    assert join_number_lists(['run', 'p', '--crop', box, '-o', 'w']) == ['run', 'p', f'--crop={box}', '-o', 'w']
    assert join_number_lists(['mesh-clean', '--crop', '1,2,3,4,5,6']) == ['mesh-clean', '--crop', '1,2,3,4,5,6']
    assert join_number_lists(['x', '--', '--crop', box]) == ['x', '--', '--crop', box]
    for argv in (['mesh-clean', 's', '-o', 'o', '--stl', 'x.stl'], ['validate', 's', '-o', 'o'],
                 ['run', 'p', '--inventory', 'i', '-o', 'w']):
        assert parser().parse_args(join_number_lists([*argv, '--crop', box])).crop is not None


@needs_gate
@pytest.mark.parametrize('form', ['joined', 'two-tokens'])
def test_a_crop_box_starting_with_a_minus_reaches_mesh_clean_and_validate(scenes, tmp_path, capsys, form):
    """World boxes usually start below zero: `run` takes them as `--crop=…` or `--crop …` and hands them on as one --crop=...
    token, which the subcommands accept."""
    scene = scenes['mixed-sizes']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'solve') == 0, capsys.readouterr().err
    stand_in_dense(scene, work)
    vertices = meshes.load(scene.stl).vertices
    low, high = vertices.min(axis=0) - 5, vertices.max(axis=0) + 5
    low[0] = min(low[0], -1.0)
    crop = ','.join(f'{v:.3f}' for v in (*low, *high))
    assert crop.startswith('-')
    flag = [f'--crop={crop}'] if form == 'joined' else ['--crop', crop]
    code = scene.run(work, '--from', 'mesh-clean', '--until', 'validate', *flag, *scene.expect())
    assert code == 0, capsys.readouterr().err
    log = json.loads((work / 'run.json').read_text())
    assert [(s['step'], s['exit']) for s in log['steps']] == [('mesh-clean', 0), ('validate', 0)]
    assert all(f'--crop={crop}' in s['argv'] for s in log['steps'])


def test_a_subcommand_rejecting_its_arguments_stops_the_run_and_is_logged(scenes, tmp_path, capsys, monkeypatch):
    """An argparse error inside a step (SystemExit) becomes a STOP recorded in run.json, not a crash with no log."""
    import cfcal.cli
    real = cfcal.cli.main

    def main_rejecting_solve(argv=None):
        if argv and argv[0] == 'solve':
            raise SystemExit(2)
        return real(argv)
    monkeypatch.setattr(cfcal.cli, 'main', main_rejecting_solve)
    scene = scenes['varied-viewpoints']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'solve') == 2
    assert 'STOPPED at solve: cfcal solve rejected its arguments' in capsys.readouterr().err
    log = json.loads((work / 'run.json').read_text())
    assert [(s['step'], s['exit']) for s in log['steps']] == [('detect', 0), ('solve', 2)]
    assert log['stopped']['step'] == 'solve' and log['stopped']['exit'] == 2


def test_run_only_calls_the_subcommands(scenes, tmp_path, monkeypatch):
    """Every step is `cfcal.cli.main` with the subcommand's own arguments, which run.json records: the chain is reproducible
    by hand, command by command."""
    import cfcal.cli
    calls = []
    real = cfcal.cli.main
    monkeypatch.setattr(cfcal.cli, 'main', lambda argv=None: calls.append(list(argv)) or real(argv))
    scene = scenes['varied-viewpoints']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'solve') == 0
    assert [c[0] for c in calls] == ['detect', 'solve']
    log = json.loads((work / 'run.json').read_text())
    assert [s['argv'] for s in log['steps']] == calls
    assert calls[1] == ['solve', str((work / 'detect.json').resolve()), '-o', str((work / 'solve.json').resolve()),
                        '--anchor', str(scene.anchor), '--ground-anchor', '--refine-intrinsics']


def test_a_resumed_run_takes_the_support_plane_from_the_solved_session(scenes, tmp_path, capsys):
    """--from mesh-clean without --ground-anchor repeated still removes the support plane: the solve recorded it
    (solution.gauge.ground), and that is what mesh-clean measures it from (PR #208 review)."""
    scene = scenes['mixed-sizes']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'solve') == 0, capsys.readouterr().err  # solved with --ground-anchor
    stand_in_dense(scene, work)
    base = ['run', str(scene.photos), '--inventory', str(scene.inventory), '-o', str(work), '--camera', str(scene.camera)]
    assert main([*base, '--from', 'mesh-clean', '--until', 'mesh-clean']) == 0, capsys.readouterr().err
    log = json.loads((work / 'run.json').read_text())
    assert log['steps'][0]['step'] == 'mesh-clean'
    assert '--remove-support' in log['steps'][0]['argv'] and '--cap-support' in log['steps'][0]['argv']


def test_ground_anchor_on_resume_must_match_the_solve(scenes, tmp_path, capsys):
    scene = scenes['mixed-sizes']
    work = tmp_path / 'work'
    base = ['run', str(scene.photos), '--inventory', str(scene.inventory), '-o', str(work), '--camera', str(scene.camera),
            '--anchor', str(scene.anchor)]
    assert main([*base, '--until', 'solve']) == 0, capsys.readouterr().err  # without --ground-anchor
    stand_in_dense(scene, work)
    capsys.readouterr()
    assert main([*base, '--from', 'mesh-clean', '--until', 'mesh-clean', '--ground-anchor']) == 4
    err = capsys.readouterr().err
    assert 'STOPPED at mesh-clean: --ground-anchor was given, but session.json was not solved with it' in err
    assert '--from solve --force' in err
    # Without it, mesh-clean fits the support plane to the mesh (#226); the stand-in holds the object alone, with no support
    # round it, so the run stops there and says how to give the plane.
    assert main([*base, '--from', 'mesh-clean', '--until', 'mesh-clean']) == 2
    err = capsys.readouterr().err
    assert 'mesh-clean fits the support plane to the mesh' in err
    assert 'The support plane could not be found in the mesh' in err and '--support-z' in err
    log = json.loads((work / 'run.json').read_text())
    assert '--remove-support' in log['steps'][0]['argv'] and '--support-z' not in log['steps'][0]['argv']


def test_photos_are_linked_into_the_work_directory(scenes, tmp_path):
    scene = scenes['varied-viewpoints']
    work = tmp_path / 'work'
    assert scene.run(work, '--until', 'detect') == 0
    assert (work / 'photos').is_symlink() and (work / 'photos').resolve() == scene.photos.resolve()
    doc = read_session(work / 'detect.json')
    assert all(i['file'].startswith('photos/') for i in doc['images'])


# --- markers at mixed heights and angles, none on the support (#226) --------------------------------------------------

#: The Calibration page's layout: cards propped at 10–40° round the object and raised on blocks, none flat on the table. The
#: blocks are smaller than the object, so the largest piece left after the cleanup is the object.
MIXED_HEIGHTS = {'markers': [{'layout': 'propped', 'count': 6, 'sizesMm': [40, 50, 60], 'radiusMm': [110, 250],
                              'tiltDeg': [10, 40]},
                             {'layout': 'raised', 'count': 3, 'sizesMm': [30], 'radiusMm': [130, 250], 'heightMm': [15, 35],
                              'maxTiltDeg': 15}],
                 'object': {'shape': 'box', 'sizeMm': [80, 60, 60]}, 'cameras': {'count': 10}, 'sceneMesh': {'write': True}}


@needs_gate
def test_markers_at_mixed_heights_need_no_ground_anchor_nor_support_height(tmp_path, capsys):
    """Photos → detect → solve without --ground-anchor → the dense stand-in (the whole scene: table, object, blocks and cards,
    spec.sceneMesh) → mesh-clean with no --support-z and no crop → validate PASS with the box's size within tolerance."""
    spec = _write(tmp_path / 'spec.json', MIXED_HEIGHTS)
    scene_dir, handover = tmp_path / 'scene', tmp_path / 'handover'
    assert main(['synth', '--preset', 'ring', '--seed', '7', '--spec', str(spec), *COMMON, '--out', str(scene_dir),
                 '--handover', str(handover)]) == 0
    truth = read_session(scene_dir / 'session.json')
    assert truth['solution']['gauge']['ground'] == 'none'
    anchor = truth['solution']['components'][0]['anchor']['markerId']
    work = tmp_path / 'work'
    base = ['run', str(handover / 'photos'), '--inventory', str(handover / 'inventory.json'), '-o', str(work),
            '--camera', str(handover / 'camera.json'), '--anchor', str(anchor), '--holdout', '2']
    assert main([*base, '--until', 'solve']) == 0, capsys.readouterr().err
    assert read_session(work / 'solve.json')['solution']['gauge']['ground'] == 'none'

    dense = work / 'dense'
    dense.mkdir()
    (dense / 'photos').symlink_to(work / 'photos', target_is_directory=True)
    doc = read_session(work / 'solve.json')
    doc['reconstruction'] = {'componentId': 0, 'pipeline': []}
    shutil.copy(scene_dir / 'scene.stl', dense / 'object.stl')  # the whole scene is what the dense step returns
    _write(dense / 'session.json', doc)
    fake_dense(dense / 'session.json')
    doc = json.loads((dense / 'session.json').read_text())
    doc.setdefault('extensions', {})['cfcal.dense'] = {'mode': 'stand-in', 'validateModel': 'model'}
    (dense / 'object.stl').unlink()
    _write(dense / 'session.json', doc)

    x, y, z = MIXED_HEIGHTS['object']['sizeMm']
    expect = ['--expect', f'x={max(x, y)}', '--expect', f'y={min(x, y)}', '--expect', f'z={z}', '--bbox-frame', 'upright']
    code = main([*base, '--from', 'mesh-clean', '--until', 'validate', *expect])
    out = capsys.readouterr()
    assert code == 0, out.err
    assert 'mesh-clean fits the support plane to the mesh' in out.err
    log = json.loads((work / 'run.json').read_text())
    argv = log['steps'][0]['argv']
    assert '--remove-support' in argv and '--support-z' not in argv and not any(a.startswith('--crop') for a in argv)
    cleaned = read_session(dense / 'cleaned.json')
    gauge = cleaned['solution']['gauge']
    assert gauge['ground'] == 'fitted-support-plane' and gauge['support']['planar']
    assert gauge['support']['tiltFromWorldZDeg'] > 5  # the anchor is a propped card: world z is not up
    validated = read_session(dense / 'validated.json')
    checks = {c['id']: c for c in validated['validation']['checks']}
    assert validated['extensions']['cfcal.validate']['verdict'] == 'pass'
    for check in REQUIRED + ('bbox', 'bbox-x', 'bbox-y', 'bbox-z'):
        assert checks[check]['status'] == 'pass', checks[check]
    assert meshes.load(dense / 'object.stl').is_watertight
