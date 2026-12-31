"""A stand-in for #190's output, built from a synth scene's ground truth: what `cfcal dense` will hand to `cfcal validate`.

The dense model lives in its own frame (an arbitrary similarity away from the world, as COLMAP's is). Its cameras are written as
a COLMAP text model; `reconstruction.alignment.worldFromModel` records the Sim3 that puts it into the world, optionally with a
scale error; and the mesh is the ground-truth proxy taken into the model frame exactly, then back through the recorded (possibly
wrong) alignment, which is how an alignment's scale error reaches a real mesh.
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import numpy as np
import trimesh

from cfcal import meshes
from cfcal.camera import Camera
from cfcal.colmap import cameras_txt_line, images_txt_line
from cfcal.transforms import Pose, rotvec_to_matrix
from cfcal.validation.frames import Similarity

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
#: The model frame: turned, moved and at COLMAP's arbitrary scale (1 model unit = 37 mm).
MODEL_R = rotvec_to_matrix([0.3, -0.5, 1.1])
MODEL_T = np.array([120.0, -40.0, 15.0])
MODEL_SCALE = 37.0


def fixture(name: str, out: Path) -> Path:
    """A copy of a committed #186 fixture (session.json, object.stl) in `out`, without its images."""
    out.mkdir(parents=True, exist_ok=True)
    for file in ('session.json', 'object.stl'):
        shutil.copy(FIXTURES / name / file, out / file)
    return out / 'session.json'


def write_mesh(doc: dict, directory: Path, mesh: trimesh.Trimesh, name: str) -> None:
    data = meshes.to_stl(mesh)
    (directory / name).write_bytes(data)
    doc['reconstruction']['mesh'] = {'file': name, 'sha256': meshes.sha256(data), 'frame': 'world', 'units': 'mm',
                                     'triangles': int(len(mesh.faces)), 'bboxMm': meshes.bbox(mesh)}


def fake_dense(session: Path, scale_error: float = 0.0, mesh_name: str = 'dense.stl') -> tuple[Path, Path]:
    """Turn a fixture's session into a dense result: model/ (cameras.txt, images.txt), an alignment and a mesh. Returns the
    session and the model directory."""
    directory = session.parent
    doc = json.loads(session.read_text())
    world_from_model_true = Similarity(MODEL_R, MODEL_T, MODEL_SCALE)
    recorded = Similarity(MODEL_R, MODEL_T, MODEL_SCALE * (1 + scale_error))

    def to_model(points):
        return (np.asarray(points, float) - MODEL_T) @ MODEL_R / MODEL_SCALE  # Rᵀ(p − t)/s, row vectors

    component = doc['reconstruction']['componentId']
    cameras = doc['cameras']
    assert len(cameras) == 1, 'the stand-in writes one COLMAP camera'
    model = directory / 'model'
    model.mkdir(exist_ok=True)
    (model / 'cameras.txt').write_text('# Camera list\n' + cameras_txt_line(1, Camera.from_json(cameras[0])) + '\n')
    lines, centres_model, centres_world = ['# Image list'], [], []
    files = {i['id']: i['file'] for i in doc['images']}
    poses = [p for p in doc['solution']['cameraPoses'] if p['componentId'] == component]
    for n, p in enumerate(poses, start=1):
        world = Pose.from_json(p['worldFromCamera'])
        model_from_camera = Pose(MODEL_R.T @ world.R, to_model(world.t[None])[0])
        lines += [images_txt_line(n, model_from_camera, 1, Path(files[p['imageId']]).name), '']
        centres_model.append(model_from_camera.t)
        centres_world.append(world.t)
    (model / 'images.txt').write_text('\n'.join(lines) + '\n')
    rms = float(np.sqrt(np.mean(np.sum((recorded.apply(np.asarray(centres_model)) - np.asarray(centres_world)) ** 2, axis=1))))
    doc['reconstruction']['pipeline'] = [{'tool': 'tests fake-dense', 'args': [f'scale-error={scale_error}']}]
    doc['reconstruction']['alignment'] = {'method': 'sim3-camera-centres', 'rmsMm': round(rms, 6), 'count': len(poses),
                                          'worldFromModel': {'q': list(Pose(MODEL_R, MODEL_T).to_json()['q']),
                                                             'tMm': [float(v) for v in MODEL_T],
                                                             'scale': float(recorded.scale)}}
    truth = meshes.load(directory / 'object.stl')
    assert np.allclose(world_from_model_true.apply(to_model(truth.vertices)), truth.vertices)
    mesh = trimesh.Trimesh(recorded.apply(to_model(truth.vertices)), truth.faces, process=False)
    write_mesh(doc, directory, mesh, mesh_name)
    session.write_text(json.dumps(doc, indent=2))
    return session, model


def with_holes(session: Path, faces: int = 1, mesh_name: str = 'holes.stl') -> Path:
    """The session's recorded mesh with `faces` triangles removed (open boundary loops), recorded instead."""
    doc = json.loads(session.read_text())
    mesh = meshes.load(session.parent / doc['reconstruction']['mesh']['file'])
    keep = np.ones(len(mesh.faces), dtype=bool)
    keep[:faces] = False
    write_mesh(doc, session.parent, meshes.keep_faces(mesh, keep), mesh_name)
    session.write_text(json.dumps(doc, indent=2))
    return session


def load(session: Path) -> dict:
    return copy.deepcopy(json.loads(session.read_text()))
