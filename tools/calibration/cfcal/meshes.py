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


def stray_boundary_vertices(mesh: trimesh.Trimesh) -> np.ndarray:
    """The vertices of the boundary edges that are not part of a simple loop (boundary_loops' stray edges)."""
    loops, stray = boundary_loops(mesh)
    if not stray:
        return np.zeros(0, dtype=int)
    directed = defaultdict(int)
    for a, b, c in mesh.faces:
        for u, v in ((a, b), (b, c), (c, a)):
            directed[(int(u), int(v))] += 1
    boundary = {(u, v) for (u, v), n in directed.items() if n == 1 and (v, u) not in directed}
    in_loops = {(loop[k], loop[(k + 1) % len(loop)]) for loop in loops for k in range(len(loop))}
    return np.array(sorted({w for edge in boundary - in_loops for w in edge}), dtype=int)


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


def cap_planar(mesh: trimesh.Trimesh, loops: list[list[int]]) -> tuple[trimesh.Trimesh, int, int]:
    """Close boundary loops that lie in one horizontal plane (the footprint on the support plane) as flat polygons: nested
    loops are holes of the loop around them (an object that stands on a ring, a valley between the object and a ridge of the
    support), each outer loop and its holes are triangulated by ear clipping (new vertices only at triangle centroids, in
    the plane), so the cap is exactly as flat as the loops. Unlike a fan, right for any simple outline, convex or not. The
    faces use each boundary edge (u, v) as (v, u). Returns the mesh, the outlines capped flat, and those that could not be
    triangulated (not simple polygons in the plane) and were closed with a fan instead."""
    if not loops:
        return mesh, 0, 0
    xy = mesh.vertices[:, :2]
    polygons = [xy[loop] for loop in loops]
    area = np.array([_signed_area(p) for p in polygons])
    depth, parent = np.zeros(len(loops), int), np.full(len(loops), -1)
    for i, loop in enumerate(loops):
        probe = polygons[i][0]
        around = [j for j in range(len(loops)) if j != i and abs(area[j]) > abs(area[i]) and _inside(probe, polygons[j])]
        depth[i] = len(around)
        if around:
            parent[i] = min(around, key=lambda j: abs(area[j]))
    faces, extra, capped, fan = [], [], 0, []
    for i in np.flatnonzero(depth % 2 == 0):
        holes = [j for j in np.flatnonzero(parent == i) if depth[j] == depth[i] + 1]
        ring = list(loops[i]) if area[i] > 0 else list(loops[i])[::-1]  # counter-clockwise
        rings = [list(loops[j]) if area[j] < 0 else list(loops[j])[::-1] for j in holes]  # clockwise
        merged_ring = _bridge(xy, ring, rings)
        done = None if merged_ring is None else _triangulate(mesh.vertices, merged_ring, len(mesh.vertices) + len(extra))
        # The cap faces run each boundary edge against the faces beside it: against the loop's direction as given.
        flip = area[i] > 0
        if done is None:
            fan += [loops[i], *[loops[j] for j in holes]]
            continue
        tri, added = np.asarray(done[0]), done[1]
        faces.extend((tri[:, ::-1] if flip else tri).tolist())
        extra.extend(added)
        capped += 1 + len(holes)
    out = trimesh.Trimesh(np.vstack([mesh.vertices, np.asarray(extra, float).reshape(-1, 3)]),
                          np.vstack([mesh.faces, np.asarray(faces, int).reshape(-1, 3)]), process=False)
    for loop in fan:
        out = fill_loop(out, loop)
    return out, capped, len(fan)


def _signed_area(p: np.ndarray) -> float:
    q = np.roll(p, -1, axis=0)
    return 0.5 * float(np.sum(p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1]))


def _inside(point: np.ndarray, polygon: np.ndarray) -> bool:
    """Even-odd point-in-polygon test (a point on an edge may go either way)."""
    x, y = point
    a, b = polygon, np.roll(polygon, -1, axis=0)
    crosses = (a[:, 1] > y) != (b[:, 1] > y)
    with np.errstate(divide='ignore', invalid='ignore'):
        at = a[:, 0] + (y - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    return bool(np.count_nonzero(crosses & (x < at)) % 2)


def _cross(o, a, b):
    return (a[..., 0] - o[..., 0]) * (b[..., 1] - o[..., 1]) - (a[..., 1] - o[..., 1]) * (b[..., 0] - o[..., 0])


def _bridge(xy: np.ndarray, ring: list[int], holes: list[list[int]]) -> list[int] | None:
    """One polygon from an outer ring (counter-clockwise) and its holes (clockwise): each hole joined to the ring by a slit, a
    segment from a hole vertex to a ring vertex that crosses no edge and runs through the region between them. The slit's
    two ends appear twice in the result. None when a hole cannot be joined."""
    holes = sorted(holes, key=lambda h: -xy[h][:, 0].max())  # the rightmost first, as the classic construction does
    for h, hole in enumerate(holes):
        m = int(np.argmax(xy[hole][:, 0]))
        M = xy[hole[m]]
        ring_xy = xy[ring]
        others = [xy[r] for r in holes[h:]]
        edges_a = np.vstack([ring_xy, *others])
        edges_b = np.vstack([np.roll(ring_xy, -1, axis=0), *[np.roll(o, -1, axis=0) for o in others]])
        joined = None
        for k in np.argsort(np.linalg.norm(ring_xy - M, axis=1)):
            V = ring_xy[k]
            if _slit_is_clear(M, V, edges_a, edges_b) and _inside((M + V) / 2, ring_xy) and not any(
                    _inside((M + V) / 2, o) for o in others):
                joined = int(k)
                break
        if joined is None:
            return None
        turned = hole[m:] + hole[:m]
        ring = ring[:joined + 1] + turned + [turned[0]] + ring[joined:]
    return ring


def _slit_is_clear(p: np.ndarray, q: np.ndarray, a: np.ndarray, b: np.ndarray) -> bool:
    """Whether the segment p–q crosses none of the edges a–b and passes through none of their ends (other than at p and q)."""
    scale = max(float(np.linalg.norm(q - p)), 1e-9)
    eps = 1e-9 * scale * scale
    touches_end = (np.linalg.norm(a - p, axis=1) < 1e-9) | (np.linalg.norm(a - q, axis=1) < 1e-9) \
        | (np.linalg.norm(b - p, axis=1) < 1e-9) | (np.linalg.norm(b - q, axis=1) < 1e-9)
    P, Q = np.broadcast_to(p, a.shape), np.broadcast_to(q, a.shape)
    o1, o2 = _cross(P, Q, a), _cross(P, Q, b)
    o3, o4 = _cross(a, b, P), _cross(a, b, Q)
    crossing = (o1 * o2 < -eps * eps) & (o3 * o4 < -eps * eps) & ~touches_end
    if crossing.any():
        return False
    # A vertex lying on the slit itself.
    d = q - p
    t = ((a - p) @ d) / (scale * scale)
    off = np.abs(_cross(P, Q, a)) / scale
    on = (t > 1e-9) & (t < 1 - 1e-9) & (off < 1e-7 * scale)
    return not on.any()


#: A vertex within this of the line through its neighbours (mm) is on it, for the cap's triangulation: a planar cut through a
#: dense mesh leaves runs of nearly collinear points along a flat wall and points a few 1e-5 mm apart next to a vertex just
#: above the cut, which ear clipping would otherwise leave for last, as a sliver without area.
COLLINEAR_MM = 1e-3
#: The smallest cap triangle (mm²): ten times the area below which the degenerate step drops a triangle.
MIN_CAP_AREA_MM2 = 1e-8
#: The deepest fold allowed in the cap (mm): a triangle turned over by at most this across its longest side.
FOLD_MM = 1e-3


def _triangulate(vertices: np.ndarray, polygon: list[int], next_id: int) -> tuple[list[list[int]], list[np.ndarray]] | None:
    """Triangles (counter-clockwise, as vertex ids) of a simple counter-clockwise polygon of vertex ids, and the vertices it
    added (ids from next_id on). The points within COLLINEAR_MM of the line through their neighbours are set aside, the rest
    is ear-clipped, and each triangle with set-aside points on its sides is split into a fan: from its opposite corner when
    they are on one side, else round its centroid (a new vertex, in the plane), so no triangle lies along a line. None when
    the polygon cannot be triangulated, or a triangle would be too small to keep or folded back."""
    xy = vertices[:, :2]
    pts = xy[polygon]
    n = len(polygon)
    # The start: the lowest-leftmost point, a corner of the convex hull, never on a line between its neighbours.
    start = int(np.lexsort((pts[:, 1], pts[:, 0]))[0])
    order = [(start + k) % n for k in range(n)]
    kept, between = [order[0]], {}
    k = 0
    while k < n:
        a = order[k]
        j = k + 1  # the furthest point after a that keeps every point between within COLLINEAR_MM of the segment
        while j + 1 <= n and j + 1 - k <= 64:
            end = order[(j + 1) % n]
            inner = [order[m] for m in range(k + 1, j + 1)]
            if not _on_segment(pts[a], pts[end], pts[inner]):
                break
            j += 1
        if j >= n:  # wrapped round to the start
            between[len(kept) - 1] = [order[m] for m in range(k + 1, n)]
            break
        between[len(kept) - 1] = [order[m] for m in range(k + 1, j)]
        kept.append(order[j])
        k = j
    if kept[-1] == kept[0]:
        kept.pop()
    if len(kept) < 3:
        return None
    triangles = _ear_clip(pts[kept])
    if triangles is None:
        return None
    position = {p: q for q, p in enumerate(kept)}
    succ = {kept[q]: kept[(q + 1) % len(kept)] for q in range(len(kept))}
    faces, added = [], []
    for tri in triangles:
        corners = [kept[q] for q in tri]
        sides = []
        for u, v in zip(corners, corners[1:] + corners[:1]):
            sides.append([u, *(between.get(position[u], []) if succ[u] == v else [])])
        ring = [p for side in sides for p in side]
        split = [k for k, side in enumerate(sides) if len(side) > 1]
        if not split:
            faces.append([polygon[p] for p in ring])
        elif len(split) == 1:  # a fan from the opposite corner, along the one side with points on it
            k = split[0]
            run = sides[k] + [sides[(k + 1) % 3][0]]
            apex = polygon[sides[(k + 2) % 3][0]]
            faces += [[polygon[run[m]], polygon[run[m + 1]], apex] for m in range(len(run) - 1)]
        else:  # a fan round the centroid (a new vertex in the plane)
            c = next_id + len(added)
            added.append(vertices[[polygon[p] for p in corners]].mean(axis=0))
            faces += [[polygon[ring[m]], polygon[ring[(m + 1) % len(ring)]], c] for m in range(len(ring))]
    # No triangle may be so small that the degenerate step drops it (that would open the cap again), and none may fold back
    # by more than FOLD_MM: the points set aside, and a noisy cut, leave folds of a fraction of a micron, which change
    # neither the cap's area nor the volume (a flat cap's signed area is the outline's, however it is triangulated).
    f = np.asarray(faces)
    new = np.asarray(added, float).reshape(-1, 3)[:, :2]
    tri = np.where((f >= next_id)[..., None], new[np.clip(f - next_id, 0, max(len(new) - 1, 0))] if len(new) else 0,
                   xy[np.clip(f, 0, len(xy) - 1)])
    area = 0.5 * _cross(tri[:, 0], tri[:, 1], tri[:, 2])
    longest = np.max(np.linalg.norm(tri - np.roll(tri, -1, axis=1), axis=2), axis=1)
    if np.any(np.abs(area) <= MIN_CAP_AREA_MM2) or np.any(-2 * area / longest > FOLD_MM):
        return None
    return faces, added


def _on_segment(a: np.ndarray, b: np.ndarray, p: np.ndarray) -> bool:
    d = b - a
    length = float(np.linalg.norm(d))
    if length < 1e-12:
        return False
    t = ((p - a) @ d) / (length * length)
    off = np.abs(d[0] * (p[:, 1] - a[1]) - d[1] * (p[:, 0] - a[0])) / length
    return bool(np.all((t > 0) & (t < 1) & (off <= COLLINEAR_MM)) and np.all(np.diff(t) > 0))  # in order along it


def _ear_clip(pts: np.ndarray) -> list[list[int]] | None:
    """Triangles (counter-clockwise, as positions in pts) of a simple counter-clockwise polygon, by ear clipping. The best-shaped
    ear goes first (the largest height over its base, so that nearly collinear corners are clipped last, if ever, instead of
    being left for the end as a sliver); an ear is taken only when it turns left and no other corner lies inside it or on its
    sides (a copy of one of its corners, a slit's end, excepted). None when no ear is found (not a simple polygon)."""
    n = len(pts)
    if n < 3:
        return None
    scale = float(np.ptp(pts, axis=0).max()) or 1.0
    eps = 1e-12 * scale * scale
    nxt, prv = np.roll(np.arange(n), -1), np.roll(np.arange(n), 1)
    alive = np.ones(n, dtype=bool)
    triangles, left = [], n
    while left > 3:
        live = np.flatnonzero(alive)
        A, B, C = pts[prv[live]], pts[live], pts[nxt[live]]
        turn = _cross(A, B, C)
        base = np.einsum('ij,ij->i', C - A, C - A)
        quality = np.where(turn > eps, turn / np.maximum(base, 1e-30), -np.inf)
        found = None
        for k in np.argsort(-quality):
            if not np.isfinite(quality[k]):
                break
            i = live[k]
            a, c = prv[i], nxt[i]
            Pa, Pb, Pc = pts[a], pts[i], pts[c]
            cand = alive.copy()
            cand[[a, i, c]] = False
            cand &= ~(np.all(pts == Pa, axis=1) | np.all(pts == Pb, axis=1) | np.all(pts == Pc, axis=1))
            P = pts[cand]
            if len(P) and np.any((_cross(Pa, Pb, P) >= -eps) & (_cross(Pb, Pc, P) >= -eps) & (_cross(Pc, Pa, P) >= -eps)):
                continue
            found = i
            break
        if found is None:
            return None
        a, c = prv[found], nxt[found]
        triangles.append([int(a), int(found), int(c)])
        alive[found] = False
        nxt[a], prv[c] = c, a
        left -= 1
    a = int(np.flatnonzero(alive)[0])
    b, c = nxt[a], nxt[nxt[a]]
    if _cross(pts[a], pts[b], pts[c]) <= eps:
        return None
    triangles.append([a, int(b), int(c)])
    return triangles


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
