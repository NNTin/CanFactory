"""Ground-truth measures for `cfcal dense` on a synth scene (the opt-in integration test): the alignment's scale against the
scale the true camera centres give, and the proxy mesh's bounding box in the object's own frame."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from cfcal.dense.model import read_model
from cfcal.dense.sim3 import umeyama
from cfcal.transforms import Pose

#: Proxy faces are kept within this of the true box (mm), and above this height, clear of the support it stands on.
CROP_MARGIN_MM = 8.0
SUPPORT_CLEARANCE_MM = 1.5


def world_from_object(truth: dict) -> Pose:
    ext = truth['extensions']['cfcal.synth']
    component = ext['object']['componentId']
    w_from_s = Pose.from_json(next(w['worldFromScene'] for w in ext['worldFromScene'] if w['componentId'] == component))
    return w_from_s @ Pose.from_json(ext['object']['sceneFromObject'])


def true_scale(workdir: Path, dense_ext: dict, truth: dict) -> float:
    """The scale from COLMAP's (unaligned) model to the true world: Umeyama on all shared true camera centres."""
    chosen = dense_ext['sparse']['chosen']
    model = read_model(workdir / 'colmap' / 'sparse-txt' / chosen)
    names = {Path(i['file']).name: i['id'] for i in truth['images']}
    poses = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in truth['solution']['cameraPoses']}
    shared = [n for n in model.images if n in names and names[n] in poses]
    src = np.array([model.images[n].centre for n in shared])
    dst = np.array([poses[names[n]].t for n in shared])
    return umeyama(src, dst).scale


def proxy_bbox(mesh_path: Path, truth: dict, truth_mesh: Path) -> dict:
    """The reconstructed proxy's box in the object frame against the true one. The base stands on the support, so its height
    is where the crop cuts, and z min is not measured; the other five faces are."""
    import trimesh
    o_from_w = world_from_object(truth).inverse()
    true_v = o_from_w.apply(trimesh.load(truth_mesh, force='mesh').vertices)
    lo, hi = true_v.min(axis=0), true_v.max(axis=0)
    mesh = trimesh.load(mesh_path, force='mesh')  # STL is a triangle soup: merge vertices so faces connect
    mesh.merge_vertices()
    v = o_from_w.apply(mesh.vertices)
    inside = np.all((v >= lo - CROP_MARGIN_MM) & (v <= hi + CROP_MARGIN_MM), axis=1) & (v[:, 2] > SUPPORT_CLEARANCE_MM)
    faces = np.flatnonzero(inside[mesh.faces].all(axis=1))
    if len(faces) == 0:
        return {'faces': 0}
    kept = mesh.faces[faces]
    # The largest connected piece (scipy, not trimesh.split, which needs networkx): the proxy, not stray blobs nearby.
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    edges = np.concatenate([kept[:, [0, 1]], kept[:, [1, 2]], kept[:, [2, 0]]])
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(len(v), len(v)))
    parts, label = connected_components(graph, directed=False)
    face_label = label[kept[:, 0]]
    biggest = np.bincount(face_label).argmax()
    part_vertices = v[np.unique(kept[face_label == biggest])]
    part_faces = int((face_label == biggest).sum())
    got_lo, got_hi = part_vertices.min(axis=0), part_vertices.max(axis=0)
    extent = hi - lo
    errors = {}
    for axis, name in enumerate('xyz'):
        tolerance = max(1.0, 0.01 * float(extent[axis]))
        errors[f'{name}min'] = (float(got_lo[axis] - lo[axis]), tolerance)
        errors[f'{name}max'] = (float(got_hi[axis] - hi[axis]), tolerance)
    errors.pop('zmin')
    extents = {name: (float(got_hi[a] - got_lo[a]), float(extent[a])) for a, name in enumerate('xy')}
    extents['z'] = (float(got_hi[2] - lo[2]), float(extent[2]))
    return {'faces': part_faces, 'parts': int(len(np.unique(face_label))), 'errorsMm': errors, 'extentsMm': extents,
            'trueMin': lo.tolist(), 'trueMax': hi.tolist(), 'min': got_lo.tolist(), 'max': got_hi.tolist()}
