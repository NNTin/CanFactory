# Calibration workflow for agents: from a photo folder to a measured part

You have been handed **a folder of photos** of an object among printed tag36h11 markers and **a marker inventory** (JSON).
This document is the whole procedure. Follow it from the repository root, in order. Every step is a tested `cfcal` command
(`tools/calibration`); this page says which one, what it reads and writes, when to stop and what to tell the user.

The method, the data format and the conventions are in [calibration.md](calibration.md). Each command's full reference is in
[tools/calibration/README.md](../tools/calibration/README.md). The `photo-reconstruction` skill is the index of the per-step
skills in `.claude/skills/`.

- [What you need](#what-you-need)
- [Setup](#setup)
- [The chain](#the-chain)
- [One command: `cfcal run`](#one-command-cfcal-run)
- [Step by step](#step-by-step)
- [Decision points](#decision-points)
- [What σ means, and what proves accuracy](#what-σ-means-and-what-proves-accuracy)
- [What to report to the user](#what-to-report-to-the-user)
- [Out of scope](#out-of-scope)
- [Rehearse on a synthetic scene](#rehearse-on-a-synthetic-scene)

## What you need

From the user:

| Input | Required | What it is |
| --- | --- | --- |
| The photo folder | yes | The original JPEG or PNG files, unedited (no crops, filters or re-saves), from **one** camera setup (lens, zoom, resolution, orientation). |
| The marker inventory | yes | A `canfactory.marker-inventory` JSON exported from the Calibration page's *Marker inventory* (or any session with `markers`): every printed marker's family, id and **black-square size** `sizeMm`, and `measuredSizeMm` where the user measured a print. **The scale comes only from these sizes.** |
| The camera | ask | One of: a saved profile's name; board photos of a printed sheet plus its sheet layout JSON; a camera file (`detect --camera`); or nothing (then the camera is an EXIF guess). See [No profile](#no-profile). |
| Does the anchor lie flat on the table? | ask | "Are the markers lying flat on the table the object stands on?" Only a "yes" lets you pass `--ground-anchor` (world +z up, the support plane z = 0). Never assume it. |
| Reference dimensions | ask | Sizes measured independently (calipers, the maker's figure), e.g. "34 mm wide, 21 mm tall". They become `--expect` and the `bbox-*` checks. **Without them no dimension can be measured**: `bbox` is `not_checked` and the report says DIMENSIONS UNVERIFIED, even on a PASS. |
| The part id | when bundling | Where the result goes in the parts library (`parts/<directory>/references/`, the part's id). |

Check the inventory before you start: `cfcal validate inventory.json` must say `valid canfactory.marker-inventory`.

## Setup

Everything runs locally, on the CPU. **There is no Docker on the NUC**, and none is needed.

1. **The Python tooling**, a `uv` venv under `.data/` (README.md, "Setup"):

   ```sh
   ao-heavy bash -c 'uv venv .data/calibration-tools --python 3.12 && \
     uv pip install --python .data/calibration-tools/bin/python -r tools/calibration/requirements.txt'
   export PYTHONPATH=tools/calibration
   PY=.data/calibration-tools/bin/python
   $PY -m cfcal --help
   ```

   Every command below is `$PY -m cfcal …` with `PYTHONPATH=tools/calibration`, from the repository root.

2. **Node and the repository's packages**, for `cfcal validate`'s mesh gate (CanFactory's own `inspectStl`): `npm ci`.
   Without them `mesh-integrity` is `not_checked` and no verdict can be PASS.

3. **The engines** for the dense step: **COLMAP 4.2.1 and OpenMVS 2.4.0, CPU builds from conda-forge**, installed by
   micromamba into a user prefix from a pinned lockfile (no sudo, nothing outside the prefix; README.md, "Engines"):

   ```sh
   ~/.local/opt/calibration-engines/env/bin/colmap help | head -1   # "COLMAP 4.2.1 … without GPU support": installed
   ao-heavy tools/calibration/engines/install.sh                    # only if that fails: → ~/.local/opt/calibration-engines
   ```

   COLMAP (BSD) and OpenMVS (AGPL-3.0) run only as external programs. Never copy, vendor or redistribute them. Pinned
   containers (`cfcal dense --runner docker --colmap-image repo@sha256:… --openmvs-image repo@sha256:…`) are a documented
   alternative **only on a machine that has a container runtime**; the NUC has none, so do not try it there.

**The NUC budget.** Run one heavy job at a time, in the foreground. Start every heavy command (`detect`, `intrinsics board`,
`solve`, `dense`, `validate -o`, `run`) through `ao-heavy`. `cfcal` caps itself at **two threads** (`CFCAL_THREADS=1`
lowers it; nothing raises it), and every engine step runs on two. **A run takes about 21 minutes per scene**, nearly all of
it the dense step (24 photos at 960 × 720: 20 minutes in `cfcal dense`, about 15 of them in DensifyPointCloud, 1.5 GB of
memory; detect, solve, mesh-clean and validate take well under a minute together). Downscale phone photos (see
[Step 4](#4-dense)), or it takes hours.

## The chain

Every step reads a **schema-valid session** and writes one: each command validates its input before it starts and its output
before it writes it, and refuses otherwise. `cfcal validate FILE` checks any of them at any time. Each step appends itself to
`provenance` and writes its own details under `extensions["cfcal.<command>"]`.

| # | Step | Command | Reads | Writes | Skill | Stop when |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | detect | `cfcal detect PHOTOS… --inventory INV -o detect.json [--camera CAM]` | photos, inventory | `observations`, `images`, `cameras` | `apriltag-detection` | exit ≠ 0; no usable observation |
| 2 | intrinsics | `cfcal intrinsics apply PROFILE detect.json -o intrinsics.json` (or `board`, or `--camera` in 1, or the EXIF estimate) | detect.json | `cameras` | `camera-calibration` | the profile does not hold (exit 2); no camera decision made |
| 3 | solve | `cfcal solve SESSION -o solve.json [--anchor ID] [--ground-anchor] [--refine-intrinsics]` | observations, cameras | `solution` (poses, σ, issues) | `marker-reconstruction` | exit ≠ 0; an `error` issue; `disconnected-components` (decide) |
| 4 | dense | `cfcal dense solve.json --images PHOTOS -o dense/ [--fixed-poses]` | solution, photos | `reconstruction` (alignment, mesh), `dense/mesh.stl` | `dense-reconstruction` | exit ≠ 0 (try fallback B once) |
| 5 | mesh-clean | `cfcal mesh-clean dense/session.json -o dense/cleaned.json --stl dense/object.stl --remove-markers [--remove-support --cap-support]` | reconstruction.mesh | the cleaned `object.stl` in `reconstruction.mesh` | `reconstruction-validation` | exit ≠ 0 |
| 6 | validate | `cfcal validate dense/cleaned.json -o dense/validated.json --model dense/<validateModel> [--expect …]` | everything above | `validation.checks[]`, `validated.validation.md` | `reconstruction-validation` | exit 1 (FAIL) or 3 (INCOMPLETE) |
| 7 | bundle | `cfcal bundle dense/validated.json --name PART --out parts/<dir>/references` | a PASS session | `PART.stl`, `PART.calibration.json`, `PART.validation.md` | `reconstruction-validation` | exit ≠ 0 (only a PASS is bundled) |
| 8 | stl-to-scad | the `stl-to-scad` skill, "From a reconstruction bundle" | the bundle | the part's SCAD and its measured dimensions | `stl-to-scad` | the bundle is not PASS; verify fails |

Then [docs/adding-parts.md, "Measured dimensions"](adding-parts.md#measured-dimensions) adds the part.

## One command: `cfcal run`

`cfcal run` is steps 1–7 in one command. It is a convenience, not a second implementation. It calls exactly the subcommands
above, prints each command line before it runs, and **stops at the first failed gate** with what failed and what to do next.
Every judgement is the subcommand's own: its exit code, the solve's issues, the verdict. `run.json` in the work directory
logs each command of the invocation and its exit code, and where and why it stopped (a resumed run starts a new log).

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal run shoot/photos \
  --inventory shoot/inventory.json -o shoot/work --profile pixel8-main-4080x3072 --ground-anchor \
  --max-image-size 2000 --dense-max-image-size 2000 \
  --expect x=34±0.3 --expect z=21 --bbox-frame upright \
  --name pixy-base --bundle-out parts/everyday-objects/references
```

| Flags | Step |
| --- | --- |
| `--camera FILE` \| `--profile NAME` \| `--exif-estimate` (exactly one; required) | 1–2: the camera decision ([No profile](#no-profile)) |
| `--anchor ID`, `--ground-anchor`, `--refine-intrinsics` | 3 |
| `--allow-disconnected` | 3: go on with one component ([Disconnected components](#disconnected-components)) |
| `--fixed-poses`, `--component`, `--max-image-size`, `--dense-max-image-size`, `--resolution-level`, `--max-resolution`, `--refine-resolution-level`, `--no-refine`, `--matcher`, `--timeout` | 4 (passed to `cfcal dense`) |
| `--mesh STL` | skip 4: clean and validate a mesh already in the solve's world frame (no alignment, so the verdict is at best INCOMPLETE) |
| `--crop`, `--support-z` | 5 (and 6) |
| `--expect`, `--bbox-frame`, `--holdout`, `--tolerance` | 6 |
| `--name`, `--bundle-out` | 7; without `--name` the run ends after a PASS |
| `--from STEP`, `--until STEP`, `--force` | resume from (or stop after) a step, on the outputs already in the work directory; replace earlier outputs |

The work directory:

```
WORK/photos -> PHOTOS         a link to the photo folder (none if PHOTOS is inside WORK)
WORK/detect.json              step 1          WORK/intrinsics.json   step 2 (--profile only)
WORK/solve.json               step 3
WORK/dense/                   step 4: cfcal dense's own (session.json, mesh.stl, colmap/, mvs/, logs/)
WORK/dense/cleaned.json       step 5, with WORK/dense/object.stl
WORK/dense/validated.json     step 6, with WORK/dense/validated.validation.md (the report)
WORK/run.json                 the log of the last invocation
```

Exit codes: 0 done; a failed subcommand's own (1 a validation FAIL or an invalid session, 2 bad arguments or a refusal, 3
INCOMPLETE); 4 a gate of `run`'s own (no usable observation, an EXIF camera not accepted, an `error` issue, disconnected
components). After a stop, fix the cause and resume with `--from <step>` (add `--force` where the step's output exists).

## Step by step

The same chain by hand, with the work directory's names. Use it to re-run one step, or to read each output before going on.
Set `PY=.data/calibration-tools/bin/python` and `export PYTHONPATH=tools/calibration`; `W=shoot/work`.

### 1. Detect

```sh
mkdir -p $W && ln -s "$(realpath shoot/photos)" $W/photos
ao-heavy $PY -m cfcal detect $W/photos/* --inventory shoot/inventory.json -o $W/detect.json [--camera CAM]
```

The session must be in the photos' folder or above it (`images[].file` is relative); the link makes that so. Read the
summary: markers per photo, photos per marker, flags. Photos with no usable marker contribute nothing. Ids not in the
inventory are rejected, never invented. Details: the `apriltag-detection` skill.

### 2. Intrinsics

One of ([No profile](#no-profile) says which):

```sh
$PY -m cfcal intrinsics apply pixel8-main-4080x3072 $W/detect.json -o $W/intrinsics.json   # a saved profile
ao-heavy $PY -m cfcal intrinsics board board/*.jpg --layout board/sheet-layout.json -o board/calibration.json  # then save it
# or step 1 with --camera FILE; or keep detect's exif-estimate camera (say so)
```

### 3. Solve

```sh
ao-heavy $PY -m cfcal solve $W/intrinsics.json -o $W/solve.json --ground-anchor   # or $W/detect.json
```

Read `solution.issues`, `solution.residuals` and `extensions["cfcal.solve"].sigmaScale`. Stop on any `error` issue
(`duplicate-marker-id`) and decide on `disconnected-components`. The warnings do not stop the chain; report them:

- **`residuals-above-sigma`**: the corner residuals are over 2 × the σ the detector states (the variance factor over 4).
  The detector's σ are optimistic (#189), so this is common, also on synthetic renders: the rehearsal below shows 2.26 ×
  with a corner RMS of 0.064 px. The poses' σ are scaled up by it. It matters when the RMS itself is large (over about
  0.5 px) or grows towards the image edges: then the intrinsics are wrong (calibrate, or `--refine-intrinsics`).
- **`not-converged`**: the outlier rounds did not settle, or the final adjustment stopped at its iteration limit, so the
  poses may not be at the minimum. It is not expected on a clean scene (an early round that reaches its limit and is then
  re-solved does not count). Report it; the validate checks still decide, and a weak geometry (views from one side,
  markers on one line) is the usual cause, which more varied photos fix.
- **`outliers-rejected`** (info): observations the χ² test set aside (the rehearsal: 5 of 130, oblique or partly covered
  tags). They are flagged `outlier` in `observations[]` and not used.

Details: the `marker-reconstruction` skill.

### 4. Dense

```sh
ao-heavy $PY -m cfcal dense $W/solve.json --images $W/photos -o $W/dense [--max-image-size 2000 --dense-max-image-size 2000]
```

About 20 minutes per scene on two threads, in the foreground (the rehearsal: 1190 s). For phone photos (4032 × 3024), downscale with
`--max-image-size 2000 --dense-max-image-size 2000` (and `--resolution-level 2` for a quick look). Read
`reconstruction.alignment` (`rmsMm`, `count`) and `extensions["cfcal.dense"].markerCheck` (edges against printed sizes):
these are measured. If it fails, see [Fallback B](#fallback-b). Details: the `dense-reconstruction` skill.

### 5. Mesh-clean

```sh
$PY -m cfcal mesh-clean $W/dense/session.json -o $W/dense/cleaned.json --stl $W/dense/object.stl \
  --remove-markers --remove-support --cap-support      # the last two need --ground-anchor in step 3, or --support-z
```

It judges nothing; holes over `--max-hole-mm` stay open and are listed. The support plane goes first, so marker cards
lying flat on the table go with it: `removed 0 faces on 0 marker card(s); 8 of the 8 markers lie on the support plane and
were removed with it` is the expected line when every marker is on the table (`onSupport` in the log lists them).
`--remove-markers` takes the cards off a stand or a box, above the support band. If the object is not the largest piece left, give
`--crop xmin,ymin,zmin,xmax,ymax,zmax` (world mm). Details: the `reconstruction-validation` skill.

### 6. Validate

```sh
ao-heavy $PY -m cfcal validate $W/dense/cleaned.json -o $W/dense/validated.json \
  --model $W/dense/<extensions["cfcal.dense"].validateModel> --expect x=34±0.3 --expect z=21 --bbox-frame upright
```

Always pass `--model`, the path in `extensions["cfcal.dense"].validateModel` (relative to `$W/dense`). Exit 0 PASS, 1 FAIL,
3 INCOMPLETE. The report is `$W/dense/validated.validation.md`.

### 7. Bundle, then 8. SCAD

```sh
$PY -m cfcal bundle $W/dense/validated.json --name pixy-base --out parts/everyday-objects/references
```

Only a PASS is bundled. Then the `stl-to-scad` skill ("From a reconstruction bundle") and
[adding-parts.md, "Measured dimensions"](adding-parts.md#measured-dimensions): the SCAD, the source and the part, whose
`measured` dimensions cite only checks that passed.

## Decision points

### No profile

Which camera to use, before the solve. `cfcal run` refuses to start without one of the three choices.

| Situation | Do | Report it as |
| --- | --- | --- |
| A profile exists for this phone, lens, resolution and orientation | `--profile NAME` (`cfcal intrinsics apply`; it refuses photos it does not hold for) | "calibrated (profile NAME, RMS … px)" |
| No profile, and accuracy matters | Ask for 15–30 photos of a printed sheet and its layout JSON; `cfcal intrinsics board`, then `intrinsics save`; then `--profile` | "calibrated from N board views" |
| A known camera file (another session's camera, a synthetic scene's) | `--camera FILE` | as its `source` says |
| No profile and no board photos | `--exif-estimate --refine-intrinsics`. The solve self-calibrates only where the views constrain it. | "**not calibrated**: EXIF estimate", and any `intrinsics-*` issue |

A refused profile (another resolution, orientation, lens, zoom, missing EXIF) means it does not hold: do not force it. See the
`camera-calibration` skill, "What invalidates a profile".

### Disconnected components

`disconnected-components`: the photos form groups that share no marker. Each group is solved in its own frame, and **they are
never merged**. `cfcal run` stops here.

- If the object is wholly inside one group (the others are stray photos), go on with `--allow-disconnected` (and
  `--component N` if it is not the largest). Report the other groups and their photos as unused.
- Otherwise ask the user for photos that see markers of both groups at once, and start again.

### Failed checks

`cfcal validate` exits 1 (FAIL) or 3 (INCOMPLETE). **Neither is validated.** Do not bundle, do not mark anything `measured`,
and **never loosen a tolerance to make it pass** (`--tolerance` is recorded and flagged; use it only when the user asks, and
say so). What each failure usually means:

| Check | Usually | Then |
| --- | --- | --- |
| `marker-edge-length`, `-max` | A wrong `sizeMm` (printer scaling), wrong intrinsics, a mis-scaled alignment | Measure the black squares (`measuredSizeMm`), calibrate the camera, solve again |
| `holdout-marker-distance` | A marker moved during the shoot, or a weak marker | Re-shoot with the markers still; more views of it |
| `reprojection`, `reprojection-dense` | Bad intrinsics or bad photos | Calibrate; drop blurred photos |
| `alignment` | A wrong camera in SfM or in the solve | Find it in `extensions["cfcal.dense"].alignment.residualsMm`; try fallback B |
| `mesh-integrity` | Holes or pieces left after cleaning | `--crop`, `--max-hole-mm`, better coverage |
| `completeness` | Surface seen from fewer than two cameras | More photos of the hidden sides |
| `bbox-*` | The mesh's size disagrees with the user's reference: a base skirt left by mesh-clean, surface noise (about 1 px on the object), or a wrong reference | Report both numbers and the measured size per axis (`extensions["cfcal.validate"].bbox`); never mark those dimensions measured. Shoot closer or at higher resolution; check the reference |

INCOMPLETE names the required checks that could not run: no dense step (`alignment`), no `npm ci` (`mesh-integrity`), no
`--model`. Supply what is missing and validate again.

### Fallback B

When `cfcal dense` fails in SfM (`COLMAP registered no images`, fewer than 3 images shared with the solve, `Alignment failed`):
re-run the dense step once with **`--fixed-poses`** (fallback B). It triangulates with the solve's camera poses held, so it
needs no SfM registration. It still needs texture for the dense matching: a plain, shiny or transparent object fails both
ways. Then ask for matte spray or a patterned surface. With `cfcal run`: `--from dense --force --fixed-poses`. Report which
mode the mesh came from (`reconstruction.alignment.method`: `sim3-camera-centres` is A, `fixed-marker-triangulation` is B).

### Other stops

- **`duplicate-marker-id`** (an `error`): two printed markers share an id. Remove one and re-shoot.
- **`marker-scale`**: a marker was printed at another size. Ask the user to measure it and set `measuredSizeMm`; never edit
  the scale.
- **No usable observation**: the inventory lists other ids than the photos show, or the tags are too small or blurred.

## What σ means, and what proves accuracy

**`cfcal solve`'s σ is a documented lower bound, never proof.** It is the corner noise propagated through the geometry and
does not cover systematic errors. On the rendered fixture through the real detector, the true pose errors are small (under
0.25 mm) but 7–10 σ out. **Pass and fail come only from `cfcal validate`'s empirical checks**: marker edges triangulated in
the mesh's frame against the printed sizes, held-out markers predicted by a solve that did not see them, the dense model's
measured alignment, CanFactory's own mesh gate, coverage, and the user's reference dimensions. `validate` quotes σ only
beside the held-out errors, labelled as a lower bound, and nothing depends on it. Never report σ as the accuracy.

**Scale is not size.** The scale checks (`marker-edge-length`, `-max`, `holdout-marker-distance`, `alignment`) show the frame is
metric; they say nothing about whether the mesh's surface is where the object's is. Only a direct dimension check, `bbox-x`,
`-y` or `-z` against the user's independent reference (`--expect`), does. A dimension read from the mesh may be `measured` only
along an axis whose `bbox-*` passed; `measured.ts` refuses anything else. Without `--expect`, a PASS says DIMENSIONS
UNVERIFIED. The synthetic rehearsal below shows why: every scale check passes and the mesh is still 4–5 mm oversize.

The accuracy target is the owner's (#181, question 9): **±0.3 mm on features under 50 mm and ±0.5 % overall**.

## What to report to the user

Always, in this order, whatever the outcome:

1. **The verdict**: PASS, FAIL or INCOMPLETE, and the checks table from `validated.validation.md` (each check's status, value
   and tolerance). If it stopped earlier, the step and `cfcal run`'s message.
2. **The camera**: profile, board calibration or "not calibrated (EXIF estimate)".
3. **What was used**: photos used of those given; markers posed; components (and any left out); outliers rejected.
4. **The dense step**: option A or fallback B; the alignment RMS and inliers; the marker-edge errors; registered photos.
5. **The dimensions** the user asked for, each with the `bbox-*` check that backs it. A value no passed `bbox-*` check backs is
   an estimate, and you say so; if the report says DIMENSIONS UNVERIFIED, say that no size was verified.
6. **Tolerances**: any override, and that it was asked for.
7. **The bundle** and the part (when PASS), and the runtime.

Do not call anything "validated" or "measured" without a PASS, nor any size "measured" without its passed `bbox-*` check. Do
not quote σ as accuracy. Say what was not checked.

## Out of scope

- **CanFactory never sees the photos.** Nothing is uploaded; the web app runs no photogrammetry; the browser's assistant
  cannot run these tools.
- **The camera model** is the phone's main lens, pinhole with OpenCV radial-tangential distortion. No fisheye or ultra-wide.
- **Markers:** tag36h11 only; no ArUco boards, chessboards or mirrored tags. Marker positions are never an input: they are
  solved from the photos.
- **Merging components**, and joint bundle adjustment of feature tracks with marker corners (#191, only if #192 and this
  workflow show option A out of tolerance).
- **GPU dense stereo** (COLMAP's needs CUDA, which the NUC lacks), and textureless objects without matte spray or texture.
- **Real-photo accuracy** is not yet measured: every threshold here is calibrated on synthetic renders. The PIXY pilot
  (#195) is the first real measurement.

## Rehearse on a synthetic scene

To check the setup, or this document, end to end with a known answer. `cfcal synth --handover` writes what a user would hand
over apart from the ground truth: the photos, the inventory and the camera. Work only from the handover, as you would from a
user's folder; the truth is for comparing afterwards.

```sh
export PYTHONPATH=tools/calibration; PY=.data/calibration-tools/bin/python; R=/tmp/cfcal-rehearsal
mkdir -p $R && cat > $R/spec.json <<'EOF'
{"image": {"width": 960, "height": 720}, "camera": {"focalPx": 960},
 "cameras": {"count": 24, "radiusMm": [300, 380], "heightMm": [160, 380], "jitterMm": 0, "rollDeg": 8, "arcDeg": 360,
             "targetMm": [0, 0, 20]},
 "render": {"supersample": 3, "quietCells": 2}}
EOF
ao-heavy $PY -m cfcal synth --preset ring --seed 7 --spec $R/spec.json --out $R/truth --handover $R/handover
```

The handover is `$R/handover/photos/` (24 photos), `$R/handover/inventory.json` and `$R/handover/camera.json`. What the
"user" says: the camera is `camera.json` (a known camera); the markers lie flat on the table (so `--ground-anchor`); the
object is a box of **60 × 45 × 50 mm** (length × width × height, by calipers); bundle it as `synthetic-ring-box` into
`$R/bundle`. Then run the workflow:

```sh
ao-heavy $PY -m cfcal run $R/handover/photos --inventory $R/handover/inventory.json -o $R/work \
  --camera $R/handover/camera.json --ground-anchor \
  --expect x=60 --expect y=45 --expect z=50 --bbox-frame upright \
  --name synthetic-ring-box --bundle-out $R/bundle
```

Expected (measured on the NUC, two threads; `tests/test_run_integration.py` asserts it):

**`cfcal run` stops at validate: FAIL, and nothing is bundled.** The scale is right and the size is not. Every scale,
alignment, reprojection, integrity and coverage check passes; the bounding-box checks fail. That FAIL is the correct verdict,
and the result to reproduce:

| Check | Status | Value (run 2; run 1) | Tolerance |
| --- | --- | --- | --- |
| `marker-edge-length` | pass | −0.045 %; −0.044 % | 0.5 % |
| `marker-edge-length-max` | pass | 0.081 mm; 0.079 mm | 0.25 mm |
| `holdout-marker-distance` | pass | 0.10 mm; 0.09 mm | 0.6–0.7 mm |
| `reprojection` | pass | 0.064 px | 1 px |
| `reprojection-dense` | pass | 0.355 px | 1 px |
| `alignment` | pass | 0.116 mm; 0.113 mm (24 of 24 cameras) | 1.74 mm |
| `mesh-integrity` | pass | | |
| `completeness` | pass | 0.99 | 0.9 |
| `bbox` | **fail** | the worst axis's error: 3.53 mm (x); 5.00 mm (y) | that axis's, 0.3 mm |
| `bbox-x`, `bbox-y`, `bbox-z` | **fail** | measured 63.5 × 48.4 × 50.6 mm; 64.0 × 50.0 × 50.7 mm, against 60 × 45 × 50 | 0.3, 0.3, 0.25 mm |

`bbox` is the summary of the three axis checks: it fails when any of them fails, and its value is the worst axis's error.
24 of 24 photos registered, about 7050 sparse points; the run takes about 21 minutes (20.9 and 21.3 min; `cfcal dense`
about 1190 s, DensifyPointCloud about 880 s). The solve warns `residuals-above-sigma` (2.26 ×, see [step 3](#3-solve)) and
rejects 5 of 130 observations; mesh-clean reports the 8 markers removed with the support plane ([step 5](#5-mesh-clean)).
The report's `Session` line says the session has no id: the handover's inventory has no `session` block.

A fresh agent that followed only this document reproduced it (#194): FAIL at validate on the bbox checks alone,
63.70 × 50.14 × 50.57 mm, every other check passing with the values above, nothing bundled, 20.9 minutes.
The size varies a little from run to run (the engines are not bit-reproducible); the test holds x within 61–66 mm, y within
46–52 mm and z within 50.3–51.5 mm, and requires every bbox check to fail and every other check to pass.

Why the size fails: `mesh-clean` removes the faces within 1 mm of the support plane, and the dense surface blends into the
table just above that, leaving a skirt 3–5 mm wide round the base that `--cap-support` then closes. Above the skirt the sides
still read 0.5–1.4 mm large, the surface noise of about 1 px (0.35 mm on the object at 960 × 720). Both are over the owner's
±0.3 mm. **This is what "scale is not size" means**: without `--expect`, this run would have passed with DIMENSIONS
UNVERIFIED, and its mesh is 3–5 mm oversize. So report it as: the frame is metric to 0.05 %, the mesh's size is not verified
(it fails the reference by 3.5 mm), and no dimension may be marked measured.

The same chain without the engines runs in CI: `tests/test_run.py` takes four synthetic cases (mixed marker sizes, varied
viewpoints, noisy and partly occluded tags, a disconnected group) through `cfcal run` with a stand-in for the dense step, and
asserts every check against the ground truth.
