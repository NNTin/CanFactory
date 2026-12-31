"""The cameras of the frame the mesh is in, for the checks that measure in it.

- **No alignment** (`reconstruction.alignment` absent): the mesh was made in the solve's world frame, so the solution's
  camera poses are its cameras.
- **An alignment** (#190: the dense model put into the world by a Sim3 `worldFromModel`): the mesh's frame is the dense model's,
  aligned. Its cameras are the model's own (a COLMAP text model, `--model DIR` with `cameras.txt` and `images.txt`) mapped
  through `worldFromModel`. Without them the checks that need them are `not_checked`: the solution's cameras would measure the
  solve, not the mesh.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from cfcal.camera import Camera
from cfcal.colmap import camera_from_colmap, pose_from_colmap
from cfcal.transforms import Pose, quat_to_matrix


class FrameError(ValueError):
    pass


@dataclass
class View:
    image_id: str
    camera: Camera
    world_from_camera: Pose

    @property
    def centre(self) -> np.ndarray:
        return self.world_from_camera.t


@dataclass
class Frame:
    source: str  # 'solution' | 'model'
    description: str
    views: dict[str, View] = field(default_factory=dict)


@dataclass
class Similarity:
    """p_world = scale·R·p_model + t."""
    R: np.ndarray
    t: np.ndarray
    scale: float

    @staticmethod
    def from_json(value: dict) -> 'Similarity':
        return Similarity(quat_to_matrix(value['q']), np.asarray(value['tMm'], float), float(value['scale']))

    def apply(self, points) -> np.ndarray:
        return self.scale * (np.asarray(points, float) @ self.R.T) + self.t

    def camera(self, model_from_camera: Pose) -> Pose:
        """A camera's worldFromCamera from its modelFromCamera: the rotation turns, the centre maps (projection does not care
        about the scale)."""
        return Pose(self.R @ model_from_camera.R, self.apply(model_from_camera.t))


def component_images(doc: dict, component: int) -> set[str]:
    for c in (doc.get('solution') or {}).get('components', []):
        if c['id'] == component:
            return set(c['imageIds'])
    return set()


def solution_frame(doc: dict, component: int) -> Frame:
    cameras = {c['id']: Camera.from_json(c) for c in doc.get('cameras', [])}
    images = {i['id']: i for i in doc.get('images', [])}
    views = {}
    for p in (doc.get('solution') or {}).get('cameraPoses', []):
        if p['componentId'] != component:
            continue
        image = images[p['imageId']]
        views[p['imageId']] = View(p['imageId'], cameras[image['cameraId']], Pose.from_json(p['worldFromCamera']))
    return Frame('solution', f"the solve's world frame (component {component}): the solution's {len(views)} camera poses", views)


def read_colmap_text(directory: Path) -> tuple[dict[int, Camera], list[tuple[str, Pose, int]]]:
    """cameras.txt and images.txt of a COLMAP text model: the cameras, and each image's (name, modelFromCamera, camera id)."""
    directory = Path(directory)
    try:
        camera_lines = (directory / 'cameras.txt').read_text(encoding='utf-8').splitlines()
        image_lines = (directory / 'images.txt').read_text(encoding='utf-8').splitlines()
    except OSError as error:
        raise FrameError(f'--model {directory}: {error.strerror}: {error.filename}') from None
    cameras = {}
    for line in camera_lines:
        if not line.strip() or line.startswith('#'):
            continue
        parts = line.split()
        try:
            cameras[int(parts[0])] = camera_from_colmap(parts[1], int(parts[2]), int(parts[3]), parts[4:])
        except (ValueError, IndexError) as error:
            raise FrameError(f'--model {directory}/cameras.txt: {line!r}: {error}') from None
    images = []
    body = [line for line in image_lines if not line.startswith('#')]
    # Two lines per image: the pose, then its 2D points (often empty).
    for n in range(0, len(body), 2):
        parts = body[n].split()
        if not parts:
            continue
        try:
            qvec, tvec, camera_id, name = [float(v) for v in parts[1:5]], [float(v) for v in parts[5:8]], int(parts[8]), ' '.join(parts[9:])
        except (ValueError, IndexError) as error:
            raise FrameError(f'--model {directory}/images.txt: {body[n]!r}: {error}') from None
        if camera_id not in cameras:
            raise FrameError(f'--model {directory}/images.txt: image {name} has camera {camera_id}, which cameras.txt lacks.')
        images.append((name, pose_from_colmap(qvec, tvec), camera_id))
    if not images:
        raise FrameError(f'--model {directory}: images.txt holds no image.')
    return cameras, images


def _image_for(name: str, images: list[dict]) -> str | None:
    for image in images:
        file = image['file']
        if name in (file, Path(file).name, image['id'], Path(file).stem) or Path(name).stem == image['id']:
            return image['id']
    return None


def model_frame(doc: dict, component: int, directory: Path, label: str | None = None) -> tuple[Frame, list[str]]:
    """The dense model's cameras, aligned into the world by `reconstruction.alignment.worldFromModel`, and the model images
    that match no session image."""
    alignment = (doc.get('reconstruction') or {}).get('alignment') or {}
    if 'worldFromModel' not in alignment:
        raise FrameError('--model needs reconstruction.alignment.worldFromModel, the Sim3 that put the model into the world.')
    similarity = Similarity.from_json(alignment['worldFromModel'])
    cameras, model_images = read_colmap_text(directory)
    in_component = component_images(doc, component)
    views, unmatched = {}, []
    for name, model_from_camera, camera_id in model_images:
        image_id = _image_for(name, doc.get('images', []))
        if image_id is None:
            unmatched.append(name)
            continue
        if in_component and image_id not in in_component:
            continue
        views[image_id] = View(image_id, cameras[camera_id], similarity.camera(model_from_camera))
    if not views:
        raise FrameError(f'--model {directory}: none of its images is one of the session’s images in component {component}.')
    # The label names the model directory as given (or relative to the session), never only its last part: COLMAP's
    # models are all called 0, 1, ...
    return Frame('model', f'the dense model {label or directory} aligned by reconstruction.alignment.worldFromModel '
                          f'(scale {similarity.scale:.9g}): {len(views)} of its cameras', views), unmatched
