"""#194's end-to-end regression with the real engines, and #209's at phone resolution: opt-in, never in CI (COLMAP and OpenMVS
are not there; #181, question 3).

    CFCAL_DENSE_INTEGRATION=1 PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m pytest -m integration \\
      tools/calibration/tests/test_run_integration.py -s [-k phone | -k rehearsal | -k stepped]

docs/calibration-workflow.md's rehearsal: #190's integration scene (`ring`, seed 7: a textured object among 8 tags of
40–60 mm, 24 cameras) written with `cfcal synth --handover`, then one `cfcal run` from the handover (photos, inventory,
camera) with the object's 60 × 45 × 50 mm as `--expect`:

- `test_phone_resolution_*`: the box at a phone main camera's 4032 × 3024 and f = 3030 px (about 67° across, the `phone`
  preset's lens), run with the workflow's downscaling for phone photos (`--max-image-size 2000 --dense-max-image-size
  2000`). #209's done-when: every check passes, the size included, and the part is bundled. Then the same scene's dense step
  again with `--refine` (OpenMVS RefineMesh, opt-in since #209), which pins RefineMesh's bias as a FAIL: if a future OpenMVS
  or option change makes the refined mesh pass, this test says so, and the default can be reconsidered.
- `test_phone_resolution_stepped`: not a box (#209: do not overfit to it): a 60 × 45 × 30 mm base with a 30 × 27 × 20 mm
  block on it, set off towards one end (synth's `stepped` shape), through the same chain. Every check passes.
- `test_rehearsal_at_960x720`: the doc's command at 960 × 720 (f = 960 px), unrefined. Every check passes.

What #209 changed: #194 found the size failing by 3–5 mm with every scale check passing. mesh-clean now cuts the skirt where
the surface meets the table (`--remove-skirt`), validate measures the size from planes fitted to the faces (the raw extremes
of the vertices are kept in the details), and the dense mesh is ReconstructMesh's, not RefineMesh's. A change that moves a
result must update this test and the doc's "Expected" together. The numbers and runtimes go to $CFCAL_RUN_REPORT (a path:
`<name>-` is prefixed to its file name per scene; default: each test's tmp dir). About 2 hours on the NUC's two threads.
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
from cfcal.validation.tolerances import length_tolerance_mm
from test_dense_integration import PREFIX, SEED, SPEC

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get('CFCAL_DENSE_INTEGRATION') != '1', reason='opt-in: set CFCAL_DENSE_INTEGRATION=1'),
    pytest.mark.skipif(not (PREFIX / 'bin' / 'colmap').is_file() or not (PREFIX / 'bin' / 'DensifyPointCloud').is_file(),
                       reason=f'COLMAP and OpenMVS are not installed in {PREFIX} (README.md, "Engines")'),
]

#: The same scene and cameras at a phone's resolution and lens, at supersample 2 (four rays per pixel, 48.8 M per image, the
#: renderer's limit): at supersample 1 the tags' edges alias, and the detector flags nearly every tag occluded.
PHONE_SPEC = {**SPEC, 'image': {'width': 4032, 'height': 3024}, 'camera': {'focalPx': 3030},
              'render': {'supersample': 2, 'quietCells': 2}}
STEPPED_SPEC = {**PHONE_SPEC, 'object': {'shape': 'stepped', 'sizeMm': [60, 45, 50]}}
PHONE_DOWNSCALE = ['--max-image-size', '2000', '--dense-max-image-size', '2000']
REFERENCE = (60, 45, 50)


def _render(base: Path, spec: dict) -> float:
    base.mkdir(parents=True, exist_ok=True)
    (base / 'spec.json').write_text(json.dumps(spec))
    started = time.monotonic()
    assert main(['synth', '--preset', 'ring', '--seed', str(SEED), '--spec', str(base / 'spec.json'), '--out', str(base / 'truth'),
                 '--handover', str(base / 'handover')]) == 0
    size = bbox_upright(meshes.load(base / 'truth' / 'object.stl').vertices)[0]
    assert [round(float(v), 3) for v in size] == list(REFERENCE)  # the doc's reference dimensions
    return time.monotonic() - started


def _run(base: Path, extra: list[str], name: str, rendered: float) -> dict:
    work, bundle, h = base / 'work', base / f'bundle-{name}', base / 'handover'
    started = time.monotonic()
    # The doc's command, word for word apart from the paths (and the phone's downscaling).
    code = main(['run', str(h / 'photos'), '--inventory', str(h / 'inventory.json'), '-o', str(work),
                 '--camera', str(h / 'camera.json'), '--ground-anchor', *extra,
                 '--expect', 'x=60', '--expect', 'y=45', '--expect', 'z=50', '--bbox-frame', 'upright',
                 '--name', 'synthetic-ring-box', '--bundle-out', str(bundle)])
    seconds = time.monotonic() - started

    validated = read_session(work / 'dense' / 'validated.json')
    checks = {c['id']: c for c in validated['validation']['checks']}
    dense = read_session(work / 'dense' / 'session.json')['extensions']['cfcal.dense']
    cleaned = read_session(work / 'dense' / 'cleaned.json')['extensions']['cfcal.mesh-clean']
    bbox = validated['extensions']['cfcal.validate']['bbox']
    skirt = next((op for op in cleaned['operations'] if op['op'] == 'remove-skirt'), None)
    report = {
        'scene': {'preset': 'ring', 'seed': SEED, 'spec': json.loads((base / 'spec.json').read_text()),
                  'images': len(read_session(base / 'truth' / 'session.json')['images'])},
        'flags': extra, 'measuredSizeMm': bbox['sizeMm'], 'rawSizeMm': bbox['rawSizeMm'], 'how': [a['how'] for a in bbox['axes']],
        'skirt': {k: skirt.get(k) for k in ('summary', 'cutHeightMm', 'skirtWidthMm')} if skirt else None,
        'exit': code, 'verdict': validated['extensions']['cfcal.validate']['verdict'],
        'checks': {k: {f: c[f] for f in ('status', 'value', 'tolerance', 'unit') if f in c} for k, c in checks.items()},
        'dense': {'alignment': dense['alignment'] if 'alignment' in dense else None, 'sparse': dense['sparse'],
                  'markerCheck': {k: dense['markerCheck'].get(k) for k in ('markers', 'edgeRelErrorMedian', 'edgeRelErrorMaxAbs', 'solutionRmsMm')},
                  'runtime': {s['tool']: s['seconds'] for s in dense['runtime']['steps']}},
        'seconds': {'render': round(rendered, 1), 'run': round(seconds, 1)},
        'log': json.loads((work / 'run.json').read_text()),
        'bundled': (bundle / 'synthetic-ring-box.stl').is_file(),
    }
    target = os.environ.get('CFCAL_RUN_REPORT')
    path = Path(target).with_name(f'{name}-{Path(target).name}') if target else base / f'{name}-report.json'
    path.write_text(json.dumps(report, indent=2))
    print(f'\nreport: {path}\n' + json.dumps({k: v for k, v in report.items() if k != 'log'}, indent=2))
    return report


def _assert_scale_and_integrity(report: dict) -> None:
    checks = report['checks']
    for check in REQUIRED + ('reprojection-dense',):
        assert checks[check]['status'] == 'pass', (check, checks[check])
    assert abs(checks['marker-edge-length']['value']) < 0.1  # %, against the true sizes


def _assert_measured(report: dict) -> None:
    """Every check passes: the frame is metric, the mesh is closed and covered, and its size is the object's."""
    _assert_scale_and_integrity(report)
    checks = report['checks']
    for axis, reference in zip('xyz', REFERENCE):
        check = checks[f'bbox-{axis}']
        assert check['status'] == 'pass' and abs(check['value']) <= check['tolerance'], (axis, check)
        assert check['tolerance'] == round(length_tolerance_mm(reference), 4)  # the owner's rule, never loosened
    assert checks['bbox']['status'] == 'pass'
    # The skirt was found and cut low, not the base cut away (completeness passed above).
    assert report['skirt'] and 0 < report['skirt']['cutHeightMm'] <= 5, report['skirt']
    assert report['verdict'] == 'pass' and report['exit'] == 0 and report['log']['stopped'] is None, report['log']['stopped']
    assert report['bundled']


@pytest.fixture(scope='module')
def phone(tmp_path_factory):
    base = tmp_path_factory.mktemp('phone')
    rendered = _render(base, PHONE_SPEC)
    return base, _run(base, PHONE_DOWNSCALE, 'phone', rendered)


def test_phone_resolution_unrefined_measures_the_box(phone):
    _, report = phone
    _assert_measured(report)
    assert 'RefineMesh' not in report['dense']['runtime']
    # The raw extremes of the vertices would still have read large: the fitted faces measure the size, not the outliers.
    assert report['rawSizeMm'][0] - REFERENCE[0] > 0.3, report['rawSizeMm']


def test_phone_resolution_refined_mesh_is_biased(phone, tmp_path):
    """RefineMesh (`--refine`) on the same scene: the frame is as good, the size is not. #209 measured 60.95 × 45.78 × 51.61 mm
    (the dense points and ReconstructMesh's mesh: 59.95 × 44.92 × 50.04): RefineMesh decimates the mesh first, and with the
    phone's wider view mostly table, the box keeps about 1250 faces of about 5 mm, which the refinement inflates and rounds.
    This pins the FAIL; when it passes, revisit the default (README.md, "RefineMesh")."""
    base, _ = phone
    report = _run(base, [*PHONE_DOWNSCALE, '--refine', '--from', 'dense', '--force'], 'phone-refined', 0.0)
    assert 'RefineMesh' in report['dense']['runtime']
    _assert_scale_and_integrity(report)
    assert report['checks']['bbox']['status'] == 'fail' and report['verdict'] == 'fail' and report['exit'] == 1
    assert report['log']['stopped']['step'] == 'validate' and not report['bundled']
    # Oversize, by more than the tolerance, on at least one axis.
    assert max(report['checks'][f'bbox-{a}']['value'] for a in 'xyz') > 0.3, report['measuredSizeMm']


def test_phone_resolution_stepped(tmp_path):
    rendered = _render(tmp_path, STEPPED_SPEC)
    _assert_measured(_run(tmp_path, PHONE_DOWNSCALE, 'stepped', rendered))


def test_rehearsal_at_960x720(tmp_path):
    rendered = _render(tmp_path, SPEC)
    _assert_measured(_run(tmp_path, [], 'rehearsal', rendered))
