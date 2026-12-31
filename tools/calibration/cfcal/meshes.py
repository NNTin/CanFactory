"""Triangle meshes for `cfcal mesh-clean` and `cfcal validate`: binary STL in mm, the world frame (docs/calibration.md,
"reconstruction"). trimesh does the I/O, components and sampling. Winding and hole filling are here, because trimesh's own
`fix_winding` needs networkx, which is not one of the approved dependencies (#181, question 2).
"""
from __future__ import annotations

import hashlib
import io
from collections import defaultdict, deque
from pathlib import Path

import numpy as np
import trimesh

#: Vertices closer than this are one vertex (mm). Far below any feature, far above float32's resolution at a metre.
MERGE_MM = 1e-4


class MeshError(ValueError):
    pass


def load(path: Path | str) -> trimesh.Trimesh:
    """An STL (binary or ASCII) as one mesh, with coincident vertices merged and nothing else changed."""
    try:
        mesh = trimesh.load(str(path), file_type='stl', force='mesh', process=False)
    except Exception as error:  # trimesh raises a variety of errors on a bad file
        raise MeshError(f'{path}: not a readable STL ({error}).') from None
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise MeshError(f'{path}: the STL has no triangles.')
    return merged(mesh)


def merged(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    out = trimesh.Trimesh(mesh.vertices.copy(), mesh.faces.copy(), process=False)
    out.merge_vertices(digits_vertex=int(round(-np.log10(MERGE_MM))))
    return out


def to_stl(mesh: trimesh.Trimesh, header: str = 'cfcal, mm, world frame') -> bytes:
    """Binary STL: 80-byte header, float32 coordinates, one normal per face."""
    data = trimesh.exchange.stl.export_stl(mesh)
    return header.encode('ascii', 'replace')[:80].ljust(80, b' ') + data[80:]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def from_stl_bytes(data: bytes) -> trimesh.Trimesh:
    return merged(trimesh.load(io.BytesIO(data), file_type='stl', force='mesh', process=False))


def keep_faces(mesh: trimesh.Trimesh, keep: np.ndarray) -> trimesh.Trimesh:
    """The mesh with only the faces where `keep` is true, unused vertices dropped."""
    out = trimesh.Trimesh(mesh.vertices, mesh.faces[np.asarray(keep, dtype=bool)], process=False)
    out.remove_unreferenced_vertices()
    return out


def face_components(mesh: trimesh.Trimesh) -> np.ndarray:
    """A component label per face (faces sharing an edge are connected)."""
    return trimesh.graph.connected_component_labels(mesh.face_adjacency, node_count=len(mesh.faces))


def drop_degenerate(mesh: trimesh.Trimesh, area_mm2: float = 1e-9) -> tuple[trimesh.Trimesh, int]:
    """Without zero-area triangles (which inspectStl refuses), and without duplicated faces."""
    tri = mesh.vertices[mesh.faces]
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    keep = area > area_mm2
    keep &= (mesh.faces[:, 0] != mesh.faces[:, 1]) & (mesh.faces[:, 1] != mesh.faces[:, 2]) & (mesh.faces[:, 0] != mesh.faces[:, 2])
    seen, unique = set(), np.zeros(len(mesh.faces), dtype=bool)
    for n, face in enumerate(mesh.faces):
        key = tuple(sorted(face))
        if keep[n] and key not in seen:
            seen.add(key)
            unique[n] = True
    return keep_faces(mesh, unique), int(len(mesh.faces) - unique.sum())


# --- boundaries and holes -----------------------------------------------------------------------------------------------


def boundary_loops(mesh: trimesh.Trimesh) -> tuple[list[list[int]], int]:
    """The closed boundary loops, each a list of vertex ids in the direction the faces use their edges, and the number of
    boundary edges that are not part of a simple loop (a non-manifold boundary)."""
    directed = defaultdict(int)
    for a, b, c in mesh.faces:
        for u, v in ((a, b), (b, c), (c, a)):
            directed[(int(u), int(v))] += 1
    # A boundary edge is used once, and its reverse not at all.
    boundary = [(u, v) for (u, v), n in directed.items() if n == 1 and (v, u) not in directed]
    nxt = defaultdict(list)
    for u, v in boundary:
        nxt[u].append(v)
    loops, used, stray = [], set(), 0
    for u, v in boundary:
        if (u, v) in used:
            continue
        loop, edges, ok = [u], [(u, v)], True
        current = v
        while current != u:
            options = [w for w in nxt[current] if (current, w) not in used and (current, w) not in edges]
            if len(options) != 1:
                ok = False
                break
            edges.append((current, options[0]))
            loop.append(current)
            current = options[0]
        used.update(edges)
        if ok and len(loop) >= 3:
            loops.append(loop)
        else:
            stray += len(edges)
    return loops, stray


def loop_perimeter(mesh: trimesh.Trimesh, loop: list[int]) -> float:
    p = mesh.vertices[loop]
    return float(np.linalg.norm(np.roll(p, -1, axis=0) - p, axis=1).sum())


def fill_loop(mesh: trimesh.Trimesh, loop: list[int]) -> trimesh.Trimesh:
    """Close one boundary loop with a fan around its centroid. The new faces use each boundary edge (u, v) as (v, u), so the
    winding agrees with the faces beside them. Right for the small, nearly flat holes it is used on, and for a star-shaped cut
    outline (a box or a cylinder cut by a plane); the result is checked by the mesh gate either way."""
    centre = mesh.vertices[loop].mean(axis=0)
    c = len(mesh.vertices)
    faces = [[loop[(k + 1) % len(loop)], loop[k], c] for k in range(len(loop))]
    return trimesh.Trimesh(np.vstack([mesh.vertices, centre]), np.vstack([mesh.faces, faces]), process=False)


# --- winding --------------------------------------------------------------------------------------------------------


def fix_winding(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, int, int]:
    """Make the winding consistent across every edge two faces share (a breadth-first walk that flips a face whose shared edge
    runs the same way as its neighbour's), then turn each closed component outwards (positive signed volume). Returns the mesh,
    the faces whose winding differs from the input's, and the components that were inside out."""
    faces = mesh.faces.copy()
    edge_faces = defaultdict(list)
    for n, face in enumerate(faces):
        for k in range(3):
            u, v = int(face[k]), int(face[(k + 1) % 3])
            edge_faces[(min(u, v), max(u, v))].append(n)
    neighbours = defaultdict(list)
    for (u, v), owners in edge_faces.items():
        if len(owners) == 2:
            a, b = owners
            neighbours[a].append((b, u, v))
            neighbours[b].append((a, u, v))

    def runs(face, u, v) -> bool:  # does the face use the edge as u → v?
        for k in range(3):
            if face[k] == u and face[(k + 1) % 3] == v:
                return True
        return False

    seen = np.zeros(len(faces), dtype=bool)
    components = []
    for start in range(len(faces)):
        if seen[start]:
            continue
        seen[start] = True
        queue, members = deque([start]), [start]
        while queue:
            f = queue.popleft()
            for g, u, v in neighbours[f]:
                if seen[g]:
                    continue
                # Consistent: the two faces use the shared edge in opposite directions.
                if runs(faces[f], u, v) == runs(faces[g], u, v):
                    faces[g] = faces[g][::-1]
                seen[g] = True
                queue.append(g)
                members.append(g)
        components.append(members)
    inverted = 0
    tri = mesh.vertices[faces]
    signed = np.einsum('ij,ij->i', tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0
    open_faces = {f for owners in edge_faces.values() if len(owners) != 2 for f in owners}
    for members in components:
        # An open component's signed volume depends on the origin: only closed ones are turned outwards.
        if not open_faces.isdisjoint(members):
            continue
        if signed[members].sum() < 0:
            faces[members] = faces[members][:, ::-1]
            inverted += 1
    # Count against the input, not the walk: a walk that starts on the one wrong face flips all the others first.
    original = mesh.faces
    same = np.zeros(len(faces), dtype=bool)
    for shift in range(3):
        same |= np.all(np.roll(original, shift, axis=1) == faces, axis=1)
    flipped = int((~same).sum())
    return trimesh.Trimesh(mesh.vertices, faces, process=False), flipped, inverted


def bbox(mesh: trimesh.Trimesh) -> dict:
    stored = mesh.vertices.astype(np.float32).astype(float)
    return {'min': [round(float(v), 4) for v in stored.min(axis=0)], 'max': [round(float(v), 4) for v in stored.max(axis=0)]}
