"""The solve's initialisation (#189; docs/calibration.md): per-observation IPPE, the image–marker graph and its components,
the anchor, and a spanning tree from the anchor that picks, for every observation, the planar-pose branch the other views
agree with.

A square seen in one image has two planar poses that fit it (IPPE's two solutions, mirror tilts about the line of sight).
For a small tag nearly facing the camera both fit to within the noise, so the smaller reprojection error picks the wrong one
often. One marker's pose is shared by every image that sees it, and one camera's by every marker it sees, so the right
branches agree across views and the wrong ones don't:

1. Nodes (images, markers) are added most-constrained first: the one with the most observations to nodes already placed.
2. Each of its observations to placed nodes, with each of its IPPE branches, proposes a pose for it. Every proposal is
   scored on *all* those observations (a truncated sum of squared whitened corner errors), the best is kept and refined
   by a small least-squares fit to them.
3. Once every node is placed, each is re-scored the same way against all its neighbours, in turn, until nothing changes:
   an early choice made from a single ambiguous view is revised when later views disagree with it.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import cv2
import numpy as np

from cfcal import limit_opencv_threads
from cfcal.camera import Camera
from cfcal.markers import corner_model
from cfcal.solve.ba import Observation, Problem
from cfcal.transforms import Pose, rotvec_to_matrix

limit_opencv_threads()

#: A proposal's score caps each corner's squared whitened error here, so that one wrong neighbour cannot outvote the rest.
SCORE_CAP = 100.0
#: Re-scoring passes after the tree.
MAX_PASSES = 6


@dataclass
class Ippe:
    """Both planar solutions of one observation, cameraFromMarker, best first, with their RMS corner error (px)."""
    poses: list[Pose]
    rms_px: list[float]

    @property
    def ratio(self) -> float:
        """How decisively the best branch wins: the second's RMS over the first's (∞ with one solution)."""
        if len(self.rms_px) < 2:
            return float('inf')
        return self.rms_px[1] / max(self.rms_px[0], 1e-12)


def ippe(obs: Observation, camera: Camera, size_mm: float) -> Ippe:
    """solvePnP IPPE_SQUARE on the undistorted corners (identity K), both solutions, scored in pixels with the full model."""
    try:
        xy = camera.undistort(camera.pixel_to_normalized(obs.corners))
    except ValueError:
        return Ippe([], [])  # the distortion cannot be inverted there: no planar pose, excluded and counted by the solve
    model = corner_model(size_mm)
    count, rvecs, tvecs, _ = cv2.solvePnPGeneric(model.astype(np.float64), xy.astype(np.float64).reshape(4, 1, 2), np.eye(3),
                                                 None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
    poses, errors = [], []
    for r, t in zip(rvecs[:count], tvecs[:count]):
        pose = Pose(rotvec_to_matrix(np.asarray(r).ravel()), np.asarray(t).ravel())
        pc = pose.apply(model)
        if np.any(pc[:, 2] <= 0):
            continue
        err = np.linalg.norm(camera.project(pc) - obs.corners, axis=1)
        poses.append(pose)
        errors.append(float(np.sqrt(np.mean(err ** 2))))
    order = np.argsort(errors)
    return Ippe([poses[i] for i in order], [errors[i] for i in order])


@dataclass
class Component:
    images: list[str]
    markers: list[str]
    observations: list[int] = field(default_factory=list)  # indices into the solve's observation list


def components(observations: list[Observation]) -> list[Component]:
    """The connected parts of the bipartite image–marker graph, largest (most observations) first. Never merged."""
    parent: dict = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for o in observations:
        a, b = find(('i', o.image)), find(('m', o.marker))
        if a != b:
            parent[a] = b
    groups: dict = defaultdict(list)
    for n, o in enumerate(observations):
        groups[find(('i', o.image))].append(n)
    out = []
    for members in groups.values():
        out.append(Component(sorted({observations[n].image for n in members}), sorted({observations[n].marker for n in members}, key=_marker_order),
                             members))
    out.sort(key=lambda c: (-len(c.observations), c.images[0]))
    return out


def _marker_order(key: str):
    family, id_ = key.split(':')
    return family, int(id_)


def default_anchor(component: Component, observations: list[Observation], avoid=frozenset()) -> str:
    """The marker with the most observations (then the smaller id): the best-determined frame. Markers in `avoid` (an id two
    physical markers share) are taken only when nothing else is left."""
    counts = defaultdict(int)
    for n in component.observations:
        counts[observations[n].marker] += 1
    return min(component.markers, key=lambda m: (m in avoid, -counts[m], _marker_order(m)))


class Initialiser:
    def __init__(self, observations: list[Observation], ippes: list[Ippe], cameras: dict[str, Camera], sizes: dict[str, float]):
        self.obs, self.ippes, self.cameras, self.sizes = observations, ippes, cameras, sizes
        #: Free scales of markers whose size the views contradict: a tag λ times the size has the same IPPE rotation and
        #: λ times the translation.
        self.scales: dict[str, float] = {}

    def _size(self, marker: str) -> float:
        return self.sizes[marker] * self.scales.get(marker, 1.0)

    # A proposal for a node from one observation and one branch.
    def _proposal(self, n: int, branch: int, known_image: Pose | None, known_marker: Pose | None) -> Pose:
        camera_from_marker = self.ippes[n].poses[branch]
        lam = self.scales.get(self.obs[n].marker, 1.0)
        if lam != 1.0:
            camera_from_marker = Pose(camera_from_marker.R, camera_from_marker.t * lam)
        if known_marker is not None:  # placing the image
            return known_marker @ camera_from_marker.inverse()
        return known_image @ camera_from_marker  # placing the marker

    def _scores(self, node: tuple[str, str], proposals: list[Pose], links: list[int], image_poses: dict, marker_poses: dict) -> np.ndarray:
        """Each proposal's score for the node over its links: Σ min(e², SCORE_CAP) of the whitened corner errors e, with a
        point behind the camera counted at the cap. Vectorised over the proposals."""
        kind, key = node
        R = np.array([p.R for p in proposals])  # (k, 3, 3)
        t = np.array([p.t for p in proposals])  # (k, 3)
        total = np.zeros(len(proposals))
        for n in links:
            o = self.obs[n]
            camera = self.cameras[o.camera]
            X = corner_model(self._size(o.marker))
            if kind == 'i':  # the proposals are worldFromCamera; the marker is placed
                world = marker_poses[o.marker].apply(X)  # (4, 3)
                pc = np.einsum('kji,kcj->kci', R, world[None] - t[:, None])  # Rᵀ(p − c)
            else:  # the proposals are worldFromMarker; the image is placed
                world = np.einsum('kij,cj->kci', R, X) + t[:, None]
                camera_from_world = image_poses[o.image].inverse()
                pc = world @ camera_from_world.R.T + camera_from_world.t
            z = pc[..., 2]
            ahead = z > 1e-3
            safe = np.where(ahead[..., None], pc, np.array([0.0, 0.0, 1.0]))
            uv = camera.normalized_to_pixel(camera.distort(safe[..., :2] / safe[..., 2:3]))
            e2 = (((uv - o.corners) / o.sigma) ** 2).sum(axis=-1)
            e2 = np.where(ahead, np.minimum(e2, SCORE_CAP), SCORE_CAP)
            total += e2.sum(axis=-1)
        return total

    def _place(self, node: tuple[str, str], links: list[int], image_poses: dict, marker_poses: dict, current: Pose | None = None) -> Pose:
        """The best proposal for the node (refined), or `current` unchanged when no proposal beats it."""
        kind, key = node
        proposals = [] if current is None else [current]
        for n in links:
            o = self.obs[n]
            for b in range(len(self.ippes[n].poses)):
                if kind == 'i':
                    proposals.append(self._proposal(n, b, None, marker_poses[o.marker]))
                else:
                    proposals.append(self._proposal(n, b, image_poses[o.image], None))
        scores = self._scores(node, proposals, links, image_poses, marker_poses)
        best = int(np.argmin(scores))
        if current is not None and (best == 0 or scores[best] >= scores[0] - 1e-6):
            return current
        return self._refine(node, links, image_poses, marker_poses, proposals[best], float(scores[best]))

    def _refine(self, node, links, image_poses, marker_poses, pose: Pose, score: float) -> Pose:
        kind, key = node
        wfc = dict(image_poses)
        wfm = dict(marker_poses)
        (wfc if kind == 'i' else wfm)[key] = pose
        sub = [self.obs[n] for n in links]
        problem = Problem(sub, self.cameras, self.sizes, wfc, wfm, [key] if kind == 'i' else [], [key] if kind == 'm' else [],
                          scales=self.scales)
        problem.optimize(loss='huber', f_scale=3.0, max_nfev=30)
        refined = problem.world_from_camera[key] if kind == 'i' else problem.world_from_marker[key]
        # Keep the refinement only if it did not make things worse (a degenerate single view can wander).
        return refined if self._scores(node, [refined], links, image_poses, marker_poses)[0] <= score + 1e-9 else pose

    def run(self, component: Component, anchor: str, start: tuple[dict, dict] | None = None) -> tuple[dict, dict, dict]:
        """worldFromCamera and worldFromMarker for every node of the component, and a record of what was done."""
        links_of: dict = defaultdict(list)
        for n in component.observations:
            o = self.obs[n]
            links_of[('i', o.image)].append(n)
            links_of[('m', o.marker)].append(n)
        image_poses: dict[str, Pose] = {}
        marker_poses: dict[str, Pose] = {anchor: Pose.identity()}
        placed = {('m', anchor)}
        if start is not None:  # a warm start from an earlier round: keep what is still in this component
            # in the anchor's frame (the anchor is the identity here, whatever frame the earlier poses were in)
            to_anchor = start[1][anchor].inverse() if anchor in start[1] else Pose.identity()
            for k, p in start[0].items():
                if ('i', k) in links_of:
                    image_poses[k] = to_anchor @ p
                    placed.add(('i', k))
            for k, p in start[1].items():
                if ('m', k) in links_of and k != anchor:
                    marker_poses[k] = to_anchor @ p
                    placed.add(('m', k))
        order = []
        while len(placed) < len(links_of):
            best, best_key = None, None
            for node, links in links_of.items():
                if node in placed:
                    continue
                known = [n for n in links if (('m', self.obs[n].marker) if node[0] == 'i' else ('i', self.obs[n].image)) in placed]
                if not known:
                    continue
                decisive = max(min(self.ippes[n].ratio, 1e6) for n in known)
                key = (len(known), decisive, node[0] == 'm', node[1])
                if best_key is None or key > best_key:
                    best, best_key = (node, known), key
            node, known = best
            pose = self._place(node, known, image_poses, marker_poses)
            (image_poses if node[0] == 'i' else marker_poses)[node[1]] = pose
            placed.add(node)
            order.append(node)

        changes, passes = 0, 0
        if order:  # a warm start that placed nothing new keeps its poses: the bundle adjustment refines them
            for passes in range(1, MAX_PASSES + 1):
                changed = 0
                for node in [*order, *[n for n in links_of if n not in order]]:
                    if node == ('m', anchor):
                        continue
                    poses = image_poses if node[0] == 'i' else marker_poses
                    before = poses[node[1]]
                    pose = self._place(node, links_of[node], image_poses, marker_poses, current=before)
                    if pose is not before:
                        poses[node[1]] = pose
                        if np.degrees(np.linalg.norm(cv2.Rodrigues(pose.R @ before.R.T)[0])) > 1.0:
                            changed += 1
                changes += changed
                if not changed:
                    break
        return image_poses, marker_poses, {'order': [f'{k}:{v}' if k == 'i' else v for k, v in order], 'passes': passes, 'branchChanges': changes}
