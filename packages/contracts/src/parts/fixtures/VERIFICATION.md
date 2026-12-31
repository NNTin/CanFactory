# Synthetic calibration box: reconstruction bundle to SCAD verification

Renderer: wasm — OpenSCAD version 2025.01.19 via openscad-wasm-prebuilt (Manifold backend). Tolerance: bbox ≤ 0.1 mm, volume ≤ 2 %, IoU ≥ 0.96, one closed manifold body; cell 0.2 mm.

| Part | Result | Size Δ (mm) | Volume Δ | IoU | Mean dev (mm) | Ref tris | SCAD bytes | Render (s) |
|---|---|---|---|---|---|---|---|---|
| synthetic-box | PASS | -0.000 / 0.000 / -0.000 | -0.00 % | 1.0000 | 0.000 | 12 | 1165 | 0.1 |

## Sources

- `synthetic-box`: source STL SHA-256 `e90ce28eb3daaacb2d9af3c3a41a6e907e841fe6715b28948f7d921a54bf55ba`, 73.40 × 74.78 × 50.00 mm

The source is the reconstruction bundle `references/synthetic-box.*` (cfcal bundle; `cfcal validate` verdict PASS).
Its mesh is in the calibration session's world frame, so the SCAD is verified in the placement the reconstruction found
(`RECONSTRUCTION_POSE=true`); the library draws it upright.
