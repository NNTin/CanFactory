# tools/calibration: `cfcal`

The calibration tools of #181: small Python CLI commands that agents run locally on a user's photos. They read and write the
**calibration session** document of [docs/calibration.md](../../docs/calibration.md), and CanFactory itself never sees the
photos. This directory is the scaffold (#186): the CLI, the shared library of conventions, the session validator and
`cfcal synth`, a generator of synthetic scenes with known ground truth that every later tool (#187 detect, #188 intrinsics,
#189 solve, …) is tested against.

Like `tools/step-to-scad`, it is Python in a local `uv` venv under `.data/`, outside the web, api and worker dependencies.

- [Setup](#setup)
- [Commands](#commands)
- [The session contract](#the-session-contract)
- [The library](#the-library)
- [cfcal synth](#cfcal-synth)
- [Fixtures](#fixtures)
- [Tests and CI](#tests-and-ci)
- [Notes for the detect tool (#187)](#notes-for-the-detect-tool-187)

## Setup

From the repository root:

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
versions. OpenCV is the 4.x line (see [Notes](#notes-for-the-detect-tool-187)).

**Two threads at most.** Importing `cfcal` caps OpenMP, OpenBLAS, MKL and OpenCV at two threads, the NUC budget for one heavy
job (AGENTS.md). `CFCAL_THREADS=1` lowers it; nothing raises it. On the NUC, start long runs through `ao-heavy`.

## Commands

| Command | What it does |
| --- | --- |
| `cfcal synth --seed N --out DIR` | Generate a synthetic scene: images, a ground-truth session and the proxy's STL ([below](#cfcal-synth)). |
| `cfcal validate FILE…` | Validate sessions or marker inventories, exactly as the browser does. Exit 1 if any is invalid. |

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

**Reproducible byte for byte:** the same arguments, seed and pinned versions give the same bytes, wherever they are written.
Randomness comes only from numpy generators seeded from `--seed`; nothing records a time; numbers are rounded before they are
written; and the provenance leaves out `--out`. The output directory must be empty, or `--force` replaces earlier output.

### The scene

All of it is built in a **scene frame**: z up, z = 0 the support surface (a table), the object standing at the origin.

- **Markers:** tag36h11, ids drawn at random (distinct, 0–586) or given, mixed sizes, each a printed card: the black square
  of `sizeMm` and a white margin of 2 cells. Layouts, which mix:
  - `plane`: flat on the support, around the object, at random positions and turns, never overlapping;
  - `box`: on support cubes, one on the top and two on the sides of each;
  - `scattered`: on cards at random heights and tilts, as on stands.
- **The object proxy:** a textured box or cylinder (a prism of `facets` sides) at the origin.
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

Flags: `--images`, `--width`, `--height`, `--focal`, `--noise`, `--blur`, `--occlusion`, `--disconnected`, `--supersample`.
The default 640 × 480 at supersample 6 takes a few CPU-seconds per image and about 1 GB of memory; a scene is refused above 24
million rays per image.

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

The suite (a couple of minutes on two threads) covers the quaternion and transform round-trips, the camera model against
OpenCV, the COLMAP exchange against a hand-computed case, the validator against the TypeScript tests' cases, `synth`'s byte
for byte reproducibility, the ground truth's validity and its corner accuracy, the corner order of both detectors, OpenCV's
codebook against the AprilTag library, the degradations, the meshes and the fixtures.

The **Calibration tools** workflow (`.github/workflows/calibration-tools.yml`) runs it on every pull request that touches
`tools/calibration` or the schema, on synthetic data only: Python 3.12, these requirements, no COLMAP or OpenMVS (#181,
question 3). The fixture comparison allows ±1 grey level on under 0.1 % of pixels and 1e-6 in numbers, so that another CPU's
last-bit floating point differences don't fail it. Byte-for-byte reproducibility is tested within one machine.

## Notes for the detect tool (#187)

- **Corner order.** OpenCV ArUco (`DICT_APRILTAG_36h11`) returns c0..c3 as they are. pupil-apriltags returns
  `[c1, c0, c3, c2]`, at every in-plane rotation, so c_k = `corners[(1, 0, 3, 2)[k]]`. `test_pupil_apriltags_corner_order_and_ids`
  pins it.
- **Accuracy as they come.** On the clean scene, pupil-apriltags' corners are typically ~0.6 px off the truth, which is
  consistent with a half-pixel origin difference, and ArUco's sub-pixel refinement ~0.4 px, with up to several px on small or
  oblique tags. Neither is close to the renders' 0.05 px yet, which leaves room for #187's own refinement and measurement.
- **pupil-apriltags crashes.** Version 1.0.4.post11, which bundles AprilTag 3.1, corrupts memory in some cases:
  - On GitHub's runners it segfaults, every run, on one 1800 × 1728 sheet of all 587 tags, but never on the NUC.
  - On the NUC, in one process with OpenCV's ArUco detector and a synthetic render, it intermittently corrupted the heap at
    exit (`malloc(): mismatching next->prev_size`), with OpenCV 4.14 and 5.1 alike. Each library alone never did.

  So the tests run pupil-apriltags in a subprocess (`tests/apriltag_probe.py`), on images like real photos' tag counts (the
  codebook test uses one tag per image). The cause is not known. #187 should isolate the detector too, and look for a fix or
  a newer AprilTag.
- **pupil-apriltags ignores `decode_sharpening`.** Its binding writes `int(decode_sharpening)`, so the default 0.25 becomes
  0, which turns sharpening off.
- **OpenCV 4.x, not 5.** The pinned 4.14 is the line the wider ecosystem tests against. OpenCV 5.1 drops
  `undistortPointsIter` (its `undistortPoints` takes the criteria instead), which `tests/test_camera.py` uses.
