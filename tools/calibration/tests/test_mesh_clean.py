"""cfcal mesh-clean on a dense-looking mesh built from #186's ground truth: the object fused with the table, a marker card, a
floating speck and two small holes."""
from __future__ import annotations

import json

import numpy as np
import pytest
import trimesh

from cfcal import meshes
from cfcal.cli import main
from cfcal.session import read_session, validate
from cfcal.transforms import Pose
from dense_helpers import fixture
from test_validate import needs_gate

#: ring-seed-1's proxy: a 60 × 45 × 50 mm box.
VOLUME = 60 * 45 * 50


def dirty(tmp_path, holes: int = 2) -> tuple:
    session = fixture('ring-seed-1', tmp_path)
    doc = json.loads(session.read_text())
    truth = meshes.load(tmp_path / 'object.stl')
    m = truth
    for _ in range(3):
        m = m.subdivide()  # triangles of a few mm, as a dense mesh has
    table = trimesh.creation.box((800, 800, 10)).apply_translation((0, 0, -5))
    anchor = doc['solution']['components'][0]['anchor']['markerId']
    pose = next(p for p in doc['solution']['markerPoses'] if p['markerId'] != anchor)
    size = next(mk['sizeMm'] for mk in doc['markers'] if mk['id'] == pose['markerId'])
    world = Pose.from_json(pose['worldFromMarker'])
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = world.R, world.t + world.R @ [0, 0, 0.4]
    card = trimesh.creation.box((size * 1.4, size * 1.4, 0.8)).apply_transform(T)
    card.apply_translation((0, 0, 3))  # on a 3 mm stand: above the support band, so only the card removal takes it
    speck = trimesh.creation.icosphere(radius=3).apply_translation(m.bounds.mean(axis=0) + [0, 0, 80])
    centres = m.triangles_center
    side = np.flatnonzero((np.abs(m.face_normals[:, 2]) < 0.1) & (np.abs(centres[:, 2] - 25) < 4))[:holes]
    keep = np.ones(len(m.faces), dtype=bool)
    keep[side] = False
    obj = trimesh.Trimesh(m.vertices, m.faces[keep], process=False)
    top = int(np.flatnonzero(obj.face_normals[:, 2] > 0.9)[0])
    obj.faces[top] = obj.faces[top][::-1]  # one face of the top wound the wrong way
    mesh = trimesh.util.concatenate([obj, table, card, speck])
    (tmp_path / 'dense.stl').write_bytes(meshes.to_stl(mesh))
    doc['reconstruction'].pop('mesh')
    session.write_text(json.dumps(doc))
    return session, pose['markerId']


def clean(tmp_path, session, *extra) -> int:
    return main(['mesh-clean', str(session), '-o', str(tmp_path / 'clean.json'), '--stl', str(tmp_path / 'object.clean.stl'),
                 '--mesh', str(tmp_path / 'dense.stl'), *extra])


def test_mesh_clean_leaves_the_object_closed_and_logs_every_operation(tmp_path):
    session, marker = dirty(tmp_path)
    assert clean(tmp_path, session, '--remove-support', '--remove-markers', '--marker-thickness', '6', '--cap-support',
                 '--max-hole-mm', '30') == 0
    out = read_session(tmp_path / 'clean.json')
    assert validate(out) == []
    mesh = meshes.load(tmp_path / 'object.clean.stl')
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert mesh.volume == pytest.approx(VOLUME, rel=1e-6)
    assert np.allclose(mesh.extents, meshes.load(tmp_path / 'object.stl').extents, atol=1e-3)
    record = out['reconstruction']['mesh']
    assert record['file'] == 'object.clean.stl' and record['units'] == 'mm' and record['frame'] == 'world'
    assert record['sha256'] == meshes.sha256((tmp_path / 'object.clean.stl').read_bytes())
    ops = {op['op']: op for op in out['extensions']['cfcal.mesh-clean']['operations']}
    assert list(ops) == ['remove-support', 'remove-markers', 'keep', 'fill-holes', 'degenerate', 'winding']
    assert ops['remove-markers']['markers'] == {f'tag36h11:{marker}': 12}
    # The other markers lie flat on the table: the support plane took them, and the log says so rather than a bare count.
    poses = [p for p in out['solution']['markerPoses'] if p['componentId'] == 0]
    flat = sorted(f"tag36h11:{p['markerId']}" for p in poses if abs(p['worldFromMarker']['tMm'][2]) <= 1)
    assert flat and ops['remove-markers']['onSupport'] == flat
    assert f'{len(flat)} of the {len(poses)} markers lie on the support plane' in ops['remove-markers']['summary']
    assert ops['keep']['components'] == 2  # the object and the speck
    assert ops['fill-holes']['filled'] == 2 and ops['fill-holes']['capped'] == 1
    assert ops['winding']['flipped'] == 1
    entry = out['provenance'][-1]
    assert entry['step'] == 'mesh-clean' and 'marker card' in entry['notes'] and 'filled 2 hole(s)' in entry['notes']
    assert out['reconstruction']['pipeline'][-1]['tool'] == 'cfcal mesh-clean'


def test_holes_over_the_limit_stay_open_and_are_reported(tmp_path):
    session, _ = dirty(tmp_path)
    assert clean(tmp_path, session, '--remove-support', '--remove-markers', '--marker-thickness', '6', '--cap-support') == 0
    ops = {op['op']: op for op in read_session(tmp_path / 'clean.json')['extensions']['cfcal.mesh-clean']['operations']}
    # One subdivided side triangle is a 23.5 mm loop, over the 20 mm default: never closed without being asked.
    assert ops['fill-holes']['filled'] == 0 and len(ops['fill-holes']['leftOpen']) == 2
    assert not meshes.load(tmp_path / 'object.clean.stl').is_watertight


@needs_gate
def test_a_cleaned_mesh_passes_the_mesh_gate_and_an_uncleaned_one_fails(tmp_path):
    session, _ = dirty(tmp_path)
    assert clean(tmp_path, session, '--remove-support', '--remove-markers', '--marker-thickness', '6', '--cap-support',
                 '--max-hole-mm', '30') == 0
    main(['validate', str(tmp_path / 'clean.json'), '-o', str(tmp_path / 'checked.json'), '--holdout', '1'])
    checks = {c['id']: c for c in read_session(tmp_path / 'checked.json')['validation']['checks']}
    assert checks['mesh-integrity']['status'] == 'pass'
    assert checks['completeness']['status'] == 'pass'
    # Without the cleaning, the same dense mesh is refused.
    assert clean(tmp_path, session, '--keep', 'all', '--max-hole-mm', '0') == 0
    main(['validate', str(tmp_path / 'clean.json'), '-o', str(tmp_path / 'checked.json'), '--holdout', '1'])
    checks = {c['id']: c for c in read_session(tmp_path / 'checked.json')['validation']['checks']}
    assert checks['mesh-integrity']['status'] == 'fail'


def test_crop_and_keep_all(tmp_path):
    session, _ = dirty(tmp_path)
    box = meshes.load(tmp_path / 'object.stl').bounds
    lo, hi = box[0] - 5, box[1] + [5, 5, 100]
    crop = ','.join(f'{v:g}' for v in [*lo[:2], 1, *hi])  # above the table, around the object and the speck
    assert clean(tmp_path, session, '--crop', crop, '--keep', 'all') == 0
    ops = {op['op']: op for op in read_session(tmp_path / 'clean.json')['extensions']['cfcal.mesh-clean']['operations']}
    assert ops['crop']['removed'] > 0 and ops['keep']['components'] == 2
    mesh = meshes.load(tmp_path / 'object.clean.stl')
    assert mesh.bounds[0][2] >= 0 and mesh.bounds[1][2] > box[1][2] + 50  # the speck (centred 80 mm above the box's middle) is kept


def test_mesh_clean_refuses_what_it_cannot_do_honestly(tmp_path):
    session, _ = dirty(tmp_path)
    # The STL must sit in the output session's directory (sessions hold relative paths without "..").
    assert main(['mesh-clean', str(session), '-o', str(tmp_path / 'clean.json'), '--stl', str(tmp_path.parent / 'x.stl'),
                 '--mesh', str(tmp_path / 'dense.stl')]) == 2
    # Without a declared ground, the support plane is unknown.
    doc = json.loads(session.read_text())
    doc['solution']['gauge']['ground'] = 'none'
    session.write_text(json.dumps(doc))
    assert clean(tmp_path, session, '--remove-support') == 2
    assert clean(tmp_path, session, '--remove-support', '--support-z', '0') == 0


def test_fix_winding_turns_an_inside_out_solid_outwards():
    box = trimesh.creation.box((2, 3, 4))
    inside_out = trimesh.Trimesh(box.vertices, box.faces[:, ::-1], process=False)
    fixed, flipped, inverted = meshes.fix_winding(inside_out)
    assert (flipped, inverted) == (12, 1)  # every face re-wound; one component was inside out
    assert fixed.volume == pytest.approx(24)
