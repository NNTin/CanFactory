"""#190's done-when, with the real engines: opt-in, never in CI (the engines are not there; #181, question 3).

    CFCAL_DENSE_INTEGRATION=1 ao-heavy .data/calibration-tools/bin/python -m pytest -m integration tools/calibration -s

It renders a textured-proxy synth scene, runs `cfcal detect` (with the scene's known camera) and `cfcal solve`, then
`cfcal dense` twice: option A (SfM + Sim3) and fallback B (`--fixed-poses`). Each must give
- the alignment scale (A) within 0.5 % of the scale the true camera centres give;
- every triangulated marker's mean edge within 0.5 % of its printed size;
- the proxy's bounding box within 1 % or 1 mm on each measured face.
The measured numbers and the runtimes are printed and written to $CFCAL_DENSE_REPORT (default: the test's tmp dir).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cfcal.dense.engines import DEFAULT_PREFIX
from cfcal.session import read_session
from dense_eval import proxy_bbox, true_scale

ROOT = Path(__file__).resolve().parents[1]
PREFIX = Path(os.environ.get('CFCAL_ENGINES_PREFIX', DEFAULT_PREFIX))

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get('CFCAL_DENSE_INTEGRATION') != '1', reason='opt-in: set CFCAL_DENSE_INTEGRATION=1'),
    pytest.mark.skipif(not (PREFIX / 'bin' / 'colmap').is_file() or not (PREFIX / 'bin' / 'DensifyPointCloud').is_file(),
                       reason=f'COLMAP and OpenMVS are not installed in {PREFIX} (README.md, "Engines")'),
]

#: A ring of 24 cameras 0.3–0.5 m out, in a band of heights, round the textured box (60 × 45 × 50 mm) of the `ring` preset,
#: at 960 × 720: the proxy is about 150–200 px across, as in photos framed on the object.
SPEC = {'image': {'width': 960, 'height': 720}, 'camera': {'focalPx': 960},
        'cameras': {'count': 24, 'radiusMm': [300, 380], 'heightMm': [160, 380], 'jitterMm': 0, 'rollDeg': 8, 'arcDeg': 360,
                    'targetMm': [0, 0, 20]},
        'render': {'supersample': 3, 'quietCells': 2}}
SEED = 7
SCALE_TOLERANCE = 0.005
EDGE_TOLERANCE = 0.005


def _cfcal(*args, cwd=ROOT) -> subprocess.CompletedProcess:
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join(filter(None, [str(ROOT), os.environ.get('PYTHONPATH')]))}
    run = subprocess.run([sys.executable, '-m', 'cfcal', *map(str, args)], capture_output=True, text=True, cwd=cwd, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    return run


@pytest.fixture(scope='module')
def scene(tmp_path_factory):
    base = tmp_path_factory.mktemp('dense')
    (base / 'spec.json').write_text(json.dumps(SPEC))
    _cfcal('synth', '--preset', 'ring', '--seed', SEED, '--spec', base / 'spec.json', '--out', base / 'scene')
    truth = read_session(base / 'scene' / 'session.json')
    inventory = {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
                 'units': truth['units'], 'markers': truth['markers']}
    (base / 'inventory.json').write_text(json.dumps(inventory))
    images = sorted((base / 'scene' / 'images').glob('*.png'))
    _cfcal('detect', *images, '--inventory', base / 'inventory.json', '--camera', base / 'scene' / 'session.json',
           '-o', base / 'detected.json')
    # The truth's world frame is its anchor's; the solve is told the same anchor, so their frames coincide.
    anchor = truth['solution']['components'][0]['anchor']['markerId']
    _cfcal('solve', base / 'detected.json', '-o', base / 'solved.json', '--anchor', anchor, '--ground-anchor')
    report_path = Path(os.environ.get('CFCAL_DENSE_REPORT', base / 'report.json'))
    report = {'scene': {'preset': 'ring', 'seed': SEED, 'spec': SPEC, 'images': len(images)}}
    yield base, truth, report
    report_path.write_text(json.dumps(report, indent=2))
    print(f'\nreport: {report_path}\n' + json.dumps(report, indent=2))


def _dense(base: Path, name: str, *extra) -> tuple[Path, dict, float]:
    work = base / name
    start = time.monotonic()
    # Relative paths from the scene's directory, as a user types them (review of #206: the engines run with the work
    # directory as their cwd, so nothing derived from it may stay relative).
    run = _cfcal('dense', 'solved.json', '--images', 'scene/images', '-o', name, *extra, cwd=base)
    print(run.stdout)
    return work, read_session(work / 'session.json'), time.monotonic() - start


def _judge(report: dict, key: str, work: Path, doc: dict, truth: dict, base: Path, seconds: float) -> list[str]:
    ext = doc['extensions']['cfcal.dense']
    check = ext['markerCheck']
    bbox = proxy_bbox(work / doc['reconstruction']['mesh']['file'], truth, base / 'scene' / 'object.stl')
    entry = {'seconds': round(seconds, 1), 'engineSeconds': {s['tool']: s['seconds'] for s in ext['runtime']['steps']},
             'alignment': doc['reconstruction']['alignment'], 'sparse': ext['sparse'],
             'markerEdges': {'markers': check['markers'], 'medianRel': check.get('edgeRelErrorMedian'),
                             'maxAbsRel': check.get('edgeRelErrorMaxAbs'), 'solutionRmsMm': check.get('solutionRmsMm'),
                             'perMarker': {r['markerId']: r['edgeRelError'] for r in check['results']}},
             'mesh': {'triangles': doc['reconstruction']['mesh']['triangles'], 'proxy': bbox},
             'pipeline': [p['tool'] + ' ' + p.get('version', '') for p in doc['reconstruction']['pipeline'][:1]]}
    failures = []
    if key == 'A':
        scale = ext['alignment']['scale']
        truth_scale = true_scale(work, ext, truth)
        entry['scale'] = {'fitted': scale, 'truth': truth_scale, 'rel': scale / truth_scale - 1,
                          'inliers': ext['alignment']['inliers'], 'shared': ext['alignment']['sharedImages'],
                          'rmsMm': ext['alignment']['rmsMm']}
        if abs(scale / truth_scale - 1) > SCALE_TOLERANCE:
            failures.append(f'A: scale {scale / truth_scale - 1:+.4%} from the truth')
    report[key] = entry
    if check['markers'] < 4:
        failures.append(f'{key}: only {check["markers"]} markers triangulated')
    if check.get('edgeRelErrorMaxAbs', 1) > EDGE_TOLERANCE:
        failures.append(f'{key}: a marker edge is {check["edgeRelErrorMaxAbs"]:.4%} off')
    if not bbox.get('faces'):
        failures.append(f'{key}: no proxy faces in the mesh')
    else:
        for face, (error, tolerance) in bbox['errorsMm'].items():
            if abs(error) > tolerance:
                failures.append(f'{key}: proxy bbox {face} {error:+.2f} mm (tolerance {tolerance:.2f})')
    return failures


def test_option_a_sfm_aligned_by_sim3(scene):
    base, truth, report = scene
    work, doc, seconds = _dense(base, 'option-a')
    assert doc['reconstruction']['alignment']['method'] == 'sim3-camera-centres'
    assert doc['reconstruction']['mesh']['frame'] == 'world' and doc['reconstruction']['mesh']['units'] == 'mm'
    assert doc['provenance'][-1]['step'] == 'dense'
    failures = _judge(report, 'A', work, doc, truth, base, seconds)
    assert not failures, failures


def test_fallback_b_fixed_poses(scene):
    base, truth, report = scene
    work, doc, seconds = _dense(base, 'fallback-b', '--fixed-poses')
    assert doc['reconstruction']['alignment']['method'] == 'fixed-marker-triangulation'
    assert doc['extensions']['cfcal.dense']['mode'] == 'fixed-poses'
    failures = _judge(report, 'B', work, doc, truth, base, seconds)
    assert not failures, failures
