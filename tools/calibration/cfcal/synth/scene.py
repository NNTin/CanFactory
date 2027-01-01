"""The synthetic scene: markers, an object proxy, support boxes and the ground, as textured planar surfaces, plus a camera path.

All of it is in the **scene frame**: z up, z = 0 the support surface, the object standing at the origin. The ground-truth
session is in each component's world frame (its anchor marker's frame), which `generate` derives from this one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from cfcal.markers import TAG36H11_BLACK_CELLS
from cfcal.synth.spec import PlacementError, SpecError, option
from cfcal.transforms import Pose, look_at, rotvec_to_matrix

#: Grey levels (0–1) of the printed tag: not pure black and white, as a print under room light is not.
BLACK, WHITE = 0.1, 0.9
SKY = 0.8
GROUND_HALF_MM = 20_000


def rz(angle: float) -> np.ndarray:
    return rotvec_to_matrix([0.0, 0.0, angle])


class Noise:
    """Smooth value noise, a deterministic texture for SfM to match on: octaves of (scaleMm, weight), mapped to [lo, hi]."""

    def __init__(self, rng: np.random.Generator, octaves: list[tuple[float, float]], lo: float, hi: float, size: int = 256):
        self.lattices = [rng.random((size, size)) for _ in octaves]
        self.offsets = [rng.random(2) * size for _ in octaves]
        self.octaves, self.lo, self.hi, self.size = octaves, lo, hi, size

    def __call__(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        # float32 and flat gathers: texture needs no more precision, and this runs on every ray that hits the ground.
        a = np.asarray(a, dtype=np.float32)
        b = np.asarray(b, dtype=np.float32)
        total = np.zeros(a.shape, dtype=np.float32)
        n = self.size
        for lattice, offset, (scale, weight) in zip(self.lattices, self.offsets, self.octaves):
            flat = lattice.astype(np.float32).ravel()
            x = a * np.float32(1 / scale) + np.float32(offset[0])
            y = b * np.float32(1 / scale) + np.float32(offset[1])
            fi, fj = np.floor(x), np.floor(y)
            fx, fy = x - fi, y - fj
            fx = fx * fx * (3 - 2 * fx)
            fy = fy * fy * (3 - 2 * fy)
            i = fi.astype(np.int64) % n
            j = fj.astype(np.int64) % n
            i1 = (i + 1) % n
            row0, row1 = j * n, ((j + 1) % n) * n
            top = flat.take(row0 + i) * (1 - fx) + flat.take(row0 + i1) * fx
            bottom = flat.take(row1 + i) * (1 - fx) + flat.take(row1 + i1) * fx
            total += np.float32(weight) * (top * (1 - fy) + bottom * fy)
        weights = sum(weight for _, weight in self.octaves)
        return self.lo + (self.hi - self.lo) * (total.astype(np.float64) / weights)


@dataclass
class Surface:
    """A planar patch: sceneFromSurface maps its plane (a, b, 0) into the scene. Its front is +z of that frame."""
    pose: Pose
    inside: Callable[[np.ndarray, np.ndarray], np.ndarray]
    shade: Callable[[np.ndarray, np.ndarray], np.ndarray]
    outline: np.ndarray | None  # scene points of its convex outline, or None for the unbounded ground
    kind: str  # ground, object, support or marker
    marker: int = -1  # the index into Scene.markers
    black: Callable[[np.ndarray, np.ndarray], np.ndarray] | None = None  # the black square, for visibility


@dataclass
class Marker:
    id: int
    size_mm: float
    scene_from_marker: Pose
    layout: str
    cluster: int  # 0 the main group, 1 the disconnected one
    group: int  # the index of its spec.markers group (-1 for the disconnected group)
    registered_mm: float | None = None  # the inventory's size when it was printed at another (spec.misprinted); else size_mm

    @property
    def inventory_mm(self) -> float:
        return self.size_mm if self.registered_mm is None else self.registered_mm


@dataclass
class Scene:
    markers: list[Marker] = field(default_factory=list)
    surfaces: list[Surface] = field(default_factory=list)
    cameras: list[tuple[Pose, int]] = field(default_factory=list)  # (sceneFromCamera, cluster)
    mesh_vertices: np.ndarray | None = None  # the object proxy, scene frame
    mesh_triangles: np.ndarray | None = None
    object: dict = field(default_factory=dict)
    blocks: list[tuple[Pose, list[float]]] = field(default_factory=list)  # support boxes: (pose of the base's centre, size)


def rect(half_a: float, half_b: float):
    return lambda a, b: (np.abs(a) <= half_a) & (np.abs(b) <= half_b)


def rect_outline(pose: Pose, half_a: float, half_b: float) -> np.ndarray:
    return pose.apply([[-half_a, -half_b, 0], [half_a, -half_b, 0], [half_a, half_b, 0], [-half_a, half_b, 0]])


def face_frame(origin, normal, spin: float = 0.0) -> Pose:
    """A frame on a face: z = the outward normal, x horizontal (or scene x on a horizontal face), turned `spin` about z."""
    n = np.asarray(normal, dtype=float)
    n = n / np.linalg.norm(n)
    up = np.array([0.0, 0.0, 1.0])
    x = np.cross(up, n)
    x = np.array([1.0, 0.0, 0.0]) if np.linalg.norm(x) < 1e-9 else x / np.linalg.norm(x)
    y = np.cross(n, x)
    return Pose(np.column_stack([x, y, n]) @ rz(spin), origin)


def tag_bitmap(marker_id: int) -> np.ndarray:
    """The black square of tag36h11 `marker_id` as OpenCV draws it (`DICT_APRILTAG_36h11`): 8 × 8 cells, row 0 printed at top,
    True for white."""
    import cv2
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    bits = cv2.aruco.generateImageMarker(dictionary, int(marker_id), TAG36H11_BLACK_CELLS, borderBits=1)
    return bits > 127


#: The seed of each card's grain, with the marker's id: apart from the scene's generator, so that a scene without
#: spec.realism draws exactly what it did before.
GRAIN_SEED = 0x6A1


def halftone_threshold(coverage: float) -> float:
    """The level t of the spot function cos 2πu + cos 2πv above which a screen cell is inked, so that `coverage` of it is."""
    u = (np.arange(256) + 0.5) / 256
    spot = (np.cos(2 * np.pi * u)[:, None] + np.cos(2 * np.pi * u)[None, :]).ravel()
    return float(np.quantile(spot, 1 - coverage)) if coverage < 1 else -np.inf


def marker_surface(marker: Marker, index: int, quiet_cells: int, realism: dict | None = None) -> Surface:
    """The printed card: the black square (s = sizeMm) inside `quiet_cells` cells of white margin. `realism` (spec.realism)
    adds the paper's grain and prints the black as a halftone screen."""
    s = marker.size_mm
    cell = s / TAG36H11_BLACK_CELLS
    half = s / 2 + quiet_cells * cell
    bits = tag_bitmap(marker.id)
    realism = realism or {}
    grain = realism.get('printGrain', 0)
    pitch = realism.get('halftonePitchMm', 0)
    coverage = realism.get('inkCoverage', 1)
    texture = (Noise(np.random.default_rng([GRAIN_SEED, marker.id]), [(realism['grainMm'], 1.0), (realism['grainMm'] / 2.5, 0.6)],
                     -grain / 2, grain / 2, size=512) if grain > 0 else None)
    threshold = halftone_threshold(coverage) if pitch > 0 and coverage < 1 else None

    def black(a, b):
        return (np.abs(a) < s / 2) & (np.abs(b) < s / 2)

    def shade(a, b):
        col = np.clip(np.floor((a + s / 2) / cell).astype(np.int64), 0, 7)
        row = np.clip(np.floor((s / 2 - b) / cell).astype(np.int64), 0, 7)
        ink = black(a, b) & ~bits[row, col]
        if threshold is not None:
            # A 45° screen: the spot function in the screen's frame, inked above the threshold.
            u, v = (a + b) / (pitch * math.sqrt(2)), (b - a) / (pitch * math.sqrt(2))
            ink &= np.cos(2 * np.pi * u) + np.cos(2 * np.pi * v) > threshold
        value = np.where(ink, BLACK, WHITE)
        if texture is not None:
            value = value + (WHITE - BLACK) * texture(a, b)
        return value

    pose = marker.scene_from_marker
    return Surface(pose, rect(half, half), shade, rect_outline(pose, half, half), 'marker', index, black)


def card_half_diagonal(size_mm: float, quiet_cells: int) -> float:
    return (size_mm / 2 + quiet_cells * size_mm / TAG36H11_BLACK_CELLS) * math.sqrt(2)


class Placer:
    """Rejection sampling of non-overlapping footprints (x, y, r) on the support surface."""

    def __init__(self):
        self.footprints: list[tuple[float, float, float]] = []

    def place(self, rng: np.random.Generator, centre, radius_range, footprint: float, what: str) -> tuple[float, float]:
        for _ in range(2000):
            r = rng.uniform(*radius_range)
            angle = rng.uniform(0, 2 * math.pi)
            x, y = centre[0] + r * math.cos(angle), centre[1] + r * math.sin(angle)
            if all(math.hypot(x - fx, y - fy) >= footprint + fr + 3 for fx, fy, fr in self.footprints):
                self.footprints.append((x, y, footprint))
                return x, y
        raise PlacementError(f'Could not place {what} without overlap: widen its radiusMm or use fewer or smaller markers.')


def box_surfaces(pose: Pose, size, shade_for, kind: str, bottom: bool = False) -> list[Surface]:
    """The faces of a box standing on its base at `pose` (its frame's origin at the base's centre)."""
    sx, sy, sz = (v / 2 for v in size)
    faces = [([0, 0, 2 * sz], [0, 0, 1], sx, sy), ([sx, 0, sz], [1, 0, 0], sy, sz), ([-sx, 0, sz], [-1, 0, 0], sy, sz),
             ([0, sy, sz], [0, 1, 0], sx, sz), ([0, -sy, sz], [0, -1, 0], sx, sz)]
    if bottom:
        faces.append(([0, 0, 0], [0, 0, -1], sx, sy))
    out = []
    for origin, normal, ha, hb in faces:
        face = pose @ face_frame(origin, normal)
        out.append(Surface(face, rect(ha, hb), shade_for(), rect_outline(face, ha, hb), kind))
    return out


#: The stepped object: the base's share of the height, the block's share of the base's x and y, and the block's centre along x
#: as a share of x (it spans −0.45 x … 0.05 x: 3 mm in from the base's −x side at 60 mm).
STEP_BASE, STEP_BLOCK, STEP_OFFSET = 0.6, (0.5, 0.6), -0.2


def stepped_parts(pose: Pose, size) -> tuple[list[float], list[float], Pose]:
    """The stepped object's base and block sizes, and the block's pose (its base's centre on the base's top)."""
    x, y, z = size
    base = [x, y, STEP_BASE * z]
    block = [STEP_BLOCK[0] * x, STEP_BLOCK[1] * y, (1 - STEP_BASE) * z]
    return base, block, pose @ Pose(np.eye(3), [STEP_OFFSET * x, 0.0, STEP_BASE * z])


def box_mesh(pose: Pose, size) -> tuple[np.ndarray, np.ndarray]:
    sx, sy, sz = (v / 2 for v in size)
    v = np.array([[x, y, z] for z in (0, 2 * sz) for y in (-sy, sy) for x in (-sx, sx)], dtype=float)
    # Outward-facing (counter-clockwise from outside) triangles of the 6 faces.
    t = np.array([[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
                  [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]])
    return pose.apply(v), t


def cylinder(pose: Pose, radius: float, height: float, facets: int, shade_for) -> tuple[list[Surface], np.ndarray, np.ndarray]:
    """A right prism of `facets` sides approximating a cylinder: its visible surfaces and its closed mesh (scene frame)."""
    step = 2 * math.pi / facets
    apothem = radius * math.cos(step / 2)
    half_width = radius * math.sin(step / 2)
    surfaces = []
    for j in range(facets):
        theta = j * step
        face = pose @ face_frame([apothem * math.cos(theta), apothem * math.sin(theta), height / 2], [math.cos(theta), math.sin(theta), 0])
        surfaces.append(Surface(face, rect(half_width, height / 2), shade_for(), rect_outline(face, half_width, height / 2), 'object'))
    normals = np.array([[math.cos(j * step), math.sin(j * step)] for j in range(facets)])

    def inside_cap(a, b):
        return (np.multiply.outer(a, normals[:, 0]) + np.multiply.outer(b, normals[:, 1])).max(axis=-1) <= apothem

    rim = np.array([[radius * math.cos((j + 0.5) * step), radius * math.sin((j + 0.5) * step)] for j in range(facets)])
    top = pose @ Pose(np.eye(3), [0, 0, height])
    surfaces.append(Surface(top, inside_cap, shade_for(), top.apply(np.column_stack([rim, np.zeros(facets)])), 'object'))
    # Mesh: rim vertices at the bottom and top, plus the two cap centres.
    vertices = np.vstack([np.column_stack([rim, np.zeros(facets)]), np.column_stack([rim, np.full(facets, height)]),
                          [[0, 0, 0], [0, 0, height]]])
    bottom_c, top_c = 2 * facets, 2 * facets + 1
    triangles = []
    for j in range(facets):
        k = (j + 1) % facets
        triangles += [[j, k, facets + k], [j, facets + k, facets + j], [top_c, facets + j, facets + k], [bottom_c, k, j]]
    return surfaces, pose.apply(vertices), np.array(triangles)


def build_scene(spec: dict, rng: np.random.Generator) -> Scene:
    scene = Scene()
    quiet = spec['render']['quietCells']
    total = sum(g['count'] * (3 if g['layout'] == 'box' else 1) for g in spec['markers']) + spec['disconnected']['markers']
    ids = [int(i) for i in (rng.choice(587, size=total, replace=False) if spec['ids'] == 'random' else spec['ids'])]
    next_id = iter(ids)

    def texture(lo, hi, scales):
        return lambda: Noise(rng, scales, lo, hi)

    ground = Noise(rng, [(40.0, 1.0), (9.0, 0.6), (2.5, 0.3)], 0.3, 0.7)
    scene.surfaces.append(Surface(Pose.identity(), rect(GROUND_HALF_MM, GROUND_HALF_MM), ground, None, 'ground'))

    # The object proxy, at the origin with a random yaw.
    placer = Placer()
    obj = spec['object']
    yaw = rng.uniform(0, 2 * math.pi)
    object_pose = Pose(rz(yaw), [0, 0, 0])
    object_texture = texture(0.1, 0.95, [(6.0, 1.0), (1.8, 0.5)])
    if obj['shape'] == 'box':
        scene.surfaces += box_surfaces(object_pose, obj['sizeMm'], object_texture, 'object')
        scene.mesh_vertices, scene.mesh_triangles = box_mesh(object_pose, obj['sizeMm'])
        placer.footprints.append((0.0, 0.0, math.hypot(obj['sizeMm'][0], obj['sizeMm'][1]) / 2))
        scene.object = {'shape': 'box', 'sizeMm': list(obj['sizeMm'])}
    elif obj['shape'] == 'stepped':
        # Not a box (#209): a base of the whole footprint and STEP_BASE of the height, with a block on it (STEP_BLOCK of the
        # base's x and y, the rest of the height) set off towards −x. No face of the block is coplanar with one of the base's.
        base_size, block_size, block_pose = stepped_parts(object_pose, obj['sizeMm'])
        scene.surfaces += box_surfaces(object_pose, base_size, object_texture, 'object')
        scene.surfaces += box_surfaces(block_pose, block_size, object_texture, 'object')
        v1, t1 = box_mesh(object_pose, base_size)
        v2, t2 = box_mesh(block_pose, block_size)
        scene.mesh_vertices, scene.mesh_triangles = np.vstack([v1, v2]), np.vstack([t1, t2 + len(v1)])
        placer.footprints.append((0.0, 0.0, math.hypot(obj['sizeMm'][0], obj['sizeMm'][1]) / 2))
        scene.object = {'shape': 'stepped', 'sizeMm': list(obj['sizeMm'])}
    else:
        surfaces, scene.mesh_vertices, scene.mesh_triangles = cylinder(object_pose, obj['radiusMm'], obj['heightMm'], obj['facets'], object_texture)
        scene.surfaces += surfaces
        placer.footprints.append((0.0, 0.0, obj['radiusMm']))
        scene.object = {'shape': 'cylinder', 'radiusMm': obj['radiusMm'], 'heightMm': obj['heightMm'], 'facets': obj['facets']}
    scene.object['sceneFromObject'] = object_pose.to_json()

    def add_marker(size, pose, layout, cluster, group):
        scene.markers.append(Marker(next(next_id), float(size), pose, layout, cluster, group))

    for g, group in enumerate(spec['markers']):
        layout = group['layout']
        for _ in range(group['count']):
            size = float(rng.choice(group['sizesMm']))
            if layout == 'plane':
                x, y = placer.place(rng, (0, 0), group['radiusMm'], card_half_diagonal(size, quiet), f'a {size:g} mm plane marker')
                add_marker(size, Pose(rz(rng.uniform(0, 2 * math.pi)), [x, y, 0]), layout, 0, g)
            elif layout == 'box':
                side = rng.uniform(*group['boxMm'])
                x, y = placer.place(rng, (0, 0), group['radiusMm'], side * math.sqrt(2) / 2, f'a {side:.0f} mm support box')
                box = Pose(rz(rng.uniform(0, 2 * math.pi)), [x, y, 0])
                scene.surfaces += box_surfaces(box, [side] * 3, texture(0.6, 0.9, [(5.0, 1.0), (1.5, 0.4)]), 'support')
                scene.blocks.append((box, [side] * 3))
                sizes = [size] + [float(rng.choice(group['sizesMm'])) for _ in range(2)]
                for s in sizes:
                    # Turned any way on its face, the card spans up to its diagonal.
                    if 2 * card_half_diagonal(s, quiet) > 0.95 * side:
                        raise SpecError(f'A {s:g} mm marker with its margin, turned on a face, does not fit on a {side:.0f} mm support box: '
                                        'widen boxMm or use smaller markers.')
                add_marker(sizes[0], box @ Pose(rz(rng.uniform(0, 2 * math.pi)), [0, 0, side]), layout, 0, g)
                normals = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0]]
                for k, s in zip(rng.choice(4, size=2, replace=False), sizes[1:]):
                    n = normals[int(k)]
                    add_marker(s, box @ face_frame([n[0] * side / 2, n[1] * side / 2, side / 2], n, rng.uniform(0, 2 * math.pi)), layout, 0, g)
            elif layout == 'propped':
                half = card_half_diagonal(size, quiet)
                x, y = placer.place(rng, (0, 0), group['radiusMm'], half, f'a {size:g} mm propped marker')
                tilt = math.radians(rng.uniform(*group['tiltDeg']))
                azimuth = math.atan2(y, x) + math.radians(rng.uniform(-30, 30))
                normal = [math.sin(tilt) * math.cos(azimuth), math.sin(tilt) * math.sin(azimuth), math.cos(tilt)]
                pose = face_frame([x, y, 0.0], normal, rng.uniform(0, 2 * math.pi))
                # The card's lowest corner rests on the support (0.2 mm above it, the paper's edge).
                edge = half / math.sqrt(2)
                corners = pose.apply([[-edge, -edge, 0], [edge, -edge, 0], [edge, edge, 0], [-edge, edge, 0]])
                pose = Pose(pose.R, [x, y, 0.2 - float(corners[:, 2].min())])
                add_marker(size, pose, layout, 0, g)
            elif layout == 'raised':
                edge = card_half_diagonal(size, quiet) / math.sqrt(2)
                side = 2 * edge + 2
                x, y = placer.place(rng, (0, 0), group['radiusMm'], side * math.sqrt(2) / 2, f'a {size:g} mm raised marker')
                height = rng.uniform(*group['heightMm'])
                block = Pose(rz(rng.uniform(0, 2 * math.pi)), [x, y, 0])
                scene.surfaces += box_surfaces(block, [side, side, height], texture(0.6, 0.9, [(5.0, 1.0), (1.5, 0.4)]), 'support')
                scene.blocks.append((block, [side, side, height]))
                tilt = math.radians(rng.uniform(0, group['maxTiltDeg']))
                turn = float(rng.integers(4)) * math.pi / 2  # tilted about one of the block's sides
                normal = [math.sin(tilt) * math.cos(turn), math.sin(tilt) * math.sin(turn), math.cos(tilt)]
                # On a wedge on the block's top, square to the block (so the card does not overhang it), its lowest corner
                # just above the top.
                local = face_frame([0.0, 0.0, 0.0], normal)
                corners = local.apply([[-edge, -edge, 0], [edge, -edge, 0], [edge, edge, 0], [-edge, edge, 0]])
                pose = block @ Pose(local.R, [0.0, 0.0, height + 0.2 - float(corners[:, 2].min())])
                add_marker(size, pose, layout, 0, g)
            else:
                half = card_half_diagonal(size, quiet)
                x, y = placer.place(rng, (0, 0), group['radiusMm'], half, f'a {size:g} mm scattered marker')
                for _ in range(1000):
                    tilt = math.radians(rng.uniform(0, group['maxTiltDeg']))
                    azimuth = math.atan2(y, x) + math.radians(rng.uniform(-30, 30))
                    height = rng.uniform(*group['heightMm'])
                    if height >= half * math.sin(tilt) + 2:
                        break
                else:
                    raise SpecError('A tilted scattered marker would go through the support surface: raise heightMm.')
                normal = [math.sin(tilt) * math.cos(azimuth), math.sin(tilt) * math.sin(azimuth), math.cos(tilt)]
                add_marker(size, face_frame([x, y, height], normal, rng.uniform(0, 2 * math.pi)), layout, 0, g)

    dis = spec['disconnected']
    centre = (float(dis['offsetMm']), 0.0)
    if dis['markers']:
        far = Placer()
        for _ in range(dis['markers']):
            size = float(rng.choice(dis['sizesMm']))
            x, y = far.place(rng, centre, (40, 160), card_half_diagonal(size, quiet), f'a {size:g} mm disconnected marker')
            add_marker(size, Pose(rz(rng.uniform(0, 2 * math.pi)), [x, y, 0]), 'plane', 1, -1)

    # Placed (and spaced) at the registered size; printed, rendered and projected at the printed one.
    for entry in option(spec, 'misprinted'):
        marker = scene.markers[entry['marker']]
        marker.registered_mm, marker.size_mm = marker.size_mm, float(entry['printedMm'])

    for index, marker in enumerate(scene.markers):
        scene.surfaces.append(marker_surface(marker, index, quiet, option(spec, 'realism')))

    cams = spec['cameras']

    def spread(value):
        """A camera's radius or height: a [min, max] range drawn uniformly, else the value ± jitterMm."""
        return rng.uniform(*value) if isinstance(value, list) else value + rng.uniform(-1, 1) * cams['jitterMm']

    def orbit(count, target, cluster):
        start = rng.uniform(0, 2 * math.pi)
        arc = math.radians(cams['arcDeg'])
        for i in range(count):
            angle = start + (arc * i / count if cams['arcDeg'] >= 360 or count == 1 else arc * i / (count - 1))
            radius = spread(cams['radiusMm'])
            eye = [target[0] + radius * math.cos(angle), target[1] + radius * math.sin(angle), spread(cams['heightMm'])]
            roll = math.radians(rng.uniform(-1, 1) * cams['rollDeg'])
            scene.cameras.append((look_at(eye, target, roll_rad=roll), cluster))

    orbit(cams['count'], np.asarray(cams['targetMm'], dtype=float), 0)
    if dis['images']:
        orbit(dis['images'], np.array([centre[0], centre[1], 0.0]), 1)
    return scene
