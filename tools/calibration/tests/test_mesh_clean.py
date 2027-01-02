"""cfcal mesh-clean on a dense-looking mesh built from #186's ground truth: the object fused with the table, a marker card, a
floating speck and two small holes."""
from __future__ import annotations

import json

import numpy as np
import pytest
import trimesh

from cfcal import meshclean, meshes
from cfcal.validation import sizes
from cfcal.cli import main
from cfcal.session import read_session, validate
from cfcal.transforms import Pose
from dense_helpers import fixture
from test_sizes import voxel_mesh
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
    assert list(ops) == ['support-plane', 'remove-support', 'remove-markers', 'keep', 'fill-holes', 'degenerate', 'winding']
    assert ops['support-plane']['method'] == 'anchor-on-support' and out['solution']['gauge']['ground'] == 'anchor-on-support'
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
    # Without a declared ground, the support plane is fitted to the mesh (#226), and --support-z overrides the fit.
    doc = json.loads(session.read_text())
    doc['solution']['gauge']['ground'] = 'none'
    session.write_text(json.dumps(doc))
    assert clean(tmp_path, session, '--remove-support') == 0
    assert read_session(tmp_path / 'clean.json')['solution']['gauge']['ground'] == 'fitted-support-plane'
    assert clean(tmp_path, session, '--remove-support', '--support-z', '0') == 0
    assert read_session(tmp_path / 'clean.json')['solution']['gauge']['ground'] == 'none'
    assert clean(tmp_path, session, '--remove-support', '--support-z', '0', '--fit-support') == 2


def test_fix_winding_turns_an_inside_out_solid_outwards():
    box = trimesh.creation.box((2, 3, 4))
    inside_out = trimesh.Trimesh(box.vertices, box.faces[:, ::-1], process=False)
    fixed, flipped, inverted = meshes.fix_winding(inside_out)
    assert (flipped, inverted) == (12, 1)  # every face re-wound; one component was inside out
    assert fixed.volume == pytest.approx(24)


# --- an uneven, soft support (#218) -------------------------------------------------------------------------------------

SUPPORT_DOC = {'solution': {'gauge': {'ground': 'anchor-on-support'}, 'markerPoses': []}, 'markers': []}


def carpet(seed: int = 1, pile_mm: float = 0.5, wave_mm: float = 1.0, sunk_mm: float = 3.0, size=(30.0, 20.0, 25.0),
           cell_mm: float = 1.0, extent=(70.0, 56.0), dome: bool = False, ridge_mm: float | None = None) -> trimesh.Trimesh:
    """A box standing in a carpet, fused with it as a dense mesh is: one height field over the scene, the carpet's pile a
    grain of σ pile_mm on an undulation of ±wave_mm round the support plane z = 0 (the markers' plane), the box's top
    size[2] − sunk_mm above it (its bottom sunk_mm into the pile, unseen), its walls vertical (the carpet starts 0.02 mm
    outside the footprint). The pile reaches 1–2.5 mm above the plane in places, above the 1 mm support band. With `dome`,
    the object is a rounded body (an ellipsoid of size, sunk by sunk_mm) that narrows all the way up: --remove-skirt finds no
    base edge on it and cuts nothing, as on the real-photo trial's figurine. With `ridge_mm`, a fold of the pile 4 mm wide and
    ridge_mm high runs along y = 0 from the box's walls to the scene's edges in x: the object joined to the support beyond any
    crop box narrower than the scene (the second real-photo trial's R2, #231)."""
    rng = np.random.default_rng(seed)

    def axis(half_extent, half_size):
        ticks = np.arange(-half_extent, half_extent + 1e-9, cell_mm)
        return np.unique(np.concatenate([ticks, [-half_size - 0.02, -half_size, half_size, half_size + 0.02]]))

    xs, ys = axis(extent[0] / 2, size[0] / 2), axis(extent[1] / 2, size[1] / 2)
    X, Y = np.meshgrid(xs, ys, indexing='ij')
    pile = rng.normal(0, pile_mm, X.shape) + wave_mm * np.sin(X / 7.0 + seed) * np.cos(Y / 9.0 + 0.4)
    if dome:  # a figurine's rounded body: an ellipsoid cap over the footprint, narrowing all the way up
        r2 = (X / (size[0] / 2)) ** 2 + (Y / (size[1] / 2)) ** 2
        inside = r2 <= 1
        body = (size[2] + sunk_mm) * np.sqrt(np.clip(1 - r2, 0, None)) - sunk_mm
        Z = np.where(inside, np.maximum(body, pile), pile)
    else:
        inside = (np.abs(X) <= size[0] / 2 + 1e-9) & (np.abs(Y) <= size[1] / 2 + 1e-9)
        Z = np.where(inside, size[2] - sunk_mm, pile)
    if ridge_mm is not None:
        Z = np.where(~inside & (np.abs(Y) <= 2.0), np.maximum(Z, ridge_mm), Z)
    ids = np.arange(X.size).reshape(X.shape)
    a, b, c, d = ids[:-1, :-1].ravel(), ids[1:, :-1].ravel(), ids[1:, 1:].ravel(), ids[:-1, 1:].ravel()
    v, f = trimesh.remesh.subdivide_to_size(np.c_[X.ravel(), Y.ravel(), Z.ravel()], np.vstack([np.c_[a, b, c], np.c_[a, c, d]]),
                                            max_edge=1.0)  # the walls in triangles of about 1 mm, as a dense mesh has
    return meshes.merged(trimesh.Trimesh(v, f, process=False))


def open_edges(mesh: trimesh.Trimesh) -> int:
    loops, stray = meshes.boundary_loops(mesh)
    return sum(len(loop) for loop in loops) + stray


@pytest.mark.parametrize('seed', [1, 2])
@pytest.mark.parametrize('skirt', [False, True])
def test_an_object_sunk_into_an_uneven_support_cleans_to_one_closed_body(seed, skirt):
    """The support removal cuts the mesh at the plane 1 mm above the support, so the footprint is a flat loop whatever the pile
    does there; the cap closes it. Dropping whole faces left a jagged boundary above the plane that no cap closed."""
    scene = carpet(seed)
    above = scene.vertices[:, 2] > 1.0
    assert np.count_nonzero(above & (scene.vertices[:, 2] < 5)) > 50  # the pile crosses the band in places
    result = meshclean.clean(scene, SUPPORT_DOC, 0, meshclean.Options(remove_support=True, cap_support=True,
                                                                        remove_skirt=skirt))
    ops = {op['op']: op for op in result.operations}
    support = ops['remove-support']
    assert support['cutZMm'] == 1 and support['cut'] > 0 and support['walls'] >= 1
    assert 'cut the mesh at z = 1 mm' in support['summary']
    fill = ops['fill-holes']
    assert fill['capped'] >= 1 and fill['cappedFan'] == 0 and fill['strayBoundaryEdges'] == 0
    assert len(fill['footprintPoints']) == fill['capped'] and min(fill['footprintPoints']) >= 3  # the ear clipping's n
    assert f"({sum(fill['footprintPoints'])} points)" in fill['summary']
    m = result.mesh
    assert open_edges(m) == 0 and m.is_watertight and m.is_winding_consistent and m.volume > 0
    assert int(meshes.face_components(m).max()) == 0  # one body
    assert abs(m.vertices[:, 2].min()) < 1e-9  # standing on the support plane
    # Its sides are the box's: the pile that rose against the walls stays as a few small bumps at the base.
    x, y, z = sizes.measure(m, np.eye(3))['sizeMm']
    assert abs(x - 30) < 0.3 and abs(y - 20) < 0.3 and abs(z - 22) < 1e-6, (x, y, z)


def test_a_rounded_body_on_the_carpet_is_closed_though_the_skirt_step_cuts_nothing():
    """The real-photo trial's case: the skirt step finds no base edge on a body that narrows all the way up, so only the
    support cut leaves a planar footprint; before it, the cap found no loop on the plane and the mesh stayed open."""
    result = meshclean.clean(carpet(1, dome=True), SUPPORT_DOC, 0, meshclean.Options(remove_support=True, cap_support=True,
                                                                                      remove_skirt=True))
    ops = {op['op']: op for op in result.operations}
    assert ops['remove-skirt']['cutHeightMm'] is None and 'nothing cut' in ops['remove-skirt']['summary']
    assert ops['fill-holes']['capped'] >= 1 and ops['fill-holes']['cappedFan'] == 0
    m = result.mesh
    assert open_edges(m) == 0 and m.is_watertight and m.is_winding_consistent and m.volume > 0
    assert int(meshes.face_components(m).max()) == 0


#: A crop box inside the carpet's 70 × 56 mm: it cuts the ridge at x = ±25 mm.
RIDGE_CROP = (np.array([-25.0, -22.0, -5.0]), np.array([25.0, 22.0, 40.0]))


def test_a_crop_that_cuts_the_footprint_warns_and_names_the_loops_and_walls():
    """#231: the object is joined to an uneven support that reaches the crop walls. The cut outline is open at the walls, so
    nothing is carried down or capped there; mesh-clean says so (crop-cuts-footprint), naming the loops and the walls, instead
    of reporting "carried 0 cut outline(s)" and "capped 0" without a reason."""
    options = meshclean.Options(crop=RIDGE_CROP, remove_support=True, remove_skirt=True, cap_support=True)
    result = meshclean.clean(carpet(1, ridge_mm=4.0), SUPPORT_DOC, 0, options)
    ops = {op['op']: op for op in result.operations}
    fill = ops['fill-holes']
    assert fill['capped'] == 0 and fill['leftOpen']
    assert open_edges(result.mesh) > 0  # left open for a better crop or a hand edit
    (warning,) = [w for w in result.warnings if w['code'] == 'crop-cuts-footprint']
    assert warning['severity'] == 'warning' and set(warning['walls']) == {'x-min', 'x-max'}
    assert warning['loops'] == fill['cropWallLoops'] and warning['loops']
    walls = {w['wall']: w['atMm'] for loop in warning['loops'] for w in loop['walls']}
    assert walls == {'x-min': -25, 'x-max': 25}
    assert {loop['perimeterMm'] for loop in warning['loops']} <= set(fill['leftOpen'])
    text = warning['message']
    assert 'open at the crop box' in text and 'x-min (x = -25 mm)' in text and 'x-max (x = 25 mm)' in text
    assert 'tighten or move the crop, or clean the mesh by hand' in text
    assert f"remove-support carried {ops['remove-support']['walls']} cut outline(s) down" in text
    assert 'fill-holes capped 0 footprint loop(s)' in text
    assert len(text) <= 2000  # the session schema's limit for an issue's message


def test_a_crop_clear_of_the_footprint_gives_no_warning():
    """The same carpet without the ridge, and the same box: the footprint closes inside it, nothing is open at the walls."""
    options = meshclean.Options(crop=RIDGE_CROP, remove_support=True, cap_support=True)
    result = meshclean.clean(carpet(1), SUPPORT_DOC, 0, options)
    fill = next(op for op in result.operations if op['op'] == 'fill-holes')
    assert fill['capped'] >= 1 and fill['cropWallLoops'] == [] and fill['strayAtCropWalls'] == []
    assert not result.warnings and open_edges(result.mesh) == 0
    # Without a crop there are no walls to run into, and the fill-holes record has no crop fields.
    plain = meshclean.clean(carpet(1, ridge_mm=4.0), SUPPORT_DOC, 0, meshclean.Options(remove_support=True, cap_support=True))
    assert not plain.warnings and 'cropWallLoops' not in next(op for op in plain.operations if op['op'] == 'fill-holes')


def test_the_crop_warning_is_recorded_in_the_session_and_printed(tmp_path, capsys):
    session = fixture('ring-seed-1', tmp_path)
    doc = json.loads(session.read_text())
    (tmp_path / 'dense.stl').write_bytes(meshes.to_stl(carpet(1, ridge_mm=4.0)))
    doc['reconstruction'].pop('mesh')
    session.write_text(json.dumps(doc))
    crop = ','.join(f'{v:g}' for v in [*RIDGE_CROP[0], *RIDGE_CROP[1]])
    assert clean(tmp_path, session, '--crop', crop, '--support-z', '0', '--remove-support', '--cap-support') == 0
    assert 'WARNING (crop-cuts-footprint)' in capsys.readouterr().err
    out = read_session(tmp_path / 'clean.json')
    assert not validate(out)
    (warning,) = out['extensions']['cfcal.mesh-clean']['warnings']
    assert warning['code'] == 'crop-cuts-footprint' and set(warning['walls']) == {'x-min', 'x-max'} and warning['loops']
    issues = [i for i in out['solution']['issues'] if i['code'] == 'crop-cuts-footprint']
    assert len(issues) == 1 and issues[0]['message'] == warning['message']
    # A second mesh-clean replaces it (here with a crop clear of the ridge's cut: no open boundary at its walls).
    (tmp_path / 'dense.stl').write_bytes(meshes.to_stl(carpet(1)))
    again = tmp_path / 'again.json'
    assert main(['mesh-clean', str(tmp_path / 'clean.json'), '-o', str(again), '--stl', str(tmp_path / 'again.stl'),
                 '--mesh', str(tmp_path / 'dense.stl'), '--crop', crop, '--support-z', '0', '--remove-support',
                 '--cap-support']) == 0
    redone = read_session(again)
    assert not any(i['code'] == 'crop-cuts-footprint' for i in redone['solution']['issues'])
    assert redone['extensions']['cfcal.mesh-clean']['warnings'] == []


def u_shape() -> trimesh.Trimesh:
    """A 30 × 20 × 10 mm U (a 10 × 12 mm notch in one long side): a footprint a fan from its centroid cannot close."""
    occ = np.zeros((15, 10, 5), bool)
    occ[:, :, :] = True
    occ[5:10, 4:, :] = False
    return voxel_mesh(occ, 2.0, max_edge_mm=1.0)


def test_the_cap_closes_non_convex_footprints_and_footprints_with_holes():
    u = u_shape()
    ring = trimesh.creation.annulus(r_min=8, r_max=15, height=10, sections=64).apply_translation((0, 0, 5))
    for name, mesh in (('U', u), ('ring', ring)):
        result = meshclean.clean(mesh, SUPPORT_DOC, 0, meshclean.Options(remove_support=True, cap_support=True))
        fill = next(op for op in result.operations if op['op'] == 'fill-holes')
        assert fill['cappedFlat'] == fill['capped'] == (2 if name == 'ring' else 1) and fill['cappedFan'] == 0, fill
        m = result.mesh
        assert m.is_watertight and m.is_winding_consistent, name
        assert m.volume == pytest.approx(mesh.volume, rel=1e-9), name
        assert np.allclose(m.bounds, mesh.bounds, atol=1e-9), name


def test_the_cap_falls_back_to_a_fan_for_an_outline_it_cannot_triangulate():
    """A loop with no area in the plane (out and back along a line) has no ear: it is fanned, and counted as such."""
    v = np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0], [1, 0, 0.0]])
    mesh = trimesh.Trimesh(v, np.zeros((0, 3), int), process=False)
    out, capped, fanned = meshes.cap_planar(mesh, [[0, 1, 2, 3]])
    assert (capped, fanned) == (0, 1) and len(out.faces) == 4


@needs_gate
def test_an_object_sunk_into_an_uneven_support_passes_the_mesh_gate(tmp_path):
    session = fixture('ring-seed-1', tmp_path)
    doc = json.loads(session.read_text())
    (tmp_path / 'dense.stl').write_bytes(meshes.to_stl(carpet(3)))
    doc['reconstruction'].pop('mesh')
    session.write_text(json.dumps(doc))
    assert clean(tmp_path, session, '--remove-support', '--remove-skirt', '--cap-support') == 0
    main(['validate', str(tmp_path / 'clean.json'), '-o', str(tmp_path / 'checked.json'), '--holdout', '1'])
    checks = {c['id']: c for c in read_session(tmp_path / 'checked.json')['validation']['checks']}
    assert checks['mesh-integrity']['status'] == 'pass', checks['mesh-integrity']
