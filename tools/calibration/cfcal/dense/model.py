"""COLMAP sparse models as text (COLMAP 4: cameras, images, points3D, rigs, frames) and the feature database's ids.

Only what `cfcal dense` needs: the cameras, every registered image's pose and name, the points' count and mean error, and,
for fallback B, writing a model of known poses that `colmap point_triangulator` completes. The conventions (cameraFromWorld,
+0.5 px) are cfcal.colmap's.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from cfcal.camera import Camera
from cfcal.colmap import camera_from_colmap, camera_to_colmap, pose_from_colmap, pose_to_colmap
from cfcal.transforms import Pose


@dataclass
class ModelImage:
    id: int
    camera_id: int
    name: str
    qvec: np.ndarray
    tvec: np.ndarray

    @property
    def world_from_camera(self) -> Pose:
        """In the model's frame."""
        return pose_from_colmap(self.qvec, self.tvec)

    @property
    def centre(self) -> np.ndarray:
        return self.world_from_camera.t


@dataclass
class Model:
    cameras: dict = field(default_factory=dict)       # id → (model, width, height, params)
    images: dict = field(default_factory=dict)        # name → ModelImage
    points: int = 0
    mean_error_px: float = 0.0
    points_xyz: np.ndarray | None = None

    def camera(self, camera_id: int) -> Camera:
        model, width, height, params = self.cameras[camera_id]
        return camera_from_colmap(model, width, height, params)


def _lines(path: Path):
    with open(path, encoding='utf-8') as file:
        for line in file:
            line = line.strip()
            if line and not line.startswith('#'):
                yield line


def read_model(directory: Path, points: bool = False) -> Model:
    """A text model (`colmap model_converter --output_type TXT`)."""
    directory = Path(directory)
    model = Model()
    for line in _lines(directory / 'cameras.txt'):
        parts = line.split()
        model.cameras[int(parts[0])] = (parts[1], int(parts[2]), int(parts[3]), [float(v) for v in parts[4:]])
    with open(directory / 'images.txt', encoding='utf-8') as file:
        rows = [line.rstrip('\n') for line in file if not line.startswith('#')]
    # Two lines per image; the second (its 2D points) may be empty.
    for header in rows[0::2]:
        parts = header.split()
        if not parts:
            continue
        image = ModelImage(int(parts[0]), int(parts[8]), ' '.join(parts[9:]), np.array([float(v) for v in parts[1:5]]),
                           np.array([float(v) for v in parts[5:8]]))
        model.images[image.name] = image
    errors, xyz = [], []
    for line in _lines(directory / 'points3D.txt'):
        parts = line.split(maxsplit=8)
        errors.append(float(parts[7]))
        if points:
            xyz.append([float(v) for v in parts[1:4]])
    model.points = len(errors)
    model.mean_error_px = float(np.mean(errors)) if errors else 0.0
    if points:
        model.points_xyz = np.array(xyz, dtype=float).reshape(-1, 3)
    return model


@dataclass
class Database:
    images: dict      # name → (image_id, camera_id)
    cameras: dict     # camera_id → (model id, width, height, params)
    frames: dict      # image_id → (frame_id, rig_id)
    rigs: dict        # rig_id → camera_id (its reference sensor)


#: COLMAP's camera model ids (colmap/sensor/models.h).
MODEL_IDS = {'SIMPLE_PINHOLE': 0, 'PINHOLE': 1, 'SIMPLE_RADIAL': 2, 'RADIAL': 3, 'OPENCV': 4, 'OPENCV_FISHEYE': 5,
             'FULL_OPENCV': 6}


def read_database(path: Path) -> Database:
    """The ids that `colmap feature_extractor` gave the images, cameras, frames and rigs (COLMAP 4's schema)."""
    connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        images = {name: (image_id, camera_id) for image_id, name, camera_id in connection.execute('SELECT image_id, name, camera_id FROM images')}
        cameras = {}
        for camera_id, model, width, height, params in connection.execute('SELECT camera_id, model, width, height, params FROM cameras'):
            cameras[camera_id] = (model, width, height, np.frombuffer(params, dtype=np.float64).tolist())
        frames, rigs = {}, {}
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'frames' in tables:
            rig_of = dict(connection.execute('SELECT frame_id, rig_id FROM frames'))
            for frame_id, data_id, sensor_id, sensor_type in connection.execute('SELECT frame_id, data_id, sensor_id, sensor_type FROM frame_data'):
                if sensor_type == 1:  # CAMERA
                    frames[data_id] = (frame_id, rig_of[frame_id])
            rigs = {rig_id: sensor for rig_id, sensor, kind in connection.execute('SELECT rig_id, ref_sensor_id, ref_sensor_type FROM rigs') if kind == 1}
    finally:
        connection.close()
    return Database(images, cameras, frames, rigs)


def write_fixed_model(directory: Path, database: Database, cameras: dict, poses: dict) -> None:
    """A text model of known poses and no points, with the database's ids, for `colmap point_triangulator` (fallback B).

    `cameras`: database camera id → Camera (the session's); `poses`: image name → worldFromCamera (the solve's). Each image is
    its own frame of a single-camera rig, as `colmap feature_extractor` makes them."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    camera_lines = []
    for camera_id in sorted(cameras):
        model, width, height, params = camera_to_colmap(cameras[camera_id])
        camera_lines.append(' '.join([str(camera_id), model, str(width), str(height), *(repr(float(v)) for v in params)]))
    (directory / 'cameras.txt').write_text('\n'.join(camera_lines) + '\n', encoding='utf-8')
    image_lines, frame_lines = [], []
    used_rigs = set()
    for name in sorted(poses, key=lambda n: database.images[n][0]):
        image_id, camera_id = database.images[name]
        qvec, tvec = pose_to_colmap(poses[name])
        pose = ' '.join(repr(float(v)) for v in (*qvec, *tvec))
        image_lines += [f'{image_id} {pose} {camera_id} {name}', '']
        frame_id, rig_id = database.frames.get(image_id, (image_id, camera_id))
        used_rigs.add(rig_id)
        frame_lines.append(f'{frame_id} {rig_id} {pose} 1 CAMERA {camera_id} {image_id}')
    rig_lines = [f'{rig_id} 1 CAMERA {database.rigs.get(rig_id, rig_id)}' for rig_id in sorted(used_rigs)]
    (directory / 'images.txt').write_text('\n'.join(image_lines) + '\n', encoding='utf-8')
    (directory / 'frames.txt').write_text('\n'.join(frame_lines) + '\n', encoding='utf-8')
    (directory / 'rigs.txt').write_text('\n'.join(rig_lines) + '\n', encoding='utf-8')
    (directory / 'points3D.txt').write_text('', encoding='utf-8')
