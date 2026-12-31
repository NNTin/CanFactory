"""cfcal bundle: the reconstruction bundle of a validated session (#193)."""
from __future__ import annotations

import json

from cfcal import meshes
from cfcal.cli import main
from cfcal.session import read_session, validate
from dense_helpers import fake_dense, fixture
from test_validate import RING_DIMENSIONS, needs_gate


def validated(tmp_path):
    """ring-seed-1 through the stand-in dense step and cfcal validate -o, verdict PASS (#192's exact-mesh case)."""
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    out = tmp_path / 'validated.json'
    code = main(['validate', str(session), '-o', str(out), '--holdout', '2', '--model', str(model), '--bbox-frame', 'upright',
                 *[a for d in RING_DIMENSIONS for a in ('--expect', d)]])
    assert code == 0
    return out


@needs_gate
def test_a_validated_session_becomes_a_reduced_bundle(tmp_path):
    out = tmp_path / 'references'
    assert main(['bundle', str(validated(tmp_path)), '--name', 'synthetic-box', '--out', str(out)]) == 0
    stl, session, report = (out / f'synthetic-box{s}' for s in ('.stl', '.calibration.json', '.validation.md'))
    doc = read_session(session)
    assert validate(doc) == []
    # Reduced: no observations, only cfcal validate's details; everything the validation rests on kept.
    assert 'observations' not in doc
    assert list(doc['extensions']) == ['cfcal.validate']
    for key in ('markers', 'cameras', 'images', 'solution', 'reconstruction', 'validation', 'provenance'):
        assert key in doc, key
    assert doc['provenance'][-1]['step'] == 'bundle'
    assert '47 observations' in doc['provenance'][-1]['notes'] and 'cfcal.synth' in doc['provenance'][-1]['notes']
    # The STL is the validated mesh, renamed; the report names it and says PASS.
    assert doc['reconstruction']['mesh']['file'] == 'synthetic-box.stl'
    assert meshes.sha256(stl.read_bytes()) == doc['reconstruction']['mesh']['sha256']
    text = report.read_text()
    assert text.splitlines()[2].startswith('**PASS') and '`synthetic-box.stl`' in text
    assert session.stat().st_size < (tmp_path / 'validated.json').stat().st_size
    # An existing bundle is replaced only with --force.
    assert main(['bundle', str(tmp_path / 'validated.json'), '--name', 'synthetic-box', '--out', str(out)]) == 2
    assert main(['bundle', str(tmp_path / 'validated.json'), '--name', 'synthetic-box', '--out', str(out), '--force']) == 0


@needs_gate
def test_a_mesh_that_is_not_the_validated_one_is_refused(tmp_path):
    session = validated(tmp_path)
    mesh = tmp_path / read_session(session)['reconstruction']['mesh']['file']
    mesh.write_bytes(mesh.read_bytes()[:-1] + b'\x01')
    assert main(['bundle', str(session), '--name', 'box', '--out', str(tmp_path / 'references')]) == 2
    assert not (tmp_path / 'references').exists()


def test_an_incomplete_validation_is_not_bundled(tmp_path, capsys):
    out = tmp_path / 'validated.json'
    main(['validate', str(fixture('ring-seed-1', tmp_path)), '-o', str(out), '--holdout', '2'])  # no dense step: incomplete
    assert main(['bundle', str(out), '--name', 'box', '--out', str(tmp_path / 'references')]) == 1
    err = capsys.readouterr().err
    assert 'not PASS' in err and 'alignment (not_checked)' in err
    assert not (tmp_path / 'references').exists()


def test_a_failed_check_recorded_after_validate_is_caught(tmp_path, capsys):
    out = tmp_path / 'validated.json'
    main(['validate', str(fixture('ring-seed-1', tmp_path)), '-o', str(out), '--holdout', '2'])
    doc = json.loads(out.read_text())
    doc['extensions']['cfcal.validate']['verdict'] = 'pass'  # recorded as pass, but the checks say otherwise
    out.write_text(json.dumps(doc))
    assert main(['bundle', str(out), '--name', 'box', '--out', str(tmp_path / 'references')]) == 1
    assert 'INCOMPLETE' in capsys.readouterr().err


def test_an_unvalidated_session_or_a_bad_name_is_refused(tmp_path):
    session = fixture('ring-seed-1', tmp_path)
    assert main(['bundle', str(session), '--name', 'box', '--out', str(tmp_path / 'references')]) == 1
    assert main(['bundle', str(session), '--name', 'Box_1', '--out', str(tmp_path / 'references')]) == 2


@needs_gate
def test_a_pass_without_reference_dimensions_is_bundled_as_unverified(tmp_path, capsys):
    session, model = fake_dense(fixture('ring-seed-1', tmp_path))
    out = tmp_path / 'validated.json'
    assert main(['validate', str(session), '-o', str(out), '--holdout', '2', '--model', str(model)]) == 0
    capsys.readouterr()
    assert main(['bundle', str(out), '--name', 'unverified-box', '--out', str(tmp_path / 'refs')]) == 0
    err = capsys.readouterr().err
    assert 'DIMENSIONS UNVERIFIED' in err and 'may mark measured only dimensions along no axis' in err
    reduced = read_session(tmp_path / 'refs' / 'unverified-box.calibration.json')
    assert reduced['extensions']['cfcal.validate']['dimensions']['verified'] is False
    assert '**DIMENSIONS UNVERIFIED' in (tmp_path / 'refs' / 'unverified-box.validation.md').read_text()
