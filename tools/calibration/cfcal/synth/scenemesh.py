"""A stand-in for the dense step's mesh (#226): the whole scene as one mesh, as `cfcal dense` returns it, with a known truth.

The support and the object are one surface, as a dense mesh fuses them: a height field in the object's frame (so the
object's walls fall on grid lines and stand vertical), the support's height wherever the object is not. The support is a hard
table (z = 0 exactly) unless spec.sceneMesh asks for a carpet: a random pile of σ pileMm per cell on a smooth undulation of
±waveMm, the object sunk sunkMm into it. The blocks (the `box` and `raised` layouts) and the marker cards (0.5 mm thick, the
printed face on the marker's plane) are bodies of their own. Everything is in the scene frame; `generate` moves it into the
object's world frame.

Only the object's box and stepped shapes have exact walls; a cylinder's are the grid's staircase round its rim (cellMm).
"""
from __future__ import annotations

import math

import numpy as np
import trimesh

from cfcal import meshes
from cfcal.synth.scene import STEP_BASE, STEP_BLOCK, STEP_OFFSET, Scene, card_half_diagonal
from cfcal.transforms import Pose

#: The card's thickness (mm), behind its printed face.
CARD_MM = 0.5
#: Outside an object's wall, the support starts this far out (mm): a vertical wall, not a slope across a whole cell.
WALL_GAP_MM = 0.02


def _object_top(scene: Scene, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The object's height over its own frame's (a, b), NaN outside its footprint."""
    obj = scene.object
    top = np.full(a.shape, np.nan)
    eps = 1e-9
    if obj['shape'] in ('box', 'stepped'):
        x, y, z = obj['sizeMm']
        inside = (np.abs(a) <= x / 2 + eps) & (np.abs(b) <= y / 2 + eps)
        if obj['shape'] == 'box':
            top[inside] = z
        else:
            top[inside] = STEP_BASE * z
            bx, by = STEP_BLOCK[0] * x, STEP_BLOCK[1] * y
            block = (np.abs(a - STEP_OFFSET * x) <= bx / 2 + eps) & (np.abs(b) <= by / 2 + eps)
            top[block] = z
    else:
        inside = np.hypot(a, b) <= obj['radiusMm']
        top[inside] = obj['heightMm']
    return top


def _edges(scene: Scene) -> tuple[list[float], list[float]]:
    """The object's wall positions along its frame's a and b, with the lower surface's first line just outside each wall."""
    obj = scene.object
    if obj['shape'] == 'cylinder':
        return [], []
    x, y, _ = obj['sizeMm']
    a, b = [(-x / 2, x / 2)], [(-y / 2, y / 2)]
    if obj['shape'] == 'stepped':
        bx, by = STEP_BLOCK[0] * x, STEP_BLOCK[1] * y
        a.append((STEP_OFFSET * x - bx / 2, STEP_OFFSET * x + bx / 2))
        b.append((-by / 2, by / 2))

    def ticks(spans):
        return [v for lo, hi in spans for v in (lo - WALL_GAP_MM, lo, hi, hi + WALL_GAP_MM)]
    return ticks(a), ticks(b)


def support_and_object(scene: Scene, settings: dict, rng: np.random.Generator) -> trimesh.Trimesh:
    cell = float(settings['cellMm'])
    reach = max([float(np.hypot(*m.scene_from_marker.t[:2])) + card_half_diagonal(m.size_mm, 2) for m in scene.markers
                 if m.cluster == 0] + [float(np.hypot(*p.t[:2])) + max(s[:2]) for p, s in scene.blocks] + [100.0])
    half = reach + float(settings['marginMm'])
    edge_a, edge_b = _edges(scene)
    ticks = np.arange(-half, half + 1e-9, cell)
    A_ticks = np.unique(np.concatenate([ticks, edge_a]))
    B_ticks = np.unique(np.concatenate([ticks, edge_b]))
    A, B = np.meshgrid(A_ticks, B_ticks, indexing='ij')
    object_pose = Pose.from_json(scene.object['sceneFromObject'])
    XY = object_pose.apply(np.c_[A.ravel(), B.ravel(), np.zeros(A.size)])[:, :2].reshape(*A.shape, 2)
    X, Y = XY[..., 0], XY[..., 1]
    support = np.zeros(A.shape)
    if settings['pileMm'] > 0:
        support += rng.normal(0.0, settings['pileMm'], A.shape)
    if settings['waveMm'] > 0:
        phase = rng.uniform(0, 2 * math.pi, 2)
        support += settings['waveMm'] * np.sin(X / 23.0 + phase[0]) * np.cos(Y / 31.0 + phase[1])
    top = _object_top(scene, A, B) - float(settings['sunkMm'])
    Z = np.where(np.isnan(top), support, np.fmax(top, support))
    ids = np.arange(A.size).reshape(A.shape)
    a, b, c, d = ids[:-1, :-1].ravel(), ids[1:, :-1].ravel(), ids[1:, 1:].ravel(), ids[:-1, 1:].ravel()
    vertices = np.c_[X.ravel(), Y.ravel(), Z.ravel()]
    faces = np.vstack([np.c_[a, b, c], np.c_[a, c, d]])
    # The walls stay one cell wide and the object's height tall: splitting only them would leave T-junctions against the flat
    # cells next to them, and the surface would not be closed where a dense mesh's is.
    return meshes.merged(trimesh.Trimesh(vertices, faces, process=False))


def _box(pose: Pose, size, centre_z: float) -> trimesh.Trimesh:
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = pose.R, pose.apply([[0.0, 0.0, centre_z]])[0]
    return trimesh.creation.box(size).apply_transform(T)


def scene_mesh(scene: Scene, settings: dict, rng: np.random.Generator, quiet_cells: int) -> trimesh.Trimesh:
    """The scene frame's dense stand-in: the support fused with the object, then each block and each main-group card."""
    parts = [support_and_object(scene, settings, rng)]
    for pose, size in scene.blocks:
        parts.append(_box(pose, size, size[2] / 2))
    for marker in scene.markers:
        if marker.cluster != 0:
            continue
        # The card just inside the quiet zone, so that mesh-clean's card margin (the same zone) takes all of it.
        side = 0.98 * 2 * card_half_diagonal(marker.size_mm, quiet_cells) / math.sqrt(2)
        parts.append(_box(marker.scene_from_marker, (side, side, CARD_MM), -CARD_MM / 2))
    return trimesh.util.concatenate(parts)
