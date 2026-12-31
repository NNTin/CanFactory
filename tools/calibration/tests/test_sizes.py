"""#209: the mesh's size measured robustly (cfcal.validation.sizes) and the support skirt removed (cfcal.meshclean), on shapes
that are not a plain box: an L-bracket, a plate with a recess and a stud (the PIXY clip's kind of part, #195), a cylinder,
and a box turned in the world, each with surface noise and spikes that a raw bounding box would read."""
from __future__ import annotations

import numpy as np
import pytest
import trimesh

from cfcal import meshclean, meshes
from cfcal.validation import Expect, Options, bbox, sizes
from cfcal.validation.tolerances import Tolerances

UPRIGHT = np.eye(3)


def voxel_mesh(occupied: np.ndarray, cell_mm: float, max_edge_mm: float = 2.0) -> trimesh.Trimesh:
    """The closed surface of the occupied cells of a grid (cell (i, j, k) spans [i, i + 1] × … × cell_mm), split into triangles of
    at most max_edge_mm: an exact solid of any orthogonal shape (no boolean engine needed)."""
    occ = np.pad(occupied.astype(bool), 1)
    vertices, faces, index = [], [], {}

    def vertex(p):
        key = tuple(p)
        if key not in index:
            index[key] = len(vertices)
            vertices.append(p)
        return index[key]

    for a, b, c in ((0, 1, 2), (1, 2, 0), (2, 0, 1)):
        step = np.zeros(3, int)
        step[a] = 1
        here = occ
        there = np.roll(occ, -1, axis=a)
        for sign, cells in ((1, np.argwhere(here & ~there)), (-1, np.argwhere(~here & there))):
            for cell in cells:
                base = cell.copy()
                base[a] += 1  # the face between cell and cell + step
                corners = []
                for db, dc in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    p = base.copy()
                    p[b] += db
                    p[c] += dc
                    corners.append(vertex(p))
                if sign < 0:
                    corners = corners[::-1]
                faces += [[corners[0], corners[1], corners[2]], [corners[0], corners[2], corners[3]]]
    v = (np.asarray(vertices, float) - 1) * cell_mm
    v, f = trimesh.remesh.subdivide_to_size(v, np.asarray(faces), max_edge=max_edge_mm)
    mesh = meshes.merged(trimesh.Trimesh(v, f, process=False))
    assert mesh.is_watertight and mesh.volume > 0
    return mesh


def noisy(mesh: trimesh.Trimesh, sigma_mm: float, spikes: int = 0, spike_mm: float = 3.0, seed: int = 1) -> trimesh.Trimesh:
    """Each vertex moved by isotropic noise of σ, and `spikes` vertices thrown out along their normals (a mesher's fins)."""
    rng = np.random.default_rng(seed)
    v = mesh.vertices + rng.normal(0, sigma_mm, mesh.vertices.shape)
    if spikes:
        picked = rng.choice(len(v), spikes, replace=False)
        v[picked] += mesh.vertex_normals[picked] * spike_mm
    return trimesh.Trimesh(v, mesh.faces, process=False)


def box(size_mm, cell_mm=5.0) -> trimesh.Trimesh:
    return voxel_mesh(np.ones([int(round(s / cell_mm)) for s in size_mm], bool), cell_mm)


def l_bracket(max_edge_mm: float = 2.0) -> trimesh.Trimesh:
    """A 50 × 20 × 40 mm L: a 50 × 20 × 8 mm foot and an 8 × 20 × 40 mm upright at x = 0 (2 mm cells)."""
    occ = np.zeros((25, 10, 20), bool)
    occ[:, :, :4] = True
    occ[:4, :, :] = True
    return voxel_mesh(occ, 2.0, max_edge_mm)


def recessed_plate() -> trimesh.Trimesh:
    """A 40 × 30 × 10 mm plate with a 20 × 16 × 4 mm recess in its top and a 4 × 4 mm stud rising from the recess floor to
    z = 12 mm, 2 mm proud of the rim (1 mm cells): the size is the stud's top, not the rim's."""
    occ = np.zeros((40, 30, 12), bool)
    occ[:, :, :10] = True
    occ[10:30, 7:23, 6:10] = False
    occ[18:22, 13:17, 6:12] = True
    return voxel_mesh(occ, 1.0, max_edge_mm=1.5)


def turned(mesh: trimesh.Trimesh, degrees: float, shift=(0.0, 0.0, 0.0)) -> trimesh.Trimesh:
    out = mesh.copy()
    out.apply_transform(trimesh.transformations.rotation_matrix(np.radians(degrees), [0, 0, 1]))
    out.apply_translation(shift)
    return out


def axes_turned(degrees: float) -> np.ndarray:
    t = np.radians(degrees)
    return np.array([[np.cos(t), np.sin(t), 0], [-np.sin(t), np.cos(t), 0], [0, 0, 1]])


@pytest.mark.parametrize('name, mesh, true_size, tol', [
    ('L-bracket', l_bracket(), (50, 20, 40), 0.05),
    ('recessed plate with a stud', recessed_plate(), (40, 30, 12), 0.05),
])
def test_sizes_of_non_box_shapes_come_from_their_outermost_faces(name, mesh, true_size, tol):
    """Each side finds its own outermost face: the L's foot end and its upright's back and top, the plate's rim sides and the
    stud's top (2 mm proud of the rim, 16 mm² of surface), with noise and spikes that set the raw bbox."""
    m = noisy(mesh, 0.08, spikes=12)
    result = sizes.measure(m, UPRIGHT)
    raw = np.asarray(result['rawSizeMm'])
    assert np.all(raw - true_size > 1.0), raw  # the spikes set the raw extent
    assert np.allclose(result['sizeMm'], true_size, atol=tol), (name, result['sizeMm'])
    for axis in result['axes']:
        assert axis['how'] in ('plane-to-plane', 'fitted'), axis


def test_a_noisy_box_turned_in_the_world_through_the_upright_bbox_check():
    """validate's bbox: 60 × 45 × 50 mm turned 31° and moved, noise σ 0.15 mm and 20 spikes of 3 mm: the raw extremes fail the
    owner's ±0.3 mm, the fitted planes do not, and the raw box stays in the details."""
    mesh = turned(noisy(box((60, 45, 50)), 0.15, spikes=20, seed=4), 31, (-170, -50, 0))
    checks, details = bbox(mesh, Options(expect=[Expect('x', 60, None), Expect('y', 45, None), Expect('z', 50, None)],
                                         bbox_frame='upright'), Tolerances())
    by_id = {c['id']: c for c in checks}
    assert all(by_id[f'bbox-{a}']['status'] == 'pass' for a in 'xyz'), by_id
    assert np.allclose(details['sizeMm'], (60, 45, 50), atol=0.05), details['sizeMm']
    assert all(r - t > 1.0 for r, t in zip(details['rawSizeMm'], (60, 45, 50))), details['rawSizeMm']
    assert all(x['rawErrorMm'] > 1.0 for x in details['expect'])
    assert 'raw extremes of the vertices' in by_id['bbox-x']['message']
    assert [a['how'] for a in details['axes']] == ['plane-to-plane'] * 3


def test_a_cylinder_is_measured_at_its_curved_sides_peak():
    """A rounded side (a hinge's barrel) has no flat outer face: the plane through its outermost facets sits inside it, so its
    position is the peak of the quadratic fitted to those facets."""
    mesh = noisy(trimesh.creation.cylinder(radius=15, height=30, sections=96), 0.03, seed=2)
    result = sizes.measure(mesh, UPRIGHT)
    x, y, z = result['sizeMm']
    assert abs(x - 30) < 0.08 and abs(y - 30) < 0.08 and abs(z - 30) < 0.05, result['sizeMm']
    sides = result['axes'][0]
    assert sides['max']['method'] == 'curved' and sides['min']['method'] == 'curved'
    assert result['axes'][2]['how'] == 'plane-to-plane'


def test_a_side_without_any_face_falls_back_to_the_trimmed_percentile():
    """A sphere has no outward face along any axis within the cone: every side is the 0.5–99.5 % range of the surface."""
    mesh = trimesh.creation.icosphere(subdivisions=4, radius=20)
    result = sizes.measure(mesh, UPRIGHT)
    assert all(a['how'] in ('percentile', 'fitted', 'mixed') for a in result['axes'])
    assert all(38.5 < v <= 40.01 for v in result['sizeMm']), result['sizeMm']


# --- the skirt --------------------------------------------------------------------------------------------------------------


def skirted(mesh: trimesh.Trimesh, width_mm: float = 4.0, height_mm: float = 2.0) -> trimesh.Trimesh:
    """The mesh with its bottom open and its walls flared out near the support plane, as a dense surface blends into the table:
    a vertex at height z < height_mm moves out by width_mm · (1 − z / height_mm)², away from the footprint's centre."""
    keep = ~np.all(mesh.vertices[mesh.faces][:, :, 2] <= 1e-6, axis=1)
    out = meshes.keep_faces(mesh, keep)
    v = out.vertices.copy()
    centre = v[:, :2].mean(axis=0)
    low = v[:, 2] < height_mm
    direction = v[low, :2] - centre
    # Outwards along the nearest wall's normal (an orthogonal footprint): the larger component of the offset.
    scale = np.abs(direction) / (np.abs(direction).max(axis=1, keepdims=True))
    push = np.sign(direction) * (scale >= 0.999)
    v[low, :2] += push * (width_mm * (1 - v[low, 2] / height_mm) ** 2)[:, None]
    return trimesh.Trimesh(v, out.faces, process=False)


@pytest.mark.parametrize('name, mesh, true_size', [
    ('box', voxel_mesh(np.ones((12, 9, 8), bool), 2.5, max_edge_mm=0.5), (30, 22.5, 20)),
    ('L-bracket', l_bracket(max_edge_mm=0.5), (50, 20, 40)),
])
def test_the_skirt_is_cut_where_the_cross_section_stops_shrinking(name, mesh, true_size):
    """The flare (4 mm out at the table, gone at 2 mm) survives the fixed ±1 mm band; --remove-skirt cuts at the height where
    the cross-section stops shrinking, carries the outline down to the plane and the cap closes it."""
    doc = {'solution': {'gauge': {'ground': 'anchor-on-support'}, 'markerPoses': []}, 'markers': []}
    flared = skirted(mesh)
    band_only = meshclean.clean(flared, doc, 0, meshclean.Options(remove_support=True, cap_support=True)).mesh
    raw = band_only.vertices.max(axis=0) - band_only.vertices.min(axis=0)
    assert raw[0] - true_size[0] > 1.0  # the skirt stays without --remove-skirt

    result = meshclean.clean(flared, doc, 0, meshclean.Options(remove_support=True, cap_support=True, remove_skirt=True))
    skirt = next(op for op in result.operations if op['op'] == 'remove-skirt')
    assert 1.0 <= skirt['cutHeightMm'] <= 2.5, skirt
    assert skirt['walls'] == 1 and skirt['skirtWidthMm'] > 0.25  # what is left of the flare above the 1 mm band
    fill = next(op for op in result.operations if op['op'] == 'fill-holes')
    assert fill['capped'] == 1
    m = result.mesh
    assert m.is_watertight and m.volume > 0
    assert abs(m.vertices[:, 2].min()) < 1e-6  # it stands on the support plane
    measured = sizes.measure(m, UPRIGHT)['sizeMm']
    assert np.allclose(measured, true_size, atol=0.15), measured


def test_an_object_without_a_skirt_is_cut_at_the_bands_top_and_keeps_its_size():
    doc = {'solution': {'gauge': {'ground': 'anchor-on-support'}, 'markerPoses': []}, 'markers': []}
    mesh = box((40, 30, 20), cell_mm=2.5)
    result = meshclean.clean(mesh, doc, 0, meshclean.Options(remove_support=True, cap_support=True, remove_skirt=True))
    skirt = next(op for op in result.operations if op['op'] == 'remove-skirt')
    assert skirt['cutHeightMm'] == 1.0 and skirt['skirtWidthMm'] == pytest.approx(0, abs=1e-6)
    assert result.mesh.is_watertight
    assert np.allclose(sizes.measure(result.mesh, UPRIGHT)['sizeMm'], (40, 30, 20), atol=1e-6)


def test_a_shape_that_narrows_all_the_way_up_is_not_cut():
    """A cone on its base narrows all the way up (0.75 mm per mm): no height stops shrinking, so no base edge is found and
    nothing is cut (a draft or a taper over SKIRT_MAX_MM is the object, not a skirt)."""
    doc = {'solution': {'gauge': {'ground': 'anchor-on-support'}, 'markerPoses': []}, 'markers': []}
    upright = trimesh.creation.cone(radius=30, height=40, sections=64)  # wide at z = 0, narrowing all the way up
    result = meshclean.clean(upright, doc, 0, meshclean.Options(remove_support=True, cap_support=True, remove_skirt=True))
    skirt = next(op for op in result.operations if op['op'] == 'remove-skirt')
    assert skirt['cutHeightMm'] is None and 'nothing cut' in skirt['summary']


def test_remove_skirt_needs_remove_support():
    doc = {'solution': {'gauge': {'ground': 'anchor-on-support'}, 'markerPoses': []}, 'markers': []}
    with pytest.raises(meshclean.CleanError, match='--remove-support'):
        meshclean.clean(box((10, 10, 10)), doc, 0, meshclean.Options(remove_skirt=True))
