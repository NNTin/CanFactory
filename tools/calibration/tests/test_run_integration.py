"""#194's end-to-end regression with the real engines: opt-in, never in CI (COLMAP and OpenMVS are not there; #181, question 3).

    CFCAL_DENSE_INTEGRATION=1 PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m pytest -m integration \\
      tools/calibration/tests/test_run_integration.py -s

Exactly docs/calibration-workflow.md's rehearsal: #190's integration scene (`ring`, seed 7: a textured 60 × 45 × 50 mm box
among 8 tags of 40–60 mm, 24 cameras at 960 × 720) written with `cfcal synth --handover`, then one `cfcal run` from the
handover (photos, inventory, camera) with the box's 60 × 45 × 50 mm as `--expect`.

The recorded result, which this test pins (owner decision on #194): the scale is right and the size is not. Every scale,
alignment, reprojection, integrity and completeness check passes, and the bounding-box checks fail: mesh-clean leaves a skirt
where the dense surface meets the table (4–5 mm in x and y), and above it the surface noise of about 0.35 mm/px reads the box
0.5–1.4 mm large, over the owner's ±0.3 mm. So `cfcal run` stops at validate (FAIL) and nothing is bundled. A change that makes
the size pass must update this test and the doc's "Expected" together. The numbers and runtimes go to $CFCAL_RUN_REPORT
(default: the test's tmp dir). About 22 minutes on the NUC's two threads, most of it DensifyPointCloud.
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
    assert main(['synth', '--preset', 'ring', '--seed', str(SEED), '--spec', str(base / 'spec.json'), '--out', str(base / 'truth'),
                 '--handover', str(base / 'handover')]) == 0
    truth = read_session(base / 'truth' / 'session.json')
    size = bbox_upright(meshes.load(base / 'truth' / 'object.stl').vertices)[0]
    assert [round(float(v), 3) for v in size] == [60, 45, 50]  # the doc's reference dimensions
    rendered = time.monotonic() - started

    work, bundle, h = base / 'work', base / 'bundle', base / 'handover'
    # The doc's command, word for word apart from the paths.
    code = main(['run', str(h / 'photos'), '--inventory', str(h / 'inventory.json'), '-o', str(work),
                 '--camera', str(h / 'camera.json'), '--ground-anchor',
                 '--expect', 'x=60', '--expect', 'y=45', '--expect', 'z=50', '--bbox-frame', 'upright',
                 '--name', 'synthetic-ring-box', '--bundle-out', str(bundle)])
    seconds = time.monotonic() - started - rendered

    validated = read_session(work / 'dense' / 'validated.json')
    checks = {c['id']: c for c in validated['validation']['checks']}
    dense = read_session(work / 'dense' / 'session.json')['extensions']['cfcal.dense']
    report = {
        'scene': {'preset': 'ring', 'seed': SEED, 'spec': SPEC, 'images': len(truth['images']), 'trueSizeMm': [round(float(v), 4) for v in size]},
        'measuredSizeMm': validated['extensions']['cfcal.validate']['bbox']['sizeMm'],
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

    # Every check but the size passes: the frame is metric and the mesh is closed and covered.
    for check in REQUIRED + ('reprojection-dense',):
        assert checks[check]['status'] == 'pass', checks[check]
    assert abs(checks['marker-edge-length']['value']) < 0.1  # %, against the true sizes
    # The size fails, honestly, and the run stops there: no bundle.
    for check in ('bbox', 'bbox-x', 'bbox-y', 'bbox-z'):
        assert checks[check]['status'] == 'fail', checks[check]
    x, y, z = report['measuredSizeMm']
    assert 61 < x < 66 and 46 < y < 52 and 50.3 < z < 51.5, report['measuredSizeMm']  # the skirt and the surface bias
    assert report['verdict'] == 'fail' and code == 1
    assert report['log']['stopped']['step'] == 'validate' and 'Validation FAILED: bbox' in report['log']['stopped']['reason']
    assert not bundle.exists()
