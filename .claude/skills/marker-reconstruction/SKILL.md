---
name: marker-reconstruction
description: Spatial reconstruction from tag36h11 marker observations with `cfcal solve` — every camera pose and marker pose at metric scale, with 1σ, outlier rejection and diagnostics (components, duplicate ids, mis-sized markers, unconstrained images) — and reading the result honestly. Use when a calibration session has observations (cfcal detect) and cameras (cfcal intrinsics) and needs poses (Calibration epic #181, issue #189), when asked where the markers or cameras are, how accurate a solve is, or why a solve reports issues.
---

# Spatial reconstruction (`cfcal solve`)

The solve turns 2D marker corners into 3D: where each photo was taken and where each marker lies, in millimetres. It needs
only the observations and the cameras. **Marker positions are never an input**: place the markers anywhere they stay still,
at mixed heights and angles. No card is assumed flat: each card's slight bend or twist is fitted (#227).

Full reference: `tools/calibration/README.md`, section "cfcal solve". Conventions: `docs/calibration.md` ("World frame, gauge
and ground", "Components"). Before it: the `apriltag-detection` skill (observations) and the `camera-calibration` skill
(intrinsics).

## Run it

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal solve session.json -o session.json
```

| Flag | Use when |
| --- | --- |
| `--anchor ID` | You want a particular marker as the origin (for example, one fixed to the bench). Default: each component's most-observed marker. |
| `--ground-anchor` | The user **says** the anchor lies flat on the table. World +z is then up. Never assume it, and it is not needed: markers stand at mixed heights and angles, and without it `cfcal mesh-clean` fits the support plane to the dense mesh (#226). An override only. |
| `--refine-intrinsics` | The camera is only an `exif-estimate`, or the residuals look like distortion. It is kept only where the views constrain it, with fx = fy (square pixels, `solution.solver.squarePixels`). |
| `--free-aspect` | With `--refine-intrinsics`, refine fx and fy apart. Only for a camera whose pixels are not square; a phone's are. Without it the tie starts at the **mean** of fx and fy, also from a board profile with fx ≠ fy: to keep such a profile as calibrated, don't refine. |
| `--rigid-cards` | Hold every card perfectly flat, as before #227. Only to compare with an older solve; by default each card has a twist. |

Use `ao-heavy` on the NUC. A 60-image, 20-marker scene took 11.8 s and 143 MB on two threads (`tests/test_solve.py` records
it and holds it under 3 minutes and 2 GB). Running it again on its
own output is safe: the previous outliers are tried again.

## Read the output

1. **The world frame is the anchor marker's frame.** The scale is real; the origin and orientation are arbitrary. Report
   distances, sizes and angles, not raw coordinates, unless the user anchored on a marker that means something to them.
2. **Components.** Each `solution.components[]` entry has its own frame. Poses in different components **cannot be
   compared**, and the solve never merges them. If there are several, say so and ask for photos that bridge them.
3. **Residuals.** Read `solution.residuals.rmsPx` and `extensions["cfcal.solve"].sigmaScale` (the residuals ÷ the stated
   corner σ). A value near 1 is consistent; over 2 is the `residuals-above-sigma` issue (the intrinsics or the σ are wrong).
   The detector's σ are optimistic (#189), so over 2 at a small RMS is common, also on synthetic renders (2.26 × at
   0.064 px on the workflow's rehearsal; 11 × at 0.34 px on the first real-photo trial's WhatsApp photos): report it, but it says the σ are low, not that the poses are bad.
   The per-image and per-marker statistics in `extensions["cfcal.solve"].residuals` show where it goes wrong. Above the
   stated σ, the solve fits an error model (`extensions["cfcal.solve"].errorModel`: `floorPx`, a floor such as JPEG and print
   grain, and `relativeMisfit` × the tag's edge, such as a card that is not flat). When it is `active`, the outlier test, the
   weights and the σ use it (`sigmaEffPx` per observation), so the large tags, whose stated σ is the smallest, are not
   rejected first.
4. **Uncertainty.** Each pose has `sigma.translationMm` and `sigma.rotationRad` (1σ). The σ covers corner noise only. It does
   **not** cover held intrinsics that are wrong, or a detector's corner bias. On detected (not synthetic) corners, treat it as
   a lower bound: on the rendered fixture through `cfcal detect` the true errors were 7–10σ out (README.md, "The error
   budget"), while the poses stayed within 0.5 mm and 0.1° (`tests/test_solve.py`; 0.23 mm measured). Say this when you quote
   accuracy. **A self-calibrated camera's σ (`--refine-intrinsics`, `source: "self"`, its `stddev`) is a lower bound too**:
   on the same real photos, the first and second trials' solves put fx 9 px and cy 14 px apart, against a stated σ of
   1.1–2 px (workflow doc, "What σ means"). Report such a camera as not calibrated, its σ as a lower bound. `extensions["cfcal.solve"].errorBudget` lists the terms; the PIXY pilot's target is ±0.3 mm on features under
   50 mm and ±0.5 % overall.
5. **Outliers.** These are observations with `used: false` and the `outlier` flag, listed with a reason in
   `extensions["cfcal.solve"].outliers`. A few percent is normal; many in one image means the image itself is bad (blur, a
   moved marker). Many at the image's edge or on the large tags is `outliers-correlated`: the intrinsics are likely wrong.
6. **Cards.** Every card has a fitted twist, `extensions["cfcal.solve"].cards["tag36h11:N"].twistMm` with its `sigmaMm`: c0
   and c2 that far out of the card's plane, c1 and c3 the other way, so a bend or twist across it of about 2 × |twistMm|. The
   corners are drawn in so that every edge keeps its printed length, so the scale is still the printed edges'. The prior is
   σ 2 % of the edge around 0, so a flat card fits as before. `card-not-flat` names a card twisted by more than 1 % of its
   edge (0.5 mm on a 50 mm card) and 3σ. The solve fitted it, but a card that bends may also flex or rock between photos,
   which no twist describes. Pass the warning on with its number ("card N is bent by about X mm: reprint it on stiffer card
   or stiffen it").
7. **Issues.** Read `solution.issues`, as in the next section.

Per marker, `cfcal markers SOLVE.json` (#235; `cfcal run` runs it) gathers what is spread over the output: its used, rejected
(χ²) and set-aside counts, its size in the photos, its `scaleFactor` and twist, with a verdict (ok, watch, reprint / replace)
and the action to tell the user, by id and size, into `extensions["cfcal.markers"]`. Reprint comes from `marker-scale`,
`card-not-flat`, `duplicate-marker-id` or most of a tag's views rejected (watch instead when `outliers-correlated` points at
the intrinsics); watch at 0.8 of the scale or twist limit is the summary's own, advisory threshold (workflow doc, "Markers to
reprint").

## Failure modes and fixes

| Symptom (issue) | Cause | Fix |
| --- | --- | --- |
| `disconnected-components` | No image sees markers of both groups | **More overlap**: shoot images that see markers from both groups at once. |
| `marker-single-view`, `image-single-marker`, large σ on a marker | Too few views, or views from one direction | More images of that marker, from varied angles (30–60° apart). |
| `image-unconstrained`, `image-not-connected` | The image's markers were not detected or were rejected | **Re-detect** (the `apriltag-detection` skill), or drop the image. |
| Poses wrong by tens of degrees, high RMS on small tags | Tags too small and frontal (the flipped-IPPE ambiguity), with too few links to resolve it | **Larger tags**, closer shots, oblique views, more markers per image. |
| `marker-scale` (`scaleFactor` ≠ 1) | The printed size is not the inventory's `sizeMm` (printer scaling) | Measure the black square with calipers, set `measuredSizeMm` in the inventory, and solve again. Never "fix" it by editing the scale factor. |
| `duplicate-marker-id` (error) | Two printed markers share an id | Remove or replace one, then re-shoot or re-detect. The rejected twin's observations are listed. |
| `residuals-above-sigma`, errors growing towards the edges of the image | Wrong intrinsics or distortion | Use a board calibration or a profile (the `camera-calibration` skill), or `--refine-intrinsics`. |
| `card-not-flat` | The card is bent or twisted (paper on card, a soft or uneven support, a propped card that flexes) | The solve fitted the twist, so its poses still hold. Tell the user the card's number and how much it is bent, and to reprint it on stiffer card or stiffen it. If it also has many outliers, it moved between photos: fix it in place and re-shoot. |
| `outliers-correlated` | The rejections concentrate at the image's edge or on the largest tags: the views that pin the distortion are thrown away | Wrong intrinsics (or large cards that are not flat): calibrate a board or use a profile; with an EXIF estimate, `--refine-intrinsics`. |
| `intrinsics-estimated` | The camera is only an EXIF guess | `--refine-intrinsics` with at least 5 varied images, or calibrate a board. |
| `intrinsics-not-refined` | The camera is in fewer than 5 images (`MIN_INTRINSICS_IMAGES`), usually a minority image size | `cfcal run` harmonises one frame at several scales itself (#230); with another aspect ratio or lens, or `--no-harmonise`, drop them or give them their own profile (workflow doc, "Mixed resolutions"). |
| Whole cards rejected, evenly over the image | The card moved, flexed or rocked between photos (a slight bend or twist alone is fitted, `card-not-flat`; #227), or was solved with `--rigid-cards` | Make the card rigid and stationary: the paper fully glued to stiff board. Any height or angle is fine. Solve without `--rigid-cards`. |
| `intrinsics-unconstrained`, `intrinsics-weakly-constrained` | The views cannot determine K and the distortion | Do a board calibration. Do not quote self-calibrated accuracy as calibrated. |
| Many outliers in one image | Motion blur, or a marker that moved during the shoot | Re-shoot. Markers must not move between photos. |
| `not-converged`, `covariance-singular` | Degenerate geometry (all views from one direction, collinear markers) | More varied viewpoints, and markers off one line. |

Do not tune thresholds or drop observations by hand to make a solve look better. Report the residuals and σ as written.

Next, after a dense reconstruction: the `reconstruction-validation` skill (`cfcal mesh-clean`, `cfcal validate -o`). Its
checks rest on measurements, not on these σ, which are a lower bound.
