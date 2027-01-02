"""cfcal solve (#189): multi-view marker pose estimation and bundle adjustment at metric scale.

The scenes are #186's generator in its observations-only mode (cfcal synth, spec `observations`): a phone's main camera
(4032 × 3024, f 3030 px, its distortion), the exact projections of every marker it sees plus Gaussian corner noise of σ 0.25 px
per axis (the default noise; 2× is 0.5 px). Errors are measured after aligning on the solve's anchor: the ground truth is put
into the anchor marker's frame, which is the solve's world frame (tests/solve_helpers.py).
"""
from __future__ import annotations

import copy
import itertools
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from cfcal import THREADS
from cfcal.camera import Camera
from cfcal.markers import marker_key
from cfcal.session import read_session, validate
from cfcal.solve import Options, SolveError, correlated_advice, solve
from cfcal.solve import noise
from cfcal.solve.ba import Observation, Problem
from cfcal.solve.init import ippe
from cfcal.transforms import Pose
from solve_helpers import (DISTANCE_REL, ROTATION_DEG, TRANSLATION_MM, allowance, propped, rejection_by, scene, solve_and_compare,
                           strip, trial_like)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURES = ROOT / 'fixtures'
NOISE_2X = {'render': False, 'cornerNoisePx': 0.5, 'outliers': {'fraction': 0.2, 'shiftPx': [1, 7]}, 'maxDistanceMm': 0}


def codes(doc: dict) -> list[str]:
    return [i['code'] for i in doc['solution']['issues']]


def assert_thresholds(c, scaled: bool):
    """#189's thresholds: 0.5 mm, 0.1° per marker, 0.2 % on every inter-marker distance; `scaled` applies the tag-size and
    distance rule (solve_helpers.allowance) per marker, and to a distance the larger of its two markers'."""
    rule = {m: allowance(c.size_mm[m], c.distance_mm[m]) if scaled else 1.0 for m in c.size_mm if m in c.distance_mm}
    for m, t in c.marker_t.items():
        assert t <= TRANSLATION_MM * rule[m], f'marker {m}: {t:.3f} mm (allowed {TRANSLATION_MM * rule[m]:.3f})'
        assert c.marker_r[m] <= ROTATION_DEG * rule[m], f'marker {m}: {c.marker_r[m]:.4f}° (allowed {ROTATION_DEG * rule[m]:.4f})'
    for a, b, rel in c.distance_rel:
        assert abs(rel) <= DISTANCE_REL * max(rule[a], rule[b]), f'distance {a}–{b}: {rel:.5%}'


# --- the model ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize('square', [False, True])
def test_the_analytic_jacobian_matches_finite_differences(square):
    truth = scene('metric', 2)
    camera = Camera.from_json(truth['cameras'][0])
    sizes = {marker_key(m): m['sizeMm'] for m in truth['markers']}
    obs = [Observation(i, o['imageId'], marker_key(o), np.array(o['corners']), 0.25, 'synth')
           for i, o in enumerate(truth['observations'][:40])]
    wfc = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in truth['solution']['cameraPoses']}
    wfm = {marker_key(p): Pose.from_json(p['worldFromMarker']) for p in truth['solution']['markerPoses']}
    anchor = marker_key(truth['solution']['components'][0]['anchor'])
    free = [k for k in wfm if k != anchor]
    # Poses, intrinsics, two free scales (one of them the anchor's) and every card's twist (#227, the anchor's too, with its prior
    # rows), away from the solution.
    seen = sorted({o.marker for o in obs})
    problem = Problem(obs, {'synth': camera}, sizes, wfc, wfm, list(wfc), free, ['synth'], scale_markers=[anchor, free[0]],
                      scales={anchor: 1.01, free[0]: 0.98}, square_pixels=square,
                      twist_prior={k: 2.0 for k in seen}, twists={k: 3.0 * (-1) ** n for n, k in enumerate(seen)})
    assert anchor in problem.twist_free and problem.n_prior == len(seen)
    rng = np.random.default_rng(0)
    x = problem.initial_vector()
    poses = problem.n_params - (7 if square else 8) - 2 - len(seen)
    x[:poses] += rng.normal(0, 0.03, poses)
    J = problem.jacobian(x).toarray()
    numeric = np.zeros_like(J)
    for j in range(problem.n_params):
        h = 1e-6 * max(1.0, abs(x[j]))
        e = np.zeros_like(x)
        e[j] = h
        numeric[:, j] = (problem.residuals(x + e) - problem.residuals(x - e)) / (2 * h)
    relative = np.abs(J - numeric).max(axis=0) / (np.abs(numeric).max(axis=0) + 1e-9)
    assert relative.max() < 1e-5


def _error_model_sample(rng, n, tau, rho, s=1.0):
    sigma = 0.04 * np.sqrt(30 / (edge := rng.uniform(25, 130, n)))  # cfcal detect's σ ∝ 1/√edge
    true = np.sqrt((s * sigma) ** 2 + tau ** 2 + (rho * edge) ** 2)
    return (rng.normal(0, 1, (n, 8)) * true[:, None]) ** 2, sigma, edge


def test_the_error_model_recovers_a_floor_and_a_relative_misfit_and_ignores_outliers():
    """#212: σ_eff² = max(s², 1)·σ² + τ² + (ρ·edge)², fitted by a redescending likelihood: gross outliers pull on nothing."""
    rng = np.random.default_rng(3)
    S, sigma, edge = _error_model_sample(rng, 400, 0.15, 0.002)
    S[:40] *= 1e4  # 10 % gross outliers
    model = noise.fit(S.sum(axis=1), sigma, edge, 26.12)
    assert model.active and abs(model.tau_px / 0.15 - 1) < 0.2 and abs(model.rho / 0.002 - 1) < 0.35
    assert model.sigma([0.04], [30])[0] > 0.15  # the stated σ only grows


def test_the_error_model_stays_off_when_the_stated_sigma_explains_the_residuals():
    """Stated σ × a factor explains them: τ and ρ do not pass the likelihood-ratio test and the solve is as without them."""
    for seed in range(5):
        S, sigma, edge = _error_model_sample(np.random.default_rng(seed), 400, 0.0, 0.0, s=2.5)
        model = noise.fit(S.sum(axis=1), sigma, edge, 26.12)
        assert not model.active and abs(math.sqrt(model.s2) / 2.5 - 1) < 0.1
    assert not noise.fit(np.ones(10), np.ones(10), np.ones(10), 26.12).active  # too few to fit


# --- #189 done-when -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize('seed', [1, 2, 3])
def test_known_configuration_recovers_the_ground_truth(seed):
    """100 mm tags flat round the object, cameras 0.5–1.5 m away, default noise: under 0.5 mm and 0.1° per marker after
    aligning on the anchor, every inter-marker distance within 0.2 %."""
    truth = scene('metric', seed)
    distances = list(scene_distances(truth))
    assert 400 < min(distances) and max(distances) < 1550 and 850 < np.median(distances) < 1050
    assert {m['sizeMm'] for m in truth['markers']} == {100}
    c = solve_and_compare(truth)
    assert not validate(c.doc)
    assert_thresholds(c, scaled=False)
    sol = c.doc['solution']
    assert len(sol['components']) == 1 and sol['solver']['converged'] and sol['gauge'] == {'kind': 'anchor-marker', 'ground': 'none'}
    assert len(sol['cameraPoses']) == len(truth['images']) and len(sol['markerPoses']) == len(truth['markers'])
    anchor = sol['components'][0]['anchor']
    assert next(p for p in sol['markerPoses'] if p['markerId'] == anchor['markerId'])['worldFromMarker'] == {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}
    # The residuals are what the noise is: RMS of a corner's 2D error √2 · 0.25 px.
    assert 0.3 < sol['residuals']['rmsPx'] < 0.4
    assert 0.9 < c.doc['extensions']['cfcal.solve']['sigmaScale'] < 1.1
    # Every pose has a σ, and it is honest: the errors over σ spread with std ≈ 1. (Pooled over seeds 1–10: std 1.04, 99.1 % of
    # them within 3σ, where a Gaussian has 99.73 %; with ~190 of them per scene, one beyond 3σ is expected in 40 % of scenes.)
    assert all('sigma' in p for p in sol['cameraPoses']) and all('sigma' in p for p in sol['markerPoses'] if p['markerId'] != anchor['markerId'])
    assert_sigma_honest(c, within=0.97, limit=5.0)


def assert_sigma_honest(c, within: float, limit: float):
    z = np.abs(c.z_all)
    assert np.mean(z <= 3) >= within, f'{np.mean(z <= 3):.4f} of the errors within 3σ'
    assert z.max() < limit, f'an error of {z.max():.2f}σ'
    assert 0.6 < c.z_all.std() < 1.4, f'errors / σ spread with std {c.z_all.std():.3f}'


def scene_distances(truth):
    syn = truth['extensions']['cfcal.synth']
    markers = {m['markerId']: Pose.from_json(m['sceneFromMarker']) for m in syn['markers']}
    cameras = {i['imageId']: Pose.from_json(i['sceneFromCamera']) for i in syn['images']}
    for o in truth['observations']:
        yield float(np.linalg.norm(cameras[o['imageId']].t - markers[o['markerId']].t))


@pytest.mark.parametrize('seed', [1, 2])
def test_mixed_sizes_and_varied_viewpoints_pass_the_scaled_thresholds(seed):
    """50/100/150 mm tags flat, on boxes and tilted on stands, cameras from 0.15 to 0.9 m high and 0.4–1.7 m away."""
    truth = scene('metric-mixed', seed)
    assert {m['sizeMm'] for m in truth['markers']} == {50, 100, 150}
    layouts = {m['layout'] for m in truth['extensions']['cfcal.synth']['markers']}
    assert layouts == {'plane', 'box', 'scattered'}
    c = solve_and_compare(truth)
    assert not validate(c.doc)
    assert_thresholds(c, scaled=True)


@pytest.mark.parametrize('seed', [1, 2, 3])
def test_twice_the_noise_and_a_fifth_of_the_observations_corrupted(seed):
    """σ 0.5 px, and 20 % of the observations with one corner moved 1–7 px (a covered tag a detector missed), unflagged:
    the solve converges, rejects the gross ones, and the poses' errors stay within their reported 3σ: per axis, at least 99 %
    of them (a Gaussian has 99.73 %; pooled over seeds 1–10 it is 99.89 %, std 1.00) and none beyond 4σ."""
    truth = scene('metric', seed, observations=NOISE_2X)
    shifted = {(o['imageId'], o['markerId']): o['outlierShiftPx'] for o in truth['extensions']['cfcal.synth']['observations']}
    corrupted = sum(1 for v in shifted.values() if v > 0)
    assert 0.15 < corrupted / len(shifted) < 0.25
    c = solve_and_compare(truth)
    assert not validate(c.doc) and c.doc['solution']['solver']['converged']
    assert_sigma_honest(c, within=0.99, limit=4.0)
    rejected = {(o['imageId'], o['markerId']) for o in c.doc['extensions']['cfcal.solve']['outliers']}
    # Every shift of 3 px or more is caught (6σ on one corner); a few clean ones may go (α = 1e-3 each).
    assert all(key in rejected for key, v in shifted.items() if v >= 3)
    assert sum(1 for key in rejected if shifted[key] == 0) <= 2
    for o in c.doc['observations']:
        assert o['used'] == ((o['imageId'], o['markerId']) not in rejected)
        assert ('outlier' in o.get('flags', [])) == ((o['imageId'], o['markerId']) in rejected)


def test_rounds_that_do_not_settle_keep_the_solved_inlier_set_and_the_anchor_frame(monkeypatch):
    """With one round only, the χ² test's new inlier set is never solved. The output must keep the observations the poses
    were solved from (all but the gross-gated ones), report not-converged, and still be in the anchor's frame: the anchor
    at exactly the identity, and the poses matching the truth in that frame."""
    import cfcal.solve as solve_module
    monkeypatch.setattr(solve_module, 'MAX_ROUNDS', 1)
    c = solve_and_compare(scene('metric', 1, observations=NOISE_2X))
    sol, ext = c.doc['solution'], c.doc['extensions']['cfcal.solve']
    assert not validate(c.doc)
    assert not sol['solver']['converged'] and 'not-converged' in codes(c.doc)
    assert len(ext['rounds']) == 1
    # Only the observations the one adjustment left out (gross at the initial poses) are not used; the χ² test's
    # proposals (an untried set) are not applied.
    assert sum(1 for o in c.doc['observations'] if not o['used']) == ext['rounds'][0]['grossGated']
    anchors = {(c_['id'], c_['anchor']['markerId']) for c_ in sol['components']}
    for p in sol['markerPoses']:
        if (p['componentId'], p['markerId']) in anchors:
            assert p['worldFromMarker'] == {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}
    # Huber bounds the corrupted observations' pull, so the poses stay close to the truth in the anchor's frame.
    assert max(c.marker_t.values()) < 3 * TRANSLATION_MM and max(c.marker_r.values()) < 3 * ROTATION_DEG


def test_an_early_round_at_its_step_limit_does_not_make_a_settled_solve_not_converged(monkeypatch):
    """Round 1 adjusts from the initial poses, and its IRLS may stop at its step limit; it only proposes the inliers the next
    round re-tests and re-solves from. When the rounds settle and the last adjustments converge, the solve has converged:
    the rehearsal scene of docs/calibration-workflow.md warned not-converged for this alone (#194's fresh-verifier run)."""
    from cfcal.solve import ba
    real = ba.Problem.optimize
    calls = []

    def first_round_at_its_limit(self, loss='linear', f_scale=1.0, max_nfev=100):
        fit = real(self, loss=loss, f_scale=f_scale, max_nfev=max_nfev)
        if loss == 'huber' and max_nfev == 200:  # a round's adjustment (the initialiser's use fewer evaluations)
            calls.append(fit)
        if len(calls) == 1 and calls[0] is fit and fit is not None:
            return ba.Fit(fit.nfev, False, fit.steps)
        return fit
    monkeypatch.setattr(ba.Problem, 'optimize', first_round_at_its_limit)
    c = solve_and_compare(scene('metric', 1, observations=NOISE_2X))
    rounds = c.doc['extensions']['cfcal.solve']['rounds']
    assert len(rounds) >= 2  # the round that settled is not the first
    assert c.doc['solution']['solver']['converged'] and 'not-converged' not in codes(c.doc)


def test_a_component_whose_poses_are_not_in_its_anchors_frame_is_re_expressed_in_it(monkeypatch):
    """The output's world frame is each component's anchor's frame, with the anchor written as the identity, so the poses
    must be in that frame whatever frame the rounds left them in. (The reviewed case: rounds that end unsettled with a
    split, the new part's poses still in the old anchor's frame. Keeping the fitted set makes that split unreachable, since
    a part is placed through a bridge that then fits; this guards the invariant directly.) Here the initialisation hands
    back every component offset by a rigid transform, so its anchor is held away from the identity; on the disconnected
    scene, both components, through a single unsettled round and through the full rounds."""
    import cfcal.solve as solve_module
    from cfcal.solve.init import Initialiser
    from cfcal.transforms import rotvec_to_matrix
    offset = Pose(rotvec_to_matrix([0.3, -0.2, 0.5]), np.array([250.0, -120.0, 80.0]))
    original = Initialiser.run

    def run(self, component, anchor, start):
        ci, cm, record = original(self, component, anchor, start)
        if start is not None:  # a warm start continues from poses already in the offset frame
            return ci, cm, record
        return {k: offset @ v for k, v in ci.items()}, {k: offset @ v for k, v in cm.items()}, record

    monkeypatch.setattr(Initialiser, 'run', run)
    obs = {**NOISE_2X, 'cornerNoisePx': 0.25, 'outliers': {'fraction': 0, 'shiftPx': [1, 7]}, 'maxDistanceMm': 3000}
    truth = scene('metric', 1, observations=obs, disconnected={'markers': 3, 'images': 4, 'offsetMm': 6000, 'sizesMm': [100]})
    for rounds in (1, solve_module.MAX_ROUNDS):
        monkeypatch.setattr(solve_module, 'MAX_ROUNDS', rounds)
        c = solve_and_compare(truth)
        sol = c.doc['solution']
        assert not validate(c.doc) and len(sol['components']) == 2
        for comp in sol['components']:
            anchor = next(p for p in sol['markerPoses'] if p['markerId'] == comp['anchor']['markerId'])
            assert anchor['worldFromMarker'] == {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}
        # Every pose matches the truth in its component's anchor frame (it would be off by the offset otherwise).
        anchor_ids = {comp['anchor']['markerId'] for comp in sol['components']}
        assert set(c.marker_t) | anchor_ids == {m['id'] for m in truth['markers']}  # the helper compares all but the anchors
        assert_thresholds(c, scaled=False)
        assert max(c.camera_t.values()) < 2.0


def test_corners_the_distortion_cannot_invert_drop_that_observation_only(monkeypatch):
    """Camera.undistort raises where Newton's method does not converge (strong distortion near the frame's edge): that
    observation has no planar pose and is excluded and counted; the solve goes on."""
    from cfcal.camera import Camera
    original, calls = Camera.undistort, []

    def undistort(self, xy, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError('Undistortion did not converge: the distortion is too strong for this part of the image.')
        return original(self, xy, *args, **kwargs)

    monkeypatch.setattr(Camera, 'undistort', undistort)
    doc = strip(scene('metric', 1))
    summary = solve(doc)
    ext = doc['extensions']['cfcal.solve']
    assert not validate(doc) and doc['solution']['solver']['converged']
    assert ext['observations']['excluded'] == {'no-planar-pose': 1}
    assert ext['observations']['candidates'] == len(doc['observations']) - 1
    assert summary['inliers'] + summary['outliers'] == len(doc['observations']) - 1


def test_a_mis_sized_marker_is_flagged_at_its_scale():
    """The inventory says 100 mm; it was printed at 97: its scale factor is ~0.97, flagged, and it does not bend the rest."""
    truth = scene('metric', 1, misprinted=[{'marker': 2, 'printedMm': 97}])
    printed = next(m for m in truth['extensions']['cfcal.synth']['markers'] if 'printedMm' in m)
    assert next(m for m in truth['markers'] if m['id'] == printed['markerId'])['sizeMm'] == 100
    c = solve_and_compare(truth)
    key = f"tag36h11:{printed['markerId']}"
    pose = next(p for p in c.doc['solution']['markerPoses'] if p['markerId'] == printed['markerId'])
    assert pose['scaleFactor'] == pytest.approx(0.97, abs=0.002)
    issue = next(i for i in c.doc['solution']['issues'] if i['code'] == 'marker-scale')
    assert issue['marker']['markerId'] == printed['markerId'] and issue['severity'] == 'warning'
    assert c.doc['extensions']['cfcal.solve']['scale'][key]['flagged']
    # Only that one is flagged; the others' factors are 1 within their σ, and every pose still meets the thresholds.
    others = [p for p in c.doc['solution']['markerPoses'] if p['markerId'] != printed['markerId']]
    assert all(abs(p['scaleFactor'] - 1) < 0.002 for p in others)
    assert codes(c.doc).count('marker-scale') == 1
    assert_thresholds(c, scaled=False)


def test_a_disconnected_scene_yields_two_components_never_merged():
    obs = {**NOISE_2X, 'cornerNoisePx': 0.25, 'outliers': {'fraction': 0, 'shiftPx': [1, 7]}, 'maxDistanceMm': 3000}
    truth = scene('metric', 1, observations=obs, disconnected={'markers': 3, 'images': 4, 'offsetMm': 6000, 'sizesMm': [100]})
    assert len(truth['solution']['components']) == 2
    c = solve_and_compare(truth)
    sol = c.doc['solution']
    assert len(sol['components']) == 2 and 'disconnected-components' in codes(c.doc)
    images = [set(comp['imageIds']) for comp in sol['components']]
    markers = [{m['markerId'] for m in comp['markers']} for comp in sol['components']]
    assert not images[0] & images[1] and not markers[0] & markers[1]
    assert sorted(len(m) for m in markers) == [3, 8]
    for comp in sol['components']:  # each in its own anchor's frame
        anchor = next(p for p in sol['markerPoses'] if p['markerId'] == comp['anchor']['markerId'])
        assert anchor['componentId'] == comp['id'] and anchor['worldFromMarker'] == {'q': [1, 0, 0, 0], 'tMm': [0, 0, 0]}
    assert not any(a in markers[0] and b in markers[1] for a, b, _ in c.distance_rel)
    assert_thresholds(c, scaled=False)
    assert not validate(c.doc)


def test_the_flipped_ippe_trap_is_resolved():
    """Small tags (20–25 mm, 24–40 px) nearly facing cameras 0.65–0.9 m above them: picking each observation's lower-error
    IPPE branch is wrong for about a third of them; the multi-view solve picks right for every marker."""
    truth = scene('ippe-trap', 1)
    camera = Camera.from_json(truth['cameras'][0])
    sizes = {m['id']: m['sizeMm'] for m in truth['markers']}
    wfc = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in truth['solution']['cameraPoses']}
    wfm = {p['markerId']: Pose.from_json(p['worldFromMarker']) for p in truth['solution']['markerPoses']}
    wrong, flips = 0, []
    for o in truth['observations']:
        both = ippe(Observation(0, o['imageId'], marker_key(o), np.array(o['corners']), 0.25, 'synth'), camera, sizes[o['markerId']])
        true = wfc[o['imageId']].inverse() @ wfm[o['markerId']]
        angles = [math.degrees(math.acos(np.clip((np.trace(p.R @ true.R.T) - 1) / 2, -1, 1))) for p in both.poses]
        assert len(angles) == 2
        wrong += int(np.argmin(angles) != 0)
        flips.append(max(angles))
    assert wrong / len(truth['observations']) > 0.25  # it is a trap
    assert np.median(flips) > 20
    c = solve_and_compare(truth)
    assert max(c.marker_r.values()) < 3 < min(flips)  # every marker on the right branch: degrees off, not the flip's 20+
    assert_sigma_honest(c, within=0.99, limit=4.0)


def test_runtime_and_memory_of_a_60_image_20_marker_scene(tmp_path, capsys):
    """`cfcal solve` on 60 images and 20 markers (~890 observations), timed as its own process: wall time and peak RSS (the
    whole process: Python, numpy, scipy, OpenCV), at the two-thread budget."""
    truth = scene('large', 1)
    assert len(truth['images']) == 60 and len(truth['markers']) == 20
    (tmp_path / 'session.json').write_text(json.dumps(strip(truth)))
    # The peak RSS is the process's own VmHWM: ru_maxrss would carry over pytest's (the forking parent's) high-water mark.
    code = ('import sys; from cfcal.cli import main; rc = main(sys.argv[1:]); '
            "hwm = [l.split()[1] for l in open('/proc/self/status') if l.startswith('VmHWM')]; "
            "print('VmHWM', *hwm, file=sys.stderr); sys.exit(rc)")
    started = time.perf_counter()
    child = subprocess.Popen([sys.executable, '-c', code, 'solve', str(tmp_path / 'session.json'), '-o', str(tmp_path / 'out.json')],
                             cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    _, status, usage = os.wait4(child.pid, 0)
    seconds = time.perf_counter() - started
    child.returncode = os.waitstatus_to_exitcode(status)
    _, err = child.communicate()
    assert child.returncode == 0, err
    hwm = [line.split()[1:] for line in err.splitlines() if line.startswith('VmHWM')]
    peak_mib = round(int(hwm[0][0]) / 1024, 1) if hwm and hwm[0] else None  # kB; absent where /proc is not Linux's
    solved = read_session(tmp_path / 'out.json')
    record = {'images': 60, 'markers': 20, 'observations': len(truth['observations']), 'seconds': round(seconds, 2),
              'cpuSeconds': round(usage.ru_utime + usage.ru_stime, 2), 'peakRssMiB': peak_mib, 'threads': THREADS}
    with capsys.disabled():
        print(f'\ncfcal solve, 60 images / 20 markers: {json.dumps(record)}')
    assert len(solved['solution']['components']) == 1 and solved['solution']['solver']['converged']
    assert seconds < 180 and (peak_mib is None or peak_mib < 2048)


# --- diagnostics ------------------------------------------------------------------------------------------------------------


def _duplicate(truth: dict) -> tuple[dict, int, int]:
    """Two markers of one size given one id, as cfcal detect would report them: in an image that sees both, both are rejected
    (duplicate-in-image); elsewhere the second is reported under the first's id."""
    doc = strip(truth)
    seen: dict = {}
    for o in doc['observations']:
        seen.setdefault(o['markerId'], set()).add(o['imageId'])
    size = {m['id']: m['sizeMm'] for m in doc['markers']}
    pairs = [(a, b) for a, b in itertools.combinations(sorted(seen), 2) if size[a] == size[b]
             and len(seen[a] - seen[b]) >= 3 and len(seen[b] - seen[a]) >= 3]
    a, b = max(pairs, key=lambda p: min(len(seen[p[0]] - seen[p[1]]), len(seen[p[1]] - seen[p[0]])))
    both = seen[a] & seen[b]
    doc['observations'] = [o for o in doc['observations'] if not (o['markerId'] in (a, b) and o['imageId'] in both)]
    for o in doc['observations']:
        if o['markerId'] == b:
            o['markerId'] = a
    doc['markers'] = [m for m in doc['markers'] if m['id'] != b]
    return doc, a, b


@pytest.mark.parametrize('preset', ['metric', 'large'])
def test_one_id_on_two_physical_markers_is_reported(preset):
    truth = scene(preset, 1)
    doc, a, b = _duplicate(truth)
    only_a = {o['imageId'] for o in truth['observations'] if o['markerId'] == a} - \
             {o['imageId'] for o in truth['observations'] if o['markerId'] == b}
    only_b = {o['imageId'] for o in truth['observations'] if o['markerId'] == b} - \
             {o['imageId'] for o in truth['observations'] if o['markerId'] == a}
    solve(doc)
    assert not validate(doc)
    issue = next(i for i in doc['solution']['issues'] if i['code'] == 'duplicate-marker-id')
    assert issue['marker']['markerId'] == a and issue['severity'] == 'error'
    (dup,) = doc['extensions']['cfcal.solve']['duplicates']
    # The id stays with the physical marker seen in more images; the other one's images are reported.
    twin_images = only_b if len(only_a) >= len(only_b) else only_a
    assert {i for t in dup['twins'] for i in t['images']} == twin_images
    # The twin's views are left out; everything else is still solved, every image keeps its pose.
    assert 'image-unconstrained' not in codes(doc) and 'marker-unconstrained' not in codes(doc)
    for o in doc['observations']:
        if o['markerId'] == a and o['imageId'] in twin_images:
            assert not o['used'] and 'outlier' in o['flags']


def test_unconstrained_images_and_markers_are_reported():
    truth = scene('metric', 1)
    doc = strip(truth)
    doc['images'].append({**doc['images'][0], 'id': 'IMG_EMPTY', 'file': 'images/IMG_EMPTY.png'})
    doc['markers'].append({'family': 'tag36h11', 'id': 586, 'sizeMm': 100})
    solve(doc)
    issues = {(i['code'], i.get('imageId') or i.get('marker', {}).get('markerId')) for i in doc['solution']['issues']}
    assert ('image-not-connected', 'IMG_EMPTY') in issues and ('marker-not-observed', 586) in issues
    assert 'IMG_EMPTY' not in {p['imageId'] for p in doc['solution']['cameraPoses']}
    assert not validate(doc)


def test_a_named_anchor_and_the_ground_assumption():
    truth = scene('metric', 2)
    chosen = sorted(m['id'] for m in truth['markers'])[3]
    c = solve_and_compare(truth, Options(anchor=chosen, ground=True))
    sol = c.doc['solution']
    assert sol['components'][0]['anchor']['markerId'] == chosen and sol['gauge']['ground'] == 'anchor-on-support'
    assert_thresholds(c, scaled=False)
    with pytest.raises(SolveError, match='not in the session'):
        solve(strip(truth), Options(anchor=999 if 999 not in {m['id'] for m in truth['markers']} else 0))


def test_residual_statistics_per_observation_image_and_marker():
    truth = scene('metric', 3)
    doc = strip(truth)
    solve(doc)
    ext = doc['extensions']['cfcal.solve']
    for level in ('images', 'markers', 'components'):
        assert ext['residuals'][level] and all({'rmsPx', 'medianPx', 'p95Px', 'maxPx', 'count'} <= set(v) for v in ext['residuals'][level].values())
    assert len(ext['residuals']['observations']) == len(doc['observations'])
    overall = ext['residuals']['overall']
    assert doc['solution']['residuals'] == {k: overall[k] for k in ('rmsPx', 'p95Px', 'maxPx', 'count')}
    assert overall['count'] == 4 * sum(o['used'] for o in doc['observations'])
    assert ext['worldFrame'].startswith('Each component’s world frame is its anchor marker’s frame')
    assert 'NOT in sigma' in ext['errorBudget']['poses']


def test_refining_intrinsics_where_the_views_constrain_them():
    truth = scene('metric', 1)
    true = truth['cameras'][0]
    doc = strip(truth)
    cam = doc['cameras'][0]
    cam.update(fx=cam['fx'] * 1.02, fy=cam['fy'] * 1.02, cx=cam['cx'] + 15, cy=cam['cy'] - 10, distortion=[0, 0, 0, 0, cam['distortion'][4]])
    held = solve_and_compare(truth, doc=copy.deepcopy(doc))
    assert held.doc['extensions']['cfcal.solve']['varianceFactor'] > 4 and 'residuals-above-sigma' in codes(held.doc)
    c = solve_and_compare(truth, Options(refine_intrinsics=True), doc=doc)
    out = c.doc['cameras'][0]
    assert out['source'] == 'self' and c.doc['solution']['solver']['refinedIntrinsics']
    for k in ('fx', 'fy', 'cx', 'cy'):
        assert abs(out[k] - true[k]) <= 3 * out['stddev'][k] + 1e-6, k
    for j in range(4):
        assert abs(out['distortion'][j] - true['distortion'][j]) <= 3 * out['stddev']['distortion'][j] + 1e-6
    assert_thresholds(c, scaled=False)


#: The trial-like scene's seed for the #212 / #216 tests (solve_helpers.TRIAL_LIKE; README.md, "The error model").
TRIAL_SEED = 1


def _within_3_sigma(out: dict, true: dict):
    for k in ('fx', 'fy', 'cx', 'cy'):
        assert abs(out[k] - true[k]) <= 3 * out['stddev'][k], (k, out[k], true[k], out['stddev'][k])
    for j, k in enumerate(('k1', 'k2')):
        assert abs(out['distortion'][j] - true['distortion'][j]) <= 3 * out['stddev']['distortion'][j], k


def test_self_calibration_from_a_12_percent_wrong_focal_keeps_the_peripheral_evidence(monkeypatch):
    """#212 done-when: the first real-photo trial as a synthetic scene (the trial's distortion, a floor and twisted cards that
    the stated σ leaves out) from the 26 mm default, 12 % off. The error model recovers fx and k1, k2 within 3σ and does not
    reject the large, peripheral observations disproportionately; the stated σ alone (before #212) does, and says so."""
    truth, doc = trial_like(TRIAL_SEED)
    true = truth['cameras'][0]
    c = solve_and_compare(truth, Options(refine_intrinsics=True), doc=copy.deepcopy(doc))
    ext = c.doc['extensions']['cfcal.solve']
    out = c.doc['cameras'][0]
    assert out['source'] == 'self' and ext['errorModel']['active']
    _within_3_sigma(out, true)
    after = rejection_by(c.doc, true)
    assert after['outer'] < 2 * after['inner'] + 0.05 and after['large'] < 2 * after['small'] + 0.05, after
    assert 'outliers-correlated' not in codes(c.doc)

    monkeypatch.setattr(noise, 'fit', lambda *args, **kwargs: noise.ErrorModel())  # the stated σ and one gate, as before
    b = solve_and_compare(truth, Options(refine_intrinsics=True, square_pixels=False), doc=copy.deepcopy(doc))
    before = rejection_by(b.doc, true)
    assert before['large'] > 2 * before['small'] and before['overall'] > after['overall'], before
    assert 'outliers-correlated' in codes(b.doc)
    # #232: it ran with --refine-intrinsics, so the warning does not advise it again.
    warning = next(i for i in b.doc['solution']['issues'] if i['code'] == 'outliers-correlated')
    assert warning['message'].endswith(correlated_advice(True)) and 'solve with --refine-intrinsics' not in warning['message']


def test_outliers_correlated_advises_refine_intrinsics_only_when_it_was_not_given():
    """#232: without --refine-intrinsics the advice names it; with it (the second real-photo trial's R1) it names a board
    calibration or a saved profile instead."""
    without, refined = correlated_advice(False), correlated_advice(True)
    assert 'solve with --refine-intrinsics' in without and 'cfcal intrinsics board' in without
    assert 'solve with --refine-intrinsics' not in refined and 'already refined' in refined
    assert 'cfcal intrinsics board' in refined and 'profile' in refined


def test_self_calibration_ties_fx_and_fy_by_default():
    """#216: fx = fy (square pixels) unless --free-aspect; the tie is recorded, and on the trial-like scene it reduces σ(fx)
    and the fx error."""
    truth, doc = trial_like(TRIAL_SEED)
    true = truth['cameras'][0]
    tied = solve_and_compare(truth, Options(refine_intrinsics=True), doc=copy.deepcopy(doc))
    free = solve_and_compare(truth, Options(refine_intrinsics=True, square_pixels=False), doc=copy.deepcopy(doc))
    t, f = tied.doc['cameras'][0], free.doc['cameras'][0]
    assert t['fx'] == t['fy'] and t['stddev']['fx'] == t['stddev']['fy'] and f['fx'] != f['fy']
    assert tied.doc['solution']['solver']['squarePixels'] is True and free.doc['solution']['solver']['squarePixels'] is False
    budget = tied.doc['extensions']['cfcal.solve']['errorBudget']['intrinsics']['synth']
    assert budget['squarePixels'] is True and tied.doc['extensions']['cfcal.solve']['settings']['squarePixels'] is True
    assert t['stddev']['fx'] < f['stddev']['fx']
    assert abs(t['fx'] - true['fx']) < abs(f['fx'] - true['fx'])
    _within_3_sigma(t, true)
    assert not validate(tied.doc)


def test_intrinsics_the_views_cannot_determine_are_held_with_a_warning(tmp_path):
    """Six 480 × 360 photos of 21–38 px tags and an EXIF guess (14 % off): with fx and fy apart (--free-aspect) refining is
    refused and the guess is flagged. With fx = fy (the default, #216), one parameter fewer, the same views determine it."""
    detected = _detected(tmp_path, camera=None)
    assert detected['cameras'][0]['source'] == 'exif-estimate'
    doc = copy.deepcopy(detected)
    solve(doc, Options(refine_intrinsics=True, square_pixels=False))
    assert doc['cameras'][0]['source'] == 'exif-estimate' and not doc['solution']['solver']['refinedIntrinsics']
    assert {'intrinsics-unconstrained', 'intrinsics-estimated'} <= set(codes(doc))
    # The undone self-calibration's σ is not reported as the camera's.
    budget = doc['extensions']['cfcal.solve']['errorBudget']['intrinsics'][doc['cameras'][0]['id']]
    assert budget['selfCalibration'] == 'reverted' and not budget['refined'] and 'sigma' not in budget
    assert not validate(doc)

    tied = copy.deepcopy(detected)
    solve(tied, Options(refine_intrinsics=True))
    out, true = tied['cameras'][0], read_session(FIXTURES / 'ring-seed-1' / 'session.json')['cameras'][0]
    assert out['source'] == 'self' and out['fx'] == out['fy'] and tied['solution']['solver']['squarePixels']
    for k in ('fx', 'cx', 'cy'):
        assert abs(out[k] - true[k]) <= 3 * out['stddev'][k], k
    assert not validate(tied)


# --- cards that are not flat (#227) ----------------------------------------------------------------------------------------


def _true_twist(truth: dict) -> dict[str, float]:
    """Each card's twist as its corners show it (synth's card shape, cfcal.synth.generate.warped_corners, onto the twist mode)."""
    from cfcal.markers import TWIST
    from cfcal.synth.generate import warped_corners
    sizes = {m['id']: m['sizeMm'] for m in truth['markers']}
    return {f"tag36h11:{m['markerId']}": float(warped_corners(sizes[m['markerId']], m.get('warpMm', 0.0), m.get('bendMm', 0.0),
                                                              m.get('bendAxisDeg', 0.0))[:, 2] @ TWIST / 4)
            for m in truth['extensions']['cfcal.synth']['markers']}


def _rejected(doc: dict) -> float:
    return float(np.mean(['outlier' in o.get('flags', []) for o in doc['observations']]))


def test_flat_cards_solve_as_before():
    """#227 done-when: on flat cards the twists change nothing that matters: the same observations are rejected, every pose
    moves by a small fraction of its σ, and no card is called bent."""
    for truth in (scene('metric', 1), propped(1)):
        free = solve_and_compare(truth)
        rigid = solve_and_compare(truth, Options(rigid_cards=True))
        assert [o['used'] for o in free.doc['observations']] == [o['used'] for o in rigid.doc['observations']]
        assert 'card-not-flat' not in codes(free.doc) and not validate(free.doc)
        cards = {k: v for k, v in free.doc['extensions']['cfcal.solve']['cards'].items() if k != 'meaning'}
        assert all(abs(v['twistMm']) < 3 * v['sigmaMm'] for v in cards.values())
        poses = {p['imageId']: p for p in rigid.doc['solution']['cameraPoses']}
        for p in free.doc['solution']['cameraPoses']:
            q = poses[p['imageId']]
            shift = np.abs(np.array(p['worldFromCamera']['tMm']) - q['worldFromCamera']['tMm']) / q['sigma']['translationMm']
            assert shift.max() < 0.35, (p['imageId'], shift)
        assert free.doc['extensions']['cfcal.solve']['sigmaScale'] == pytest.approx(rigid.doc['extensions']['cfcal.solve']['sigmaScale'], rel=0.03)
        assert 'cards' not in rigid.doc['extensions']['cfcal.solve'] and rigid.doc['extensions']['cfcal.solve']['settings']['rigidCards']


@pytest.mark.parametrize('warp, bend', [(1.0, 0.0), (0.0, 2.0), (1.0, 1.0)])
def test_twisted_and_bent_cards_are_fitted_not_rejected(warp, bend):
    """#227 done-when: cards at mixed heights and angles, twisted by up to ±warp mm or bent as paper bends by up to ±bend mm
    (over 30 and 50 mm). Held flat (--rigid-cards, as before) a large part of the observations is rejected and the poses miss
    the thresholds; with each card's twist they pass, the rejections are those of flat cards, the fitted twists are the
    cards' own, and `card-not-flat` names the strongly bent ones."""
    truth = propped(1, warp, bend)
    rigid = solve_and_compare(truth, Options(rigid_cards=True))
    c = solve_and_compare(truth)
    assert not validate(c.doc) and c.doc['solution']['solver']['converged']
    assert _rejected(rigid.doc) > 0.3 and _rejected(c.doc) < 0.03, (_rejected(rigid.doc), _rejected(c.doc))
    assert_thresholds(c, scaled=True)
    true = _true_twist(truth)
    cards = {k: v for k, v in c.doc['extensions']['cfcal.solve']['cards'].items() if k != 'meaning'}
    sizes = {f"tag36h11:{m['id']}": m['sizeMm'] for m in truth['markers']}
    for key, v in cards.items():
        assert abs(v['twistMm'] - true[key]) < max(4 * v['sigmaMm'], 0.002 * sizes[key]), (key, v, true[key])
    flagged = {i['marker']['markerId'] for i in c.doc['solution']['issues'] if i['code'] == 'card-not-flat'}
    strong = {int(k.split(':')[1]) for k, w in true.items() if abs(w) > 0.02 * sizes[k] and k in cards}
    slight = {int(k.split(':')[1]) for k, w in true.items() if abs(w) < 0.005 * sizes[k]}
    assert strong and strong <= flagged and not flagged & slight, (strong, flagged, slight)
    message = next(i['message'] for i in c.doc['solution']['issues'] if i['code'] == 'card-not-flat')
    assert 'not flat' in message and 'stiffen' in message


# --- end to end through cfcal detect and the CLI ------------------------------------------------------------------------------


def _detected(tmp_path: Path, camera: Path | None) -> dict:
    fixture = FIXTURES / 'ring-seed-1'
    truth = read_session(fixture / 'session.json')
    (tmp_path / 'images').mkdir()
    for image in truth['images']:
        (tmp_path / image['file']).write_bytes((fixture / image['file']).read_bytes())
    inventory = {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
                 'units': truth['units'], 'markers': truth['markers']}
    (tmp_path / 'inventory.json').write_text(json.dumps(inventory))
    args = [sys.executable, '-m', 'cfcal', 'detect', *sorted(str(p) for p in (tmp_path / 'images').glob('*.png')),
            '--inventory', str(tmp_path / 'inventory.json'), '-o', str(tmp_path / 'session.json')]
    if camera is not None:
        args += ['--camera', str(camera)]
    subprocess.run(args, check=True, capture_output=True, cwd=ROOT)
    return read_session(tmp_path / 'session.json')


def test_end_to_end_from_rendered_photos(tmp_path):
    """#186's ring fixture through cfcal detect (with its known camera) and cfcal solve on the command line."""
    _detected(tmp_path, camera=FIXTURES / 'ring-seed-1' / 'session.json')
    run = subprocess.run([sys.executable, '-m', 'cfcal', 'solve', str(tmp_path / 'session.json'), '-o', str(tmp_path / 'solved.json'),
                          '--ground-anchor'], capture_output=True, text=True, cwd=ROOT)
    assert run.returncode == 0, run.stderr
    assert 'component(s)' in run.stdout
    solved = read_session(tmp_path / 'solved.json')
    assert solved['provenance'][-1]['step'] == 'solve' and solved['solution']['gauge']['ground'] == 'anchor-on-support'
    truth = read_session(FIXTURES / 'ring-seed-1' / 'session.json')
    doc = copy.deepcopy(solved)
    doc.pop('solution')
    c = solve_and_compare(truth, doc=doc)
    # 40–60 mm tags of 21–38 px: the detector's corners are good to ~0.03 px, so the poses are sub-mm here.
    assert max(c.marker_t.values()) < 0.5 and max(c.marker_r.values()) < 0.1
    assert max(abs(r) for _, _, r in c.distance_rel) < DISTANCE_REL
    # Solving the solved session again (its outliers are tried again) gives the same answer.
    again = subprocess.run([sys.executable, '-m', 'cfcal', 'solve', str(tmp_path / 'solved.json'), '-o', str(tmp_path / 'again.json')],
                           capture_output=True, text=True, cwd=ROOT)
    assert again.returncode == 0, again.stderr
    second = read_session(tmp_path / 'again.json')
    first_poses = {p['markerId']: Pose.from_json(p['worldFromMarker']) for p in solved['solution']['markerPoses']}
    for p in second['solution']['markerPoses']:
        assert np.abs(Pose.from_json(p['worldFromMarker']).t - first_poses[p['markerId']].t).max() < 1e-4
    bad = subprocess.run([sys.executable, '-m', 'cfcal', 'solve', str(tmp_path / 'solved.json'), '-o', str(tmp_path / 'x.json'),
                          '--anchor', '586'], capture_output=True, text=True, cwd=ROOT)
    assert bad.returncode == 2 and 'anchor' in bad.stderr and not (tmp_path / 'x.json').exists()


def test_a_single_parameter_least_squares_does_not_crash():
    """#209: scipy's LSMR trust region raises IndexError on most one-parameter problems with a sparse Jacobian (the size test
    of a held anchor marker frees only its scale); `ba.trf` sends those to the exact solver."""
    from scipy import sparse
    from cfcal.solve.ba import trf
    for seed in range(20):
        rng = np.random.default_rng(seed)
        a, b = rng.normal(size=40), rng.normal(size=40)
        fit = trf(lambda x: np.sin(a * x[0]) + b, lambda x: sparse.csr_matrix((a * np.cos(a * x[0]))[:, None]), [0.3], 60)
        assert np.isfinite(fit.x).all() and fit.cost <= 0.5 * np.sum((np.sin(a * 0.3) + b) ** 2) + 1e-12
