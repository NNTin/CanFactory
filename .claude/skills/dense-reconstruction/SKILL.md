---
name: dense-reconstruction
description: Dense 3D reconstruction of a solved calibration session with `cfcal dense` — COLMAP structure-from-motion on the CPU, aligned to the marker world frame by a Sim3 (or fixed marker poses as the fallback), then an OpenMVS dense mesh in millimetres — and reading the result honestly. Use when a solved calibration session (cfcal solve) needs the object's surface or mesh (Calibration epic #181, issue #190), or when asked why a dense reconstruction failed or looks wrong. For the whole photos-to-part workflow start at the photo-reconstruction skill.
---

# Dense reconstruction (`cfcal dense`)

`cfcal dense` turns the photos of a solved session into the object's mesh, **in the marker world frame, in mm**. COLMAP finds
the geometry from image features (it does not see the AprilTags); the marker solution supplies the metric frame.

One step of the workflow in `docs/calibration-workflow.md` (the `photo-reconstruction` skill is its index). Full reference:
`tools/calibration/README.md`, sections "Engines" and "cfcal dense". Before it: the `marker-reconstruction`
skill (`cfcal solve`). After it: `cfcal mesh-clean` and `cfcal validate` (the `reconstruction-validation` skill, #192)
judge the result. This step only reports numbers.

## What it needs

- **A solved session**: `cameras`, `images` and `solution.cameraPoses` from `cfcal solve`, and the photo directory.
- **The engines**: COLMAP 4.2.1 and OpenMVS 2.4.0, CPU builds from conda-forge, in the user-level prefix
  `~/.local/opt/calibration-engines/env`. They are not Python dependencies and are not in CI. Check them with:
  ```sh
  ~/.local/opt/calibration-engines/env/bin/colmap help | head -1   # "COLMAP 4.2.1 … without GPU support"
  ```
  If they are missing, install them as README.md "Engines" describes (micromamba from a pinned lockfile; no sudo, no Docker).
  Never vendor, copy or redistribute them. COLMAP is BSD, OpenMVS is AGPL-3.0, and both run only as external programs.
  Pinned containers (`--runner docker --colmap-image repo@sha256:… --openmvs-image repo@sha256:…`) are the documented
  alternative where a container runtime exists. The NUC has none.
- **Texture**: SfM and MVS match image texture. Plain, shiny or transparent objects fail (see below).

## Run it

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal dense solved.json --images photos/ -o work/
```

It writes `work/session.json` (the input plus `reconstruction`, `extensions["cfcal.dense"]` and a `dense` provenance entry),
`work/mesh.stl`, and the COLMAP and OpenMVS files with one log per engine step in `work/logs/`.

**It is heavy.** Always start it through `ao-heavy`, one heavy job at a time, in the foreground, never detached. Every engine
runs on at most two threads. Runtime grows with the number of photos and their resolution. 24 photos at 960 × 720 took
20 minutes on the NUC (15 of them in DensifyPointCloud) and about 1.5 GB of memory (measured by the opt-in
`tests/test_dense_integration.py` and `tests/test_run_integration.py`). For phone photos (4032 × 3024),
downscale:

| Flag | Effect |
| --- | --- |
| `--max-image-size 2000` | COLMAP features on images at most 2000 px wide (the keypoints are scaled back). |
| `--dense-max-image-size 2000` | The undistorted images that OpenMVS reads. |
| `--resolution-level N` (default 1) | DensifyPointCloud halves the images N times. 2 is about 4 × faster than 1. |
| `--refine`, `--refine-resolution-level N` | Run RefineMesh (opt-in since #209: on the phone-resolution rehearsal it biased the size by +0.7–1.4 mm while the dense points were within 0.05 mm; README.md, "RefineMesh (opt-in)"). A refined mesh must still pass `bbox-*`. |
| `--matcher sequential` | Photos in shooting order, many of them (over about 150). |
| `--fixed-poses` | **Fallback B**: no SfM; the solve's poses are held and the points are triangulated. |

## Read the output (before believing it)

1. **Alignment (option A).** `reconstruction.alignment`: `method: sim3-camera-centres`, `worldFromModel.scale`, `rmsMm`
   (inlier camera centres) and `count` (inliers). `extensions["cfcal.dense"].alignment` lists `sharedImages`,
   `outlierImages`, `thresholdMm` and each image's residual. **Judge it by these measured residuals, not by the solve's σ.**
   The solve's σ is a lower bound (marker-reconstruction skill). RMS below about 1 mm with nearly every image an inlier is
   good. Outlier images or an RMS of several mm mean that SfM or the solve has a wrong camera: find it in `residualsMm`.
   Cameras whose solve pose is weak (σ|t| above 0.5 % of the camera spread, e.g. a photo seen on one tag) are kept out of
   the fit and listed in `alignment.poseSigma.weakPoseImages` with their σ and residual; `exceedsTolerance: true` means the
   solve's poses as a whole are too uncertain for the alignment tolerance (improve the poses, do not loosen it).
2. **The independent scale check.** `extensions["cfcal.dense"].markerCheck` triangulates every marker's four corners in the
   aligned model, from the observations and the model's own cameras. Its `edgeRelErrorMedian` and `edgeRelErrorMaxAbs`
   compare the triangulated edges with the printed sizes. Over 0.5 % fails the epic's target, so do not report the mesh as
   metric. `solutionRmsMm` compares the corners with the solve's markers. These are a preview: `cfcal validate` re-measures
   them independently. **Until it has passed, say "unvalidated".**
3. **Registration.** `extensions["cfcal.dense"].sparse`: `registeredImages` out of `images`, `unregistered`, `points` and
   `meanReprojectionErrorPx` (below about 1 px is healthy). Unregistered photos contribute nothing.
4. **The mesh.** `reconstruction.mesh` is `mesh.stl`, in the world frame, in mm, with its `bboxMm`. It still contains the
   table and the markers around the object: cropping and cleanup are #192's job. If the user asked about the object's size,
   do not quote the raw bbox. Even cropped, a raw bbox reads large by the surface noise: 0.4–0.8 mm on the synthetic test
   (README.md, "Measured"), plus the skirt where the surface meets the table. The size comes from `cfcal validate`'s `bbox-*`
   after `mesh-clean --remove-skirt` (#209).
5. **Runtime and provenance.** `reconstruction.pipeline` lists every engine command with the exact conda-forge build and its
   SHA-256. `extensions["cfcal.dense"].runtime` gives the seconds per step.

## Failure modes and fixes

| Symptom | Cause | Fix |
| --- | --- | --- |
| `COLMAP registered no images`, or few `registeredImages` | Too little texture or overlap | Add texture (matte spray, a patterned cloth under the object), more photos at 10–20° steps, then retry, or use `--fixed-poses`. |
| `Only N images are both in the SfM model and the marker solution` | SfM and the solve share fewer than 3 images | Photos where markers are visible and the object is textured; or `--fixed-poses`. |
| `Alignment failed`, outlier images, `rmsMm` of several mm | A camera that is wrong in SfM (repeated texture) or in the solve (a bad marker) | Check that image's solve residuals (`cfcal.solve` residuals). Drop it (`used: false`) and run again. |
| Marker edges off by > 0.5 % while the alignment RMS is low | Wrong `sizeMm` (printer scaling) or intrinsics | Measure the black squares (`measuredSizeMm`), recalibrate the camera, solve again. |
| Holes or blobs on shiny, dark or plain surfaces | MVS cannot match them | Matte spray or texture. `--fixed-poses` does not help the dense step. |
| `not installed in …` | The engines are missing | Install them (README.md, "Engines"). Never fall back to a different engine silently. |
| Very long runtime | Full-resolution phone photos | `--max-image-size`, `--dense-max-image-size`, `--resolution-level 2`. |
| `point_triangulator moved a camera` | The engine did not hold the poses (a version change) | Report it. Do not use the output. |

## Then validate (#192)

```sh
PYTHONPATH=tools/calibration .data/calibration-tools/bin/python -m cfcal mesh-clean work/session.json -o work/cleaned.json \
  --stl work/object.stl --remove-support --remove-skirt --remove-markers --cap-support
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal validate work/cleaned.json -o work/validated.json \
  --model work/<extensions["cfcal.dense"].validateModel>
```

Always pass `--model`, the path in `extensions["cfcal.dense"].validateModel`. For option A that is the COLMAP model
**before** the Sim3 (`colmap/sparse-txt/N`), because validate applies `worldFromModel` itself. Giving it the already aligned
model would apply the Sim3 twice. Then follow the `reconstruction-validation` skill.

Report the alignment RMS and inliers, the marker-edge errors, the registered images and the runtime. Until `cfcal validate`
has passed, call the mesh unvalidated.
