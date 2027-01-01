"""`completeness`: how much of the object's surface the photos saw from two or more cameras, which is what a surface point needs
to have been measured at all (one view gives no depth). Points seen by fewer were filled in by the mesher, not measured.

An estimate: the surface is sampled (area-uniform, seeded, so the result is reproducible), and a sample counts as seen from a
camera when it is in front of it and inside its image, faces it (within VIEW_ANGLE_DEG of the view direction), and is not
hidden by the mesh itself, tested on a buffer of the nearest face at reduced resolution (the triangles painted far to
near) and the exact depth of that face along the ray. The support and
the markers are not in the cleaned mesh, so they hide nothing here; faces lying on the support plane cannot be seen from above
and are left out of the measure (and counted).
"""
from __future__ import annotations

import cv2
import numpy as np
import trimesh

from cfcal import limit_opencv_threads
from cfcal.validation.frames import View

limit_opencv_threads()

SAMPLES = 4000
SEED = 192
#: The largest angle between a face's normal and the direction to the camera for it to count as seen (degrees).
VIEW_ANGLE_DEG = 80.0
#: The face buffer's long side (px).
BUFFER_PX = 800
#: Subpixel bits for cv2.fillConvexPoly.
SHIFT = 4


def _project(view: View, points: np.ndarray, scale: float) -> tuple[np.ndarray, np.ndarray]:
    """(pixels at the buffer's scale, depth) of world points; depth ≤ 0 behind the camera."""
    pc = view.world_from_camera.inverse().apply(points)
    z = pc[:, 2]
    safe = np.where(z > 1e-6, z, 1.0)
    uv = view.camera.normalized_to_pixel(view.camera.distort(pc[:, :2] / safe[:, None]))
    return uv * scale, z


def _face_buffer(view: View, mesh: trimesh.Trimesh, scale: float, size: tuple[int, int]) -> np.ndarray:
    """The nearest face at each buffer pixel (-1 for none): the faces in front of the camera painted far to near."""
    buffer = np.full(size, -1, dtype=np.int32)
    uv, z = _project(view, mesh.vertices, scale)
    faces = mesh.faces
    front = np.all(z[faces] > 1e-6, axis=1)
    depth = z[faces].mean(axis=1)
    for f in np.flatnonzero(front)[np.argsort(-depth[front], kind='stable')]:
        pts = np.round(uv[faces[f]] * (1 << SHIFT)).astype(np.int32)
        cv2.fillConvexPoly(buffer, pts, int(f), lineType=cv2.LINE_8, shift=SHIFT)
    return buffer


def support_faces(mesh: trimesh.Trimesh, support, tolerance_mm: float = 1.0) -> np.ndarray:
    """The faces lying on the support plane and facing down into it (the footprint's cap). `support` is a cfcal.support.Support,
    a world height z (the plane z = that), or None."""
    if support is None:
        return np.zeros(len(mesh.faces), dtype=bool)
    if isinstance(support, (int, float)):
        from cfcal.support import from_world_z
        support = from_world_z(float(support), 'support-z')
    height = support.height(mesh.vertices)[mesh.faces]
    return np.all(np.abs(height) <= tolerance_mm, axis=1) & (mesh.face_normals @ support.normal < -0.9)


def completeness(mesh: trimesh.Trimesh, views: list[View], crop: tuple[np.ndarray, np.ndarray] | None,
                 support, samples: int = SAMPLES) -> dict:
    """The share of the surface (inside `crop`, without faces on the support) seen from ≥ 2 and ≥ 1 cameras."""
    centres = mesh.triangles_center
    considered = np.ones(len(mesh.faces), dtype=bool)
    if crop is not None:
        considered &= np.all((centres >= crop[0]) & (centres <= crop[1]), axis=1)
    on_support = support_faces(mesh, support) & considered
    considered &= ~on_support
    area = mesh.area_faces
    total = float(area[considered].sum())
    if total <= 0 or not views:
        return {'samples': 0, 'areaMm2': total, 'supportAreaMm2': float(area[on_support].sum())}
    rng = np.random.default_rng(SEED)
    weights = np.where(considered, area, 0.0)
    face = rng.choice(len(mesh.faces), size=samples, p=weights / weights.sum())
    u, v = rng.random(samples), rng.random(samples)
    flip = u + v > 1
    u, v = np.where(flip, 1 - u, u), np.where(flip, 1 - v, v)
    tri = mesh.vertices[mesh.faces[face]]
    points = tri[:, 0] + u[:, None] * (tri[:, 1] - tri[:, 0]) + v[:, None] * (tri[:, 2] - tri[:, 0])
    normals = mesh.face_normals[face]
    count = np.zeros(samples, dtype=int)
    cos_limit = np.cos(np.radians(VIEW_ANGLE_DEG))
    for view in views:
        cam = view.camera
        scale = BUFFER_PX / max(cam.width, cam.height)
        size = (int(np.ceil(cam.height * scale)), int(np.ceil(cam.width * scale)))
        buffer = _face_buffer(view, mesh, scale, size)
        uv, z = _project(view, points, scale)
        to_camera = view.centre - points
        distance = np.linalg.norm(to_camera, axis=1)
        facing = np.einsum('ij,ij->i', normals, to_camera) / np.maximum(distance, 1e-9) > cos_limit
        col, row = np.round(uv[:, 0]).astype(int), np.round(uv[:, 1]).astype(int)
        inside = (z > 1e-6) & (col >= 0) & (row >= 0) & (col < size[1]) & (row < size[0])
        ok = facing & inside
        # Not hidden: the face painted at its pixel is its own, or that face's plane, along the ray from the camera to the
        # sample, is no nearer than the sample (within three buffer pixels' footprint at its depth, or 1 mm).
        front_face = np.full(samples, -1)
        front_face[ok] = buffer[row[ok], col[ok]]
        other = ok & (front_face >= 0) & (front_face != face)
        if other.any():
            n = mesh.face_normals[front_face[other]]
            a = mesh.vertices[mesh.faces[front_face[other], 0]]
            ray = points[other] - view.centre
            denominator = np.einsum('ij,ij->i', n, ray)
            s = np.einsum('ij,ij->i', n, a - view.centre) / np.where(np.abs(denominator) > 1e-12, denominator, np.inf)
            tolerance = np.maximum(3 * z[other] / (cam.fx * scale), 1.0) / np.maximum(distance[other], 1e-9)
            hidden = (s > 0) & (s < 1 - tolerance)
            ok[np.flatnonzero(other)[hidden]] = False
        count += ok
    seen2 = float((count >= 2).mean())
    seen1 = float((count >= 1).mean())
    return {'samples': samples, 'areaMm2': total, 'supportAreaMm2': float(area[on_support].sum()), 'seen2': seen2,
            'seen1': seen1, 'cameras': len(views)}
