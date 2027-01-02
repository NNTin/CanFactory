"""#213: weak-pose cameras must not dominate the alignment, and fallback B's alignment is not_checked.

The first real-photo trial (25 photos of a figurine among 18 tags) had one photo whose pose rested on one tag: σ|t| 37 mm,
residual 37 mm, the alignment RMS 8.28 mm with it and 3.81 mm without; and its median camera σ (2.7–4.1 mm) was above the
alignment tolerance (2.52 mm). The photos are private, so a synth scene reproduces both: a ring of 12 cameras at 640 × 480
with one camera's observations cut to its smallest tag, solved by cfcal solve. The dense model stands in for COLMAP's, which
is independent of the marker solve: the true camera centres (with 0.2 mm of SfM noise) in a model frame of its own.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

from cfcal.cli import main
from cfcal.dense import Options as DenseOptions
from cfcal.dense import fit_world_from_model, pose_screen
from cfcal.dense.sim3 import ransac_sim3
from cfcal.posesigma import NEAR_TOLERANCE_SHARE, OUTLIER_FACTOR, camera_sigmas, screen
from cfcal.session import read_session
from cfcal.solve import solve
from cfcal.transforms import Pose
from cfcal.validation import REQUIRED, alignment, required_checks, verdict
from cfcal.validation.frames import Frame, View, solution_frame
from cfcal.validation.tolerances import Tolerances
from dense_helpers import fake_dense, fixture
from solve_helpers import scene, strip

WEAK = 'IMG_0003'
MODEL_SCALE = 1 / 37.0
MODEL_T = np.array([50.0, -20.0, 10.0])


def weak_scene(corner_noise_px: float, seed: int = 1) -> tuple[dict, dict]:
    """(the solved session with WEAK cut to one tag, image id → the dense model's camera centre)."""
    truth = scene('ring', seed, observations={'render': False, 'cornerNoisePx': corner_noise_px}, cameras={'count': 12})
    doc = strip(truth)
    smallest = min((o for o in doc['observations'] if o['imageId'] == WEAK), key=lambda o: o['edgePx'])
    doc['observations'] = [o for o in doc['observations'] if o['imageId'] != WEAK or o is smallest]
    solve(doc)
    synth = truth['extensions']['cfcal.synth']
    scene_marker = {m['markerId']: Pose.from_json(m['sceneFromMarker']) for m in synth['markers']}
    scene_camera = {i['imageId']: Pose.from_json(i['sceneFromCamera']) for i in synth['images']}
    world_from_scene = scene_marker[doc['solution']['components'][0]['anchor']['markerId']].inverse()
    rng = np.random.default_rng(0)
    model = {p['imageId']: ((world_from_scene @ scene_camera[p['imageId']]).t + rng.normal(0, 0.2, 3) - MODEL_T) * MODEL_SCALE
             for p in doc['solution']['cameraPoses']}
    return doc, model


def dense_alignment(doc: dict, model: dict, screened: bool = True) -> tuple[Frame, dict]:
    """What cfcal dense (option A) records, and the dense model's cameras mapped into the world (validate's --model frame)."""
    poses = {v.image_id: v.world_from_camera for v in solution_frame(doc, 0).views.values()}
    fit, fitted, _, _ = fit_world_from_model(model, poses, pose_screen(doc, 0, poses) if screened else None, DenseOptions())
    solution = solution_frame(doc, 0)
    views = {i: View(i, solution.views[i].camera, Pose(np.eye(3), fit.sim3.apply(c[None])[0])) for i, c in model.items()}
    record = {'method': 'sim3-camera-centres', 'rmsMm': fit.rms, 'count': int(fit.inliers.sum())}
    doc['reconstruction'] = {'componentId': 0, 'alignment': record}
    return Frame('model', 'the stand-in dense model', views), {'fitted': fitted, 'fit': fit}


@pytest.fixture(scope='module')
def well_posed():
    """Corner noise 0.25 px: every camera but WEAK is placed within the tolerance (median σ|t| 1.5 mm against 2.17 mm)."""
    return weak_scene(0.25)


@pytest.fixture(scope='module')
def poorly_posed():
    """Corner noise 0.5 px: the real trial's case, the median camera σ above the tolerance."""
    return weak_scene(0.5)


def test_the_scene_reproduces_a_single_marker_camera(well_posed):
    doc, _ = well_posed
    assert any(i['code'] == 'image-single-marker' and i.get('imageId') == WEAK for i in doc['solution']['issues'])
    sigmas = camera_sigmas(doc, 0)
    others = [s for i, s in sigmas.items() if i != WEAK]
    assert sigmas[WEAK] > 5 * max(others)


def test_a_single_marker_camera_no_longer_dominates_alignment(well_posed):
    doc, model = well_posed
    frame, dense = dense_alignment(doc, model)
    assert WEAK not in dense['fitted']  # out of the Sim3 fit
    check, details = alignment(doc, 0, frame, Tolerances())
    weak = details['poseSigma']['weakPoseImages']
    assert list(weak) == [WEAK] and weak[WEAK]['sigmaMm'] > check['tolerance']
    # Measured with it, the all-camera RMS is several times the well-posed cameras' and fails; without it, it passes.
    assert details['allCamerasRmsMm'] > check['tolerance'] > check['value']
    assert details['allCamerasRmsMm'] > 3 * check['value']
    assert check['status'] == 'pass', check['message']
    assert details['count'] == 11 and WEAK in check['message'] and 'weak solve pose' in check['message']
    assert not details['poseSigma']['exceedsTolerance']
    # The weak camera's own error is reported, not hidden.
    assert weak[WEAK]['errorMm'] > check['tolerance']


def test_the_weak_camera_is_reported_in_the_dense_report(well_posed):
    doc, model = well_posed
    poses = {v.image_id: v.world_from_camera for v in solution_frame(doc, 0).views.values()}
    weak_screen = pose_screen(doc, 0, poses)
    assert set(weak_screen.weak) == {WEAK}
    record = weak_screen.to_json()
    assert record['weakPoseImages'][WEAK]['sigmaMm'] > record['toleranceMm'] and record['screened']


def test_pose_sigma_above_the_tolerance_says_so_and_fails(poorly_posed):
    doc, model = poorly_posed
    frame, _ = dense_alignment(doc, model)
    check, details = alignment(doc, 0, frame, Tolerances())
    assert details['poseSigma']['exceedsTolerance']
    assert details['poseSigma']['medianSigmaMm'] > check['tolerance']
    assert 'SOLVE POSE UNCERTAINTY EXCEEDS THE ALIGNMENT TOLERANCE' in check['message']
    assert 'Improve the poses' in check['message'] and 'bigger or closer markers' in check['message']
    # The tolerance is not loosened to the poses' uncertainty: 0.5 % of the spread, and a fail.
    assert check['tolerance'] == pytest.approx(0.005 * details['cameraSpreadMm'], rel=1e-3)
    assert check['status'] == 'fail'
    # The single-marker camera is still left out (far above the others), so the RMS stays meaningful.
    assert WEAK in details['poseSigma']['weakPoseImages'] and details['count'] == 11


def test_the_weighted_fit_is_no_worse_than_the_plain_one(well_posed):
    doc, model = well_posed
    _, plain = dense_alignment(doc, model, screened=False)
    _, weighted = dense_alignment(doc, model)
    # Model units are 1/37 mm; the true scale is 37.
    assert abs(weighted['fit'].sim3.scale * MODEL_SCALE - 1) <= abs(plain['fit'].sim3.scale * MODEL_SCALE - 1) + 1e-4


# --- the screen's rules --------------------------------------------------------------------------------------------------


def test_screen_rules():
    tight = screen({'a': 0.5, 'b': 0.6, 'c': 3.0, 'd': None}, tolerance_mm=2.0)
    assert set(tight.weak) == {'c', 'd'} and not tight.exceeds_tolerance and tight.limit_mm == 2.0
    loose = screen({'a': 3.0, 'b': 3.5, 'c': 4.0, 'd': 37.0}, tolerance_mm=2.5)
    assert set(loose.weak) == {'d'} and loose.exceeds_tolerance and loose.limit_mm == pytest.approx(3 * 3.75)
    none = screen({'a': None, 'b': None}, tolerance_mm=2.0)
    assert not none.weak and not none.screened and 'no camera pose σ' in none.message()
    assert tight.weight('a') == pytest.approx(4.0) and none.weight('a') == 1.0


def trial_2_sigmas() -> dict[str, float]:
    """The second real-photo trial's R1 (#233): 24 ordinary cameras round a median σ|t| of 2.34 mm, 9 of them at 2.53–2.89 mm
    (just above the 2.51 mm tolerance), and p14, the one-tag photo, at 29 mm."""
    below = np.linspace(1.9, 2.34, 15)
    above = np.linspace(2.53, 2.89, 9)
    sigmas = {f'p{k:02d}': float(s) for k, s in enumerate([*below, *above], start=1) if k != 14}
    sigmas['p25'] = 2.34
    sigmas['p14'] = 29.0
    return sigmas


TRIAL_2_TOLERANCE = 2.51


def test_a_lone_one_tag_camera_is_still_screened_near_the_tolerance():
    s = screen(trial_2_sigmas(), TRIAL_2_TOLERANCE)
    assert 'p14' in s.weak and s.limit_mm == pytest.approx(OUTLIER_FACTOR * s.median_mm)
    assert 'median' in s.weak['p14']


def test_ordinary_cameras_just_above_the_tolerance_are_not_screened_wholesale():
    """#233: relative to the median, the 9 ordinary cameras at 2.53–2.89 mm stay in and are judged; only p14 is left out."""
    sigmas = trial_2_sigmas()
    s = screen(sigmas, TRIAL_2_TOLERANCE)
    assert sum(1 for v in sigmas.values() if TRIAL_2_TOLERANCE < v < 3) == 9
    assert set(s.weak) == {'p14'}
    assert not s.exceeds_tolerance and s.to_json()['weakAboveMm'] > 2.89


def test_the_pose_uncertainty_is_named_near_the_tolerance():
    s = screen(trial_2_sigmas(), TRIAL_2_TOLERANCE)
    assert s.median_mm / TRIAL_2_TOLERANCE > NEAR_TOLERANCE_SHARE and s.near_tolerance and not s.exceeds_tolerance
    text = s.message()
    assert 'SOLVE POSE UNCERTAINTY NEAR THE ALIGNMENT TOLERANCE' in text and 'EXCEEDS' not in text
    assert 'cfcal intrinsics board' in text and 'bigger or closer markers' in text
    assert s.to_json()['nearTolerance'] is True and s.to_json()['nearToleranceShare'] == NEAR_TOLERANCE_SHARE
    # Well within the tolerance it says nothing of the kind; above it, the stronger message replaces it.
    calm = screen({'a': 1.0, 'b': 1.1, 'c': 1.2}, tolerance_mm=2.5)
    assert not calm.near_tolerance and 'POSE UNCERTAINTY' not in calm.message()
    over = screen({'a': 3.0, 'b': 3.1, 'c': 3.2}, tolerance_mm=2.5)
    assert over.exceeds_tolerance and not over.near_tolerance and 'NEAR' not in over.message()


def test_alignment_near_the_tolerance_keeps_the_ordinary_cameras_and_names_the_cause(well_posed):
    """The solved scene with the tolerance at 1.07 × its median camera σ|t| (the trial's 93 %): only the one-tag camera is
    left out, the check keeps the other 11, and its message names the pose uncertainty whatever its verdict."""
    doc, model = well_posed
    frame, _ = dense_alignment(doc, model)
    median = float(np.median([s for s in camera_sigmas(doc, 0).values() if s is not None]))
    tight = round(median / 0.93, 4)
    others = [s for i, s in camera_sigmas(doc, 0).items() if i != WEAK]
    assert any(s > tight for s in others)  # a screen on the tolerance alone would leave these out
    check, details = alignment(doc, 0, frame, Tolerances({'alignment': tight}))
    assert check['tolerance'] == pytest.approx(tight)
    assert list(details['poseSigma']['weakPoseImages']) == [WEAK] and details['count'] == 11
    assert details['poseSigma']['nearTolerance'] and not details['poseSigma']['exceedsTolerance']
    assert 'SOLVE POSE UNCERTAINTY NEAR THE ALIGNMENT TOLERANCE' in check['message']


def test_an_undetermined_camera_weighs_less_than_every_placed_one():
    # The weak fallback fits the weak cameras too: a covariance-singular camera (no σ) must not outweigh 2–4 mm ones.
    s = screen({'a': 2.0, 'b': 3.0, 'c': 4.0, 'd': None}, tolerance_mm=1.0)
    assert 'd' in s.weak
    assert s.weight('d') < min(s.weight(i) for i in 'abc')
    assert s.weight('d') == pytest.approx(1 / (3 * 4.0) ** 2)
    zero = screen({'a': 0.0, 'b': 0.5}, tolerance_mm=1.0)
    assert zero.weight('a') == pytest.approx(zero.weight('b')) == pytest.approx(4.0)


# --- fallback B ---------------------------------------------------------------------------------------------------------


def fixed_poses(doc: dict) -> dict:
    doc['reconstruction'] = {'componentId': 0, 'alignment': {'method': 'fixed-marker-triangulation', 'rmsMm': 0.0, 'count': 6,
                                                             'worldFromModel': {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0], 'scale': 1.0}}}
    return doc


def test_fallback_b_reports_alignment_not_checked(well_posed):
    doc = fixed_poses(json.loads(json.dumps(well_posed[0])))
    frame = solution_frame(doc, 0)  # B's model cameras are the solve's: the comparison would be 0 mm by construction
    check, details = alignment(doc, 0, Frame('model', 'B', frame.views), Tolerances())
    assert check['status'] == 'not_checked' and 'value' not in check
    assert 'compare them with themselves' in check['message'] and 'reprojection-dense' in check['message']
    assert details == {'method': 'fixed-marker-triangulation'}


def test_fallback_b_requires_reprojection_dense_instead():
    doc = fixed_poses({})
    required = required_checks(doc)
    assert 'alignment' not in required and 'reprojection-dense' in required
    assert required_checks({'reconstruction': {'alignment': {'method': 'sim3-camera-centres'}}}) == REQUIRED
    passing = [{'id': r, 'status': 'pass'} for r in required] + [{'id': 'alignment', 'status': 'not_checked'}]
    assert verdict(passing, required) == 'pass'
    assert verdict(passing[1:], required) == 'incomplete'  # reprojection-dense not run: never a pass under B


def test_fallback_b_through_the_cli(tmp_path):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    doc = json.loads(session.read_text())
    doc['reconstruction']['alignment']['method'] = 'fixed-marker-triangulation'
    session.write_text(json.dumps(doc))
    main(['validate', str(session), '-o', str(tmp_path / 'out.json'), '--holdout', '1', '--model', str(model)])
    out = read_session(tmp_path / 'out.json')
    checks = {c['id']: c for c in out['validation']['checks']}
    assert checks['alignment']['status'] == 'not_checked'
    details = out['extensions']['cfcal.validate']
    assert 'reprojection-dense' in details['required'] and 'alignment' not in details['required']
    report = (tmp_path / 'out.validation.md').read_text()
    assert '| `alignment` | *not checked* |' in report and report.count('| yes |') == len(details['required'])


def test_an_undetermined_camera_cannot_pull_the_fit():
    # The weak fallback: fewer than 3 cameras are well placed, so every camera is fitted, weighted by 1/σ². Cameras a and b
    # (σ|t| 2 and 3 mm) and c (40 mm: weak, far above 3 × the median) sit exactly where the model puts them; d, covariance
    # singular (no σ, weak), is 1.5 mm off, inside the RANSAC threshold (2 mm). Before #219's review fix d weighed 1, far
    # above a's 0.25, and pulled the Sim3; now it weighs less than any placed camera.
    rng = np.random.default_rng(3)
    world = {i: rng.uniform(-300, 300, 3) for i in 'abcd'}
    model = {i: (c - MODEL_T) * MODEL_SCALE for i, c in world.items()}
    poses = {i: Pose(np.eye(3), world[i] + (np.array([1.5, 0, 0]) if i == 'd' else 0)) for i in world}
    weak_screen = screen({'a': 2.0, 'b': 3.0, 'c': 40.0, 'd': None}, tolerance_mm=1.0)
    assert set(weak_screen.weak) == {'c', 'd'}
    assert weak_screen.weight('d') < min(weak_screen.weight(i) for i in 'abc')
    fit, fitted, fallback, _ = fit_world_from_model(model, poses, weak_screen, DenseOptions(align_threshold_mm=2.0))
    assert fallback and fitted == list('abcd') and fit.inliers.all()

    def worst(sim3):
        return max(float(np.linalg.norm(sim3.apply(model[i][None])[0] - world[i])) for i in 'abc')

    # d at weight 1 (the old behaviour) against the others' 1/σ².
    old = ransac_sim3([model[i] for i in 'abcd'], [poses[i].t for i in 'abcd'], 2.0,
                      weights=[0.25, 1 / 9, 1 / 1600, 1.0])
    assert worst(fit.sim3) < 0.2 * worst(old.sim3), (worst(fit.sim3), worst(old.sim3))


def test_the_incomplete_hint_under_fallback_b_names_reprojection_dense():
    from cfcal.commands.run import incomplete_hint
    hint = incomplete_hint(['reprojection-dense'])
    assert 'reprojection-dense' in hint and 'fallback B' in hint and 'for alignment' not in hint
    assert 'for alignment' in incomplete_hint(['alignment']) and 'npm ci' in incomplete_hint(['alignment', 'mesh-integrity'])
