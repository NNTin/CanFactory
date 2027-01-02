# tools/calibration: `cfcal`

The calibration tools of #181: small Python CLI commands that agents run locally on a user's photos. They read and write the
**calibration session** document of [docs/calibration.md](../../docs/calibration.md), and CanFactory itself never sees the
photos. The scaffold (#186) is the CLI, the shared library of conventions, the session validator and `cfcal synth`, a
generator of synthetic scenes with known ground truth that every later tool is tested against. `cfcal detect` (#187) turns
photos into observations; `cfcal intrinsics` (#188) calibrates the camera; `cfcal solve` (#189) finds the camera and marker
poses at metric scale; `cfcal dense` (#190) reconstructs the object's mesh in that metric frame with COLMAP and OpenMVS;
poses at metric scale; `cfcal mesh-clean` and `cfcal validate -o` (#192) clean a reconstructed mesh and validate it metrically;
`cfcal bundle` (#193) writes the reconstruction bundle that brings a validated mesh into the parts library; and `cfcal run`
(#194) chains them all, stopping at the first failed gate, and since #230 is one command from a photo folder to a bundle or a
FAIL report: it chooses the camera (`--camera auto`), harmonises mixed sizes (`cfcal harmonise`), and ends with `cfcal
preview` and `cfcal report`; `cfcal doctor` checks the setup. The agents' procedure is
[docs/calibration-workflow.md](../../docs/calibration-workflow.md).

Like `tools/step-to-scad`, it is Python in a local `uv` venv under `.data/`, outside the web, api and worker dependencies.

- [Setup](#setup)
- [Commands](#commands)
- [The session contract](#the-session-contract)
- [The library](#the-library)
- [cfcal synth](#cfcal-synth)
- [Fixtures](#fixtures)
- [Tests and CI](#tests-and-ci)
- [cfcal detect](#cfcal-detect)
- [cfcal intrinsics](#cfcal-intrinsics)
- [cfcal solve](#cfcal-solve)
- [Engines](#engines)
- [cfcal dense](#cfcal-dense)
- [cfcal mesh-clean](#cfcal-mesh-clean)
- [cfcal validate](#cfcal-validate)
- [cfcal bundle](#cfcal-bundle)
- [cfcal run](#cfcal-run)
- [cfcal harmonise, preview, report, doctor](#cfcal-harmonise-preview-report-doctor)
- [Notes](#notes)

## Setup

From the repository root, the one setup entry point (#230):

```sh
ao-heavy tools/calibration/setup.sh      # uv venv .data/calibration-tools + requirements.txt, then cfcal doctor
```

It is the two `uv` commands below, then `cfcal doctor`, which checks the Python, the pinned packages, the engines ([Engines](#engines)),
npm and `node_modules` (the mesh gate) and the profile stores, and reports what is missing with the command that provides it.
**It never installs system packages**, engines or Node (exit 1 when something the dense chain needs is missing;
`--no-engines` when there is no dense step, e.g. on synthetic data).

```sh
uv venv .data/calibration-tools --python 3.12
uv pip install --python .data/calibration-tools/bin/python -r tools/calibration/requirements.txt
```

Run the tools with the venv's Python, with `tools/calibration` on the path:

```sh
PYTHONPATH=tools/calibration .data/calibration-tools/bin/python -m cfcal --help
```

The dependencies are the ones the owner approved on #181 (question 2): numpy, scipy, opencv-python-headless, jsonschema,
pupil-apriltags and trimesh, plus pytest. They are pinned: `cfcal synth` is reproducible byte for byte only with these
versions. OpenCV is the 4.x line (see [Notes](#notes)).

**Two threads at most.** Importing `cfcal` caps OpenMP, OpenBLAS, MKL and OpenCV at two threads, the NUC budget for one heavy
job (AGENTS.md). `CFCAL_THREADS=1` lowers it; nothing raises it. On the NUC, start long runs through `ao-heavy`.

## Commands

| Command | What it does |
| --- | --- |
| `cfcal synth --seed N --out DIR` | Generate a synthetic scene: images, a ground-truth session and the proxy's STL ([below](#cfcal-synth)). |
| `cfcal validate FILE…` | Validate sessions or marker inventories, exactly as the browser does. Exit 1 if any is invalid. |
| `cfcal validate FILE -o FILE` | Validate a reconstruction metrically: `validation.checks[]` and a Markdown report ([below](#cfcal-validate)). |
| `cfcal mesh-clean FILE -o FILE --stl STL` | The object alone from a reconstructed mesh, closed, as an STL in mm ([below](#cfcal-mesh-clean)). |
| `cfcal detect IMAGE… --inventory FILE -o FILE` | Detect tag36h11 markers in photos and write a session of observations ([below](#cfcal-detect)). |
| `cfcal intrinsics board IMAGE… --layout FILE -o FILE` | Calibrate the camera from photos of a printed marker sheet ([below](#cfcal-intrinsics)). |
| `cfcal intrinsics save\|list\|apply`, `estimate` | Camera profiles, and the EXIF fallback without one ([below](#profiles)). |
| `cfcal solve FILE -o FILE` | Camera and marker poses, metric, with σ, outliers and diagnostics ([below](#cfcal-solve)). |
| `cfcal dense FILE --images DIR -o WORKDIR` | COLMAP SfM aligned to the marker frame (or `--fixed-poses`), then an OpenMVS mesh in mm ([below](#cfcal-dense)). |
| `cfcal bundle FILE --name NAME --out DIR` | The reconstruction bundle of a validated (PASS) session: STL, reduced session and report ([below](#cfcal-bundle)). |
| `cfcal run PHOTOS --inventory FILE -o WORK …` | The whole chain, detect → … → bundle → markers → preview → report, calling each subcommand and stopping at the first failed gate ([below](#cfcal-run)). |
| `cfcal harmonise IMAGE… -o DIR --record FILE` | One image size for one frame at several scales: exact-factor INTER_AREA to lossless PNG, or a refusal ([below](#cfcal-harmonise-preview-report-doctor)). |
| `cfcal preview WORK -o DIR` | PNGs of a run: the meshes from four sides, tight marker crops, never a full frame ([below](#cfcal-harmonise-preview-report-doctor)). |
| `cfcal markers SESSION\|WORK [-o FILE] [--json FILE]` | Per-tag summary: counts and reasons, px, scale, twist, a verdict (ok, watch, reprint / replace) and an action naming the id and size to reprint ([below](#cfcal-markers)). |
| `cfcal report WORK [-o FILE] [--compare OTHER]` | `report.md` of a run: verdict table, camera, summaries, warnings, size, previews ([below](#cfcal-harmonise-preview-report-doctor)). |
| `cfcal doctor` | Check the setup and say what is missing; installs nothing ([Setup](#setup)). |
| `cfcal synth-board --layout FILE --seed N --out DIR` | Synthetic photos of a marker sheet with known K and distortion ([below](#synthetic-board-views)). |

Later issues add their commands as modules in `cfcal/commands/`, each with `NAME`, `HELP`, `configure(parser)` and
`run(args, argv)`, listed in `cfcal/commands/__init__.py`. Exit codes: 0 done, 1 an invalid session, 2 bad arguments or files.

## The session contract

Every command that takes a session:

1. reads it and **validates** it (`cfcal.session.read_session`), refusing an invalid one before doing anything;
2. does its step;
3. **appends** one `provenance` entry `{ tool: "cfcal", version, step, at, args }`;
4. **validates** the result and only then writes it (`write_session`). A tool never writes an invalid session.

`cfcal.session.run_step(source, target, step, args, transform)` is that shape; a new command passes its step as `transform`.
Tools write their own extra data only under namespaced `extensions` keys, `cfcal.<command>` (e.g. `cfcal.synth`).

### The validator

`cfcal.session.validate(doc)` mirrors `validateCalibrationSession` (`packages/contracts/src/calibration/validate.ts`): the
size gate, then the JSON Schema `docs/schemas/calibration-session.schema.json` (draft-07, via `jsonschema`), then the same
referential checks with the same JSON Pointer paths and messages, at most 100 issues. `tests/test_session.py` holds the
TypeScript tests' cases. Schema messages come from `jsonschema`, so their wording differs from TypeBox's; their paths match.
The schema is not changed here: `npm run contracts:generate` owns it.

Three points where the TypeScript side is easy to mirror wrongly:

- **The size gate counts UTF-16 code units, not bytes.** The TypeScript check is `JSON.stringify(value).length` against
  `CALIBRATION_LIMITS.bytes` (10 000 000). `cfcal.session.json_length` reproduces that count exactly: ECMAScript number
  formatting (`100`, not `100.0`; `1e-7`, `1e+21`), the same escapes, and an astral character as two units. A test compares it
  with Node's `JSON.stringify` where Node is installed. So both sides refuse the same documents, and a document of mostly
  non-ASCII text may exceed 10 MB as UTF-8 and still pass.
- **Extension keys are meant to be namespaced** (`cfcal.debug`), but the schema only requires a slug, so `debug` is valid
  there. `extension_warnings(doc)` reports keys without a `.`, and `cfcal validate` prints them as warnings, not errors, so
  that it accepts what the browser accepts.
- **Patterns are JavaScript regular expressions.** TypeBox runs each `pattern` and `patternProperties` key as
  `new RegExp(pattern, 'u')`; `jsonschema` would run them with Python's `re`, where `$` also matches before a trailing
  newline, `.` matches `\r`, U+2028 and U+2029, `\d` and `\w` are Unicode and `\s` differs. `cfcal.session.js_pattern`
  translates them when the schema loads (`$` → `\Z`, `.` → no line terminator, `\s` → JavaScript's set, `(?a)`), and refuses
  what Python cannot mirror (`\p{…}`, named groups, inline flags…) instead of matching differently. A differential test runs
  every schema pattern and a set of stress patterns on mutated samples (line terminators, Unicode spaces and digits, astral
  and lone-surrogate characters) and every single character in both Python and Node. Lengths need nothing: TypeBox's
  `minLength`/`maxLength` count code points, as Python does.

Python's `json` reads `NaN` and `Infinity`, which JSON cannot hold; `cfcal.session.parse` refuses them, like `JSON.parse`.

## The library

The conventions of docs/calibration.md ("Coordinate conventions"), in one place each:

| Module | What |
| --- | --- |
| `cfcal.transforms` | Quaternions `[w, x, y, z]`, canonical w ≥ 0 (`quat_canonical`, `quat_to_matrix`, `matrix_to_quat`, `quat_multiply`, rotation vectors) and `Pose`, a transform `aFromB` (p_A = R·p_B + t) with `inverse`, `@` (aFromB @ bFromC = aFromC), `apply` and the schema's `{ q, tMm }` (`from_json`, `to_json`). `look_at` builds an OpenCV camera's worldFromCamera. |
| `cfcal.markers` | The canonical corner model `corner_model(s)`: X_0..X_3 = TL, TR, BR, BL = (∓s/2, ±s/2, 0); `edge_mm` (`measuredSizeMm`, else `sizeMm`); `signed_area`, positive for corners clockwise in the image. |
| `cfcal.camera` | The `opencv` model: pinhole with `[k1, k2, p1, p2, k3]` distortion. `project`, `project_world`, `distort`, an exact Newton `undistort` and `ray`. Pixels are in the session's frame (the origin at the centre of the top-left pixel). Tested against `cv2.projectPoints` and `cv2.undistortPoints`. |
| `cfcal.colmap` | Exchange with COLMAP: `pose_to_colmap` / `pose_from_colmap` (worldFromCamera ↔ COLMAP's cameraFromWorld `qvec`, `tvec`), `pixel_to_colmap` / `pixel_from_colmap` (±0.5 px), `camera_to_colmap` / `camera_from_colmap` (`OPENCV` when k3 = 0, else `FULL_OPENCV`; fisheye and rational models are refused), and `cameras.txt` / `images.txt` lines. `tests/test_colmap.py` checks it against a case computed by hand. |
| `cfcal.session` | Validation, reading and writing, provenance (above). |
| `cfcal.exif`, `cfcal.images` | A dependency-free EXIF reader (JPEG APP1, PNG `eXIf`: orientation, focal length, capture time, device) and `load_gray`, which applies the EXIF orientation itself. |
| `cfcal.detect` | `cfcal detect`'s pipeline: the isolated AprilTag worker, the refinement, the quality measures and the cross-check ([below](#cfcal-detect)). |
| `cfcal.intrinsics` | `board` (a sheet layout as a known board), `calibrate` (OpenCV `calibrateCamera`, σ, coverage, warnings), `profiles` (the store, the fingerprint and its checks) and `estimate` (the EXIF fallback, which `cfcal detect` uses too) ([below](#cfcal-intrinsics)). |

## cfcal synth

```sh
PYTHONPATH=tools/calibration .data/calibration-tools/bin/python -m cfcal synth --seed 1 --out /tmp/scene
```

writes

```
/tmp/scene/session.json   the ground-truth session, `solution` filled in
/tmp/scene/object.stl     the object proxy's ground-truth mesh, in mm, in the session's world frame
/tmp/scene/images/IMG_0000.png …
```

and, with `--handover DIR` (apart from `--out`), what a user would hand an agent, without the truth: `DIR/photos/` (the same
images), `DIR/inventory.json` (a `canfactory.marker-inventory` of the markers only) and `DIR/camera.json` (the known camera,
as `cfcal detect --camera` takes it). The truth's bytes do not depend on it. docs/calibration-workflow.md's rehearsal uses it.

**Reproducible byte for byte:** the same arguments, seed and pinned versions give the same bytes, wherever they are written.
Randomness comes only from numpy generators seeded from `--seed`; nothing records a time; numbers are rounded before they are
written; and the provenance leaves out `--out`. The output directory must be empty, or `--force` replaces earlier output.

### The scene

All of it is built in a **scene frame**: z up, z = 0 the support surface (a table), the object standing at the origin.

- **Markers:** tag36h11, ids drawn at random (distinct, 0–586) or given, mixed sizes, each a printed card: the black square
  of `sizeMm` and a white margin of 2 cells. Layouts, which mix:
  - `plane`: flat on the support, around the object, at random positions and turns, never overlapping;
  - `box`: on support cubes, one on the top and two on the sides of each;
  - `scattered`: on cards at random heights and tilts, as on stands;
  - `propped` (#226): cards propped up on the support, the lowest corner on it, the card `tiltDeg` [min, max] from the
    support (0 flat, 90 upright), facing outwards within ±30°;
  - `raised` (#226): cards on blocks of `heightMm` [min, max] as wide as the card, tilted up to `maxTiltDeg` on a wedge.

  `propped` and `raised` are the Calibration page's markers at mixed heights and angles: none lies flat on the support.
- **The object proxy:** a textured box, a cylinder (a prism of `facets` sides) or a `stepped` block (#209: not a box; a
  base of the whole `sizeMm` footprint and 0.6 of its height, with a block of half its x, 0.6 of its y and the rest of the
  height on it, set off towards −x) at the origin.
- **Cameras:** on a ring around a target, looking at it, with jitter and roll, all with the same known intrinsics and
  distortion.
- **Rendering:** each pixel is a ray-cast through the exact inverse of the camera model, so the image shows each point where
  `Camera.project` puts it. The marker bitmaps are OpenCV's own (`cv2.aruco.generateImageMarker`, `DICT_APRILTAG_36h11`), on a
  value-noise textured support. Supersampling (`render.supersample`, default 6, so 36 rays a pixel) uses stratified jitter
  from a fixed generator. A regular grid would place near-axis-aligned edges only to 1/supersample px and so bias the corners.
- **Degradations:** Gaussian noise (`--noise`), motion blur (`--blur`), a disc over part of some tags (`--occlusion`), small
  or oblique tags (through the sizes and tilts), and a **disconnected group** (`--disconnected N`: N images and 3 markers
  6 m away, sharing nothing with the rest).

**Accuracy.** For an undegraded render, the projected ground-truth corners match the corners the image shows, measured by
area-based edge fitting independent of any detector, to under 0.05 px with `--supersample 8` (typically 0.01 px; tested)
and about 0.02 px at the default 6.

### The ground truth

`session.json` is a valid `canfactory.calibration-session`:

- `markers`, `cameras` (`source: "profile"`: the intrinsics are known), `images` (with `sha256`, sharpness and mean luma);
- `observations`: the **exact projections** of each marker's corners, rounded to 1e-4 px, for every marker an image sees.
  "Sees" means it faces the camera, all four corners are in the image, at least half its black square is unhidden, and its mean
  edge is ≥ 8 px. `flags` mark `small` (< 20 px), `oblique` (> 60° from the view) and `edge-of-image` (< 10 px from the
  border). Occluder discs and blur do not remove an observation: what a detector should still find is the detector's test.
- `solution`: one component per connected group of the image–marker graph, each in its **anchor's frame** (the smallest id
  among the markers flat on the support, else the smallest id). `gauge.ground` is `anchor-on-support` when every anchor lies
  on the support. Camera and marker poses are exact. `issues` report disconnected groups, images that see no marker, and
  markers that no image sees.
- `reconstruction.mesh`: `object.stl`, in the world frame of the component that holds the object.
- With `sceneMesh.write` (#226), `scene.stl` in the same frame: a stand-in for the dense step's mesh, the whole scene as
  `cfcal dense` returns it. The support and the object are one surface (a height field in `cellMm` cells over the markers'
  ring and `marginMm` beyond, the object's walls vertical on its grid lines), the blocks and the cards (0.5 mm thick) bodies of
  their own. The support is a hard table (z = 0) unless `pileMm` (σ of a grain per cell) and `waveMm` (a smooth undulation)
  make it a carpet, with the object sunk `sunkMm` into it. Only this mesh is uneven: the images keep a flat ground.
  `extensions["cfcal.synth"].sceneMesh` records its file, sha256 and triangles.
- `extensions["cfcal.synth"]`: the full resolved spec, the seed, `worldFromScene` per component, every marker's and camera's
  scene pose, and, for each image and observation, what was done to it (blur length and angle, noise σ, visible and occluded
  fraction, view angle).

### Presets and specs

`--preset` picks a full scene spec. `--spec FILE` merges a JSON spec over it (objects key by key; lists, including the marker
list, are replaced; unknown keys are errors), and the flags override both. The keys are in `cfcal/synth/spec.py`.

| Preset | Scene |
| --- | --- |
| `ring` (default) | 8 plane markers of 40–60 mm round a textured box, 8 cameras, lens distortion, no degradation. |
| `mixed` | Plane, box and scattered markers of 30–70 mm round a cylinder, 10 cameras, mild noise. |
| `degraded` | Small (18 mm) and steeply tilted (≤ 75°) tags, noise σ 6, 7 px blur on half the images, 30 % of tags partly covered, and a disconnected group of 2 images. |
| `metric` | For the solve (#189): 8 plane markers of 100 mm round a box, 24 cameras 0.4–1.0 m out and 0.3–0.75 m up, a 4032 × 3024 phone camera with distortion; observations only, σ 0.25 px. |
| `metric-mixed` | The same camera, markers of 50/100/150 mm on the plane, on boxes and scattered, 30 cameras. |
| `ippe-trap` | 20–25 mm tags seen near frontally from 0.65–0.85 m (1280 × 960): the flipped-IPPE ambiguity. |
| `large` | 60 images and 20 markers (50–100 mm, plane, box, scattered): the solve's runtime scene. |

**Optional keys**, absent from the first three presets (their output is unchanged):

- `realism` (#211), all off by default: what a real print and a phone add. `printGrain` (peak-to-peak, a fraction of the
  black–white contrast) at `grainMm` on the paper; `halftonePitchMm` with `inkCoverage` (the black printed as a 45° screen,
  e.g. 0.17 mm = 150 lpi at 0.9); `sharpenAmount` at `sharpenSigmaPx` (an unsharp mask after the sensor noise: a phone's
  edge halo); `jpegQuality` (a JPEG round trip before the PNG is written: ringing and blocks).

- `observations`:
  - `render: false` writes no images, only the observations. Visibility is ray-cast through the same surfaces on a 6 × 6
    grid per black square, so a phone-resolution scene of 60 images takes seconds.
  - `cornerNoisePx` adds Gaussian corner noise and sets `cornerSigmaPx`.
  - `outliers: {fraction, shiftPx: [min, max]}` shifts one corner of that fraction of observations.
  - `maxDistanceMm` hides markers farther than that from the camera.

  Each observation's extension records its `outlierShiftPx`.
- `misprinted: [{marker, printedMm}]`: that marker is printed at another size than the inventory's `sizeMm`, for the
  solve's scale test.
- `cornerErrors` (observations-only scenes; #212): a real shoot's corner errors, which fit worse than their stated σ and
  worse on large tags than on small ones (`realism` is the rendered images' equivalent).
  - `statedSigma: "detect"` states each tag's σ as `cfcal detect` does, `cornerNoisePx × √(30 px / edge)`, and draws its
    noise with it (`"noise"`, the default: `cornerNoisePx` for every tag).
  - `floorPx` adds Gaussian noise that `cornerSigmaPx` does not state: JPEG blocking, print grain, halftone. It does not
    shrink with the tag.
  - `warpMm` twists every card out of its plane (c0 and c2 up by h, c1 and c3 down, h uniform in ±warpMm per marker, in
    `extensions["cfcal.synth"].markers[].warpMm`): a card on a soft or uneven support. It is the one out-of-plane shape
    of four corners that no plane absorbs. The corners move straight out of the plane, so the edges lengthen by 2h²/s,
    which paper would not (0.24 mm at h = 2 mm on a 30 mm card).
  - `bendMm` bends every card as paper bends (#227): a cylinder about an axis through its centre at a random angle
    (`bendAxisDeg`), its corners farthest from the axis sagging by d, uniform in ±bendMm per marker (`bendMm` in the
    markers' extension), the paper's length kept, so the corners draw in. Along an edge the corners stay coplanar and the
    square draws in by 8·d²/(3·s²) of s; along a diagonal the corners twist by d/2. The corners are given relative to
    their mean plane, the marker's frame.

  `tests/solve_helpers.py` `TRIAL_LIKE` is the first real-photo trial as such a scene.
- `cameras.radiusMm` and `heightMm` take a `[min, max]` range.

Flags: `--images`, `--width`, `--height`, `--focal`, `--noise`, `--blur`, `--occlusion`, `--disconnected`, `--supersample`.
The default 640 × 480 at supersample 6 takes a few CPU-seconds per image and about 1 GB of memory; a scene is refused above 50
million rays per image (a phone's 4032 × 3024 at supersample 2, about 11 GB at the peak and 9 minutes for 24 images).

## Fixtures

`fixtures/` holds three small scenes (under 2 MB together; a test keeps it so). Larger scenes are generated on demand. Each
fixture's `provenance[0].args` is the command that made it, and a test regenerates it and compares the result.

| Fixture | Command |
| --- | --- |
| `ring-seed-1` | `synth --preset ring --seed 1 --width 480 --height 360 --focal 420 --images 6` |
| `mixed-seed-3` | `synth --preset mixed --seed 3 --width 400 --height 300 --focal 350 --images 6` |
| `degraded-seed-2` | `synth --preset degraded --seed 2 --width 400 --height 300 --focal 350 --images 4` |

After a change to the generator, regenerate them with `--force`:

```sh
PYTHONPATH=tools/calibration .data/calibration-tools/bin/python -m cfcal synth --preset ring --seed 1 --width 480 --height 360 \
  --focal 420 --images 6 --out tools/calibration/fixtures/ring-seed-1 --force
```

## Tests and CI

```sh
.data/calibration-tools/bin/python -m pytest tools/calibration
```

The suite (about 24 minutes on two threads, run in [shards](#shards) in CI) covers the quaternion and transform round-trips, the camera model against
OpenCV, the COLMAP exchange against a hand-computed case, the validator against the TypeScript tests' cases, `synth`'s byte
for byte reproducibility, the ground truth's validity and its corner accuracy, the corner order of both detectors, OpenCV's
codebook against the AprilTag library, the degradations, the meshes and the fixtures; `cfcal detect` (`tests/test_detect.py`):
corner order, detection rate, accuracy, false ids, flags, σ, duplicates, the cross-check, the detector's isolation, EXIF; and
`cfcal intrinsics` (`tests/test_intrinsics.py`): the board, the recovery of K and distortion and the honesty of σ, coverage
warnings, outliers, profiles and every kind of mismatch, the EXIF fallback; and `cfcal solve` (`tests/test_solve.py`):
the done-when thresholds of #189 ([below](#measured-synthetic-186)); and `cfcal mesh-clean` and `cfcal validate`
(`tests/test_mesh_clean.py`, `tests/test_validate.py`): #192's done-when cases ([below](#tests)). Test data that is not a synth scene (the board
layout, a synthetic profile) is in `tests/data/`.

The **Calibration tools** workflow (`.github/workflows/calibration-tools.yml`) runs it on every pull request that touches
`tools/calibration`, the schema or CanFactory's mesh gate, on synthetic data only: Python 3.12, these requirements, no COLMAP or
OpenMVS (#181, question 3). It also installs Node and runs `npm ci`, for `cfcal validate`'s mesh gate, and sets
`CFCAL_REQUIRE_MESH_GATE=1`, so that the tests that need the gate run there rather than skip. `tests/test_dense.py` covers `cfcal dense` without the engines (the Sim3 fit, COLMAP's text models and database,
the marker check, the runners, the refusals); `tests/test_run.py` is #194's end-to-end regression without the engines ([below](#tests-1)), and
`tests/test_run_auto.py` covers #230 (harmonised and refused sizes, each `--camera auto` branch, step durations, previews
that hold crops only, the report on a PASS and a FAIL);
`tests/test_dense_integration.py` and `tests/test_run_integration.py` run the engines and are opt-in
([below](#measured-synthetic-186-1)). The fixture comparison allows ±1 grey level on under 0.1 % of pixels and 1e-6 in numbers, so that another CPU's
last-bit floating point differences don't fail it. Byte-for-byte reproducibility is tested within one machine.

### Shards

The whole suite takes about 24 minutes on two threads (measured 2027-01-02, #240: `pytest tools/calibration --durations=0`),
so CI runs it as six parallel shards, each a job at `CFCAL_THREADS=2`. `tests/conftest.py` defines them (`SHARDS`) by test
file or `file::test_function`. A test that no shard names runs in `core`, so a new test file always runs somewhere.

| Shard | Tests | About (local, 2 threads) |
| --- | --- | --- |
| `run-scenes` | `test_run.py::test_synthetic_scene_through_cfcal_run_to_a_bundle` (cfcal run on each synthetic scene) | 4 min |
| `run` | the rest of `test_run.py` | 5.5 min |
| `run-auto` | `test_run_auto.py` | 3 min (about 6 in CI) |
| `cards` | `test_solve.py::test_twisted_and_bent_cards_are_fitted_not_rejected`, `test_support.py` | 3.5 min |
| `solve` | the rest of `test_solve.py` | 4 min |
| `core` | everything else | 4.5 min |

Run one shard locally like this. Without `CFCAL_SHARD`, every test runs as before, and an unknown shard name stops the run:

```sh
CFCAL_SHARD=solve CFCAL_THREADS=2 .data/calibration-tools/bin/python -m pytest tools/calibration
CFCAL_SHARD=solve .data/calibration-tools/bin/python -m pytest tools/calibration --collect-only -q | tail -n 1   # 33/454
```

The checks are named `cfcal pytest (synthetic data, <shard>)`, one per shard. `cfcal pytest (synthetic data)`, the name
of the single job before #240, is now a summary job. It passes only if every shard passed and the shards' test counts add
up to the whole suite's collected count. When a shard nears its 20-minute limit, rebalance `SHARDS` from `--durations=0`.
Splitting a file rebuilds its module-scoped fixtures in each shard that runs part of it.

## cfcal detect

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal detect shoot/photos/*.jpg \
  --inventory shoot/inventory.json -o shoot/session.json [--cross-check] [--camera profile.json]
```

writes a new `canfactory.calibration-session`: the inventory's `markers`, a camera per image size, `images` (with
`sha256`, `quality.sharpness` and `meanLuma`, `capturedAt` when EXIF has a time with its UTC offset) and `observations`,
and the inventory's provenance plus a `detect` step. It prints the cameras (`cameras: N (id: W×H, K images, …)`, with a warning when N > 1 or a camera is in fewer than 5 images, `MIN_INTRINSICS_IMAGES`; `cameras[]` is the machine-readable list), markers per image and images per marker (used / detected)
and flag counts, and warns about images with no usable marker, markers in no image, unknown ids and ids seen twice in one
image. "Images per marker" counts the images a marker was detected in, a rejected detection (`duplicate-in-image`)
included; the warning counts detections. A marker that was detected but never used is not "in no image": the warning says how often it was detected and
counts the flags of those detections (`Marker tag36h11:1 was detected 21 times, none used: occluded 21, hamming 4.`), and an
image whose detections were all set aside says the same. The agents'
guide is the skill `.claude/skills/apriltag-detection/SKILL.md`.

- **Sizes come from the inventory only.** A detected id that is not in it goes to `extensions["cfcal.detect"].rejected`
  (`reason: "unknown-id"`, `used: false`) with no size; no marker is invented for it.
- **Images** must be inside the folder of `-o`: `images[].file` is relative and has no `..`. The id is the file's stem.
- **EXIF orientation is applied by cfcal** (`cfcal.images.load_gray`: OpenCV reads the stored pixels with
  `IMREAD_IGNORE_ORIENTATION`, then `apply_orientation`), so all of a photo's coordinates and its `width` × `height` are in the
  upright image, whatever OpenCV's defaults for a format. Damaged EXIF never stops a run: bad entries (wrong type or count,
  offsets outside the block, truncated or looping IFDs) are skipped and the rest is read; a block that cannot be read at all
  is ignored with a warning and `exifError` in the image's extension entry (orientation 1, no focal length).
- **Cameras.** `--camera` takes a known camera (from a session, e.g. #188's board calibration, or a profile, whose
  fingerprint every photo must match: [Profiles](#profiles)). Otherwise each image size gets an `exif-estimate` camera
  ([the fallback](#the-fallback-without-a-profile)): fx = fy from EXIF's focal length and sensor width, else f₃₅ / 43.27 mm ×
  the image diagonal (px), where f₃₅ is EXIF's 35 mm-equivalent focal length, or 26 mm (a phone's main lens) when there is
  none, which `extensions["cfcal.detect"].cameras` says; the principal point at the centre; no distortion.

### The detector

AprilTag 3 through **pupil-apriltags** (owner decision Q2 on #181), with two of its defects worked round and its output
converted to the session's conventions. Measured on the #186 fixtures (`tests/test_detect.py` pins all of it):

| What | Found | Done about it |
| --- | --- | --- |
| **Heap corruption, crashes** | `Detector.__del__` frees the tag family, then calls `apriltag_detector_destroy`, which still reads it (`apriltag_detector_clear_families` → `quick_decode_uninit`): a use-after-free. With glibc's `MALLOC_PERTURB_` it crashes (SIGBUS) whenever the heap exposes it, also on the 587-tag sheet; overwriting the family as a poisoned `free()` would make it crash every time. Detection itself never crashed. | `SafeDetector` destroys the detector first, then the family, and disarms `__del__`. And the detector runs in its own **worker process** (`cfcal/detect/apriltag_worker.py`), which imports neither OpenCV nor cfcal. A native crash or a hang (`--timeout`) fails that image only (`used: false`, the reason in `extensions`); the worker restarts and the run goes on. |
| **Corner order** | `[c1, c0, c3, c2]` of the canonical c0..c3, at every in-plane rotation. | `canonical[k] = raw[(1, 0, 3, 2)[k]]`. |
| **Pixel origin** | Raw − truth = (+0.501, +0.501) px on average over 296 corners: AprilTag puts the origin at the top-left pixel's outer corner. | −0.5 px. |
| **`decode_sharpening` ignored** | The binding writes `int(0.25)` = 0. | The worker writes the double into the C struct (whose layout it checks by reading back AprilTag 3.1's `qtp` defaults). |
| **Detection rate** | Its defaults (`quad_decimate` 2, no sharpening) found 61 of the 74 sharp, unoccluded tags of ≥ 20 px away from the border. | `quad_decimate` 1 (`--decimate`) and sharpening 0.25: 79 of 79. |

### Corner refinement

`--refine area-edges` (the default) is cfcal's own (`cfcal/detect/refine.py`): profiles across each edge of the black square,
where the area under (white − I) / (white − black) gives the edge's position whatever its blur; the black and white levels
from the template fit (below); a robust line per edge; corners at the intersections. `--refine apriltag` keeps AprilTag's
own corners (its `refine_edges`, −0.5 px). Each observation records the refinement it got (`extensions…observations[].refinement`).

Per-corner error against the ground truth, unoccluded tags of ≥ 20 px on the fixtures:

| | Sharp (79 tags) | 7 px motion blur (6 tags found) |
| --- | --- | --- |
| AprilTag's corners, −0.5 px (`--refine apriltag`) | median 0.078, max 0.44 px | median 0.30, max 1.37 px |
| **`area-edges`** | **median 0.026, max 0.080 px** | **median 0.08, max 0.34 px** |
| OpenCV `cornerSubPix` on them | median 0.32 px: worse, not offered | |

### What each observation records

The schema's fields: `corners` (c0..c3), `cornerSigmaPx`, `decisionMargin`, `hamming`, `edgePx`, `flags`, `used`. Under
`extensions["cfcal.detect"].observations[]`, for the same (image, marker): `refinement` and `refinementShiftPx`,
`sharpness` (variance of the Laplacian over the tag's quad), `blurSigmaPx` (image px), `fitScale`, `occludedFraction`,
`codeMismatchCells`, `contrast`, `aspect`, `skewDeg`, `crossCheckPx`, `crossCheckRawPx`, and the full `flags`.

**The template fit** (`quality.template_fit`): the ideal tag (its code, the black border and a 1-cell white ring), mapped
through the corners' homography at 4× and box-filtered down, is fitted to the image as black + contrast · Gaussian(σ) ∗
ideal for σ from 0.4 to 5 px; the σ with the smallest median residual is the tag's **blur**. Pixels whose residual exceeds
25 % of the contrast (after a 2 × 2 opening) are the **occluded fraction**. Tags whose ring leaves the image are not fitted.
Each detection is fitted once, on the detector's corners: the refinement takes its levels and the measures reuse it.

**At most 8 px a cell** (`FIT_CELL_PX`, #211; recorded as `templateFit.maxCellPx`): a tag whose cells are larger is fitted
on its crop shrunk to 8 px a cell (INTER_AREA, a box filter), and `fitScale` (< 1) is the fit's pixels per image pixel. At a
phone's full resolution a cell spans 15–50 px, and pixel by pixel the print's grain and halftone, the phone's sharpening halo
and JPEG ringing differ from the ideal tag by more than 25 % of the contrast: before this, the first real-photo trial's
3000 × 4000 photos had 0 usable tags of 14–16 (1.7–19 % "occluded" on every tag), and 7–14 after a ×0.4 downscale. That
texture is finer than a cell and averages out; a finger or a shadow is not, and still shows. `blurSigmaPx` is reported in
image pixels (the fit's σ / `fitScale`), and `blurry` judges it in the fit's pixels, so a tag is as blurry at full
resolution as downscaled. The fit also reads the code **cell by cell** (the mean of each cell's middle half against the
fitted mid-level): `codeMismatchCells` is the number of the square's 8 × 8 cells that disagree with the id.

**Flags.** The schema has `blurry`, `small`, `oblique`, `edge-of-image`, `low-margin`, `hamming`, `occluded`,
`cross-check-disagrees` (and `outlier`, for the solve), so an observation set aside as `occluded` says so itself (#215).
`unknown-id` and `duplicate-in-image` never make an observation: they are the `reason` of the extension's `rejected[]`.

| Flag | When (default) | Effect |
| --- | --- | --- |
| `small` | mean edge < 20 px (`--small-px`) | warning |
| `edge-of-image` | a corner < 10 px from the border (`--border-px`): truncated, or nearly | warning |
| `blurry` | fitted blur σ > 1.2 px in the fit's pixels (`--blur-px`; `blurSigmaPx` · `fitScale`); sharp renders fit 0.4 px, 7 px motion blur 1.3–2 px | warning |
| `oblique` | the shorter pair of opposite edges < 0.5 × the longer, or a corner > 30° from square | warning |
| `low-margin` | decision margin < 40 | warning |
| `hamming` | bits corrected > 0 | warning; `used: false` above 1, unless the tag was fitted shrunk (`fitScale` < 1) and every cell of its code reads right (`codeMismatchCells` 0): AprilTag reads a bit from one sample, which at full resolution can land on a halftone dot, while a wrong tag36h11 id differs in at least 11 cells |
| `occluded` | occluded fraction > 1.5 %: on test scenes every covered tag scored ≥ 2.1 %, every clear one ≤ 0.7 %. Covered tags' corners were 1–7 px off. | `used: false` |
| `unknown-id` (extension) | the id is not in the inventory | rejected |
| `duplicate-in-image` (extension) | the id appears more than once in the image: two physical markers share it | all of them rejected |
| `cross-check-disagrees` | `crossCheckPx` > 0.5 px | warning |

**Corner σ.** `cornerSigmaPx` is a per-axis 1σ:
σ = 0.016 px · √(30 / edgePx) · √(1 + (blurσ / 0.55)²) · (1 + 50 / decisionMargin), at least 0.02 px (`SIGMA_MODEL`).
Fitted by maximum likelihood (Rayleigh-distributed corner errors) on the fixtures and two extra scenes (occluded; blurred
and noisy) with the margin reference fixed. On the fixtures, 58 % of the used corners fall within 1.18σ (the median of
a 2D Gaussian) and 95 % within 2.45σ. It is calibrated on **renders**: real photos add print, focus and compression error,
so treat it as a lower bound that the solve rescales from its residuals.

### The cross-check

`--cross-check` runs OpenCV ArUco (`DICT_APRILTAG_36h11`) in cfcal's process: an independent detector and decoder. Its
corner refinement matters (per-corner error against the truth, clean tags of ≥ 20 px on the ring and mixed fixtures):

| ArUco `cornerRefinementMethod` | Median, p90 |
| --- | --- |
| NONE, CONTOUR | 0.64, 1.05 px; 0.68, 0.89 px (pulled 0.5–0.7 px towards the centre) |
| SUBPIX | 0.38, 0.73 px (pulled 0.28 px inwards; `cornerRefinementWinSize` has no effect, OpenCV 4's relative window decides) |
| APRILTAG | 0.61, 0.73 px: the same pixel-corner origin, (+0.43, +0.43) px |
| APRILTAG, −0.5 px | 0.13, 0.26 px, max 0.75 px |

So the cross-check takes ArUco's APRILTAG corners − 0.5 px and refines them like the primary's. `crossCheckPx` compares the
final corners with those (clean fixtures: median 0.010, max 0.052 px); `crossCheckRawPx` compares each library's corners as
it gives them (median 0.26, max 0.70 px: ArUco's are the worse). The first says the two quads converge to the same corners
with the same id and order; the second is the libraries' own disagreement, for the record.

### Limits

Detection gives 2D corners, not 3D: no poses, scale or shape (#189). It cannot tell two markers with one id apart, nor
find a duplicate id across images. It does not measure sizes, calibrate the lens, see mirrored tags or other families. Under
strong motion blur, tags of under ~30 px are often not found at all. The thresholds and σ are calibrated on synthetic
renders. On the [first real-photo trial](https://gist.github.com/nntin-bot/df1b703bd515bba3f8e936fafc73a5d0) (25 WhatsApp photos, before #211) 66–100 of 360 observations were
`occluded`, and a marker whose quiet zone was cut too narrow was `occluded` in every photo (docs/calibration-workflow.md,
"Real photos: the first trial").

## cfcal intrinsics

The camera's intrinsics and distortion, with their uncertainty, in v1's only model, `opencv`: pinhole with
`[k1, k2, p1, p2, k3]` (#181, question 6: a phone's main lens, so no fisheye). The agents' guide is the skill
`.claude/skills/camera-calibration/SKILL.md`. A camera's `source` says where it came from:

| `source` | From | Trust |
| --- | --- | --- |
| `board` | `cfcal intrinsics board`, this session's own board photos | calibrated, with `rmsPx` and `stddev` |
| `profile` | `cfcal intrinsics apply` (or `detect --camera`) of a saved board calibration | calibrated, if the fingerprint matches |
| `exif-estimate` | `cfcal detect` without `--camera`, or `cfcal intrinsics estimate` | a guess: low confidence, never a calibration |
| `self` | the solve's self-calibration (#189) | |

### Board calibration

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal intrinsics board board/*.jpg \
  --layout board/sheet-layout.json -o board/calibration.json [--lens main-1x] [--fix-k3] [--square-pixels]
```

A printed sheet is a known board: its layout JSON (#184, downloaded with the PDF) gives every tag's corners on the sheet, so
each detected tag gives four object points in the sheet frame (z = 0). The tool runs `cfcal detect`'s pipeline on the photos
(the isolated AprilTag worker, the area-edge refinement) with the layout's markers as the inventory, takes the `used`
observations, groups them into **views** (one photo and one page: pages of a layout are separate boards), and calls OpenCV's
`calibrateCameraExtended`. It writes the detect session with the board camera in `cameras`, every image pointing at it, and
`extensions["cfcal.intrinsics"].board`: the layout's sha256, the fingerprint, every view (markers, points, RMS, tilt,
distance, used), the coverage and the warnings.

- **Refused:** photos of two sizes or orientations, or mixing EXIF make, model, focal length, zoom or orientation (one
  calibration is one camera), and fewer than 4 views. Views with fewer than `--min-markers` (3) tags are skipped.
- **Left out:** tags flagged `edge-of-image` (a corner within 10 px of the border), which may be truncated with corners px
  off (`--keep-edge-of-image` keeps them); then any view whose RMS exceeds max(1 px, 3 × the median view's), once, and the fit
  is repeated (`--keep-outliers` keeps them). Both are listed in the extension.
- **`rmsPx`:** √(Σ‖e‖² / N) over all used corners (OpenCV's definition); per view in the extension.
- **`stddev`:** OpenCV's `stdDeviationsIntrinsics`, the 1σ from (JᵀJ)⁻¹ scaled by the residual variance. It assumes the
  model fits and the corners' errors are independent, so a bent sheet makes it optimistic. `--fix-k3` and
  `--zero-tangential` hold parameters at 0, with σ 0 (an assumption, listed under `fixed`). `--square-pixels` ties fx = fy
  (`fixed` lists `fy/fx`; both get fy's σ). By default a board calibration keeps both free: the board determines them.
- **Coverage:** the fraction of an 8 × 6 grid over the image that holds a used corner, the corners in each image corner's
  20 % box, and the farthest corner from the centre as a fraction of the half diagonal. Warnings: grid < 60 % ("poorly
  spread"), an empty corner box or a radius < 85 % (distortion extrapolated there), fewer than 3 views tilted ≥ 20° (the
  focal length is poorly determined), fewer than 15 views, RMS > 1 px, σ(fx) > 0.5 % of fx, σ(cx or cy) > 2 px.

Measured (`tests/test_intrinsics.py`): 16 rendered views of the 9-tag A4 sheet at 640 × 480 with σ 2 grey levels of noise
recover fx, fy within 0.06 %, cx, cy within 0.3 px and k1, k2 within 1σ, at an RMS of 0.08 px. On exact projections with
0.05 px noise, the errors divided by the reported σ spread with a standard deviation of 0.75–1.0 over 30 seeds: σ is
honest there. On renders the errors reach about 2σ for fx: the detector's small systematic error near strongly distorted
edges is not in σ, so treat σ as a lower bound, and the more so for real photos.

### Profiles

```sh
cfcal intrinsics save board/calibration.json --name pixel8-main-4080x3072 [--lens main-1x] [--shared]
cfcal intrinsics list
cfcal intrinsics apply pixel8-main-4080x3072 shoot/session.json -o shoot/session-profiled.json
cfcal detect shoot/*.jpg --inventory inv.json -o shoot/session.json --camera ~/.config/canfactory/calibration/profiles/pixel8-main-4080x3072.json
```

A profile is a valid calibration session with one camera (`source: "profile"`, its id the profile's name) and
`extensions["cfcal.profile"]`: `lensId`, `device`, the **fingerprint** (the upright size, EXIF orientation, make, model,
focal length in mm and 35 mm equivalent, digital zoom of the board photos) and a summary of the calibration. Only a `board`
camera can be saved; an `exif-estimate` never becomes a profile.

- **Stored locally by default:** `$CFCAL_PROFILE_DIR`, else `$XDG_CONFIG_HOME/canfactory/calibration/profiles`, else
  `~/.config/canfactory/calibration/profiles`. `--shared` writes to `tools/calibration/profiles/`, which is empty in the
  repository unless the owner decides to share a profile; `--store DIR` uses another folder. `list` and `apply` look
  locally, then in the shared store (a name in both is ambiguous: `--local` or `--shared`).
- **`apply` refuses any mismatch,** for every photo, and writes nothing: another resolution; a portrait photo for a
  landscape profile or the reverse; another EXIF orientation (the principal point and tangential terms turn with the
  sensor); another focal length (mm within 0.5 %, or 35 mm equivalent), i.e. another lens; digital zoom; another make or
  model. A fingerprint field the photo lacks (no EXIF) is a mismatch too, unless `--allow-missing-exif`, which leaves only
  the size checked. `detect --camera PROFILE` makes the same checks.
- What no fingerprint can see, and the skill says: focus at a very different distance, electronic stabilisation, and phone
  processing that crops or warps the image also invalidate a profile.

### The fallback without a profile

`cfcal intrinsics estimate SESSION -o OUT [--sensor-width-mm W]` (and `cfcal detect` without `--camera`) gives each image
size and lens an `exif-estimate` camera: fx = fy from EXIF's focal length and the sensor width (`--sensor-width-mm`, else
EXIF's focal plane resolution, believed only for 1–60 mm), else from the 35 mm-equivalent focal length (f₃₅ / 43.27 mm ×
the diagonal), else 26 mm equivalent; the principal point at the centre; no distortion; no `stddev` or `rmsPx`.
`extensions["cfcal.intrinsics"].estimate` marks it `confidence: "low"` and says where f came from. It is a starting point for
#189's self-calibration, documented as a fallback, never presented as calibrated. `estimate` refuses to replace a `board`,
`profile` or `self` camera unless `--replace-calibrated`.

### Synthetic board views

`cfcal synth-board --layout FILE --seed N --out DIR [--views 16] [--width 640 --height 480 --focal 560 --noise 2]` renders
a layout page flat on a table, seen from random tilts (0–50°), turns, distances and offsets, through #186's ray caster and
the exact `opencv` model with a phone-like distortion (`cfcal/synth/board.py`). It writes `images/`, `layout.json` and
`truth.json` (the true camera, exact corner projections and each view's `cameraFromSheet`). The test board is
`tests/data/board/a4-36mm-layout.json`, tags 0–8 at 36 mm on A4, exactly as `markerSheets` writes it (a contracts test checks
that).

## cfcal solve

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal solve session.json -o session.json \
  [--anchor ID] [--ground-anchor] [--refine-intrinsics [--free-aspect]] [--rigid-cards]
```

It reads a session with observations (`cfcal detect`) and cameras (`cfcal intrinsics`). It estimates every image's camera
pose and every marker's pose, at metric scale, from those observations alone, and writes them to `solution` with a 1σ for
each pose. It also writes the diagnostics that say how far to trust them. Marker positions are never assumed and never an
input. The code is in `cfcal/solve/`; the agents' guide is the skill `.claude/skills/marker-reconstruction/SKILL.md`.

**The world frame is the anchor marker's frame.** The scale is real: it comes from the markers' sizes (`measuredSizeMm` when
the inventory has it, else `sizeMm`). The origin and the orientation are arbitrary. They are where the anchor marker happens
to lie, and nothing else (docs/calibration.md, "World frame, gauge and ground"). By default the anchor of each component is
its most-observed marker; `--anchor ID` names one. `--ground-anchor` records the user's statement that the anchor lies flat
on the support, so world +z is up (`gauge.ground: anchor-on-support`). It is an assumption, never one the solve infers,
and it is not needed: without it `cfcal mesh-clean` fits the support plane to the dense mesh (#226). Markers stand round the
object at mixed heights and angles, so it is only an override, for an anchor the user knows lies flat on the support.
Compare two solves of one scene only after aligning them on a common marker.

### Stages

1. **Components.** The images and markers form a bipartite graph, and each connected part is solved on its own, with its
   own anchor and its own gauge. Components are reported (`disconnected-components`) and **never merged**: nothing relates
   their frames.
2. **Initialisation.** Each observation gets both planar poses from IPPE_SQUARE (on undistorted corners). Starting at the
   anchor, a spanning tree places one node at a time, the most-constrained first. Every proposal from either IPPE branch of
   every link to a placed node is scored by its truncated reprojection error on all the links to placed nodes. That
   consensus resolves the **flipped-IPPE ambiguity** of small, near-frontal tags, where the lower-error branch on its own is
   often the wrong one. Re-scoring passes (ICM) then re-place nodes whose other branch fits better.
3. **Bundle adjustment.** `scipy.optimize.least_squares` (trf, an LSMR trust region, an analytic sparse Jacobian checked
   against finite differences in the tests). The parameters are the camera rotations and centres and the marker rotations
   and translations, as left perturbations on SO(3), each card's twist ([Cards that are not flat](#cards-that-are-not-flat)),
   plus optionally the intrinsics (`fx fy cx cy k1 k2 p1 p2`; k3 held). The anchor's pose is fixed. Residuals are whitened by each observation's σ: its `cornerSigmaPx` (0.5 px if absent), or the
   [error model](#the-error-model)'s σ_eff once that is active. The loss is
   **Huber** on each corner's whitened error, with scale `2 × √(variance factor)` (written as `solver.lossScalePx`). It is
   solved by iteratively reweighted linear steps: scipy's own `loss='huber'` converged far more slowly on these problems
   (over 3000 evaluations against about 70).
4. **Outliers.** Each observation's χ² (8 coordinates whitened by its σ, over the variance factor) is tested against χ²₈ at
   α = 10⁻³. Those over it are outliers in the next round, and those back under it are admitted again. Rounds repeat until the
   set stops changing (at most 8). Observations whose error at the initial poses is gross (over 20 × the robust scale) sit
   out the first adjustment so that Huber is not dragged.
5. **Duplicates and sizes.** Then two tests run on the inliers:
   - **Duplicate physical ids.** One id on two printed markers shows up as two clusters of single-view poses, more than one
     marker size or 15° apart. The larger cluster keeps the id; the other's observations are rejected
     (`reason: duplicate-id`), and the issue is an **error**.
   - **Contradicted sizes.** A marker whose observations disagree with its stated size gets a free scale λ.
   - **A rejected anchor.** A default anchor whose own observations the χ² test rejects (most of them, in two or more
     images) would leave the world frame on what is left of it: another marker becomes the anchor (`anchorsRejected` in
     the round). A named `--anchor` is kept. This and the re-pose below come with the cards' twists (not with
     `--rigid-cards`).

   Any of these makes the solve restart cold (at most 3 times). Before the size test, a card that lost most of its
   observations is **re-posed**: its pose and twist are fitted again, the cameras held, from each distinct IPPE branch of
   its views through their solved cameras. If one fit explains most of its observations, the card takes it and they are
   inliers again (`reposed` in the round). A twisted card's two branches fit a near-frontal view about equally, the
   initialisation scores them as if the card were flat, and the adjustment does not undo a wrong start (#227).
6. **Polish and covariance.** A final linear least-squares step on the inliers gives the covariance
   `(JᵀJ)⁻¹ · max(s², 1)`, where `s² = Σr² / (m − n)` is the variance factor (its diagonal blocks, through a sparse LU). Each pose's 1σ
   is `rotationRad` (δ about the world axes, R = exp([δ]×)·R̂) and `translationMm`.

### The error model

`cfcal detect` states a corner σ that shrinks with the tag (∝ 1/√edge). Real photos add errors that do not: a floor (JPEG
blocking, print grain, halftone) and errors that grow with the tag's image (a card that is not flat, the distortion model's
misfit towards the edge). Whitened by the stated σ alone, the large tags carry the largest χ², so a global gate rejects them
first, and those are the views that pin the distortion. In the first real-photo trial the gate rejected 7 % of observations
in the image's centre and 72 % at radius 0.5–0.7, and the self-calibration then fitted the centre (#212).

So after each round's adjustment the solve fits, to the residuals of the observations that round was solved from,

    σ_eff² = max(s², 1)·σ² + τ² + (ρ·e)²

with σ the stated `cornerSigmaPx`, e the tag's mean edge (px), τ a floor (px) and ρ a relative misfit (`cfcal/solve/noise.py`).
The fit is maximum likelihood with a redescending loss: an observation counts until its χ² reaches the outlier gate's, and
beyond that it pulls on nothing. τ and ρ are kept only when they pass a likelihood-ratio test against the stated σ times one
factor (2·ΔNLL > χ²₂(1 − 10⁻³) = 13.8). Otherwise the model is inactive and the solve is exactly as without it, as on the
synthetic scenes below, whose stated σ is right. When active, σ_eff replaces the stated σ in the next round's weights, in the
χ² test and in the final covariance. It only ever grows the stated σ.

Three options were measured on `tests/solve_helpers.py` `TRIAL_LIKE` (the trial as a synthetic scene; 10 seeds, the 26 mm
default start 12 % off, `--refine-intrinsics`, fx and fy apart to compare like with like):

| | rejected | by radius: < 0.3 / 0.3–0.5 / 0.5–0.7 | by edge: < 40 / 40–80 / > 80 px | fx error (RMS) | residuals ÷ σ used |
| --- | --- | --- | --- | --- | --- |
| the stated σ and one gate (before) | 14.3 % | 9 / 23 / 38 % | 3 / 16 / 39 % | 0.70 px | 6.9 |
| a robust pre-pass (Cauchy, nothing rejected) before the rounds | 14.5 % | 10 / 23 / 38 % | 5 / 16 / 39 % | 0.70 px | 6.9 |
| the error model (the gate scaled with the expected σ and the tag's size): **chosen** | 9.2 % | 8 / 11 / 12 % | 6 / 10 / 15 % | 0.46 px | 1.04 |

The pre-pass changes nothing: the rounds' Huber adjustment already converges on all the evidence, and it is the hard χ²
test afterwards that throws the large tags away. The error model keeps them. Its limit: a twisted card misfits on every view
of it, by its own twist, which no per-observation σ describes. On twist alone (`warpMm` 0.4, no floor) whole cards were still
rejected, evenly over radius and size; the error model kept the σ honest but could not keep those cards. Each card's twist
does ([below](#cards-that-are-not-flat)).

As the last check, `outliers-correlated` is raised when the rejections still concentrate at radius ≥ 0.5 of the half
diagonal or on the top quarter of the tags by edge (that group rejected ≥ 2 × as often as the rest, ≥ 10 points more, one-sided
Fisher exact p < 10⁻³, ≥ 10 observations in each group; the numbers are in `outlierCorrelation`).

**Intrinsics.** Without `--refine-intrinsics`, the cameras are held as given. An `exif-estimate` camera then gets the issue
`intrinsics-estimated`. With the flag, a camera seen in at least 5 images is refined, and the refinement is undone (the
solve re-runs with the camera held, `intrinsics-unconstrained`) if the views do not determine it: σf over 2 % of f, σc over
1 % of the image size, or a singular block. If it stays but misses #188's bar for a calibration (σf ≤ 0.5 %, σc ≤ 2 px), it
is kept with `intrinsics-weakly-constrained`. A refined camera becomes `source: "self"` with its `stddev` and `rmsPx`.
That `stddev` comes from the corner noise, like the poses' σ, so it is a lower bound: the two real-photo trials, the same
photos, moved fx by 9 px and cy by 14 px against a stated 1.1–2 px.
The self-calibration ties **fx = fy** (square pixels, #216): a phone's pixels are square, and in a weakly constrained solve
one parameter fewer helps (the first trial found fx − fy = 3.3 px, 1.5σ, with them apart). The tie starts at the mean of
fx and fy, whatever the camera's source: a board profile with fx ≠ fy loses its aspect unless `--free-aspect` is given (or
the camera is not refined). The camera's block is then
`f cx cy k1 k2 p1 p2`, fx = fy = f, both with σ(f). `--free-aspect` refines them apart. The choice is in
`solution.solver.squarePixels`, the settings and `errorBudget.intrinsics`; `cfcal validate` repeats it in its re-solves.


### Cards that are not flat

The markers stand around the object at mixed heights and angles, propped on stands, boxes and soft supports, and a printed
card is paper on card: it bends and twists slightly. No card can be assumed flat (#181, #227). A card fitted as a rigid, flat
square misfits on every view of it, so the χ² test rejects it wholesale. On the scenes [measured below](#cards-that-are-not-flat-measured)
a twist or bend of 0.5–2 mm rejected 20–59 % of the observations and missed the thresholds in most runs.

Four corners have exactly one shape that no plane absorbs: 12 coordinates, less 6 for the pose, 1 for the scale and 4 for
the corners' place in the plane. That shape is the **twist**, c0 and c2 out of the plane by +w and c1 and c3 by −w. A paper
bend is a cylinder (paper is developable). Along a diagonal it is a twist at the corners (w = half the sag). Along an edge it
leaves the corners coplanar and only draws them in across the axis, by 8·d²/(3·s²) of the edge (0.11 % at 1 mm on 50 mm,
0.43 % at 2 mm). So the adjustment gives every card one more parameter, its twist w:

- The corners are `c·X_k + w·T_k` (`cfcal/markers.py` `card_corners`), T_k = (0, 0, ±1). c = √(1 − (w / (s/2))²) draws them
  in so that every edge keeps its printed length s. Paper does not stretch, so **the scale stays the printed edges'**. Moving
  the corners straight out of the plane would lengthen each edge by 2w²/s, +0.08 % at w = 1 mm on a 50 mm card.
- A Gaussian prior around 0 of σ **2 % of the edge** (1 mm on a 50 mm card, `TWIST_PRIOR_REL`), one residual row per card.
  That is wide enough for a realistic bend and keeps a twist that the views cannot see (near-frontal views only) at 0.
- Every card has it, the anchor's too (a twist is not a gauge freedom). The twists go into the covariance, so the poses' σ
  include them.
- **`card-not-flat`** (warning) names a card twisted by more than **1 % of its edge** (its corners 0.5 mm out of one plane on
  a 50 mm card, 0.3 mm on a 30 mm one) and by more than 3σ. The message gives the bend across the card (about 2|w|) and asks
  for a reprint on stiffer card or a stiffened card. The solve has fitted the twist, so the poses hold. But a card that
  bends may also flex or rock between photos, and no twist describes that.
- `cfcal validate` uses the same corners: the reprojection check with each card's fitted twist, and the holdout fit with the
  held-out card's twist free under the same prior. So does `cfcal dense`'s marker check.
- `--rigid-cards` holds every card flat (w = 0, no prior rows, no `cards`), as before #227. It is only for comparing with an
  older solve. `cfcal validate` repeats it in its re-solves (`settings.rigidCards`).

Two other options were weighed. One was to inflate the σ of a card whose planarity residual is high, instead of fitting
anything. That keeps the card's views but not their information: the misfit is systematic on every view of the card, so it
biases the poses, and a larger σ only hides that. The other was a second, in-plane mode for the edge-parallel draw-in. It is
second order: its derivative at a flat card is zero, so a fit cannot start it from 0. It is also small (0.1 % at 1 mm), and on
the scenes below what is left of it stays inside the thresholds. So the twist is the one mode.

### What it writes

- `solution`:
  - `solver`: `loss: huber`, `lossScalePx`, `refinedIntrinsics` (and with it `squarePixels`), `iterations`, `converged`;
  - `gauge`, `components` (each with its `anchor`);
  - `cameraPoses` and `markerPoses`, with `sigma`, `componentId` and, for a free-scale marker, `scaleFactor`. The anchor is
    exactly the identity;
  - `residuals` (RMS, p95, max, count of the inlier corners, in px);
  - `issues`.
- `observations`: an outlier gets `used: false` and the flag `outlier`. A later solve tries it again.
- `extensions["cfcal.solve"]`:
  - `settings` and `worldFrame` (the text above);
  - the inlier counts, the rounds (each with its `errorModel`), `varianceFactor` and `sigmaScale` (= √s², residuals ÷ the
    stated σ), `covarianceFactor` (max(s², 1) with s² over the σ the solve used: σ_eff when the error model is active) and `dof`;
  - `errorModel`: `active`, `statedSigmaFactor`, `floorPx`, `relativeMisfit`, the observations it was fitted to and its
    likelihood ratio;
  - `cards` ([Cards that are not flat](#cards-that-are-not-flat)): per card `twistMm`, `sigmaMm` and `flagged`, and their
    `meaning` (absent with `--rigid-cards`); the settings add `rigidCards`, `twistPriorRel`, `cardWarnRel` and `cardWarnSigmas`;
    each round records `anchorsRejected` and `reposed`;
  - `outlierCorrelation`: the rejection rates by radius and by size that the `outliers-correlated` test reads;
  - `residuals`: RMS, median, p95 and max per observation (with `sigmaPx` stated and, when the error model is active,
    `sigmaEffPx`), image, marker and component, and overall;
  - `outliers` (each with `reason`: `chi2` or `duplicate-id`);
  - `scale`: every marker's scale factor and its σ, with `flagged`;
  - `anchorDistances`: each marker's distance from its anchor, with σ;
  - `duplicates`;
  - `errorBudget` ([below](#the-error-budget)).

### Issues

| Code | Severity | Meaning, and what to do |
| --- | --- | --- |
| `disconnected-components` | warning | More than one component, each in its own frame. Shoot images that see markers of both. |
| `component-single-image` | warning | A component of one image: its marker poses rest on one view. |
| `image-unconstrained`, `image-not-connected` | warning | An image sees no usable marker, or is not linked to the rest. |
| `marker-unconstrained`, `marker-single-view` | warning | A marker with no inlier, or seen in one image only (its σ shows how weak that is). |
| `marker-not-observed`, `image-single-marker` | info | An inventory marker no image sees; an image that links only one marker. |
| `marker-scale` | warning | The marker's printed size differs from the inventory: `scaleFactor` (e.g. 0.97 for 97 mm printed as 100). Measure it and set `measuredSizeMm`. |
| `duplicate-marker-id` | error | Two printed markers share an id. Remove one and re-shoot or re-detect. |
| `outliers-rejected` | info | The number of observations rejected by χ². |
| `card-not-flat` | warning | A card twisted by more than 1 % of its edge and 3σ ([Cards that are not flat](#cards-that-are-not-flat)): its corners are `twistMm` out of one plane, a bend across it of about twice that. The solve fitted it. Reprint it on stiffer card or stiffen it; if it also has many outliers, it moved between photos. |
| `outliers-correlated` | warning | The rejections concentrate at the image's edge or on the largest tags ([the error model](#the-error-model)): the views that pin the distortion are thrown away, so the intrinsics are likely wrong (or the large cards not flat). Calibrate a board or use a profile; with an EXIF estimate, `--refine-intrinsics`. |
| `intrinsics-*` | warning | See [Intrinsics](#stages). |
| `not-converged` | warning | The outlier rounds did not settle, or the last round's or the final adjustment stopped at its limit: the poses may be off their minimum. An earlier round that reaches its limit does not count (it only proposes the inliers the next round re-solves from). |
| `residuals-above-sigma` | warning | The residuals are over 2 × the stated σ (variance factor over 4): the σ are optimistic or the model misfits. The detector's σ are optimistic (#189), so it is common even on synthetic renders (the workflow's rehearsal: 2.26 × at a corner RMS of 0.064 px); the poses' σ are scaled by it, or, when the [error model](#the-error-model) is active, it accounts for it (the message gives its floor and relative misfit). Wrong intrinsics show as a large RMS growing towards the image edges. |
| `covariance-singular` | warning | Some σ could not be computed: the geometry leaves a direction free. |
| `ground-assumed-for-every-anchor` | info | `--ground-anchor` with several components: the assumption applies to each anchor. |

A named `--anchor` that is not in the session, or a session with no usable observations, exits 2.

### The error budget

`errorBudget` keeps the metric error terms apart rather than folding them into one number:

- **Poses:** the σ above. It covers the corner noise propagated through the geometry. It does **not** cover systematic
  errors: wrong intrinsics held fixed, or a detector's corner bias.
- **Marker sizes:** a relative size error of the inventory scales the reconstruction by the same amount. The
  `measuredSizeMm` you enter is the limit.
- **Size consistency:** each marker's free scale factor, flagged when it is more than 0.5 % from 1 and more than 3σ.
- **Intrinsics:** whether they were held, self-calibrated (with their σ) or weakly constrained, or a self-calibration
  was undone (`selfCalibration: reverted`, no σ: the views did not determine it).

The σ never shrinks below the stated corner σ (the covariance factor is max(s², 1)). That matters with a real detector. On
the rendered `ring-seed-1` fixture through `cfcal detect`, the poses are within 0.23 mm and 0.03°, but the true errors run up
to 7–10 σ. The corners carry a per-tag bias that is uniform along each edge, and depth absorbs it, so the residuals understate
it. Until #190 measures it on real photos, take the σ of a detected session as a lower bound.

### Measured (synthetic, #186)

`tests/test_solve.py` checks these against the ground truth, after aligning on the solve's anchor (the thresholds are the
issue's, not tuned):

| Scene | Threshold | Measured |
| --- | --- | --- |
| `metric` (100 mm tags, cameras 0.4–1.0 m out and 0.3–0.75 m up, σ 0.25 px), seeds 1–3 | marker < 0.5 mm, < 0.1°; distances < 0.2 % | ≤ 0.155 mm, ≤ 0.035°; ≤ 0.013 % |
| `metric-mixed` (50/100/150 mm), seeds 1–2 | the same, × max(1, (100 / size) · (z / 1 m)) | ≤ 0.35 × the allowance, ≤ 0.061°; ≤ 0.022 % |
| 2 × noise and 20 % of observations shifted 1–7 px, seeds 1–3 | converges; errors within 3σ | converged; max \|z\| 2.18 / 2.99 / 2.25; every shift ≥ 3 px rejected |
| one marker printed at 97 mm, inventory 100 | flagged at ≈ 0.97 | `marker-scale`, 0.96999 ± 0.00013 |
| a group 6 m away | 2 components and an issue | 2 components, `disconnected-components` |
| `ippe-trap` (20–25 mm tags, near frontal) | resolved | the naive lower-error branch is wrong for 30–41 % of observations; the solve's markers are within 1.6° and 1.6 mm, max \|z\| 2.1 |
| `large` (60 images, 20 markers, 890 observations) | runtime and memory recorded | 11.8 s wall, 12.0 s CPU, 143 MiB peak RSS, 2 threads |

**The first real-photo trial, synthetic (`TRIAL_LIKE`, #212, #216),** seeds 1–10, from the 26 mm default (12 % off), with
`--refine-intrinsics`. Before: the stated σ and one gate, fx and fy apart; after: the error model and fx = fy.

| | before | after |
| --- | --- | --- |
| observations rejected | 14.3 % | 9.1 % |
| rejected by radius < 0.3 / 0.3–0.5 / 0.5–0.7 of the half diagonal | 9 / 23 / 38 % | 8 / 11 / 12 % |
| rejected by edge < 40 / 40–80 / > 80 px | 3 / 16 / 39 % | 6 / 10 / 15 % |
| `outliers-correlated` raised | 10 of 10 | 2 of 10 |
| fx error, RMS; σ(fx), mean | 0.70 px; 0.78 px | 0.38 px; 0.54 px |
| z = error ÷ σ, standard deviation: fx, k1, k2 | 0.86, 0.79, 0.86 | 0.63, 0.51, 0.61 |
| z of the poses, standard deviation (seed 10 left out, below) | 0.76 | 0.61 |

fx and k1, k2 are within 3σ on every seed, before and after. fx = fy on its own (the error model, fx and fy apart) gives an fx
error of 0.46 px and σ(fx) 0.76 px: the tie takes a third off σ(fx) and a sixth off the error. On the same scene with the
stated σ right (no floor, no twist) the error model stays off, and the tie takes the fx error from 0.49 to 0.29 px (z: 1.64
to 1.25; the poses' z 0.97). After, the σ is conservative on twisted cards, not optimistic: a twist's misfit is mostly
orthogonal to the parameters, so it inflates the residuals more than the estimates. This table is #222's, measured with
every card held flat; #227 now fits each card's twist ([Cards that are not flat](#cards-that-are-not-flat); on this scene
[below](#cards-that-are-not-flat-measured)). Seed 10 has a marker seen once and a duplicate id reported for a card that has
none, before and after alike (its pose errors are 24σ).

Over 10 seeds, the normalised errors (true error ÷ σ) have a standard deviation of 1.04 at the default noise and 1.00 at
2 × noise with outliers, and 99.1 % and 99.9 % of them are within 3σ. The σ is honest on these scenes. The remaining tests
cover duplicate ids, unconstrained images and markers, a named anchor with `--ground-anchor`, the residual statistics,
self-calibration from intrinsics 2 % off (recovered within 3σ) and from the trial's start (above), the error model, the EXIF fallback, and the CLI end to end (detect, then solve)
on `ring-seed-1`.

#### Cards that are not flat, measured

`tests/solve_helpers.py` has two scenes for it (#227), observations only, the camera known (held), seeds 1–3. **metric-mixed**
is 50/100/150 mm cards flat, on a box and tilted on stands, with a phone at 0.4–1.7 m (σ 0.25 px). **propped** (`PROPPED`) is
the trial's shoot (1200 × 1600, f 1070 px) with ten 30 mm and seven 50 mm cards propped up to 60 and 100 mm high, tilted up to
40° and 60°, and none flat on the support. Its σ is cfcal detect's model and right. Each card is twisted by up to ±w
(`cornerErrors.warpMm`, uniform per card) or bent as paper bends by up to ±d (`bendMm`, a random axis). Before is the solve
with every card flat (`--rigid-cards`, identical to #222's); after is each card's twist, with the anchor and re-pose rescues. The
thresholds are #189's, unchanged, with the tag-size and distance rule (`solve_helpers.allowance`); a run is within them when
every marker's translation and rotation and every inter-marker distance is.

| Scene | Cards | Rejected | Cards rejected whole | Runs within the thresholds | Worst marker error ÷ allowance | Worst distance error ÷ allowance | `card-not-flat` (cards) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| metric-mixed | flat | 0.6 → 0.5 % | 0 → 0 | 3 → 3 of 3 | 0.71 → 0.71 | 0.05 → 0.05 | 0 |
| metric-mixed | twist ±0.5 mm | 29.0 → 0.7 % | 1 → 0 | 1 → 3 of 3 | 6.14 → 0.72 | 3.18 → 0.04 | 0 |
| metric-mixed | twist ±1 mm | 51.8 → 0.6 % | 10 → 0 | 1 → 3 of 3 | 7.69 → 0.37 | 2.80 → 0.06 | 7 |
| metric-mixed | twist ±2 mm | 59.2 → 1.6 % | 17 → 0 | 1 → 3 of 3 | 19 → 0.54 | 1.42 → 0.18 | 21 |
| metric-mixed | bend ±1 mm | 19.6 → 0.6 % | 1 → 0 | 1 → 3 of 3 | 16 → 0.73 | 5.81 → 0.06 | 0 |
| metric-mixed | bend ±2 mm | 29.8 → 0.7 % | 6 → 0 | 0 → 3 of 3 | 2.77 → 0.83 | 0.14 → 0.09 | 7 |
| metric-mixed | twist ±1 and bend ±1 mm | 43.8 → 0.7 % | 7 → 0 | 3 → 3 of 3 | 0.93 → 0.35 | 0.19 → 0.05 | 12 |
| propped | flat | 0.3 → 0.3 % | 0 → 0 | 3 → 3 of 3 | 0.40 → 0.40 | 0.04 → 0.04 | 0 |
| propped | twist ±0.5 mm | 34.3 → 0.3 % | 4 → 0 | 1 → 3 of 3 | 11 → 0.38 | 1.14 → 0.07 | 11 |
| propped | twist ±1 mm | 43.8 → 0.5 % | 7 → 0 | 0 → 3 of 3 | 550 → 0.38 | 0.63 → 0.17 | 24 |
| propped | twist ±2 mm | 48.0 → 6.1 % | 6 → 0 | 0 → 3 of 3 | 155 → 0.90 | 2.17 → 0.49 | 37 |
| propped | bend ±1 mm | 34.2 → 0.3 % | 3 → 0 | 0 → 3 of 3 | 8.21 → 0.43 | 2.22 → 0.08 | 13 |
| propped | bend ±2 mm | 47.8 → 1.0 % | 8 → 0 | 0 → 3 of 3 | 24 → 0.64 | 1.41 → 0.20 | 21 |
| propped | twist ±1 and bend ±1 mm | 49.4 → 0.9 % | 5 → 0 | 0 → 3 of 3 | 155 → 0.51 | 2.26 → 0.12 | 26 |

- Rejections drop to the flat cards' level (0.3–1.6 %; 6.1 % with a ±2 mm twist on the 30 mm cards, below), and no card is
  rejected whole (up to 17 of 13 × 3 before). Every run is within the thresholds: 42 of 42, against 14 of 42 before.
- **Flat cards are unchanged:** the same observations are rejected, and the poses move by a small fraction of their σ (at
  most 0.35 σ per camera, `tests/test_solve.py`). No card is flagged.
- The fitted twists are the cards' own (within 4σ, or 0.2 % of the edge). `card-not-flat` names every card twisted by more
  than 2 % of its edge and none under 0.5 %. It does not fire at ±0.5 mm on the 50–150 mm cards, where that is under 1 %.
- Its limits: a ±2 mm twist on a 30 mm card is 6.7 % of its edge, beyond a realistic bend, and synth's `warpMm` stretches
  such a card's edges by 0.24 mm, which paper would not. What the twist cannot fit there (and, at ±2 mm, a bend's in-plane
  draw-in) makes the σ optimistic: the errors ÷ σ spread with std 4.2 (twist ±2 mm) and 2.3 (bend ±2 mm) on propped, against
  1.1–1.8 up to ±1 mm. The poses stay within the thresholds.
- Three propped runs went wrong for another reason at first, all from a twisted card's IPPE branches. On seed 1 at ±1 mm the
  default anchor (a 30 mm card twisted 0.8 mm, seen by all 25 cameras) started on the wrong branch: its own observations were
  rejected, and the world frame rested on its one remaining view, so the cameras were 1 m off (before as well). Another card
  started 66° off and was rejected whole. The anchor and re-pose rescues ([Stages](#stages), 5) fix both.

**On the trial-like scene** (`TRIAL_LIKE`, #222's: seeds 1–10, `--refine-intrinsics` from the 26 mm default, fx = fy), its
cards twisted by up to ±0.4 mm. *As is* is with its unstated 0.15 px floor; *twist alone* has no floor, the case #222 could
not keep:

| | as is: flat cards → twist | twist alone: flat cards → twist |
| --- | --- | --- |
| observations rejected | 9.1 → 1.8 % | 45.0 → 1.2 % |
| cards rejected whole (over the 10 seeds) | 1 → 0 | 24 → 0 |
| fx error, RMS; σ(fx), mean | 0.39 → 0.35 px; 0.54 → 0.31 px | 0.16 → 0.08 px; 0.40 → 0.06 px |
| worst marker translation error | 0.69 → 0.69 mm | 3.62 → 0.16 mm |
| `not-converged`; `outliers-correlated`; `duplicate-marker-id` | 0 → 1; 2 → 0; 1 → 0 | 10 → 0; 0; 1 → 0 |

The flat-card column repeats #222's 9.1 %. Seed 10's duplicate id for a card that has none (above) was a twisted card, and it
goes. One run (as is, seed 4) now reports `not-converged`; its cameras are within 0.58 mm and its markers within 0.15 mm. With
the twist the fx error is within 2.7 σ(fx) on every seed.

## Engines

`cfcal dense` runs two external engines on the CPU (the NUC has no CUDA and no container runtime):

| Engine | Package (conda-forge, linux-64) | Licence | Programs |
| --- | --- | --- | --- |
| COLMAP | `colmap 4.2.1 cpu_lgpl_hbd58a20_11` | BSD-3-Clause | `colmap` (feature_extractor, matchers, mapper, point_triangulator, model_*, image_undistorter) |
| OpenMVS | `openmvs 2.4.0 cpu_h74edffe_204` (x86-64-v3) | AGPL-3.0-only | InterfaceCOLMAP, DensifyPointCloud, ReconstructMesh, RefineMesh, TextureMesh |

**Licences (#181, question 5).** Both are invoked as external programs and are **never redistributed, vendored or linked**.
Nothing of theirs is in this repository or in the web, api or worker images, and `cfcal` does not import them. The lockfile
lists their URLs, not their bytes. COLMAP's `cpu_lgpl` build is chosen over `cpu_gpl`: it leaves out the GPL SuiteSparse
solvers.

**Install** (owner decision on #181: pinned CPU builds from conda-forge with micromamba, in a user-level prefix):

```sh
tools/calibration/engines/install.sh            # → ~/.local/opt/calibration-engines/{bin/micromamba, env/, root/}
```

The script fetches micromamba 2.10.0 as conda-forge's own package and checks it against a pinned SHA-256. It extracts only
the binary: micromamba's `install.sh`, which edits shell start-up files, is not used. It then creates `env/` from
`engines/conda-linux-64.lock`, an explicit lockfile with every one of the 253 packages by URL and MD5 and no solver. There is
no sudo and nothing outside the prefix. The download is about 450 MB; the prefix takes 2.8 GB on disk (the environment
hard-links into the package cache under `root/`). Two packages run post-link scripts, and both only write inside the prefix:
gdk-pixbuf (`gdk-pixbuf-query-loaders --update-cache`) and ucx (a note about CUDA). The lockfile was exported on an
x86-64-v4 machine (the `_x86_64-microarch-level-4` marker); the OpenMVS build itself needs only v3 (AVX2).

`cfcal dense` finds the engines in `$CFCAL_ENGINES_PREFIX`, else `~/.local/opt/calibration-engines/env`, or wherever
`--engines-prefix` points. It records each package's exact version, build string and SHA-256 (from the prefix's
`conda-meta`) in every `reconstruction.pipeline[].version`, e.g.
`4.2.1 conda-forge/linux-64 cpu_lgpl_hbd58a20_11 sha256:b5b3cc91…`, and again in `extensions["cfcal.dense"].engines`, with the
licences.

**The runner is pluggable** (`cfcal/dense/engines.py`). `--runner local` (the default) is the prefix above.
`--runner docker --colmap-image repo@sha256:… --openmvs-image repo@sha256:…` runs pinned container images instead, for
machines with Docker. Images must be given by digest (tags are refused, because a tag can move). Each step is a `docker run
--rm --cpus 2 --user $UID` with the work directory at `/work` and the photos read-only at `/images`, labelled
`ao.session=$AO_SESSION_ID` under Orchestrator, and the digest is recorded as the version. It is tested only for the commands
it builds, since there is no container runtime here.

**The NUC budget.** Every engine step runs on at most `cfcal.THREADS` (two) threads: `--FeatureExtraction.num_threads`,
`--FeatureMatching.num_threads`, `--Mapper.num_threads` and `--num_threads` for COLMAP, `--max-threads` for OpenMVS, and
`OMP_NUM_THREADS` for both. Start `cfcal dense` itself through `ao-heavy`; then the steps run inside its slot. Started
without it, the local runner wraps each step in `ao-heavy` when that is on PATH. Run one at a time, in the foreground. `--timeout S` stops any one engine step that runs more than S seconds. Waiting for the
heavy-job slot does not count: the step marks its own start once `ao-heavy` lets it run.

**Rerunning.** `cfcal dense work/session.json --images work/images -o work --force` reruns on dense's own output. Its
`work/images` is the link to the photos: the directory is resolved before `--force` clears the work directory, and the link is
made again to the real photos.

## cfcal dense

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal dense solved.json --images photos/ -o work/ \
  [--fixed-poses] [--max-image-size PX] [--dense-max-image-size PX] [--resolution-level N] [--refine] [--texture]
```

It reads a solved session (`cfcal solve`: cameras, images, `solution.cameraPoses`) and the photo directory, and writes into
the work directory (empty, or `--force`):

```
work/session.json   the input + reconstruction + extensions["cfcal.dense"] + a "dense" provenance entry;
                    images[].file now point at work/images/, a link to the photo directory
work/mesh.stl       the mesh, binary STL, in the component's world frame, in mm
work/colmap/        database.db, sparse/ (SfM), fixed/ (B's input), aligned/ (the metric model) and their text copies
work/dense/ work/mvs/   the undistorted images; OpenMVS's scene, dense cloud and meshes
work/logs/NN-*.log  one log per engine step, with its command line
```

The agents' guide is the skill `.claude/skills/dense-reconstruction/SKILL.md`. The code is in `cfcal/dense/`.

### Stages

1. **Features and matches (COLMAP).** One `feature_extractor` run per session camera, on that camera's images, with
   `--ImageReader.camera_params` from the session in COLMAP's convention (`cfcal.colmap`: `OPENCV` or `FULL_OPENCV`, cx and
   cy +0.5 px), so the database holds the calibrated camera as a prior. Then `exhaustive_matcher` (default) or
   `sequential_matcher` (`--matcher sequential`). The GPU is off everywhere.
2. **Option A (default): SfM, then a Sim3.** `colmap mapper` with `ba_refine_focal_length`, `principal_point` and
   `extra_params` all 0: **the intrinsics are held** at the calibration's values. The model that registers the most images
   is used. Then the similarity worldFromModel is fitted from COLMAP's camera centres to the centres of the solve's
   `worldFromCamera`, over the images both share. It is our own fit (`cfcal/dense/sim3.py`), Umeyama's closed form inside
   RANSAC, not `colmap model_aligner`. Then the inliers, residuals and threshold are ours to report, the fit is tested without
   the engine, and the solve's poses need no conversion into a reference model. Every minimal sample of 3 is tried when there
   are at most 2000 of them, else 2000 are drawn with a seeded generator, so the result is deterministic. Collinear samples
   are skipped. The inlier threshold is `--align-threshold-mm`, default max(2 mm, 1 % of the cameras' RMS distance from their
   centroid). The best set is refitted until it stops changing. It needs at least 3 shared images and 3 inliers. The Sim3 is
   applied by `colmap model_transformer` (its file is `scale qw qx qy qz tx ty tz`), and **the result is read back**: if a
   camera centre is more than 0.001 mm from the fit's prediction, the run stops.
3. **Fallback B (`--fixed-poses`): known poses.** For scenes SfM cannot register, such as textureless objects. A COLMAP 4
   text model (cameras, images, rigs, frames, no points) is written with the solve's poses (worldFromCamera inverted to
   cameraFromWorld) and the session's intrinsics, under the database's own image, camera, frame and rig ids (the feature
   extractor's threads number images in no fixed order). `colmap point_triangulator` (intrinsics held) then triangulates
   the matches. The poses come back unchanged (checked to 0.001 mm), and worldFromModel is the identity.
4. **The marker check (the independent scale check, #192's input).** In the aligned model, every marker seen in at least 2
   registered images has its four corners triangulated from its observations, through the **model's** cameras and poses:
   DLT on undistorted rays, then Gauss–Newton on the reprojection error (`cfcal/dense/triangulate.py`). The solution's marker
   poses are not used. The edges of each triangulated square are compared with its printed size (`measuredSizeMm`, else
   `sizeMm`). In A, the scale came from the solve's camera centres, so this checks the whole chain. The triangulated corners
   are also compared with the solution's.
5. **Dense and mesh (OpenMVS).** `colmap image_undistorter` (to PINHOLE) → `InterfaceCOLMAP` → `DensifyPointCloud`
   (`--tower-mode 0`: by default it would add synthetic points on a cylinder at the scene's centre) → `ReconstructMesh` →
   `RefineMesh` (only with `--refine`: opt-in since #209, [below](#refinemesh-opt-in)) → `TextureMesh` (only with `--texture`, as an OBJ in `mvs/`). The model is already
   metric, so the mesh is in the world frame, in mm, as it comes out. It is written as binary STL (trimesh), with no
   vertex beyond ±10 m.

### What it writes

- `reconstruction` (the schema is unchanged):
  - `componentId`: the solution component (`--component`, default the one with most posed images);
  - `pipeline`: every engine command in order, `{ tool: "colmap mapper", version: "<version> <channel> <build> sha256:<…>",
    args }`, with paths relative to the work directory. The schema allows 32 entries, and nothing is cut silently. If a run
    has more steps (many cameras, many SfM models), the `colmap model_converter` text conversions are left out first. If it
    still doesn't fit, the first steps and the dense and mesh steps (from `image_undistorter` on) are kept. Either way, one
    `cfcal dense (pipeline truncated)` entry says how many steps were left out, and `extensions["cfcal.dense"].pipeline`
    holds the full list;
  - `alignment`:
    - A: `method: sim3-camera-centres`, `worldFromModel` (`scale`, `q`, `tMm`), `rmsMm` (the inlier camera centres) and
      `count` (the inliers);
    - B: `method: fixed-marker-triangulation`, `worldFromModel` the identity (its model was built in the world frame),
      `rmsMm` (the RMS of the triangulated marker corners from the solution's) and `count` (those corners);
  - `mesh`: `mesh.stl`, `sha256`, `frame: world`, `units: mm`, `triangles`, `bboxMm`.
- `extensions["cfcal.dense"]`:
  - `mode`, `settings`, `runner`, `engines` (package, version, build, channel, SHA-256 and licence);
  - `alignment`:
    - A: `scale`, `rmsMm`, `inliers`, `sharedImages`, `fittedImages`, `outlierImages`, `thresholdMm`, `samples`,
      `maxInlierMm`, each shared image's `residualsMm` (the weak-pose ones included), and `poseSigma`: the cameras whose solve
      pose is too uncertain to fit (#213; `weakPoseImages` with each one's σ|t| and residual, `medianSigmaMm`, `toleranceMm`,
      `exceedsTolerance`, `weights`). A camera whose σ|t| (the norm of `cameraPoses[].sigma.translationMm`) is above the
      alignment tolerance `cfcal validate` applies (0.5 % of the cameras' spread) is left out of the Sim3 fit, as long as 3
      others remain; when the median σ|t| is itself above it, only those above 3 × the median are. A camera without σ when
      the others have one (the solve left it undetermined) is weak too. The RANSAC refits weight each camera by 1/σ|t|² (one
      without σ, fitted only when fewer than 3 others remain, by 1/(3 × the largest σ|t|)²: less than any placed camera);
    - B: `poseDriftMm`;
  - `sparse`: the models found, `registeredImages` of `images`, `unregistered`, `points`, `meanReprojectionErrorPx`;
  - `markerCheck`: per marker its `views`, `cornersMm` (c0..c3, world), `edgesMm`, `meanEdgeMm`, `edgeRelError`,
    `reprojectionRmsPx` and `solutionDeviationMm`, plus the median, mean and max |relative edge error| and `solutionRmsMm`;
  - `validateModel`: the COLMAP text model to give `cfcal validate --model` (#192), relative to the work directory. For A
    it is the model **before** the Sim3 (`colmap/sparse-txt/N`), because validate applies `worldFromModel` itself. For B it
    is `colmap/aligned-txt` (identity);
  - `mesh` (its source PLY and vertex count) and `runtime` (the total, each step's seconds and log, and `queueSeconds`:
    the time spent waiting for the `ao-heavy` slot, which the step's own seconds leave out).

**Next:** `cfcal mesh-clean work/session.json -o work/cleaned.json --stl work/object.stl --remove-support --remove-markers
--cap-support`, then `cfcal validate work/cleaned.json -o work/validated.json --model work/<validateModel>`
([below](#cfcal-validate)). On the integration test's option A output, that validation passes `marker-edge-length`
(−0.047 %), `marker-edge-length-max` (0.082 mm), `holdout-marker-distance`, `reprojection`, `alignment` (0.118 mm against
1.74 mm) and `completeness` (0.99). `mesh-integrity` (no Node here) and `bbox` (no `--expect`) stay `not_checked`.

Validation is #192's (`cfcal validate`): `cfcal dense` reports numbers and judges nothing. The mesh still holds the support
and the markers around the object; `cfcal mesh-clean` crops and cleans it. Judge the alignment by its **measured** residuals (`rmsMm`, the
per-image residuals, the marker check), not by the solve's σ, which is a lower bound ([above](#the-error-budget)). The σ
only keeps a camera the solve barely placed (one seen on a single tag) out of the fit; it never makes the alignment pass.

Refusals (exit 2, nothing written): no `solution.cameraPoses`; fewer than 2 posed images in the directory; a missing photo;
two photos with one name; a photo directory inside the work directory, which `--force` would clear; COLMAP reading fewer
photos than were selected (the missing ones are named); the engines not installed; SfM registering nothing, or fewer than 3 images shared with the
solution (try `--fixed-poses`); an alignment without 3 agreeing cameras; an engine failing (its log's tail is printed).

### Downscaling

Dense matching dominates the runtime. Each option trades detail for time:

| Option | Engine flag | Default |
| --- | --- | --- |
| `--max-image-size PX` | COLMAP `--FeatureExtraction.max_image_size`: features on images at most PX wide (keypoints are scaled back) | full size |
| `--dense-max-image-size PX` | COLMAP `image_undistorter --max_image_size`: the images OpenMVS reads | full size |
| `--resolution-level N` | DensifyPointCloud: halve the images N times (it never goes below 640 px) | 1 |
| `--max-resolution PX` | DensifyPointCloud: cap the longest side | 2560 |
| `--refine`, `--refine-resolution-level N` | Run RefineMesh, and its halvings ([RefineMesh](#refinemesh-opt-in)) | off; 1 |

For phone photos (4032 × 3024), start with `--max-image-size 2000 --dense-max-image-size 2000`.

### RefineMesh (opt-in)

OpenMVS's RefineMesh moves the mesh to agree photometrically across the photos. Since #209 it runs only with `--refine`
(`cfcal dense` and `cfcal run`), because on the phone-resolution rehearsal it was what made the size wrong. Measured on that
scene (the `ring` box, 4032 × 3024, f = 3030 px, `--max-image-size 2000 --dense-max-image-size 2000`), face by face in the
box's frame against 60 × 45 × 50 mm:

| Stage | Size (mm) | Spread on a face (MAD) |
| --- | --- | --- |
| DensifyPointCloud's points | 59.95 × 44.92 × 50.04 | 0.02–0.03 mm |
| ReconstructMesh's mesh (the default now) | 59.95 × 44.92 × 50.04 | 0.01–0.03 mm |
| RefineMesh, `--refine-resolution-level 1` | 60.69 × 44.66 × 51.43 | 0.25–0.51 mm |
| RefineMesh, `--refine-resolution-level 2` | 60.81 × 45.64 × 50.98 (validate's `bbox`) | 0.18–0.31 mm (plane RMS) |
| RefineMesh, level 1, again (`tests/test_run_integration.py`) | 60.70 × 46.18 × 50.53 (validate's `bbox`) | |

RefineMesh moved the surface by 0.7–1.4 mm, at either level, while the points it starts from are within 0.05 mm. Through
mesh-clean and validate, the refined mesh fails `bbox-*` (60.95 × 45.78 × 51.61 mm) and the unrefined one passes every check
(59.957 × 44.923 × 50.035 mm). At 960 × 720 the refined mesh was harmless (60.02 × 44.94 × 50.01 and 60.07 × 44.94 × 50.04, both
passing).

Why, as far as it can be seen: RefineMesh decimates the mesh before it refines it, to a face budget for the whole scene. The
phone's wider view (67° against 53°) puts far more table in the mesh, so the box keeps about 1250 faces of about 5 mm (from
33 000 in ReconstructMesh's mesh; about 2900 at 960 × 720), and refining triangles that coarse over a box's sharp edges rounds
the edges and bulges the faces. The synthetic texture may add to it: the renderer shades each face by its texture alone (no
lighting, no specular, no noise), and the object's texture is smooth at 1.8–6 mm, which gives the photometric term little to
hold on to at the working resolution. Real photos have finer texture and real shading, but the decimation does not depend on
either, so the same bias is likely on a real shoot taken as wide.

`--refine` stays available: **a refined mesh must pass `bbox-*` like any other**, and the PIXY pilot (#195) compares refined
and unrefined against calipers. The obvious remedy, a follow-up and not done here: crop the dense cloud or the mesh to the
object's region (or raise the face budget) before RefineMesh, and test again. `tests/test_run_integration.py` pins the refined
FAIL on the phone scene, so a change that fixes it is noticed.

### Measured (synthetic, #186)

`tests/test_dense_integration.py` is #190's done-when with the real engines. It is opt-in and not in CI:

```sh
CFCAL_DENSE_INTEGRATION=1 PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m pytest -m integration \
  tools/calibration/tests/test_dense_integration.py -s
```

The scene is the `ring` preset, seed 7: a textured 60 × 45 × 50 mm box among 8 tags of 40–60 mm, 24 cameras 0.3–0.5 m out at
960 × 720 (f = 960 px, with lens distortion). It is rendered, then put through `cfcal detect` (with the scene's known camera)
and `cfcal solve` (`--anchor` the truth's anchor, so the frames coincide). Then `cfcal dense` runs twice with the default
settings. The thresholds are the issue's. The proxy's box is measured in the object's frame, on the largest connected
piece of the mesh within 8 mm of the true box and 1.5 mm above the support. Its base stands on the support, so z min is not
measured.

| Measure | Threshold | Option A (SfM + Sim3) | Fallback B (fixed poses) |
| --- | --- | --- | --- |
| Registered images, sparse points | — | 24 / 24, 7057, 0.35 px | 24 / 24, 7103, 0.37 px |
| Alignment | — | 24 / 24 inliers (threshold 3.48 mm), RMS 0.118 mm | poses held (drift 0 mm) |
| Scale vs. the scale of the true camera centres | ≤ 0.5 % | −0.116 % | (identity) |
| Triangulated marker edges vs. printed size, 8 markers | ≤ 0.5 % each | median −0.051 %, max \|0.097\| % | median −0.034 %, max \|0.109\| % |
| Triangulated corners vs. the solve's | — | RMS 0.102 mm | RMS 0.024 mm |
| Proxy bbox faces (x−, x+, y−, y+, z+) | ≤ 1 mm (1 % of 45–60 mm is less) | −0.53, +0.71, −0.64, +0.81, +0.54 mm | −0.36, +0.73, −0.56, +0.70, +0.44 mm |
| Mesh | — | 93 611 triangles (2621 on the proxy) | 90 279 (2643) |
| Runtime, 2 threads | recorded | 19.8 min: DensifyPointCloud 880 s, RefineMesh 209 s, ReconstructMesh 63 s, COLMAP 31 s | 19.9 min: 896 s, 211 s, 61 s, 26 s |

These are #190's runs, when RefineMesh still ran by default (it is opt-in since #209; [RefineMesh](#refinemesh-opt-in)).
Peak memory is about 1.5 GB (DensifyPointCloud), and a work directory is about 430 MB. The whole test, including rendering,
detection and the solve, took 40.7 minutes.

What the numbers say:

- **A's scale error is the solve's.** The Sim3 is fitted to the solve's camera centres, which are 0.5–0.7 mm from the truth
  here. The −0.116 % is that error, passed on, and it is still well inside 0.5 %. With the true poses as input, the fitted
  scale equals the true one to 1e-15.
- **The raw bounding box reads 0.4–0.8 mm large.** That is the outward bias of a box taken over a noisy surface: the
  extremes of the noise, at about 1 px ≈ 0.35 mm on the object. It is within the 1 mm tolerance, but it is the margin to
  watch on real photos. #192's cleanup and robust measures belong there.
- **B matches A**, so it is a faithful fallback where the object has texture. Where it has none, the dense step still needs
  texture.

## cfcal mesh-clean

```sh
PYTHONPATH=tools/calibration .data/calibration-tools/bin/python -m cfcal mesh-clean session.json -o session.json \
  --stl object.stl --remove-support --remove-skirt --remove-markers --cap-support
```

reads the mesh recorded in `reconstruction.mesh` (or `--mesh`), in the world frame and in mm, and writes the object alone as a
binary STL (`--stl`, inside the output session's directory, since sessions hold relative paths). The operations run in this
order (the first three only when asked; the others always, with the defaults below), and each is logged into `provenance` (its `notes`) and, with its numbers,
`extensions["cfcal.mesh-clean"].operations`; the STL is recorded in `reconstruction.mesh` (sha256, triangles, bbox) and the step
in `reconstruction.pipeline`:

| Operation | Flags | What |
| --- | --- | --- |
| `crop` | `--crop xmin,ymin,zmin,xmax,ymax,zmax`, `--above-support` | Keep the faces whose centroid is inside the world-frame box, or above the support plane. |
| `remove-support` | `--remove-support` | Cut the mesh with the plane `--support-tolerance` (1 mm) above the support plane: the faces in or below it go, those crossing it are cut, and each cut outline is carried straight down to the support plane as vertical walls, so the footprint is a flat loop on the plane even on an uneven support with the object sunk into it (#218). On a soft one (a carpet) the pile above the cut stays joined to the object, and the footprint does not close: manual cleanup, a crop box or a hand-edited `--mesh` (docs/calibration-workflow.md, "A soft support: manual cleanup"; the second real-photo trial: 11 686 open edges by default, 928 with a crop). A chamfer or draft in that lowest millimetre becomes a vertical wall. Logged: the cut height, the faces removed and cut, the outlines walled. |
| `remove-markers` | `--remove-markers` | Drop the faces on each marker's card: its black square plus `--marker-margin` (0.25 of its edge, the 2-cell quiet zone) on each side, within `--marker-thickness` (1.5 mm) of its plane, from the solution's poses. |
| `keep` | `--keep largest\|all` | The largest component by area (default), or all of them (after a crop). |
| `remove-skirt` | `--remove-skirt` (with `--remove-support`), `--skirt-max-mm` (10) | Cut off the skirt where the dense surface blends into the table (#209). The horizontal cross-section's convex hull is followed up from the support band's top every 0.25 mm; the skirt ends at the lowest height where its outline moves in by less than 0.1 mm over the next 1 mm of height (a wall within about 6° of vertical). The mesh is cut there and each cut outline is carried straight down to the support plane as vertical walls, which `--cap-support` closes. Logged: the cut height, the skirt's width, the area before and after, the shrink profile. When the section never stops shrinking up to `--skirt-max-mm` (a taper, a cone), nothing is cut, and the log says so. |
| `fill-holes` | `--max-hole-mm` (20), `--cap-support` | Close boundary loops up to that perimeter with a fan; with `--cap-support`, also the footprint loops on the support plane, as flat polygons by ear clipping (any simple outline, convex or not; a loop inside another is a hole of it). Larger holes stay open and are listed; a footprint loop that is not a simple outline in the plane is fanned and counted (`cappedFan`). The ear clipping is about O(n²) in a loop's points (`footprintPoints`, also in the summary): a dense real footprint of 10 000+ points may take seconds to tens of seconds. |
| `degenerate` | | Drop zero-area and duplicated triangles (the mesh gate refuses them). |
| `winding` | | Make the winding consistent across every shared edge and turn each closed component outwards. |

### The support plane (#226)

The markers stand round the object at mixed heights and angles, so none can be assumed to lie on the support, and the world
frame (the anchor's) may be tilted or lifted off it. So, whenever a step needs the support plane, mesh-clean first finds it
(the `support-plane` operation, logged first), by default **from the mesh itself** (`cfcal/support.py`):

1. Every camera of the component stands at least 20 mm above the plane, and the point the cameras look at (their optical
   axes' least-squares meeting point) is above it. This rules out a propped card (cameras on both sides of it).
2. RANSAC over 60 000 points spread over the surface by area (a fixed seed): the plane with the most surface within 3 mm of
   it and facing up out of it, within `--support-radius` (300 mm) of the look-at point, and less surface below it than above (not a block's or the
   object's top).
3. A trimmed least-squares refit on those points whose faces are within 60° of its normal (the object's walls are left out),
   iterated on the points within 2.5 robust σ: a carpet's pile and waviness average out.
4. Reported: the RMS of the points about the plane, the share of the surface near the object on it, its tilt from world z,
   its spread (the plane refitted on each quarter round the object: the largest change in height under it and in tilt), and
   each marker's height above it and tilt from it (`onPlane` for cards lying on it: evidence, never a requirement). A support
   that is not planar within 0.5 mm RMS (over every support point within 3 mm, the pile included) is flagged `support-not-planar` (a carpet: its mean surface is the plane, and where the
   object meets it is uncertain by about the RMS); one that is under 35 % of the surface near the object, `support-small`.
   Under 20 %, or no plane with the cameras above it (a mesh of the object alone), mesh-clean refuses.

With a fitted plane every step works in the **support frame** (z along the plane's normal, z = 0 on it, the origin under the
look-at point, x the world x turned into the plane), and the cleaned STL is put back into the world frame. The plane is
recorded in `solution.gauge`: `ground: "fitted-support-plane"` and `support` (the pose `worldFromSupport`, RMS, share, tilt,
spread, `planar`, and `solveGround`, what the solve had declared), and its warnings in `solution.issues`. `cfcal validate`
reads it from there.

The explicit overrides: `--support-z Z` (the plane z = Z of the world frame), and the anchor declared flat on the support
(`cfcal solve --ground-anchor`: z = 0), which is used unless `--fit-support` asks for the fit anyway. An explicit plane on a
session fitted earlier puts the gauge back to what the solve declared.

`--remove-skirt` assumes the object's walls continue straight down
over the last few mm to the table: a chamfer or a draft at the very base, below the cut, is rebuilt as a vertical wall (the
cut height in the log says how much). `--crop` takes `--crop=-50,-50,-1,50,50,80` or `--crop -50,-50,-1,50,50,80` (every
`cfcal` command joins a box starting with a minus to its flag before parsing). The fan closes small holes; the footprint cap
closes any simple outline (an L, a U, a ring); anything else is left for the gate to judge. `mesh-clean` itself judges nothing: run `cfcal validate`.

trimesh reads and writes the meshes. Its own winding repair needs networkx, which is not an approved dependency, so the winding
walk and the hole filling are in `cfcal/meshes.py`.

## cfcal validate

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal validate session.json -o session.json \
  [--model DIR] [--expect x=34±0.3 …] [--bbox-frame world|support|upright] [--holdout 5] [--crop …] [--tolerance ID=VALUE …]
```

With `-o`, `cfcal validate` validates the reconstruction metrically (without it, it only checks the schema, as before). It
writes `validation.checks[]`, each `pass`, `fail` or `not_checked` with its value, tolerance and unit and a message saying what
was checked against what; the details (per-marker edges, held-out markers, tolerances) in `extensions["cfcal.validate"]`; and a
short Markdown report beside the JSON, `<name>.validation.md` (`--report` to choose; `.json`, `.calibration` and `.session` are
taken off the name). Exit codes: 0 pass, 1 fail (or an invalid session), 2 bad arguments, 3 incomplete. The agents' guide is the
skill `.claude/skills/reconstruction-validation/SKILL.md`.

**Evidence, not σ.** Pass and fail rest on measurements that are independent of the solver's own error model: #189's pose σ
is optimistic on detected corners (the real errors sit 7–10 σ out), so it is a lower bound. It is quoted only beside the
held-out errors, labelled so, and decides nothing.

### The mesh's frame

The checks that measure in the mesh's frame need its cameras:

- **No alignment** recorded: the mesh was made in the solve's world frame, and the solution's camera poses are its cameras.
- **An alignment** (`reconstruction.alignment`, from `cfcal dense`, #190): the mesh is the dense model put into the world by
  `worldFromModel`. `--model DIR` gives the model's cameras (a COLMAP text model: `cameras.txt`, `images.txt`; images are matched
  to the session's by file name or id), mapped through that Sim3. Without it, `marker-edge-length`, `marker-edge-length-max` and
  `completeness` are `not_checked` (the solve-frame numbers are given for information): the solution's cameras would measure the
  solve, not the mesh. This is how a mis-scaled alignment is caught: the marker edges are triangulated with the cameras the
  mesh was built with.

### The checks

| Check | Required | What | Default tolerance |
| --- | --- | --- | --- |
| `marker-edge-length` | yes | Every marker seen in ≥ 2 views (rays ≥ 2° apart): its four corners triangulated with the frame's cameras held fixed (least-squares ray intersection, then the pixel residual); the mean relative error of all edges against the known sizes (`measuredSizeMm`, else `sizeMm`): the scale error. | ±0.5 % |
| `marker-edge-length-max` | yes | The single edge worst against its own tolerance. | the length rule |
| `holdout-marker-distance` | yes | The `--holdout` (5) non-anchor markers seen most, each in turn: its observations dropped, `cfcal solve` re-run with the original solve's options (the same anchor and ground, and `--refine-intrinsics` if the last `cfcal solve` in the provenance asked for it or `solution.solver.refinedIntrinsics` says it was kept; the loss is always Huber; recorded in `extensions["cfcal.validate"].holdout.solveOptions`), its pose fitted to its corners with the re-solved cameras fixed (a square of the known edge, its twist free under the solve's prior unless the solve held the cards flat, #227), and its corners compared with the solution's. | the length rule on its distance from the anchor |
| `reprojection` | yes | The solution's corner reprojection, recomputed from its poses, cameras and each card's fitted twist (`extensions["cfcal.solve"].cards`) over the used observations: RMS (p95 and max in the message). | 1 px |
| `reprojection-dense` | no | The dense model's own fit: the mean reprojection error of its feature tracks, as `cfcal dense` recorded it (`extensions["cfcal.dense"].sparse.meanReprojectionErrorPx`, COLMAP's figure, not recomputed). `not_checked` without a dense step (or with no triangulated point). Optional, but like every check that runs, a fail fails the verdict: a dense model that does not fit its own photos to 1 px is the frame `marker-edge-length` and `alignment` are measured in, so their passes would not mean much. | 1 px |
| `alignment` | yes (A) | The Sim3's RMS against #189's camera centres: recomputed from `--model`, else as recorded; at least 3 points. The cameras whose solve pose is weak (σ\|t\| above the tolerance, or above 3 × the median when the median is; no σ when others have one) are left out of the RMS and named, with their error, in the message and `details.alignment.poseSigma`; the all-camera RMS is in `allCamerasRmsMm` (#213). A median camera σ\|t\| above the tolerance **fails** the check, saying so (SOLVE POSE UNCERTAINTY EXCEEDS THE ALIGNMENT TOLERANCE: improve the poses with calibrated intrinsics, bigger or closer markers, more markers per photo, a higher resolution): the solve cannot place the mesh to within it. `not_checked` without an alignment, and under fallback B (`fixed-marker-triangulation`: the model's cameras are the solve's, so it would compare them with themselves); `reprojection-dense` is then required in its place. | 0.5 % of the cameras' spread (RMS distance from their centroid) |
| `mesh-integrity` | yes | CanFactory's mesh gate (below). | must pass |
| `bbox` and `bbox-x`, `-y`, `-z` | no | The mesh's size, along the world axes (`--bbox-frame world`), the support frame's (`support`: z the fitted support plane's normal, the default when mesh-clean fitted it, #226) or the smallest box upright on the support (`upright`: turned about the plane's normal, or world z without a fitted plane; x the longer horizontal side), against `--expect AXIS=MM[±MM]`, measured robustly ([below](#the-size-measured-from-the-faces)); the raw extremes of the vertices are in the message and the details. `not_checked` without reference dimensions. | as given, else the length rule |
| `completeness` | yes | The share of the surface inside `--crop` (default: all), less the faces lying on the support plane (`--support-z`, the anchor declared on it, or the plane mesh-clean fitted), seen from two or more cameras (in front, inside the image, within 80° of facing, not hidden: a face buffer at 800 px and the exact depth of the face in front along the ray; 4000 seeded samples). The open boundary loops are reported in its message. | ≥ 0.9 |

**Scale is not size.** The required checks show the frame is metric and the mesh closed and covered; only `bbox-*` against an
independent reference (`--expect`) checks the mesh's size. `extensions["cfcal.validate"].dimensions` records which axes passed
one (`verified`, `axes`, `unverifiedAxes`, `message`), and the report and the CLI print its message under the verdict: without
`--expect`, a PASS says **DIMENSIONS UNVERIFIED**. A measured dimension must cite a passed `bbox-*` (`measured.ts`). #194's
dense end-to-end run is why: every scale check passed with the cleaned mesh 4–5 mm oversize ([cfcal run](#cfcal-run)).

### The size, measured from the faces

A dense mesh's raw bounding box is set by its few most outlying vertices, about 1 px of surface noise on each side (#209).
So `bbox-*` measures each side of each axis from the surface (`cfcal/validation/sizes.py`):

1. **A fitted face.** The faces whose normals are within 25° of the outward axis are the candidates; the outermost cluster of
   them with at least max(4 mm², 0.05 % of the mesh's area) of surface within a 1 mm band is the side's face. A plane is
   fitted to it by area-weighted least squares, then refitted on every agreeing face within 2.5 robust σ until the set settles
   (a deterministic, RANSAC-like consensus). Nothing assumes a box: each side finds its own outermost face (a box's side, an
   L-bracket's end, the rim round a recess, a stud's top). A face whose quadratic fit rises 0.05 mm or more above its plane is
   **curved** (a hinge's barrel, a rounded edge), and its extreme is the quadratic's peak.
2. **A trimmed percentile** where a side has no such face (a sphere, a ridge of steep faces), or where the 99.5 % percentile of
   the surface lies beyond the fitted face by more than its noise and 1 mm (more than 0.5 % of the surface stands out beyond
   it): the 0.5–99.5 % range of 200 000 points spread over the surface by area, from a fixed seed. A feature with less surface
   than that and no outward face is below what this measures.

An axis's size is the difference of its two sides' positions along it. `extensions["cfcal.validate"].bbox` keeps `sizeMm`
(the checked size), `rawSizeMm` (the extremes of the vertices) and, per axis and side, the method, the plane's position, RMS,
area, tilt and bulge, and the percentile; each `expect` entry has `rawMm` and `rawErrorMm` beside the checked error.

The **length rule** is the owner's accuracy target (#181, question 9): 0.3 mm for a length under 50 mm, else 0.5 % of it, read
literally (0.25 mm at 50 mm). The **verdict**, in the report and `extensions["cfcal.validate"].verdict`: `fail` if any check
fails; `pass` only if every required check passed; else `incomplete`, which is not validated either.

**Tolerances are never loosened silently.** `--tolerance ID=VALUE` (for `marker-edge-length` %, `marker-edge-length-max` mm,
`holdout-marker-distance` mm, `reprojection` and `reprojection-dense` px, `alignment` mm, `completeness` ratio, `bbox` mm) and a tolerance given in
`--expect` are recorded in `extensions["cfcal.validate"].tolerances`, flagged `LOOSER THAN THE DEFAULT` in the check's message
when they are, and listed at the top of the report. "Looser" is always judged against the default (the length rule or the
fixed value), never against another override. For `bbox`, a tolerance in `--expect` wins over `--tolerance bbox`, and each
`bbox-*` records its `defaultToleranceMm`.

The directories of `-o` and `--report` are created before anything is written; if one cannot be, `validate` exits 2 and writes
neither.

The mesh validated must be the one the session records: when `reconstruction.mesh.sha256` is set and `--mesh` gives another
file, `validate` refuses (exit 2).

### The mesh gate

`mesh-integrity` is CanFactory's own gate, not a copy of it, so that the verdict is the worker's:

```
cfcal validate (cfcal/validation/gate.py)
  → npm run --silent stl-scad -- inspect <stl>          (package.json: tsx tools/stl-to-scad/cli.ts)
  → tools/stl-to-scad/cli.ts inspect, its "gate" field
  → tools/stl-to-scad/gate.ts meshGate
  → packages/server/src/mesh.ts repairFloat32Slivers + inspectStl   (as the worker's finishStl, packages/server/src/render.ts)
```

`inspectStl` accepts one closed, consistently wound, connected binary STL with positive volume and no zero-area triangle, up to
1 000 000 triangles. When npm or the repository's `node_modules` are missing (`npm ci`), the check is `not_checked`.
`CFCAL_NPM` names another npm. The call takes about a second.

### Tests

`tests/test_validate.py` runs #192's done-when cases on #186's committed fixtures. `tests/dense_helpers.py` stands in for #190:
the ground truth's cameras as a COLMAP text model in a model frame an arbitrary similarity away, the recorded `worldFromModel`
(optionally with a scale error) and the proxy taken through it, which is how an alignment's scale error reaches a real mesh.

- the exact mesh (with its alignment and model, and the box's 60 × 45 × 50 mm as `--expect`) passes every check, verdict pass;
- scaled by 1 % (the alignment's scale 1 % off) it fails `marker-edge-length` (+1.000 %), `bbox` (+0.6 mm on 60 mm) and
  `alignment`, while `holdout-marker-distance` and `mesh-integrity` still pass;
- with three triangles removed it fails `mesh-integrity` through the gate, and the holes are reported;
- without reference dimensions `bbox` is `not_checked`; without a dense step `alignment` is too, and the verdict is
  `incomplete` (exit 3), never pass;
- the output validates against the schema, with `cfcal.session.validate` and with the browser's `validateCalibrationSession`.

Also: the gate's verdicts as `inspect` reports them; `not_checked` without npm; the checks in the mesh's frame `not_checked`
for an alignment without `--model`; a looser tolerance flagged; a 3 mm error in a marker's pose found by the holdout; the
length rule; occlusion in `completeness`. `tests/test_mesh_clean.py` cleans a dense-looking mesh (the proxy, subdivided, fused
with a table, a marker card on a stand, a floating speck, two holes and a face wound backwards) back to the proxy's exact volume,
and checks what each operation logged. On ring-seed-1, `cfcal validate` takes about 6 s, mostly the five re-solves; on a
60-image scene each re-solve takes about 12 s.

## cfcal bundle

```sh
PYTHONPATH=tools/calibration .data/calibration-tools/bin/python -m cfcal bundle session.json --name <part-id> \
  --out parts/everyday-objects/references
```

writes the **reconstruction bundle** an agent commits for a validated reconstruction. Three files with one base name, side by
side:

| File | What |
| --- | --- |
| `<name>.stl` | The mesh of `reconstruction.mesh`, byte for byte. Its sha256 must match the recorded one, or `bundle` refuses (exit 2). |
| `<name>.calibration.json` | The session, reduced: `schemaVersion`, `kind`, `conventions`, `units`, `session`, `markers`, `cameras`, `images` (metadata only: no photo is copied), `solution`, `reconstruction` (the mesh renamed to `<name>.stl`), `validation` and `provenance`, plus a `bundle` step. Of the extensions only `cfcal.validate` is kept. The per-image `observations` and every other extension (`cfcal.synth`, `cfcal.mesh-clean`…) are dropped, and the provenance note counts them. It is validated before it is written. |
| `<name>.validation.md` | `cfcal validate`'s report, written again from the stored checks and details so that it names `<name>.stl`. |

**Only a PASS is bundled.** The verdict is recomputed from `validation.checks` (no fail, every required check pass), and
`extensions["cfcal.validate"].verdict` must say pass too. Otherwise `bundle` names the checks that did not pass and exits 1.
An existing bundle of that name is replaced only with `--force`. The bundle's `extensions["cfcal.validate"].dimensions` is
recomputed from the checks, and when an axis has no passed `bbox-*` check `bundle` says DIMENSIONS UNVERIFIED for it: a part
citing the bundle may mark measured only the verified axes, and `measured.ts` refuses the rest. The parts library's side of the contract is
`packages/contracts/src/parts/measured.ts`, and docs/adding-parts.md ("Measured dimensions") covers the full handoff.
`tests/test_bundle.py` bundles ring-seed-1 after the validation of `tests/test_validate.py` and refuses an incomplete one.

## cfcal run

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal run shoot/photos --inventory shoot/inventory.json \
  -o shoot/work [--camera auto | --camera FILE | --profile NAME | --exif-estimate] [--board-photos DIR --board-layout FILE] \
  [--ground-anchor] [--expect x=34±0.3 …] [--name PART --bundle-out DIR] [--from STEP] [--until STEP]
```

The whole chain in one command: (`harmonise`) → (`intrinsics board`) → `detect` → `intrinsics apply` (with a profile) →
`solve` → `dense` → `mesh-clean` → `validate` → `bundle`, then `markers` (the per-tag summary, #235), `preview` and `report`,
which are written after a stop too.
**The camera is `--camera auto` by default** (#230): a saved profile that holds for every photo (local store, then shared;
two that hold stop the run), else `intrinsics board` on `--board-photos` with `--board-layout`, else the EXIF estimate with
`--refine-intrinsics`. The choice and its reason are printed, logged in `run.json` (`camera`) and written into detect.json's
`extensions["cfcal.run"]`, which every later session carries. An explicit `--camera FILE`, `--profile` or `--exif-estimate`
wins. **Mixed sizes** that are one frame scaled are harmonised by `cfcal harmonise` into `WORK/harmonised/` (the record in
`WORK/harmonise.json`, `run.json` `harmonised` and `extensions["cfcal.run"].harmonised`), and detect and dense read that set;
others stop the run before detect (exit 4); `--no-harmonise` keeps the sizes. `run.json` records each step's `startedAt`,
`endedAt` (UTC) and `seconds`, and the invocation's. **It is not a second implementation.** Each step is the subcommand itself (`cfcal.cli.main` with its own
arguments), printed before it runs and logged in `WORK/run.json` with its exit code (the last invocation's steps), so any step can be re-run by hand. It
stops at the **first failed gate** with what failed and what to do next, and every judgement is the subcommand's: its exit
code, the solve's `issues`, the validation's verdict. `run` adds only the decisions the workflow asks the agent to make
explicitly. The procedure around it, with the decision points, is [docs/calibration-workflow.md](../../docs/calibration-workflow.md);
the skill is `.claude/skills/photo-reconstruction/SKILL.md`. The code is `cfcal/commands/run.py`.

| Gate | After | Exit |
| --- | --- | --- |
| More than one explicit camera choice (`--camera FILE`, `--profile`, `--exif-estimate`), or `--board-photos` without `--board-layout` or with an explicit choice | (before anything) | 2 |
| Mixed sizes that are not one frame scaled (unless `--no-harmonise`); `cfcal harmonise` refuses | before detect | 4; its own |
| `--camera auto`: two saved profiles hold for the photos | before detect | 4 |
| The board calibration fails | before detect | its own |
| The subcommand fails | any step | its own |
| No used observation in any photo | detect | 4 |
| The cameras are all `exif-estimate` but another camera was asked for (`--camera FILE`, or auto's board, at `--from intrinsics`) | intrinsics | 4 |
| An `error` issue (`duplicate-marker-id`) | solve | 4 |
| `disconnected-components`, unless `--allow-disconnected` | solve | 4 |
| Verdict FAIL (the failed checks are named) or INCOMPLETE (the required `not_checked` are named) | validate | 1, 3 |
| `cfcal bundle` refuses | bundle | its own |

The work directory, and what each step is given:

| Step | Command run | Writes |
| --- | --- | --- |
| | (a link `WORK/photos` → the photo folder, unless it is inside `WORK`) | |
| detect | `harmonise WORK/photos/* -o WORK/harmonised --record WORK/harmonise.json` (mixed sizes only) | `WORK/harmonised/`, `WORK/harmonise.json` |
| detect | `intrinsics board WORK/board/photos/* --layout FILE -o WORK/board/board.json` (auto's board branch only) | `WORK/board/board.json` |
| detect | `detect WORK/(photos\|harmonised)/*.{jpg,jpeg,png} --inventory INV -o WORK/detect.json [--camera FILE]` | `WORK/detect.json` |
| intrinsics | `intrinsics apply NAME WORK/detect.json -o WORK/intrinsics.json` (only with a profile) | `WORK/intrinsics.json` |
| solve | `solve WORK/(intrinsics\|detect).json -o WORK/solve.json [--anchor] [--ground-anchor] [--refine-intrinsics]` | `WORK/solve.json` |
| dense | `dense WORK/solve.json --images WORK/photos -o WORK/dense [the dense flags]` | `WORK/dense/` |
| mesh-clean | `mesh-clean WORK/dense/session.json -o WORK/dense/cleaned.json --stl WORK/dense/object.stl --remove-markers --remove-support --remove-skirt --cap-support`, plus `--support-z` and `--crop=…` when given (the support plane is fitted to the mesh unless the solve declared the anchor on it or `--support-z` gives it, #226) | `WORK/dense/cleaned.json`, `object.stl` |
| validate | `validate WORK/dense/cleaned.json -o WORK/dense/validated.json --model WORK/dense/<validateModel> [--expect …]` | `validated.json`, `validated.validation.md` |
| bundle | `bundle WORK/dense/validated.json --name NAME --out DIR` (only with `--name`) | the bundle |
| markers | `markers WORK/solve.json` (else `WORK/detect.json`: this invocation's freshest session) | `extensions["cfcal.markers"]` in it; `run.json` `markers` |
| preview | `preview WORK -o WORK/preview` (unless `--no-preview`) | `WORK/preview/` |
| report | `report WORK -o WORK/report.md [--compare OTHER]` | `WORK/report.md` |

`--mesh STL` skips the dense step: the mesh, already in the solve's world frame, is cleaned and validated in `WORK` itself
(`--component` the largest component, unless given). It has no alignment, so the verdict is at best INCOMPLETE and nothing
is bundled. `--from STEP` starts on the outputs already in `WORK`; `--until STEP` stops after one; `--force` replaces
earlier outputs (detect, dense and bundle refuse without it). The support plane is always removed: mesh-clean fits it to the
mesh ([The support plane](#the-support-plane-226)) unless the solved session's `solution.gauge.ground` is `anchor-on-support`
(so a run resumed with `--from mesh-clean` uses the anchor without `--ground-anchor` repeated) or `--support-z` gives it. When
no plane is found in the mesh (the object alone, no support round it), the run stops at mesh-clean and says to give
`--support-z` or `--ground-anchor`. `--ground-anchor` on a session solved without it stops the run (exit 4): re-solve with it
(`--from solve --force`), give `--support-z`, or leave it out to fit the plane. `--expect`,
`--tolerance` and `--crop` are checked by validate's and mesh-clean's own parsers when `run` starts, and a step that rejects
its arguments stops the run like any other failure, logged in `run.json`.

### Tests

`tests/test_run.py` is #194's end-to-end regression, in CI. Four scenes are rendered by `cfcal synth --handover` at 480 × 360,
one per case of #194, and handed over as a user would (photos and inventory). Since #230 `cfcal run` gets **no camera and no
size flag**: `--camera auto` finds no profile (the store is an empty directory in the tests) and no board photos, takes the
EXIF estimate and self-calibrates it in the solve (fx 420 ± 2 px recovered from the 26 mm default's 347 px), and in the
mixed-sizes case two of the photos are handed over at twice the size and harmonised:

| Case | Scene |
| --- | --- |
| mixed marker sizes | `mixed`, seed 3, 8 images: plane, box and scattered markers of 30–70 mm round a cylinder |
| varied viewpoints | `ring`, seed 5, 10 cameras 220–480 mm out, 60–420 mm up, rolled up to 25° |
| noisy and partially occluded | `ring`, seed 11, 10 images, noise σ 6, 30 % of tags partly covered, 3 px motion blur |
| one disconnected group | `ring`, seed 13, 8 images plus a group of 2 images and 3 markers 6 m away |

Each goes through `cfcal run --until solve`: every marker and image of the object's component posed, within 1 mm and 3 mm of
the truth (5 mm for a marker the solve reports as `marker-single-view`); covered tags set aside; the disconnected group
reported (and the run stopped without `--allow-disconnected`). The dense step is then a **stand-in**
(`tests/dense_helpers.fake_dense`: the true proxy put through an arbitrary Sim3, the solve's cameras as the model), and
`cfcal run --from mesh-clean` cleans, validates against the true size and bundles: every required check and `bbox-*` pass,
`marker-edge-length` within 0.1 % and `bbox` within 0.01 mm of the truth, `reprojection-dense` `not_checked` (the stand-in
has no feature tracks); then `preview` and `report` (a PASS report). The gates are tested too: a 1 % scale error stops at
validate (FAIL, no bundle), `--mesh` stops INCOMPLETE, at most one explicit camera choice, outputs are not overwritten
without `--force`, and `run` calls only the subcommands. About nine minutes on the NUC's two threads (most of it validate's
mesh gate through Node); `tests/test_run_auto.py`, #230's cases, about three more.

`tests/test_run_integration.py` is the same chain with the real engines, opt-in: #190's integration scene (`ring`, seed 7,
24 cameras), from the handover to the bundle in one `cfcal run`, with the object's true 60 × 45 × 50 mm as `--expect`:

```sh
CFCAL_DENSE_INTEGRATION=1 PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m pytest -m integration \
  tools/calibration/tests/test_run_integration.py -s [-k phone | -k stepped | -k rehearsal]
```

It pins #209's result, measured on the NUC's two threads (about 2 hours for the four, so run them in two halves under the
2-hour limit of a background job). Every scale and integrity check passes in each; the size is validate's `bbox`, measured
from planes fitted to the faces:

| Test | Scene | bbox (mm) against 60 × 45 × 50 | Verdict | Time |
| --- | --- | --- | --- | --- |
| `test_phone_resolution_unrefined_measures_the_box` | box, 4032 × 3024, f = 3030 px, `--max-image-size 2000 --dense-max-image-size 2000` | 59.948 × 44.929 × 50.042 | PASS, bundled | 21.2 min + 9 min render |
| `test_phone_resolution_refined_mesh_is_biased` | the same, `--refine --from dense` | 60.703 × 46.182 × 50.533 | FAIL on bbox (pinned) | 24.4 min |
| `test_phone_resolution_stepped` | `stepped` block, as the first | 59.921 × 44.940 × 50.073 | PASS, bundled | about 30 min |
| `test_rehearsal_at_960x720` | box, 960 × 720, f = 960 px (the workflow doc's rehearsal) | 59.928 × 44.928 × 49.990 | PASS, bundled | 17.8 min + 40 s render |

The tolerances are the owner's (0.3, 0.3 and 0.25 mm), never loosened. Before #209 the rehearsal stopped at validate with
the cleaned mesh 63.5–64.0 × 48.4–50.1 × 50.6 mm: a 3–5 mm skirt where the dense surface meets the table, left by the ±1 mm
support band, and the raw bounding box reading 0.5–1.4 mm of surface noise. `--remove-skirt` (mesh-clean) and the fitted
faces (validate) fixed those; RefineMesh, opt-in since, was the error left at phone resolution ([RefineMesh](#refinemesh-opt-in)).
The raw extremes of the vertices still read 0.3–1.0 mm large and stay in the details. A change that moves a result updates the
test and docs/calibration-workflow.md's "Expected" together.

## cfcal harmonise, preview, report, doctor

The pieces of #230's one-command path. `cfcal run` calls the first three as steps; each also runs on its own.

**`cfcal harmonise IMAGE… -o DIR --record FILE`** (`cfcal/harmonise.py`). When a folder holds one frame at several scales (the
same upright aspect ratio exactly, so one factor on both axes, and no EXIF lens field differing: make, model, focal length,
35 mm equivalent, digital zoom), the larger photos are downscaled to the smallest size by the exact factor with
`cv2.INTER_AREA` and written to `DIR` as lossless PNG, each keeping its stored orientation and its EXIF block (copied into
the PNG's `eXIf` chunk, so it gets the same camera as the photos that were that size); the others are linked. The originals
are never touched. `FILE` records the sizes, each re-saved photo (`file`, `fromSize`, `toSize`, `factor`, `as`, `sha256`) and
the interpolation. Sizes that are not one frame scaled are refused (exit 2) with docs/calibration-workflow.md's advice.

**`cfcal preview WORK -o DIR`** (`cfcal/preview.py`). PNGs: `mesh-raw.png` (the dense step's `mesh.stl`),
`mesh-raw-near-object.png` (its faces within the cleaned object's box grown by half) and `mesh-cleaned.png` (`object.stl`),
each from four sides 90° apart, 20° above the horizon, up along the fitted support plane's normal when there is one, by a
small numpy z-buffer (no GPU or display; back faces tinted red, so holes show); and `detections.png`, up to 24 tight crops of
marker detections from solve.json (else detect.json), round-robin over marker sizes and statuses, with the corners c0..c3
(c0 ringed) and the status colour (green used, orange χ² outlier, red set aside in detect). **Crops only, never a full
frame**: a crop is the marker's quad grown by 0.35 of its edge, and one that would exceed half the photo's width or height is
left out and counted. `preview.json` lists each crop's box in its photo. After a stop, a mesh or session the stopped
invocation did not write again (the stop step's or a later one's, older than the invocation) is not previewed, and is listed
in `skippedStale`.

**`cfcal report WORK [-o FILE] [--compare OTHER] [--title T]`** (`cfcal/commands/report.py`). `report.md` from what the run
left: the verdict (PASS, FAIL, INCOMPLETE, or where the run stopped; after a stop, an output of the stop step or a later one
that is older than the invocation is not read, and is named), the checks table (check, status, value, tolerance, unit; with `--compare` the other run's status and value and the
change), the camera and how it was chosen, the re-saved photos, a summary of headline numbers (compared too), the detect,
solve, dense and mesh-clean summaries, the warnings, the size (UNVERIFIED unless `bbox` passed), the previews linked
relatively, and each step's seconds. When mesh-clean kept part of the support or left the footprint open (its support
warnings, holes left open, no base edge, or a failed `mesh-integrity`), a "Mesh cleanup" section gives the manual path, a crop
box or a hand-edited mesh, validated as before. It restates the subcommands' judgements and publishes nothing. The report is
an ordered list of sections (`SECTIONS` in `cfcal/commands/report.py`); `add_section(name, function, after)` puts a new one
in place: #235's "Markers to reprint" ([cfcal markers](#cfcal-markers)) is added after the warnings that way.

**`cfcal doctor [--no-engines]`**: see [Setup](#setup).

## cfcal markers

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal markers shoot/work/solve.json [-o FILE] [--json FILE] [--no-write]
```

Which printed markers to reprint, replace or watch (#235; `cfcal/markerhealth.py`, `cfcal/commands/markers.py`). It reads a
session (solve.json; detect.json before a solve; or a later one that carries them) or a `cfcal run` work directory (its
solve.json, else detect.json), prints a per-tag summary and writes it into the session as `extensions["cfcal.markers"]` (in
place, or to `-o`; `--no-write` prints only, `--json` also writes the summary alone). `cfcal run` calls it after the chain,
also after a stop, and the report shows it as "Markers to reprint". It reads only what detect and the solve recorded, with
their own thresholds (`extensions["cfcal.detect"].thresholds`, `extensions["cfcal.solve"].settings`):

- per marker (`markers[]`): `family`, `markerId`, `sizeMm`, `card`; `detected`, `usedByDetect`, `setAside` with
  `setAsideReasons` (`occluded`, `hamming`, `duplicate-in-image`, `image-not-used`, `other`); after a solve `usedBySolve`,
  `rejected` with `rejectedReasons` (`chi2`, `duplicate-id`) and `posed`; `flags` (every detect flag over its detections);
  `edgePx` (median, min, max); `scaleFactor` and `scaleSigma`; `twistMm` and `twistSigmaMm`; `verdict` and `reasons[]`
  (`verdict`, `code`, `message`, `action`, and `printSizeMm` for a reprint);
- `reprint[]`: the markers to reprint per size, as the Calibration page prints them (`ids`, `idsText` in its "Tag IDs" form,
  `sizeMm`) with a `link` that fills in its generator (`#/calibration?section=print-markers&ids=…&size=…`);
- `counts`, `bySize` (each size's px range), `notSeen` (inventory markers in no photo: no verdict) and `rules`.

| Verdict | Rule |
| --- | --- |
| reprint / replace | `marker-scale` (the solve: over `scaleTolerance` 0.5 % and 3σ; measure with calipers or reprint), `card-not-flat` (over `cardWarnRel` 1 % of the edge and 3σ; glue it to stiff board or reprint on stiff card), `duplicate-marker-id` (replace one by an unused id), detect's "none used" (every detection set aside as `occluded` or `hamming`); or more than `REPRINT_SHARE` (half) of its detections, at least `MIN_COUNT` (3), set aside as `occluded`/`hamming`, flagged `small`, or rejected by the χ² test when `outliers-correlated` is not raised |
| watch | **The summary's own thresholds, advisory only** (no check, gate or tolerance uses them): `WATCH_FRACTION` (0.8) of the scale or twist limit, beyond the same σ; `WATCH_SET_ASIDE_SHARE` (a quarter) set aside; a χ² rejection rate `CORRELATION_RATIO` (2) × the other tags' and `CORRELATION_EXCESS` (10 points) more, or most views rejected when `outliers-correlated` says the intrinsics are the cause; a median edge under `SMALL_WATCH_FACTOR` (2) × `smallEdgePx` (40 px); `marker-single-view` |
| ok | none of these |

The stored copy is only a copy: `cfcal report` always works the summary out from the session itself, and `cfcal solve` drops
a `cfcal.markers` it finds in its input (a detect-only summary no longer describes the solved session).

A small tag's action suggests one larger size per size (the smallest inventory size, else the next 10 mm, at which its weak
tags would reach 40 px) or closer photos. No action says to lay a marker flat: markers go at any height and angle, rigid and
stationary. The tests are `tests/test_markers.py` (in CI): a synthetic session per verdict (an occluded-prone tag, an
outlier-heavy tag with and without `outliers-correlated`, a scale-off tag over and near the limit, small-in-frame tags, a
twisted card, a healthy tag), and the real path, a fixture detected with one inventory size 3 % off, solved, then
`cfcal markers`; `tests/test_run.py` checks the summary in the session, `run.json` and the report.

## Notes

- **OpenCV 4.x, not 5.** The pinned 4.14 is the line the wider ecosystem tests against. OpenCV 5.1 drops
  `undistortPointsIter` (its `undistortPoints` takes the criteria instead), which `tests/test_camera.py` uses.
- `tests/apriltag_probe.py`, which #186's tests use for the raw corner order and the codebook, runs the same `SafeDetector`
  with pupil-apriltags' effective defaults (`quad_decimate` 2, no sharpening), so those tests see the library as it comes.
