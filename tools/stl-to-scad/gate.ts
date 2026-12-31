import { inspectStl, repairFloat32Slivers } from '@canfactory/server';

/** CanFactory's own mesh gate, as `inspect` reports it: the verdict of the worker's `finishStl` (packages/server/src/render.ts),
 * which repairs float32 slivers (`repairFloat32Slivers`) and then validates the mesh with `inspectStl` (packages/server/src/mesh.ts)
 * as one closed, consistently wound, connected solid with positive volume. Nothing is reimplemented here: only the attribution
 * stamp, which rewrites the 80-byte header and nothing the gate reads, is left out. */
export type MeshGate =
  | { pass: true; triangles: number; volume: number; dimensions: { x: number; y: number; z: number }; meshRepairs: number }
  | { pass: false; error: string };

export function meshGate(bytes: Buffer): MeshGate {
  try {
    const repaired = repairFloat32Slivers(bytes);
    const info = inspectStl(repaired.bytes);
    return { pass: true, triangles: info.triangles, volume: info.volume, dimensions: info.dimensions, meshRepairs: repaired.repaired };
  } catch (error) {
    return { pass: false, error: error instanceof Error ? error.message : String(error) };
  }
}
