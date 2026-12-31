"""#194's end-to-end regression with the real engines: opt-in, never in CI (COLMAP and OpenMVS are not there; #181, question 3).

    CFCAL_DENSE_INTEGRATION=1 PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m pytest -m integration \\
      tools/calibration/tests/test_run_integration.py -s

The scene is #190's integration scene (`ring`, seed 7: a textured 60 × 45 × 50 mm box among 8 tags of 40–60 mm, 24 cameras
at 960 × 720), handed over as a user would (photos, inventory, camera). One `cfcal run` goes from the photos to the bundle:
detect → solve → dense (option A) → mesh-clean → validate → bundle, with the true box's size as `--expect`. Every check is
asserted, and the numbers and runtimes are written to $CFCAL_RUN_REPORT (default: the test's tmp dir). About 25 minutes on the
NUC's two threads, most of it DensifyPointCloud.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from cfcal import meshes
from cfcal.cli import main
from cfcal.session import read_session
from cfcal.validation import REQUIRED
from cfcal.validation.geometry import bbox_upright
from test_dense_integration import PREFIX, SEED, SPEC

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get('CFCAL_DENSE_INTEGRATION') != '1', reason='opt-in: set CFCAL_DENSE_INTEGRATION=1'),
    pytest.mark.skipif(not (PREFIX / 'bin' / 'colmap').is_file() or not (PREFIX / 'bin' / 'DensifyPointCloud').is_file(),
                       reason=f'COLMAP and OpenMVS are not installed in {PREFIX} (README.md, "Engines")'),
]


def test_photos_to_bundle_with_the_engines(tmp_path):
    base = tmp_path
    (base / 'spec.json').write_text(json.dumps(SPEC))
    started = time.monotonic()
    assert main(['synth', '--preset', 'ring', '--seed', str(SEED), '--spec', str(base / 'spec.json'), '--out', str(base / 'scene')]) == 0
    truth = read_session(base / 'scene' / 'session.json')
    (base / 'inventory.json').write_text(json.dumps({
        'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
        'units': truth['units'], 'markers': truth['markers']}))
    (base / 'camera.json').write_text(json.dumps(truth['cameras'][0]))
    anchor = truth['solution']['components'][0]['anchor']['markerId']
    size = bbox_upright(meshes.load(base / 'scene' / 'object.stl').vertices)[0]
    expect = [a for axis, v in zip('xyz', size) for a in ('--expect', f'{axis}={v:.4f}')]
    rendered = time.monotonic() - started

    work, bundle = base / 'work', base / 'bundle'
    code = main(['run', str(base / 'scene' / 'images'), '--inventory', str(base / 'inventory.json'), '-o', str(work),
                 '--camera', str(base / 'camera.json'), '--anchor', str(anchor), '--ground-anchor', *expect,
                 '--bbox-frame', 'upright', '--name', 'synthetic-ring-box', '--bundle-out', str(bundle)])
    seconds = time.monotonic() - started - rendered

    validated = read_session(work / 'dense' / 'validated.json')
    checks = {c['id']: c for c in validated['validation']['checks']}
    dense = read_session(work / 'dense' / 'session.json')['extensions']['cfcal.dense']
    report = {
        'scene': {'preset': 'ring', 'seed': SEED, 'spec': SPEC, 'images': len(truth['images']), 'trueSizeMm': [round(float(v), 4) for v in size]},
        'exit': code, 'verdict': validated['extensions']['cfcal.validate']['verdict'],
        'checks': {k: {f: c[f] for f in ('status', 'value', 'tolerance', 'unit') if f in c} for k, c in checks.items()},
        'dense': {'alignment': dense['alignment'] if 'alignment' in dense else None, 'sparse': dense['sparse'],
                  'markerCheck': {k: dense['markerCheck'].get(k) for k in ('markers', 'edgeRelErrorMedian', 'edgeRelErrorMaxAbs', 'solutionRmsMm')},
                  'runtime': {s['tool']: s['seconds'] for s in dense['runtime']['steps']}},
        'seconds': {'render': round(rendered, 1), 'run': round(seconds, 1)},
        'log': json.loads((work / 'run.json').read_text()),
    }
    path = Path(os.environ.get('CFCAL_RUN_REPORT', base / 'run-report.json'))
    path.write_text(json.dumps(report, indent=2))
    print(f'\nreport: {path}\n' + json.dumps({k: v for k, v in report.items() if k != 'log'}, indent=2))

    assert code == 0, report['log']['stopped']
    assert report['verdict'] == 'pass'
    for check in REQUIRED + ('reprojection-dense', 'bbox', 'bbox-x', 'bbox-y', 'bbox-z'):
        assert checks[check]['status'] == 'pass', checks[check]
    assert sorted(p.name for p in bundle.iterdir()) == ['synthetic-ring-box.calibration.json', 'synthetic-ring-box.stl',
                                                        'synthetic-ring-box.validation.md']
