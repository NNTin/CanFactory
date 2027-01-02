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
- [Real photos: the first trial](#real-photos-the-first-trial)
- [Out of scope](#out-of-scope)
- [Rehearse on a synthetic scene](#rehearse-on-a-synthetic-scene)

## What you need

From the user:

| Input | Required | What it is |
| --- | --- | --- |
| The photo folder | yes | The original JPEG or PNG files, unedited (no crops, filters or re-saves), from **one** camera setup (lens, zoom 1×, resolution, orientation). Photos sent through a messenger are not originals: see [Photos from a messenger](#photos-from-a-messenger-or-re-saved). Sizes mixed in one folder: see [Mixed resolutions](#mixed-resolutions). |
| The marker inventory | yes | A `canfactory.marker-inventory` JSON exported from the Calibration page's *Marker inventory* (or any session with `markers`): every printed marker's family, id and **black-square size** `sizeMm`, and `measuredSizeMm` where the user measured a print. **The scale comes only from these sizes.** |
| The camera | ask | One of: a saved profile's name; board photos of a printed sheet plus its sheet layout JSON; a camera file (`detect --camera`); or nothing (then the camera is an EXIF guess). `cfcal run --camera auto`, the default, takes a saved profile that holds, else the board photos, else the EXIF guess, and says which. See [No profile](#no-profile). |
| Does the anchor lie flat on the table? | no | Not needed: markers stand round the object at mixed heights and angles, and mesh-clean fits the support plane to the dense mesh (#226, [The object's support](#the-objects-support)). Only if the user says the anchor lies flat on the support may you pass `--ground-anchor` (world +z up, the support plane z = 0), as an override. Never assume it. |
| Reference dimensions | ask | Sizes measured independently (calipers, the maker's figure), e.g. "34 mm wide, 21 mm tall". They become `--expect` and the `bbox-*` checks. **Without them no dimension can be measured**: `bbox` is `not_checked` and the report says DIMENSIONS UNVERIFIED, even on a PASS. |
| The part id | when bundling | Where the result goes in the parts library (`parts/<directory>/references/`, the part's id). |

Check the inventory before you start: `cfcal validate inventory.json` must say `valid canfactory.marker-inventory`.

## Setup

Everything runs locally, on the CPU. **There is no Docker on the NUC**, and none is needed.

1. **The Python tooling**, a `uv` venv under `.data/`, built by the one setup entry point (README.md, "Setup"), which then
   runs `cfcal doctor`: it checks the Python, the pinned packages, the engines (point 3), npm and `node_modules` (point 2)
   and the profile stores, and says what is missing and the command that provides it. **It never installs system
   packages**, engines or Node.

   ```sh
   ao-heavy tools/calibration/setup.sh          # uv venv + requirements, then cfcal doctor; --no-engines without a dense step
   export PYTHONPATH=tools/calibration
   PY=.data/calibration-tools/bin/python
   $PY -m cfcal doctor                          # again at any time: changes nothing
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
lowers it; nothing raises it), and every engine step runs on two. **A run takes about 20 minutes per scene**, nearly all of
it the dense step (24 photos at 960 × 720: 16.5 minutes in `cfcal dense`, about 15 of them in DensifyPointCloud, 1.5 GB of
memory; 24 phone photos downscaled to 2000 px: 20 minutes; detect, solve, mesh-clean and validate take a minute or two
together). Downscale phone photos (see
[Step 4](#4-dense)), or it takes hours.

## The chain

Every step reads a **schema-valid session** and writes one: each command validates its input before it starts and its output
before it writes it, and refuses otherwise. `cfcal validate FILE` checks any of them at any time. Each step appends itself to
`provenance` and writes its own details under `extensions["cfcal.<command>"]`.

| # | Step | Command | Reads | Writes | Skill | Stop when |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | detect | `cfcal detect PHOTOS… --inventory INV -o detect.json [--camera CAM]` | photos, inventory | `observations`, `images`, `cameras` | `apriltag-detection` | exit ≠ 0; no usable observation |
| 2 | intrinsics | `cfcal intrinsics apply PROFILE detect.json -o intrinsics.json` (or `board`, or `--camera` in 1, or the EXIF estimate) | detect.json | `cameras` | `camera-calibration` | the profile does not hold (exit 2); two saved profiles hold (run: exit 4) |
| 3 | solve | `cfcal solve SESSION -o solve.json [--anchor ID] [--ground-anchor] [--refine-intrinsics [--free-aspect]]` | observations, cameras | `solution` (poses, σ, issues) | `marker-reconstruction` | exit ≠ 0; an `error` issue; `disconnected-components` (decide) |
| 4 | dense | `cfcal dense solve.json --images PHOTOS -o dense/ [--fixed-poses]` | solution, photos | `reconstruction` (alignment, mesh), `dense/mesh.stl` | `dense-reconstruction` | exit ≠ 0 (try fallback B once) |
| 5 | mesh-clean | `cfcal mesh-clean dense/session.json -o dense/cleaned.json --stl dense/object.stl --remove-markers [--remove-support --remove-skirt --cap-support]` | reconstruction.mesh | the cleaned `object.stl` in `reconstruction.mesh` | `reconstruction-validation` | exit ≠ 0 |
| 6 | validate | `cfcal validate dense/cleaned.json -o dense/validated.json --model dense/<validateModel> [--expect …]` | everything above | `validation.checks[]`, `validated.validation.md` | `reconstruction-validation` | exit 1 (FAIL) or 3 (INCOMPLETE) |
| 7 | bundle | `cfcal bundle dense/validated.json --name PART --out parts/<dir>/references` | a PASS session | `PART.stl`, `PART.calibration.json`, `PART.validation.md` | `reconstruction-validation` | exit ≠ 0 (only a PASS is bundled) |
| 8 | stl-to-scad | the `stl-to-scad` skill, "From a reconstruction bundle" | the bundle | the part's SCAD and its measured dimensions | `stl-to-scad` | the bundle is not PASS; verify fails |

Then [docs/adding-parts.md, "Measured dimensions"](adding-parts.md#measured-dimensions) adds the part.

## One command: `cfcal run`

`cfcal run` is steps 1–7 in one command, **from a photo folder to a bundle or a FAIL report, plus previews** (#230). It is a
convenience, not a second implementation. It calls exactly the subcommands above, prints each command line before it runs,
and **stops at the first failed gate** with what failed and what to do next. Every judgement is the subcommand's own: its
exit code, the solve's issues, the verdict. The one command is:

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal run shoot/photos \
  --inventory shoot/inventory.json -o shoot/work --expect x=34±0.3 --expect z=21
```

No camera flag and no size flag are needed:

- **The camera is `--camera auto`**: a saved profile that holds for every photo; else a board calibration, when
  `--board-photos DIR --board-layout LAYOUT` are given (`cfcal intrinsics board` into `WORK/board/board.json`, which detect
  then uses); else the EXIF estimate, with `--refine-intrinsics` turned on. `run` prints the choice and why ("camera (auto):
  exif-estimate: not calibrated: EXIF estimate (no saved profile, no --board-photos) …") and records it in `run.json` and in
  the sessions (`extensions["cfcal.run"].camera`). Two saved profiles that both hold stop the run (exit 4): choose one with
  `--profile`. An explicit `--camera FILE`, `--profile NAME` or `--exif-estimate` still wins. See [No profile](#no-profile).
- **Mixed image sizes are harmonised** when they are one frame scaled: `cfcal harmonise` downscales the larger photos to the
  smallest size by the exact factor (INTER_AREA, lossless PNG in `WORK/harmonised/`, the EXIF block kept, the originals
  never touched), and detect and dense read that set. It says so in the summary, `run.json` (`harmonised`), the sessions
  (`extensions["cfcal.run"].harmonised`) and the report, as a re-save. Other aspect ratios, orientations or lenses stop the
  run before detect (exit 4) with the advice of [Mixed resolutions](#mixed-resolutions); `--no-harmonise` opts out.
- **After the chain, also after a stop**, `cfcal preview` writes `WORK/preview/` (the raw and cleaned meshes from four sides,
  and tight marker-detection crops with the corners c0..c3, green used, orange rejected by the solve's χ² test, red set aside
  in detect; **crops only, never a full frame**, because the photos can be private; `--no-preview` skips it) and `cfcal report`
  writes `WORK/report.md` ([What to report](#what-to-report-to-the-user); `--compare OTHER_WORK` adds a before/after column).
- **`run.json`** logs each command of the invocation, its exit code, its start, end and seconds, the camera chosen and why,
  what was re-saved, and where and why it stopped (a resumed run starts a new log).
- **Nothing is published.** No step uploads anything or writes a gist; publishing a report is a deliberate manual act.

With a profile, phone-photo downscaling for the dense step, the size references and a bundle:

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal run shoot/photos \
  --inventory shoot/inventory.json -o shoot/work --profile pixel8-main-4080x3072 --ground-anchor \
  --max-image-size 2000 --dense-max-image-size 2000 \
  --expect x=34±0.3 --expect z=21 --bbox-frame upright \
  --name pixy-base --bundle-out parts/everyday-objects/references
```

| Flags | Step |
| --- | --- |
| `--camera auto` (the default) \| `--camera FILE` \| `--profile NAME` \| `--exif-estimate` (at most one explicit); `--board-photos DIR --board-layout LAYOUT` (auto only); `--allow-missing-exif` | 1–2: the camera decision ([No profile](#no-profile)) |
| `--no-harmonise` | before 1: keep mixed sizes as they are (one camera per size) |
| `--anchor ID`, `--ground-anchor`, `--refine-intrinsics`, `--free-aspect`, `--rigid-cards` | 3 |
| `--allow-disconnected` | 3: go on with one component ([Disconnected components](#disconnected-components)) |
| `--fixed-poses`, `--component`, `--max-image-size`, `--dense-max-image-size`, `--resolution-level`, `--max-resolution`, `--refine`, `--refine-resolution-level`, `--matcher`, `--timeout` | 4 (passed to `cfcal dense`) |
| `--mesh STL` | skip 4: clean and validate a mesh already in the solve's world frame (no alignment, so the verdict is at best INCOMPLETE) |
| `--crop`, `--support-z` | 5 (and 6) |
| `--expect`, `--bbox-frame`, `--holdout`, `--tolerance` | 6 |
| `--name`, `--bundle-out` | 7; without `--name` the run ends after a PASS |
| `--no-preview`, `--compare OTHER_WORK` | after 7: `cfcal preview` and `cfcal report` |
| `--from STEP`, `--until STEP`, `--force` | resume from (or stop after) a step (`detect` … `bundle`, `preview`, `report`), on the outputs already in the work directory; replace earlier outputs |

The work directory:

```
WORK/photos -> PHOTOS         a link to the photo folder (none if PHOTOS is inside WORK)
WORK/harmonise.json           before step 1, mixed sizes only: what was re-saved; WORK/harmonised/ the set detect reads
WORK/board/board.json         before step 1, --camera auto with --board-photos and no profile holding
WORK/detect.json              step 1          WORK/intrinsics.json   step 2 (--profile, or a profile auto chose)
WORK/solve.json               step 3
WORK/dense/                   step 4: cfcal dense's own (session.json, mesh.stl, colmap/, mvs/, logs/)
WORK/dense/cleaned.json       step 5, with WORK/dense/object.stl
WORK/dense/validated.json     step 6, with WORK/dense/validated.validation.md (the report)
WORK/preview/                 cfcal preview: mesh-raw.png, mesh-raw-near-object.png, mesh-cleaned.png, detections.png
WORK/report.md                cfcal report
WORK/run.json                 the log of the last invocation
```

Exit codes: 0 done; a failed subcommand's own (1 a validation FAIL or an invalid session, 2 bad arguments or a refusal, 3
INCOMPLETE); 4 a gate of `run`'s own (sizes that are not one frame scaled, two saved profiles that both hold, no usable
observation, an EXIF camera where another was asked for, an `error` issue, disconnected components). The preview and the
report are written after a stop too, and the exit code stays the stop's. After a stop, fix the cause and resume with `--from <step>` (add `--force` where the step's output exists).

## Step by step

The same chain by hand, with the work directory's names. Use it to re-run one step, or to read each output before going on.
Set `PY=.data/calibration-tools/bin/python` and `export PYTHONPATH=tools/calibration`; `W=shoot/work`.

### 1. Detect

```sh
mkdir -p $W && ln -s "$(realpath shoot/photos)" $W/photos
ao-heavy $PY -m cfcal detect $W/photos/* --inventory shoot/inventory.json -o $W/detect.json [--camera CAM]
```

The session must be in the photos' folder or above it (`images[].file` is relative); the link makes that so. Read the
summary: markers per photo, photos per marker (used / detected), flags. Photos with no usable marker contribute nothing; a
marker "detected N times, none used" is in the photos but was set aside each time (the flag counts say why). "Photos per
marker" counts images, a rejected detection (`duplicate-in-image`) included; the warning counts detections, so a marker
twice in one photo reads `0 / 1` and "detected 2 times". A marker `occluded` in **every** photo is usually its print: a
white border cut inside the 2-cell quiet zone (the first trial's 100 mm marker: `occludedFraction` 4.9–10.6 % in 21 of 21
detections). Reprint it with the full quiet zone and cut outside it. Check the summary's `cameras:` line too (or `cameras[]` in the
session): more than one camera (detect warns) means [mixed resolutions](#mixed-resolutions). Ids not in the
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
  with a corner RMS of 0.064 px, and real photos more (the first trial: 11 ×). The solve then fits an error model to the
  residuals (`extensions["cfcal.solve"].errorModel`: a floor in px and a part growing with the tag's edge, on top of the
  stated σ), and the outlier test, the weights and the poses' σ use it, so that the large tags, whose stated σ is the
  smallest, are not the first rejected. It matters when the RMS itself is large (over about 0.5 px) or grows towards the
  image edges: then the intrinsics are wrong (calibrate, or `--refine-intrinsics`).
- **`outliers-correlated`**: the rejected observations concentrate at the image's edge or on the largest tags. Those are
  the views that pin the distortion, so the intrinsics are likely wrong (or the large cards not flat). Report it; calibrate
  with a board or a profile, or, with an EXIF estimate, solve with `--refine-intrinsics`.
- **`card-not-flat`**: a card is bent or twisted by more than 1 % of its edge (0.5 mm on a 50 mm card). The solve fits each
  card's twist, with the corners drawn in so that the edges keep their printed length, so its poses still hold and its views
  are not rejected for it (#227). Report the card's number and how much it is bent (the message gives both), and advise
  reprinting it on stiffer card or stiffening it: a card that bends may also flex or rock between photos, and many outliers
  on it say it did. `--rigid-cards` holds every card flat (as before #227), only to compare with an older solve.
- **`not-converged`**: the outlier rounds did not settle, or the final adjustment stopped at its iteration limit, so the
  poses may not be at the minimum. It is not expected on a clean scene (an early round that reaches its limit and is then
  re-solved does not count). Report it; the validate checks still decide, and a weak geometry (views from one side,
  markers on one line) is the usual cause, which more varied photos fix.
- **`intrinsics-not-refined`**: with `--refine-intrinsics`, a camera in fewer than 5 images (`MIN_INTRINSICS_IMAGES`) keeps
  its start. Usually a minority resolution: see [Mixed resolutions](#mixed-resolutions).
- **fx = fy.** `--refine-intrinsics` ties fx = fy **at their mean**, whatever the start, a board profile with fx ≠ fy
  included. Keep a board profile's fx ≠ fy by not refining, or pass `--free-aspect`.
- **Bent or twisted cards.** The solve fits each card's slight twist (#227), so a card that is not planar is no longer
  rejected wholesale, and `card-not-flat` (above) names one bent by more than 1 % of its edge. Each card must still be
  rigid during the shoot: the paper fully glued to stiff board, so that it does not flex or rock between photos, which no
  twist describes. Its height and angle do not matter.
- **`outliers-rejected`** (info): observations the χ² test set aside (the rehearsal: 5 of 130, oblique or partly covered
  tags). They are flagged `outlier` in `observations[]` and not used.

Details: the `marker-reconstruction` skill.

### 4. Dense

```sh
ao-heavy $PY -m cfcal dense $W/solve.json --images $W/photos -o $W/dense [--max-image-size 2000 --dense-max-image-size 2000]
```

About 17–20 minutes per scene on two threads, in the foreground (the rehearsal: 991 s at 960 × 720, 1181 s at phone resolution downscaled to 2000 px). For phone photos (4032 × 3024), downscale with
`--max-image-size 2000 --dense-max-image-size 2000` (and `--resolution-level 2` for a quick look). Read
`reconstruction.alignment` (`rmsMm`, `count`) and `extensions["cfcal.dense"].markerCheck` (edges against printed sizes):
these are measured. If it fails, see [Fallback B](#fallback-b).

**Two alignment numbers.** They differ, and only one is the result:

| Where | What | The first trial |
| --- | --- | --- |
| `cfcal dense` log, `reconstruction.alignment.rmsMm` / `count` | RMS over the RANSAC **inliers** of the Sim3 fit | 2.90 mm, 21 of 25 |
| `cfcal validate`'s `alignment` check | RMS over every shared camera except the weak-pose ones it names | 8.28 mm with p14, a one-tag photo (σ\|t\| 37 mm) that #213 now leaves out; 3.81 mm with p14 dropped |
| `details.alignment.allCamerasRmsMm` | every shared camera, weak ones included | 8.28 mm |

Report validate's `alignment` value, with the cameras it left out. The dense log's inlier RMS is a diagnostic only. Details: the `dense-reconstruction` skill.

### 5. Mesh-clean

```sh
$PY -m cfcal mesh-clean $W/dense/session.json -o $W/dense/cleaned.json --stl $W/dense/object.stl \
  --remove-markers --remove-support --remove-skirt --cap-support   # the support plane is fitted to the mesh
```

The support plane comes from the mesh, not from a marker (#226): its first line, `support-plane: fitted the support plane to
the mesh …`, gives the plane's RMS, the share of the surface near the object on it, its tilt from world z and its spread. A
`WARNING` `support-not-planar` (over 0.5 mm RMS: a carpet, a cloth) means the object's base height is uncertain by about that
much: report it. `--support-z Z` (world mm) or `--ground-anchor` in step 3 override the fit, only on the user's word; if no
plane is found (the mesh holds no support round the object), mesh-clean stops and asks for one of them.

It judges nothing; holes over `--max-hole-mm` stay open and are listed. `--remove-support` cuts the mesh with the plane
1 mm (`--support-tolerance`) above the support and carries the cut straight down to it, so on an uneven or soft support (a
carpet, the object sunk into it) the footprint is still one flat loop, which `--cap-support` closes as a flat polygon: its
line reads `capped N footprint loop(s) (P points)` with N ≥ 1. The cap is ear clipping, about O(P²): a dense real footprint
of 10 000+ points may take seconds to tens of seconds (`footprintPoints` in the log gives each loop's size). `--remove-skirt` cuts off the skirt where the dense
surface blends into the table (it is 2–3 mm high and reaches out 3–5 mm on the rehearsal): at the height where the
cross-section stops shrinking, the cut carried straight down to the support plane, then capped. Its line says where it cut
(`cut the mesh 2.5 mm above the support plane …`); "no base edge found … nothing cut" means the object tapers all the way up,
and the skirt, if any, is still there: say so. The support plane goes first, so marker cards
lying flat on the table go with it: `removed 0 faces on 0 marker card(s); 8 of the 8 markers lie on the support plane and
were removed with it` is the expected line when every marker is on the table (`onSupport` in the log lists them).
`--remove-markers` takes the cards off a stand or a box, above the support band. If the object is not the largest piece left, give
`--crop xmin,ymin,zmin,xmax,ymax,zmax` (world mm; `--crop=-60,-60,-1,60,60,80` and `--crop -60,-60,-1,60,60,80` both work). Details: the `reconstruction-validation` skill.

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

Which camera to use, before the solve. `cfcal run --camera auto` (the default) makes this decision in the table's order and
says which row it took and why; only the question "is there a profile or board photos?" stays the user's (ask for them when
accuracy matters). An explicit flag overrides it.

| `--camera auto` takes | When |
| --- | --- |
| the saved profile (`cfcal intrinsics apply`) | exactly one profile, in the local store or the shared one, holds for every photo (size, orientation, and the EXIF lens fields the profile records; `--allow-missing-exif` to accept photos without EXIF). Two that hold stop the run. |
| a board calibration of `--board-photos` with `--board-layout` | no profile holds |
| the EXIF estimate, with `--refine-intrinsics` | no profile holds and no board photos were given: **not calibrated** |

| Situation | Do | Report it as |
| --- | --- | --- |
| A profile exists for this phone, lens, resolution and orientation | `--profile NAME` (`cfcal intrinsics apply`; it refuses photos it does not hold for) | "calibrated (profile NAME, RMS … px)" |
| No profile, and accuracy matters | Ask for 15–30 photos of a printed sheet and its layout JSON; `cfcal intrinsics board`, then `intrinsics save`; then `--profile` | "calibrated from N board views" |
| A known camera file (another session's camera, a synthetic scene's) | `--camera FILE` | as its `source` says |
| No profile and no board photos | Nothing (`--camera auto`), or `--exif-estimate --refine-intrinsics` by hand. The solve self-calibrates only where the views constrain it, with fx = fy (square pixels; `--free-aspect` frees them). | "**not calibrated**: EXIF estimate", and any `intrinsics-*` issue |

A refused profile (another resolution, orientation, lens, zoom, missing EXIF) means it does not hold: do not force it. See the
`camera-calibration` skill, "What invalidates a profile".

### Photos from a messenger or re-saved

WhatsApp, Signal and the like re-encode photos. Ask for the originals first.

| What the messenger does (WhatsApp standard, the first trial) | Effect |
| --- | --- |
| Downscales 0.4× (4000 → 1600 px); "HD" keeps 3000×4000 but mixes sizes | 2.5× fewer pixels per tag edge: 30 mm tags at 30–45 px; dense detail lost |
| Re-encodes at JPEG q ≈ 61 (HD too) | 8 × 8 px blocks on small tags; a higher corner-noise floor (the error model absorbs it) |
| Strips EXIF | No focal prior (26 mm default, 12 % off in the trial), no capture time, a profile refuses the photos without `--allow-missing-exif` |
| Names files by **receive** time | No shooting order: `--matcher sequential` and "which shot came after which" are meaningless |

| Situation | Do |
| --- | --- |
| The user can resend | Originals by USB cable, the cloud app's "download original" (Google Photos, iCloud), a sync tool, or WhatsApp **as a document** (keeps the file and EXIF). |
| Only messenger photos | Go on, say "not originals" in the report, expect the camera to be an estimate (`--exif-estimate --refine-intrinsics`, or `--profile` with `--allow-missing-exif`, which checks only the size), and treat the verdict as a lower bound on what originals would give. |

### Mixed resolutions

`cfcal detect` makes **one camera per image size** (and focal length); the summary's `cameras: N (id: W×H, K images, …)` line lists them, and detect warns when N > 1
and for any camera in fewer than 5 images. `cameras[]` in the written session (and `images[].cameraId`) is the
machine-readable source. A camera in fewer
than 5 images (`MIN_INTRINSICS_IMAGES`) is never self-calibrated (`intrinsics-not-refined`) and keeps a guess.
**`cfcal run` harmonises one frame at several scales itself** (#230, `cfcal harmonise`); the other cases stop it before
detect (exit 4) with this section's advice.

| Situation | What `cfcal run` does | Do |
| --- | --- | --- |
| The sizes are one frame scaled (same upright aspect ratio exactly, e.g. 3000×4000 and 1200×1600, and no EXIF lens field differs) | Downscales the larger ones to the smallest size by the exact factor (INTER_AREA) to lossless PNG in `WORK/harmonised/`, keeping each photo's stored orientation and EXIF block; links the others; never touches the originals. One camera for all. The second trial's 3 HD photos are this case. | Nothing; say "re-saved" in the report (`report.md` does). If the smaller photos are the few, consider dropping them instead, to keep the resolution. |
| Another aspect ratio (a crop, another camera mode), orientation (portrait and landscape) or lens (EXIF focal length, zoom, device) | Stops: "Mixed image sizes: … not one frame scaled". | Drop the minority (or treat it as a second camera with its own profile), or pass `--no-harmonise` to go on with one camera per size. Never rescale across a crop. |
| A board profile exists for one size | Harmonises to the smallest size, where the profile may not hold (auto then falls back). | Keep that size: drop the others (or pass `--profile` after removing them). |

By hand, the same re-save: `$PY -m cfcal harmonise PHOTOS/* -o OUT --record OUT.json`.

### The object's support

The markers go round the object at **any height and angle**: mixed heights and angles help the solve. Each must be
**rigid** (the paper fully glued to stiff board) and **stationary** during the shoot. None needs to lie flat.

mesh-clean's support plane (`--remove-support`, `--remove-skirt`, `--cap-support`) comes from the reconstruction itself
(#226): a plane fitted to the dense mesh under the object, with every camera above it, whatever the markers do. The world
frame (the anchor's) may be tilted against it (2.0° in the first trial; a propped anchor, 10–40°): mesh-clean works in the
support frame, and `cfcal validate` measures the size upright on the fitted plane.

| Situation | Do |
| --- | --- |
| The usual case: markers at mixed heights and angles | Nothing for the plane: no `--ground-anchor`, no `--support-z`. Read the `support-plane` line (RMS, share, tilt, spread) and report a `support-not-planar` warning. On a hard support no `--crop` either; on a soft one (a carpet, a cloth) expect to clean the mesh by hand ([below](#a-soft-support-manual-cleanup)). |
| The user says the anchor marker lies on the surface the object stands on | `--ground-anchor` (z = 0 is the support) may be given; it overrides the fit (`--fit-support` fits anyway). |
| mesh-clean finds no plane (the mesh holds no support round the object) | Give `--support-z` (world mm, in the anchor's frame) just above the support round the object's base. |

On a soft or uneven surface under the object (the trials' carpet), the fitted plane is the support's mean surface, so no
height is lost to a hand-picked `--support-z` (10 mm in the first trial). But where the object meets a soft support is
uncertain by about the fit's RMS (`support-not-planar`): say so, and do not quote the height as measured from the floor.
**A hard surface under the object (a table, a board) stays the capture tip**: it gives a clean footprint, which a soft one
does not (next section). A tip, not a requirement.

#### A soft support: manual cleanup

**What to expect.** `--remove-support` cuts 1 mm (`--support-tolerance`) above the fitted plane. A carpet's pile stands
higher than that in places (its RMS is about the cut's height), so that pile survives the cut and stays joined to the
object, and "keep the largest component" keeps the object with the carpet round it. The cut outline then runs out to the
pile's edge instead of round the object's foot, so `--remove-skirt` and `--cap-support` have no footprint to close. The
second real-photo trial ([below](#real-photos-the-first-trial)), with the defaults and no crop: 118 components, the kept one
91 % of the surface (the figurine, about 1 m² of carpet and a furniture leg), and `mesh-integrity` FAIL with 11 686 open
edges. With a crop box round the figurine: the figurine alone, but 928 open edges in 3 holes at the crop walls, because the
hem itself merges into the pile. `report.md`'s "Mesh cleanup" section lists these signs (the open holes, "no base edge",
a failed `mesh-integrity`), and mesh-clean's `crop-cuts-footprint` warning names the loops that end at the crop walls.

**Manual cleanup is an accepted path** (the owner's decision, #230, #234): a crop box, or a mesh edited by hand. Either is
validated exactly as before, with the same tolerances.

1. **A crop box** (world mm, the faces whose centroid is inside are kept). Choose it from horizontal slices of the raw mesh
   (world z), read from the top down: the bands above the pile hold the object alone, and the band where x and y widen
   suddenly is the pile. `report.md` also gives the cleaned mesh's span to start from, and `WORK/preview/mesh-raw.png` shows
   what else is in the scene (furniture, cards).

   ```sh
   $PY - WORK/dense/mesh.stl 10 <<'PY'   # slices 10 mm high: each band's x and y extent (1st–99th percentile)
   import sys, numpy as np, trimesh
   v = trimesh.load(sys.argv[1]).vertices; step = float(sys.argv[2])
   for z in np.arange(np.floor(v[:, 2].min() / step) * step, v[:, 2].max(), step):
       s = v[(v[:, 2] >= z) & (v[:, 2] < z + step)]
       if len(s) >= 20:
           (x0, y0), (x1, y1) = np.percentile(s[:, :2], 1, axis=0), np.percentile(s[:, :2], 99, axis=0)
           print(f'z {z:7.1f} … {z + step:7.1f}: x {x0:7.1f} … {x1:7.1f}  y {y0:7.1f} … {y1:7.1f}  ({len(s)} vertices)')
   PY
   ```

   Take x and y from the object's widest band above the pile, 5–10 mm wider on each side; zmin well below the support under
   the object (the support is cut by the plane, not by the box) and zmax above its top. A distant piece (a furniture leg)
   widens a band too: run the snippet on vertices inside a first rough box to check. When the support-plane line gives a
   large tilt from world z (a propped anchor), the world-z slices are slanted against the support: add margin, or edit by
   hand. Then resume: `cfcal run PHOTOS --inventory INV -o WORK --from mesh-clean --force --crop=XMIN,YMIN,ZMIN,XMAX,YMAX,ZMAX`.
   A `crop-cuts-footprint` warning after it means the object is still joined to the support beyond the box: tighten or move
   the box, or edit by hand.
2. **A mesh edited by hand**: edit a copy of `WORK/dense/mesh.stl` in a mesh editor (MeshLab, Blender) without moving,
   rotating or scaling it (it is in the world frame, in mm): delete the pile and everything that is not the object, and fill
   the footprint if you can. Then `cfcal mesh-clean WORK/dense/session.json -o WORK/dense/cleaned.json --stl
   WORK/dense/object.stl --mesh EDITED.stl --remove-markers --remove-support --remove-skirt --cap-support` and
   `cfcal run PHOTOS --inventory INV -o WORK --from validate` (or [step 6](#6-validate) by hand).

**`mesh-integrity` may still fail** after either: where the object's base merges into the pile, no box separates them, and
the footprint stays open. That is a FAIL like any other: do not bundle, do not mark anything `measured`, never loosen a
tolerance. Report it as it is: the verdict and the checks table, which cleanup was done (the crop box's numbers, or "edited
by hand" and what was removed), `mesh-integrity`'s open edges and holes, the `crop-cuts-footprint` loops (their walls and
lengths), the `support-not-planar` RMS, and `mesh-cleaned.png`. `cfcal report WORK --compare OTHER_WORK` gives the default
run and the cleaned one side by side. The other checks still say whether the frame is metric; for a PASS, re-shoot on a hard
support.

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
| `alignment` | A wrong camera in SfM or in the solve | Find it in `extensions["cfcal.dense"].alignment.residualsMm`; drop that photo and re-run. **Not fallback B**: B does not fix `alignment`, it makes it `not_checked` |
| `alignment`: SOLVE POSE UNCERTAINTY EXCEEDS THE ALIGNMENT TOLERANCE | The median camera σ\|t\| of the solve is above 0.5 % of the cameras' spread: the poses cannot place the mesh that well | No dense option can pass (not fallback B, not dropping photos). Improve the poses: calibrate the camera (`cfcal intrinsics board`), bigger or closer markers, more markers per photo, higher resolution. The tolerance is not loosened |
| `alignment`: SOLVE POSE UNCERTAINTY NEAR THE ALIGNMENT TOLERANCE | The median camera σ\|t\| is above 80 % of the tolerance: the solve places its cameras barely within it, and ordinary cameras just above it are judged, not left out (the second real-photo trial: median 2.34 mm against 2.51 mm, 3.26 mm RMS) | As the row above: improve the poses. Dropping photos does not help, since no one camera is wrong. The tolerance is not loosened |
| `mesh-integrity` | Holes or pieces left after cleaning. With mesh-clean's `crop-cuts-footprint` warning: the object is joined to a soft support (a carpet) beyond the crop box, and the loops it names stay open at the walls | `--crop`, `--max-hole-mm`, better coverage. After `crop-cuts-footprint`: tighten or move the crop, or clean the mesh by hand. On a soft support it is expected and may still fail after the cleanup: [A soft support](#a-soft-support-manual-cleanup) says how to clean it and how to report it. A hard support next time |
| `completeness` | Surface seen from fewer than two cameras | More photos of the hidden sides |
| `bbox-*` | The mesh's size disagrees with the user's reference: a skirt mesh-clean did not cut (no `--remove-skirt`, or "nothing cut"), surface noise on a side without a flat face (about 1 px on the object), or a wrong reference | Report both numbers and the measured size per axis (`extensions["cfcal.validate"].bbox`: `sizeMm`, how each side was measured, and the raw `rawSizeMm`); never mark those dimensions measured. Shoot closer or at higher resolution; check the reference |

INCOMPLETE names the required checks that could not run: no dense step (`alignment`), no `npm ci` (`mesh-integrity`), no
`--model`. Supply what is missing and validate again.

Cameras whose solve pose is weak (a photo seen on one tag: σ|t| far above the others) are left out of the Sim3 fit and of the
`alignment` RMS, and named in its message with their σ and error (`details.alignment.poseSigma`). Weak means σ|t| above both
the tolerance and 3 × the median camera σ|t| (#233): the screen is for the odd camera, never for the ordinary ones just
above the tolerance when the median is close to it. Those stay in, and from a median of 80 % of the tolerance the message
names the pose uncertainty as the cause (`poseSigma.nearTolerance`).

### Fallback B

When `cfcal dense` fails in SfM (`COLMAP registered no images`, fewer than 3 images shared with the solve, `Alignment failed`):
re-run the dense step once with **`--fixed-poses`** (fallback B). It triangulates with the solve's camera poses held, so it
needs no SfM registration. It still needs texture for the dense matching: a plain, shiny or transparent object fails both
ways. Then ask for matte spray or a patterned surface. With `cfcal run`: `--from dense --force --fixed-poses`. Report which
mode the mesh came from (`reconstruction.alignment.method`: `sim3-camera-centres` is A, `fixed-marker-triangulation` is B).
Under B, `alignment` is `not_checked`: the model's cameras **are** the solve's, so it would compare them with themselves
(before #213 it "passed" at 0.000 mm, vacuously). `reprojection-dense` is required in its place and is the check that
matters under B: it says whether the held poses fit the photos (the first trial: 1.10 px, a fail). B is for a failed SfM,
never a remedy for a failed `alignment`.

### Other stops

- **`duplicate-marker-id`** (an `error`): two printed markers share an id. Remove one and re-shoot.
- **`marker-scale`**: a marker was printed at another size. Ask the user to measure it and set `measuredSizeMm`; never edit
  the scale.
- **No usable observation**: the inventory lists other ids than the photos show, or the tags are too small or blurred.

### Markers to reprint

`cfcal run` ends with a per-tag summary (#235), also after a stop: `cfcal markers` on this run's solve.json (else detect.json)
prints it, writes it into that session (`extensions["cfcal.markers"]`) and its headline into `run.json` (`markers`), and the
report shows it as **"Markers to reprint"**. On any session or work directory by hand:

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal markers shoot/work [--json markers.json] [--no-write]
```

For each marker: its id, family, size and card; detected, used, rejected (χ²) and set-aside counts with the reasons
(`occluded`, `hamming`, and the flags `oblique`, `blurry`, `edge-of-image`, `small`); its size in the photos (median and range,
px); its scale factor and its card's twist. Each gets a verdict with a reason and an action that names the marker's id and
size:

| Verdict | From | Action, for example |
| --- | --- | --- |
| **reprint / replace** | the tools' own flags and warnings: `marker-scale` (over 0.5 % and 3σ), `card-not-flat` (over 1 % of the edge and 3σ), `duplicate-marker-id`, detect's "none used"; or more than half of its detections (3 or more) set aside as `occluded`/`hamming`, flagged `small`, or rejected by the χ² test | "Reprint marker 1 at 100 mm from the Calibration page and cut outside its full white quiet zone (it reads as occluded in 12 of 21 photos)"; "Card 10 is not flat (twist 0.9 mm): glue it to stiff board, or reprint marker 10 at 30 mm on stiff card" |
| **watch** | thresholds of the summary's own, **advisory only** (no check, gate or tolerance uses them): a scale or twist past 0.8 of its limit (and beyond the same σ); a quarter of its detections set aside; a χ² rejection rate 2 × the other tags' and 10 points more (the solve's outliers-correlated ratios); a median edge under 2 × `smallEdgePx` (40 px); `marker-single-view` | "Marker 6's printed size is 0.46 % off: measure it with calipers (set measuredSizeMm) or reprint it at 50 mm"; "30 mm tags are 30–45 px in these photos: use 50 mm tags or shoot closer" |
| **ok** | none of the above | |

When the solve's `outliers-correlated` warning fires, a tag whose views are mostly rejected is **watch**, not reprint: the
rejections follow the camera's intrinsics, so calibrate the camera first. The summary lists the markers to reprint **per size
as the Calibration page prints them** (tag IDs and a size), each with a link that fills in the page's generator
(`#/calibration?section=print-markers&ids=1-3, 6&size=50`). Pass the list on to the user; never a photo. Markers go at any
height and angle, rigid and stationary: a reprinted marker goes back where it helps, and nothing here says to lay one flat.
Reprinting changes no tolerance and validates nothing: photograph again and run again.

## What σ means, and what proves accuracy

**`cfcal solve`'s σ is a documented lower bound, never proof.** It is the corner noise propagated through the geometry and
does not cover systematic errors. On the rendered fixture through the real detector, the true pose errors are small (under
0.25 mm) but 7–10 σ out. **Pass and fail come only from `cfcal validate`'s empirical checks**: marker edges triangulated in
the mesh's frame against the printed sizes, held-out markers predicted by a solve that did not see them, the dense model's
measured alignment, CanFactory's own mesh gate, coverage, and the user's reference dimensions. `validate` quotes σ only
beside the held-out errors, labelled as a lower bound, and no pass depends on it. It only makes `alignment` stricter: a
camera whose σ already exceeds the tolerance is left out of it, and a median camera σ above the tolerance fails it. Never
report σ as the accuracy.

**A self-calibrated camera's σ is a lower bound too.** With `--refine-intrinsics` the solve states the camera's σ
(`stddev` in the camera, `source: "self"`) from the same corner noise, so it shares the poses' blind spots. The two
real-photo trials, the same photos on two versions of the solve, moved fx by 9 px and cy by 14 px, against a stated σ of
1.1 px and 1.6 px. Report a self-calibrated camera as "not calibrated" with its σ labelled a lower bound. A board
calibration (`cfcal intrinsics board`) constrains the camera far better, though its σ is a lower bound as well (the
`camera-calibration` skill).

**Scale is not size.** The scale checks (`marker-edge-length`, `-max`, `holdout-marker-distance`, `alignment`) show the frame is
metric; they say nothing about whether the mesh's surface is where the object's is. Only a direct dimension check, `bbox-x`,
`-y` or `-z` against the user's independent reference (`--expect`), does. A dimension read from the mesh may be `measured` only
along an axis whose `bbox-*` passed; `measured.ts` refuses anything else. Without `--expect`, a PASS says DIMENSIONS
UNVERIFIED. #194's rehearsal showed why: every scale check passed and the cleaned mesh was still 3–5 mm oversize, from a skirt
round its base and the raw bounding box's noise (#209 fixed both, [below](#rehearse-on-a-synthetic-scene)). A wrong size can
always hide behind a right scale; only the direct check tells.

The accuracy target is the owner's (#181, question 9): **±0.3 mm on features under 50 mm and ±0.5 % overall**.

## What to report to the user

`cfcal run` writes `WORK/report.md` (`cfcal report WORK`, also after a stop) in this order: the verdict and the checks table,
the camera and how it was chosen, the re-saved photos, the detect, solve, dense and mesh-clean summaries, the warnings, the
markers to reprint ([above](#markers-to-reprint)), the size (**UNVERIFIED** unless `bbox` passed), the previews linked relatively, and each step's seconds. `--compare OTHER_WORK`
adds the other run's status and value per check and per headline number, for a before/after. Start from it; the reading
(why a check failed, what to do next) is yours. It is never published by the tools.

Always, in this order, whatever the outcome:

1. **The verdict**: PASS, FAIL or INCOMPLETE, and the checks table from `validated.validation.md` (each check's status, value
   and tolerance). If it stopped earlier, the step and `cfcal run`'s message.
2. **The camera**: profile, board calibration or "not calibrated (EXIF estimate)".
3. **What was used**: photos used of those given; markers posed; components (and any left out); outliers rejected.
4. **The dense step**: option A or fallback B; **validate's `alignment` value** and the cameras it left out (not the
   dense log's inlier RMS, see [Step 4](#4-dense)); under B, `reprojection-dense` instead; the marker-edge errors;
   registered photos. Say whether the photos were originals.
5. **The dimensions** the user asked for, each with the `bbox-*` check that backs it. A value no passed `bbox-*` check backs is
   an estimate, and you say so; if the report says DIMENSIONS UNVERIFIED, say that no size was verified.
6. **Tolerances**: any override, and that it was asked for.
7. **The bundle** and the part (when PASS), and the runtime.
8. **The markers to reprint or watch** ([Markers to reprint](#markers-to-reprint)): each with its id, size and action, and the
   per-size print list for the Calibration page.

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
- **Real-photo accuracy** is not yet measured against a reference: the thresholds are calibrated on synthetic renders.
  The [first real-photo trial](#real-photos-the-first-trial) shows how they behave on real photos; the PIXY pilot (#195) is
  the first real measurement.

## Real photos: the first trial

[The trial report](https://gist.github.com/nntin-bot/df1b703bd515bba3f8e936fafc73a5d0): a figurine on a carpet, 25 WhatsApp photos (22 at 1200×1600, 3 "HD" at 3000×4000), 18
tag36h11 markers (30, 50 and 100 mm), no board calibration, no reference dimension. Verdict FAIL (`marker-edge-length-max`,
`mesh-integrity`, `alignment`), so nothing was measured. It ran on develop before #211–#216; the fixes since are noted.

[The second trial](https://gist.github.com/nntin-bot/e808dee3a5a7defbd2a578f99701e271) re-ran the same photos and inventory
on develop after #229 (#211–#218, #227, #226), with one `cfcal run` (19.4 min) and the 3 HD photos downscaled by hand
(which `cfcal run` now does itself, #230). Still FAIL, on the same three checks: `marker-edge-length-max` 0.312 mm (was
0.444; tolerance 0.25), `alignment` 3.26 mm (was 8.28; tolerance 2.51) and `mesh-integrity`. The first two come from the
photos (an uncalibrated camera, 30 mm tags at 30–45 px); the last from the carpet
([A soft support](#a-soft-support-manual-cleanup)).

| Threshold (tuned on renders) | Renders | The first trial | The second trial | Since |
| --- | --- | --- | --- | --- |
| `occludedFraction` 1.5 % | 3 of 162 (phone-resolution rehearsal, after #211) | 66–100 of 360 occluded; every tag of the 3000×4000 photos | 52 of 360; 18 of 18 markers posed (the 100 mm one where it spans ≥ 138 px) | #211 fits at ≤ 8 px a cell: full resolution no longer reads print texture as occlusion. A narrow quiet zone still does |
| `residuals-above-sigma` (> 2×) | 2.26× | 11×; 25 % of observations rejected, half of the 50 mm tags' | 14.3×; 24 % rejected, 43 % of the 50 mm tags'; `outliers-correlated` (51 % at the edge against 19 %) | #212's error model: the gate scales with the tag, `outliers-correlated` warns |
| `alignment` 0.5 % of the camera spread | 0.115 mm of 1.74 | 2.52 mm tolerance under a camera σ of 2.7–4.1 mm | 3.26 mm against 2.51, over 15 of 25 cameras: 9 ordinary ones at σ\|t\| 2.53–2.89 mm left out as weak-pose (median 2.34 mm) | #213 fails it with the pose-uncertainty message; #233 keeps ordinary cameras in and names the pose uncertainty from 80 % of the tolerance |
| `mesh-integrity` | pass | 233–352 open edges (carpet) | 11 686 open edges by default (the carpet kept with the figurine); 928 with a crop box (3 holes at the crop walls) | #218 cuts the support flat and caps it, on a hard support. On a carpet, manual cleanup ([A soft support](#a-soft-support-manual-cleanup)); #231 names the loops a crop cuts |
| The camera's stated σ (self-calibrated) | | fx 1073.4 ± 2, cy 768.2 px | fx = fy 1064.4 ± 1.1, cy 781.9 ± 1.6 px | A lower bound ([What σ means](#what-σ-means-and-what-proves-accuracy)) |

Capture advice for the pilot, in order of impact:

1. **Originals**, not a messenger ([above](#photos-from-a-messenger-or-re-saved)).
2. **A board calibration** at the shooting resolution (`cfcal intrinsics board`, the `camera-calibration` skill), saved as a
   profile. The trial's self-calibration was the weakest link (fx ± 0.7 %, residuals growing to 1.5 px at the edge).
3. **Rigid, stationary markers** round the object at mixed heights and angles, each print fully glued to stiff board
   (a slight bend or twist is fitted, #227, but a card that flexes between photos is not). A hard surface under the object gives a cleaner footprint than a carpet
   ([The object's support](#the-objects-support)): a quality tip, not a requirement.
4. **Bigger tags near the object**: each ≥ 60–80 px across at the resolution sent (30 mm tags at 30–45 px limited the poses).
   Print with the full quiet zone and cut outside it.
5. **One resolution, zoom 1×**, one lens; hold still (one blurred photo kept one usable marker).
6. Calipers on one black square per size (`measuredSizeMm`) and on the object (`--expect`).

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

**`cfcal run` goes through to the bundle: PASS, with the size verified on x, y and z.** Every check passes:

| Check | Status | Value | Tolerance |
| --- | --- | --- | --- |
| `marker-edge-length` | pass | −0.045 % | 0.5 % |
| `marker-edge-length-max` | pass | 0.079 mm | 0.25 mm |
| `holdout-marker-distance` | pass | 0.10 mm | 0.70 mm |
| `reprojection` | pass | 0.064 px | 1 px |
| `reprojection-dense` | pass | 0.357 px | 1 px |
| `alignment` | pass | 0.115 mm (24 of 24 cameras) | 1.74 mm |
| `mesh-integrity` | pass | | |
| `completeness` | pass | 1.00 | 0.9 |
| `bbox` | pass | the worst axis's error: 0.072 mm (x) | that axis's, 0.3 mm |
| `bbox-x`, `bbox-y`, `bbox-z` | pass | 59.928 × 44.928 × 49.990 mm against 60 × 45 × 50 (−0.072, −0.072, −0.010) | 0.3, 0.3, 0.25 mm |

`bbox` is the summary of the three axis checks: it fails when any of them fails, and its value is the worst axis's error.
Each axis is measured between planes fitted to its two sides; the raw extremes of the vertices, kept in
`extensions["cfcal.validate"].bbox.rawSizeMm`, read 60.33 × 46.02 × 50.06 mm and would have failed y. mesh-clean cut the
skirt 2.25 mm above the table (`remove-skirt: cut the mesh 2.25 mm above the support plane …`). 24 of 24 photos registered,
about 7070 sparse points; the run takes about 18 minutes (`cfcal dense` 991 s, DensifyPointCloud 883 s; the mesh is
ReconstructMesh's, unrefined). The solve warns `residuals-above-sigma` (2.26 ×, see [step 3](#3-solve)) and rejects 5 of
130 observations; mesh-clean reports the 8 markers removed with the support plane ([step 5](#5-mesh-clean)). The report's
`Session` line says the session has no id: the handover's inventory has no `session` block. The engines are not
bit-reproducible, so the numbers move by a few hundredths from run to run; the test requires every check to pass and the
bundle to be written.

**At phone resolution** (#209's done-when): the same scene and cameras rendered at 4032 × 3024 with a phone main camera's
lens (f = 3030 px, about 67° across; `"image": {"width": 4032, "height": 3024}, "camera": {"focalPx": 3030}, "render":
{"supersample": 2, …}`), run with the downscaling for phone photos (`--max-image-size 2000 --dense-max-image-size 2000`):

| Scene | bbox (mm, against 60 × 45 × 50) | Errors (mm; tolerance 0.3, 0.3, 0.25) | Raw extremes (mm) | Other checks | Run |
| --- | --- | --- | --- | --- | --- |
| Box, default (unrefined) | 59.948 × 44.929 × 50.042 | −0.052, −0.071, +0.042 | 60.45 × 45.80 × 50.12 | all pass: edges −0.007 %, worst edge 0.022 mm, holdout 0.034 mm, reprojection 0.049 px, dense 0.64 px, alignment 0.097 mm (24/24), completeness 1.00 | 21.2 min + 9 min render; DensifyPointCloud 930 s |
| Stepped block (not a box: a 60 × 45 × 30 base with a 30 × 27 × 20 block on it, off centre) | 59.921 × 44.940 × 50.073 | −0.079, −0.060, +0.073 | 60.57 × 45.48 × 50.14 | all pass: edges −0.008 %, holdout 0.070 mm, alignment 0.076 mm, completeness 1.00 | about 30 min with the render |
| Box, `--refine` (RefineMesh, opt-in) | **60.703 × 46.182 × 50.533: FAIL** | +0.70, **+1.18**, +0.53 | 62.87 × 48.10 × 51.65 | all others pass | 24.4 min |

So at phone resolution the frame is metric to 0.01 % and the size is within ±0.08 mm on both shapes, and RefineMesh is what
made it fail ([README.md, "RefineMesh (opt-in)"](../tools/calibration/README.md#refinemesh-opt-in): it decimates the mesh
first, and with the phone's wider view mostly table, the object is left with about 1250 faces of about 5 mm, which the
refinement inflates). The test pins that refined FAIL so that a change which fixes it is noticed. At phone resolution the
detector flagged many tags `occluded` (74 of 162) and set them aside, because its template fit compared every pixel and
counted the renderer's aliased edges as mismatches; the solve still posed every image and marker. Since #211 the fit works at
most 8 px a cell, and the same 24 images give 3 of 162 `occluded` and 159 used (worst corner per tag: median 0.27 → 0.15 px).
Send phone photos at full resolution: detect no longer needs them downscaled.

**What #209 fixed, and why the rule stays.** Before it, this rehearsal stopped at validate, FAIL, with every scale check
passing and the mesh 63.5–64.0 × 48.4–50.1 × 50.6 mm: `mesh-clean` removed only the faces within 1 mm of the support plane,
and the dense surface blends into the table just above that, leaving a skirt 3–5 mm wide round the base that `--cap-support`
closed; and the raw bounding box read the sides 0.5–1.4 mm large, about 1 px of surface noise. **This is what "scale is not
size" means**, and it still holds: without `--expect` that run would have passed with DIMENSIONS UNVERIFIED. Report a size
only with its passed `bbox-*` check.

The same chain without the engines runs in CI: `tests/test_run.py` takes four synthetic cases (mixed marker sizes, varied
viewpoints, noisy and partly occluded tags, a disconnected group) through `cfcal run` with a stand-in for the dense step, and
asserts every check against the ground truth. It gives `cfcal run` **no camera and no size flag** (#230): `--camera auto`
takes the EXIF estimate and self-calibrates it, and two of the mixed-sizes case's photos are handed over at twice the size and
harmonised. `tests/test_run_auto.py` covers the rest of #230: sizes harmonised and refused, each `--camera auto` branch,
step durations, previews that hold crops only, and the report on a PASS and on a FAIL.
