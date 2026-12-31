# Validation: cfcal synth: ring, seed 1

**PASS: every required check passed.**

- Mesh: `synthetic-box.stl`, 12 triangles, sha256 `e90ce28eb3daaacb…`
- Measured in: the dense model of model aligned by reconstruction.alignment.worldFromModel (scale 37): 6 of its cameras
- Session: `synth-ring-1`; written by cfcal validate (see the session’s provenance)

| Check | Status | Value | Tolerance | Unit | Required |
| --- | --- | ---: | ---: | --- | --- |
| `marker-edge-length` | pass | 0 | 0.5 | % | yes |
| `marker-edge-length-max` | pass | 0 | 0.3 | mm | yes |
| `holdout-marker-distance` | pass | 0.0003 | 1.8254 | mm | yes |
| `reprojection` | pass | 0 | 1 | px | yes |
| `reprojection-dense` | *not checked* |  |  |  | no |
| `alignment` | pass | 0 | 2.1639 | mm | yes |
| `mesh-integrity` | pass | 0 | 0 | count | yes |
| `bbox` | pass | 0 | 0.3 | mm | no |
| `bbox-x` | pass | 0 | 0.3 | mm | no |
| `bbox-y` | pass | 0 | 0.3 | mm | no |
| `bbox-z` | pass | 0 | 0.25 | mm | no |
| `completeness` | pass | 1 | 0.9 | ratio | yes |

## What each result says

- `marker-edge-length` (pass): Marker corners triangulated with the cameras of the dense model of model aligned by reconstruction.alignment.worldFromModel (scale 37): 6 of its cameras: the mean relative error of 32 edges of 8 marker(s) against their known sizes, i.e. the scale error of the mesh’s frame; \|-0.000 %\| against 0.5 %.
- `marker-edge-length-max` (pass): The worst single edge, relative to its tolerance: tag36h11:20 (60 mm) measures 60 mm, +0.000 mm against ±0.3 mm (0.3 mm under 50 mm, else 0.5 %). Marker corners triangulated with the cameras of the dense model of model aligned by reconstruction.alignment.worldFromModel (scale 37): 6 of its cameras.
- `holdout-marker-distance` (pass): 5 marker(s) held out in turn: each re-solved without its observations (anchor tag36h11:20 kept, and the original solve’s options: ground anchor yes, intrinsics refined no), then its pose predicted from its own corners with those cameras fixed, and compared with the solution. Worst: tag36h11:84, its corners up to 0.0003 mm off, against ±1.8254 mm for its 365.072 mm from the anchor (0.3 mm under 50 mm, else 0.5 %).
- `reprojection` (pass): The solution’s marker-corner reprojection, recomputed from its poses and cameras over 188 corners of the used observations in component 0: RMS 0.000 px (p95 0.0001 px, max 0.0001 px) against 1 px. A consistency check of the solve, not of the mesh.
- `reprojection-dense` (not_checked): The dense step (cfcal dense, #190) recorded no reprojection error of its feature tracks: not built yet, or not run on this session. Optional, but without it the dense model’s own fit is unknown.
- `alignment` (pass): The sim3-camera-centres alignment’s RMS against #189’s camera centres, recomputed from the dense model’s 6 camera centres mapped by worldFromModel (the dense step recorded 0 mm over 6 points): 0.000 mm against 2.16 mm, 0.5 % of the cameras’ spread (432.8 mm RMS from their centroid).
- `mesh-integrity` (pass): CanFactory’s mesh gate accepts it as the worker would: one closed, consistently wound solid of 12 triangles, 135000 mm³. (npm run stl-scad -- inspect → tools/stl-to-scad/gate.ts meshGate → packages/server/src/mesh.ts repairFloat32Slivers + inspectStl (the worker’s finishStl))
- `bbox` (pass): 3 reference dimension(s) along the smallest upright box (turned 131.29° about world z; x the longer horizontal side, y the shorter, z the height): all within tolerance; the worst, y, +0.000 mm against ±0.3 mm.
- `bbox-x` (pass): The mesh’s x extent along the smallest upright box (turned 131.29° about world z; x the longer horizontal side, y the shorter, z the height): 60.000 mm against the reference 60 mm, +0.000 mm, ±0.3 mm by the default rule.
- `bbox-y` (pass): The mesh’s y extent along the smallest upright box (turned 131.29° about world z; x the longer horizontal side, y the shorter, z the height): 45.000 mm against the reference 45 mm, +0.000 mm, ±0.3 mm by the default rule.
- `bbox-z` (pass): The mesh’s z extent along the smallest upright box (turned 131.29° about world z; x the longer horizontal side, y the shorter, z the height): 50.000 mm against the reference 50 mm, +0.000 mm, ±0.25 mm by the default rule.
- `completeness` (pass): The share of the surface of the whole mesh (13200 mm²; 2700 mm² lying on the support plane is left out) seen from two or more of 6 cameras: 1.000 (from one or more: 1.000), against at least 0.9. Unseen surface was filled in by the mesher, not measured. An estimate from 4000 seeded samples. Holes: 0 open boundary loop(s).

## Marker edges (triangulated in the mesh’s frame)

| Marker | Known (mm) | Views | Edges (mm) | Worst error (mm) |
| --- | ---: | ---: | --- | ---: |
| tag36h11:20 | 60 | 6 | 60, 60, 60, 60 | +0 |
| tag36h11:84 | 40 | 6 | 40, 40, 40, 40 | +0 |
| tag36h11:274 | 50 | 6 | 50, 50, 50, 50 | +0 |
| tag36h11:297 | 40 | 5 | 40, 40, 40, 40 | +0 |
| tag36h11:439 | 60 | 6 | 60, 60, 60, 60 | +0 |
| tag36h11:482 | 50 | 6 | 50, 50, 50, 50 | +0 |
| tag36h11:554 | 50 | 6 | 50, 50, 50, 50 | +0 |
| tag36h11:556 | 60 | 6 | 60, 60, 60, 60 | +0 |

## Held-out markers

| Marker | Views | Error (mm) | Tolerance (mm) | From anchor (mm) | Solver σ (mm, a lower bound) |
| --- | ---: | ---: | ---: | ---: | ---: |
| tag36h11:84 | 6 | 0.0003 | 1.8254 | 365.072 | – |
| tag36h11:274 | 6 | 0.0002 | 1.5698 | 313.9551 | – |
| tag36h11:439 | 6 | 0.0002 | 1.7552 | 351.0442 | – |
| tag36h11:482 | 6 | 0.0002 | 1.8601 | 372.0141 | – |
| tag36h11:554 | 6 | 0.0002 | 1.3024 | 260.4828 | – |

## Reference dimensions

| Axis | Reference (mm) | Measured (mm) | Error (mm) | Tolerance (mm) |
| --- | ---: | ---: | ---: | ---: |
| x | 60 | 60 | +0 | ±0.3 |
| y | 45 | 45 | +0 | ±0.3 |
| z | 50 | 50 | +0 | ±0.25 |

## Before using it

- Use a mesh as measured only when the verdict is PASS. `not_checked` is never a pass.
- The solver’s σ is a lower bound (#189: real errors sat 7–10 σ out); no result here rests on it.
- The default tolerances are the owner’s target (#181): ±0.3 mm under 50 mm, ±0.5 % overall. They are never loosened silently; an override is listed above.
- Dimensions from this mesh may be marked `measured` only from checks that passed (#193).
