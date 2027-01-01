# Calibration: the session document and its conventions

Calibration (#181) measures real objects with printed AprilTag markers. You print tag36h11 markers of known size, place them
anywhere around an object and photograph it. Small CLI tools and agent skills (`tools/calibration`, `.claude/skills/`) then
recover metric camera and marker poses from the photos, reconstruct a mesh and validate its dimensions. CanFactory itself never
receives or processes the photos. The agents' procedure, step by step, is [calibration-workflow.md](calibration-workflow.md).

Every step reads and writes one document, the **calibration session** (`CalibrationSession`,
`packages/contracts/src/calibration/`). This page defines it and the coordinate conventions behind it,
`canfactory-calibration-v1`. Each tool step enriches the same document and records itself in `provenance`. A marker inventory
exported from the browser is the same document with `kind: "canfactory.marker-inventory"` and only markers.

- [Concepts](#concepts)
- [The marker size](#the-marker-size)
- [Printing markers](#printing-markers)
- [Coordinate conventions](#coordinate-conventions-canfactory-calibration-v1)
- [Knowns and unknowns](#knowns-and-unknowns)
- [Where the schema lives](#where-the-schema-lives)
- [The document, field by field](#the-document-field-by-field)
- [Validation](#validation)
- [Example](#example)
- [Changes from the epic's proposal](#changes-from-the-epics-proposal)

## Concepts

- **Intrinsics** describe one camera: its focal lengths `fx`, `fy` and principal point `cx`, `cy` in pixels, plus lens
  distortion. They map a direction in the camera's frame to a pixel. They hold for one device, lens, zoom, focus and
  resolution, so a phone's main and wide lenses are two `cameras`, and so are its portrait and landscape images, and
  photos of one phone at two sizes (a messenger's standard and HD copies).
- **Pose** is where something is: a rotation and a translation, here always written as a transform `aFromB` from frame B into
  frame A. Each photo has a camera pose and each marker a marker pose, both in a world frame.
- **Marker-metric reconstruction**: each detected marker gives four image corners whose positions on the marker are known, in
  millimetres, from its printed size. With the intrinsics, one marker in one photo already gives the camera's pose relative to
  the marker, in millimetres (planar PnP). Photos that share markers chain those relations into one network, so camera and
  marker poses come out in metric units without any marker being surveyed.
- **Bundle adjustment (BA)** refines all poses (and optionally the intrinsics) together. It minimises the reprojection error:
  the distance in pixels between each detected corner and the projection of that corner's known position through the
  estimated poses. For an observation of marker *j* in image *i*, corner *k* gives the residual

  `π(K, d, cameraFromWorld_i · worldFromMarker_j · X_k) − x_ijk`

  where `X_k` is the corner on the marker (below), `π` the projection with intrinsics `K` and distortion `d`, and `x_ijk` the
  detection. No card is assumed flat: `cfcal solve` gives each card a small twist, c0 and c2 out of its plane by +w and c1
  and c3 by −w, with the edges kept at their printed length, and a prior around 0 (#227; its `extensions["cfcal.solve"].cards`).
  The marker frame is then the one about which the corners twist. The solution's `sigma` comes from the covariance of that fit. Photogrammetry (COLMAP, OpenMVS) then reconstructs
  the object's surface from image features, and a similarity transform puts it into the metric marker frame
  (`reconstruction.alignment`).

## The marker size

**`sizeMm` is the edge of the black square.** This is AprilTag's "distance between the detection corners", the edge that the
four detected corners span. It is **not** the outer edge of the white margin.

![A tag36h11 marker: sizeMm spans the black square between the detection corners, not the white margin around it](calibration/marker-size.svg)

- A tag36h11 marker is 10 cells across: 1 white cell, 8 cells of black square (a 1-cell black border round 6 × 6 data cells),
  and 1 white cell. So the black square is 8/10 of the tag's printed width without extra quiet zone.
- The detector finds the black square's outer corners. That edge, and only that edge, sets the scale. The white margin and any
  extra quiet zone around it don't affect scale, though the detector needs them to find the tag.
- `measuredSizeMm` is the same edge measured on the print (calipers, or the sheet's ruler). Solvers use it instead of
  `sizeMm` when it is present. It catches a printer that scaled the page.

## Printing markers

The Calibration page (`#/calibration?section=print-markers`) prints tag36h11 markers as a vector PDF, single-tag SVGs and a
sheet layout JSON. The geometry is pure code in `packages/contracts/src/calibration/` (`tag36h11.ts`, `markerSheet.ts`); the
SVG and PDF writers are in `apps/web/src/markerSheetSvg.ts` and `markerSheetPdf.ts`, and the PDF writer loads only when a PDF
is downloaded.

- **Codebook.** The 587 codes and the bit layout are copied from AprilRobotics' `tag36h11.c` (BSD 2-Clause, attribution in
  [packages/contracts/src/calibration/ATTRIBUTION.md](../packages/contracts/src/calibration/ATTRIBUTION.md)). `tagCells(id)`
  returns the 10 × 10 grid and is checked cell for cell against the official `apriltag-imgs` renders.
- **Exact size.** A tag is never scaled: its black square is exactly `sizeMm` and a cell is `sizeMm / 8`. The black cells
  are drawn as filled rectangles, merged per tag. The SVG's `viewBox` is in millimetres and its `width`/`height` carry `mm`;
  the PDF is in points, 1 mm = 72 / 25.4 pt, on an exact A4 (595.2756 × 841.8898 pt) or Letter (612 × 792 pt) page, with
  standard Helvetica text and no raster image. It asks viewers not to scale it (`/PrintScaling /None`).
- **Quiet zone.** `quietZoneCells` (at least 2, default 2) is the white margin between the black square and the cut line on
  every side, in cells, counting the tag's own white border. A label strip (family, ID and size) sits under it, inside the
  cut line, so text never enters the quiet zone. **Cut on the cut line, never inside it**: with under a cell of white, the
  card edge and the background fall in the ring detect expects white, and the marker is `occluded` in every photo (the first
  real-photo trial's 100 mm marker, 21 of 21).
- **One page per tag at most.** A tag whose quiet zone does not fit the page's printable area (10 mm margins, minus the
  header and the ruler footer) is refused, with the largest size that fits; it is never tiled. On A4 with a 2-cell quiet
  zone, labels and the ruler, the largest is 126.6 mm; on Letter 130.6 mm.
- **Every page** has a header, a 100 mm ruler with 1 mm ticks, a 1 inch check box (outer edge 25.4 mm) and the line
  "Print at 100 % / Actual size, no fit-to-page. Check the ruler before use." Measure the ruler before using a sheet, and
  record a tag's measured black square as `measuredSizeMm` if it differs.
- **Mixed sizes:** `markerSheets` takes a list of `{ id, sizeMm }`, or `ids` with one `sizeMm`, or both. Each ID appears once.

### The sheet layout JSON

`kind: "canfactory.marker-sheet-layout"`, `schemaVersion: 1`, in the **sheet frame**: origin at the paper's top-left corner,
x to the right, y down, in millimetres at 100 % print scale. It lets a flat printed sheet serve as a rigid calibration board,
with every tag's corners known relative to the others.

```jsonc
{
  "kind": "canfactory.marker-sheet-layout", "schemaVersion": 1, "conventions": "canfactory-calibration-v1", "units": "mm",
  "paper": { "name": "A4", "widthMm": 210, "heightMm": 297 }, "quietZoneCells": 2, "labels": true, "cutLines": true,
  "instruction": "Print at 100 % / Actual size, no fit-to-page. Check the ruler before use.",
  "pages": [{
    "index": 0,
    "markers": [{
      "family": "tag36h11", "id": 0, "sizeMm": 50, "cellMm": 6.25, "quietZoneCells": 2,
      "blackSquare": { "x": 22.5, "y": 29.5, "sizeMm": 50 }, "centerMm": [47.5, 54.5],
      "corners": [[22.5, 29.5], [72.5, 29.5], [72.5, 79.5], [22.5, 79.5]],   // c0..c3 = TL, TR, BR, BL as printed
      "cutRect": { "x": 10, "y": 17, "width": 75, "height": 80 },
      "label": "tag36h11  ID 0  50 mm black square"
    }],
    "ruler": { "originMm": [13, 256.5], "lengthMm": 100 },
    "inchBox": { "x": 127, "y": 253, "width": 25.4, "height": 25.4 }
  }]
}
```

The corners follow the [canonical corner order](#canonical-corner-order). The sheet frame's y points down, so a marker's
frame (y to the printed top) has its y axis along −y of the sheet. The layout is the nominal print; a printer that scales or
a sheet that is not flat moves the real corners, which is why the ruler is checked first.

## The marker inventory

Section 3 of the Calibration page (`apps/web/src/calibrationInventory.ts`) keeps the physical markers a user owns: the list
an agent receives with the photos. It is stored in the browser's `localStorage` (key `canfactory.calibration.inventory.v1`)
as a `canfactory.marker-inventory` document, the same document **Export JSON** writes, and every read, from storage or from
a file, goes through `validateCalibrationSession`.

- **One physical marker per `(family, id)`.** Adding an ID that is already there at the same size (within 1 µm) is a
  **reprint**: the entry keeps its serial and notes and drops `measuredSizeMm`, since the new print has not been measured.
  At a different size it is **refused**: reprint the ID at its size, or choose a new ID. Different IDs may have different
  sizes.
- **Add to inventory** in the generator adds a sheet's IDs at its size; **Print selected** sends selected IDs back to the
  generator, one size at a time.
- **Import** reads a `canfactory.marker-inventory` (or the markers of a `canfactory.calibration-session`) with a bounded
  parse and the shared validator; an invalid file shows its field-level issues and changes nothing. New IDs are added,
  identical entries are left alone, and for every ID that differs the user chooses to replace the local entry or skip it.
- Without usable storage (private mode, blocked or full) the page still works, for the visit only; saved data that is not
  a valid inventory is shown, offered as a download, and kept until the list is changed.

## Coordinate conventions (`canfactory-calibration-v1`)

`conventions: "canfactory-calibration-v1"` in a document means all of the following.

### Units

Millimetres, radians and pixels (`units: { length: "mm", angle: "rad", image: "px" }`). All 3D frames are right-handed.

### Image frame

- The origin is the **centre** of the top-left pixel, as in OpenCV. u points right and v points down.
- So the top-left pixel covers [−0.5, 0.5] × [−0.5, 0.5], and the image's centre is ((width − 1) / 2, (height − 1) / 2).
- Corners, the principal point (`cx`, `cy`) and every other pixel coordinate use this frame.
- **COLMAP's origin is the top-left pixel's outer corner**, so its centre is (0.5, 0.5). Add 0.5 px to u and v when exporting
  points to COLMAP, and subtract 0.5 px on import. The same holds for `cx` and `cy`.

### Camera frame

OpenCV's: x right, y down, z forward along the optical axis. A point in front of the camera has z > 0. With the intrinsics, a
camera point (X, Y, Z) projects to (`fx`·x′ + `cx`, `fy`·y′ + `cy`), where (x′, y′) is (X/Z, Y/Z) after distortion.

### Marker frame

![The marker frame: origin at the black square's centre, x to the printed right, y to the printed top, z out of the face; corners c0 to c3 at TL, TR, BR, BL](calibration/marker-frame.svg)

- The origin is the centre of the black square.
- x points to the tag's printed right, y to its printed top, and z out of the printed face, towards a camera that sees it.
- The marker lies in z = 0.

### Canonical corner order

With `s` the edge used (`measuredSizeMm`, else `sizeMm`), the corners are:

| Corner | Where, as printed | In the marker frame |
| --- | --- | --- |
| c0 | top left | (−s/2, +s/2, 0) |
| c1 | top right | (+s/2, +s/2, 0) |
| c2 | bottom right | (+s/2, −s/2, 0) |
| c3 | bottom left | (−s/2, −s/2, 0) |

- `observations[].corners` lists the detected corners in this order.
- A marker can only be detected from its printed side, so c0..c3 always run **clockwise in the image** (u right, v down). This
  is OpenCV ArUco's order.
- Detectors differ: AprilTag's C library and `pupil-apriltags` start at another corner and wrap the other way. The detect tool
  (#187) maps their output to c0..c3, and an asymmetric synthetic test (#186) pins the mapping: pupil-apriltags gives
  `[c1, c0, c3, c2]`, OpenCV ArUco c0..c3 as they are. Never assume a detector's order.

### Transforms

- `aFromB` maps points from frame B into frame A: **p_A = R·p_B + t**. So `t` is frame B's origin, given in frame A.
- `R` is a unit quaternion **`[w, x, y, z]`**, scalar first, **canonical**: w ≥ 0. Of the two quaternions q and −q that give
  the same rotation, the one with w ≥ 0 is stored. (When w = 0 both are allowed.)
- Translations are `tMm`, in millimetres.
- Camera poses are stored as `worldFromCamera`: `tMm` is then the camera's centre in the world. Marker poses are
  `worldFromMarker`.
- COLMAP and OpenCV's `solvePnP` give `cameraFromWorld`. **Invert on exchange**: R′ = Rᵀ, t′ = −Rᵀ·t. COLMAP's quaternions are
  also `[w, x, y, z]` (`qvec`), but not necessarily with w ≥ 0.

### World frame, gauge and ground

- Known marker sizes fix the **metric scale**, not a meaningful origin or orientation. Six degrees of freedom (a global
  rotation and translation) stay free: the gauge.
- The gauge is fixed by an **anchor marker** held at the identity. Each component's world frame is its anchor marker's frame
  (`solution.gauge.kind: "anchor-marker"`, `components[].anchor`). Any marker of the component can be the anchor; the solve
  (#189) records which one it used (by default the component's most-observed marker; `cfcal solve --anchor ID` names one).
- So a solved world frame is **the anchor marker's frame: the scale is real, the origin and orientation are arbitrary**.
  Distances, angles and sizes are metric and meaningful. Coordinates are only meaningful relative to that anchor, and two
  solves of one scene agree only after aligning them on a common marker. `cfcal solve` writes the same statement to
  `extensions["cfcal.solve"].worldFrame`.
- **World +z is up only if the user says so.** If they declare the anchor flat on the support surface (a table, the bench),
  `solution.gauge.ground` is `anchor-on-support`, and world z = 0 is that surface with +z up. Otherwise it is `none`, and world
  +z means nothing physical. It is an assumption the user makes, recorded, never one the solver infers.
- **Up from the geometry (#226).** Markers stand round the object at mixed heights and angles, so usually none lies on the
  support. Then `cfcal mesh-clean` fits the support plane to the reconstructed mesh (a RANSAC plane under the object, with
  every camera above it, refitted by trimmed least squares) and records it: `ground` becomes `fitted-support-plane` and
  `gauge.support` holds the support frame `worldFromSupport` (z up from the plane, z = 0 on it), the fit's `rmsMm`,
  `inlierFraction`, `tiltFromWorldZDeg`, `spreadMm`/`spreadDeg` (the plane refitted on each quarter round the object),
  `planar` (RMS within 0.5 mm) and `solveGround`, what the solve had declared. The world frame stays the anchor's; up is the
  plane's normal.

### Components

- The images and markers form a bipartite graph: an image is linked to every marker it observes. A **component** is a
  connected part of that graph.
- Two components share no image and no marker, so nothing relates their frames. Each is solved in its own world frame, with
  its own anchor.
- Disconnected components are reported (a `solution.issues` entry), never merged. Every pose names the component it is in.

## Knowns and unknowns

| Known (input) | Unknown (estimated) |
| --- | --- |
| Marker family and id | Every marker's position and orientation (`markerPoses`) |
| Each marker's black-square size (`sizeMm`, `measuredSizeMm`) | Every camera's pose, one per image (`cameraPoses`) |
| The photos and their detected corners | The intrinsics, unless they come from a profile or a board (`cameras[].source`) |
| Optionally: the intrinsics, the ground assumption | The object's surface (`reconstruction`) |

Nothing requires surveyed marker positions. Place the markers anywhere they stay still, and the solve finds where they are.

## Where the schema lives

- **TypeBox:** `CalibrationSessionSchema` in `@canfactory/contracts` (`packages/contracts/src/calibration/schema.ts`), with
  `CALIBRATION_LIMITS`, `CAMERA_DISTORTION_LENGTHS` and the part schemas.
- **Validator:** `validateCalibrationSession(value)` (`validate.ts`). See [Validation](#validation).
- **JSON Schema:** [`docs/schemas/calibration-session.schema.json`](schemas/calibration-session.schema.json), draft-07, for the
  Python tools and other consumers that cannot import TypeBox.
  - `npm run contracts:generate` writes it from the TypeBox schema, next to the wire-guide schema and `docs/openapi.json`.
  - `npm run contracts:check` fails when it is stale.
  - Its `$id` is the file's URL on `develop`.
- **Examples:** [`docs/schemas/examples/calibration-session.json`](schemas/examples/calibration-session.json) and
  [`docs/schemas/examples/marker-inventory.json`](schemas/examples/marker-inventory.json). The unit tests validate both.

An external consumer needs only the JSON Schema file. For example:

```sh
npx ajv-cli@5 validate --spec=draft7 -s docs/schemas/calibration-session.schema.json -d docs/schemas/examples/calibration-session.json
```

The JSON Schema checks the shape and bounds. The referential checks below are `validateCalibrationSession`'s. The Python
tools mirror them in `cfcal.session.validate` ([tools/calibration](../tools/calibration/README.md#the-validator)).

## The document, field by field

Every object rejects unknown properties, except `extensions`. Every array, string and number is bounded; the limits are in
`CALIBRATION_LIMITS`. A field marked *optional* may be absent.

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schemaVersion` | `1` | The schema's version. |
| `kind` | `canfactory.calibration-session` \| `canfactory.marker-inventory` | A full session, or an inventory export (only markers). |
| `conventions` | `canfactory-calibration-v1` | The conventions above. |
| `units` | `{ length: "mm", angle: "rad", image: "px" }` | Stated so that no reader has to assume them. |
| `session` | object, optional | What the session is about. |
| `markers` | array, ≤ 587 | The physical markers. Required, may be empty. |
| `cameras` | array, ≤ 16, optional | Intrinsics. |
| `images` | array, ≤ 1000, optional | The photos. |
| `observations` | array, ≤ 20 000, optional | The detections. |
| `solution` | object, optional | Camera and marker poses. |
| `reconstruction` | object, optional | The dense model and mesh. |
| `validation` | object, optional | Metric checks. |
| `provenance` | array, ≤ 100, optional | The steps that wrote the document, in order. |
| `extensions` | object, optional | Free-form data under namespaced keys. |

### `session`

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | id | e.g. `pixy-base-2026-12-30`. |
| `title`, `subject` | label, optional | Display title; what is measured. |
| `createdAt` | RFC 3339 date-time, optional | e.g. `2026-12-30T10:00:00Z`. |
| `notes` | text, optional | Free text. |

### `markers[]`

| Field | Type | Meaning |
| --- | --- | --- |
| `family` | `tag36h11` | The only family in v1. |
| `id` | integer 0–586 | The tag id. `(family, id)` is unique. |
| `sizeMm` | 4–1000 | Nominal black-square edge ([The marker size](#the-marker-size)). |
| `measuredSizeMm` | 4–1000, optional | The same edge, measured on the print. Used instead of `sizeMm` when present. |
| `inventoryId` | label, optional | The user's serial for the physical marker, e.g. `CF-A-010`. |
| `notes` | text, optional | Free text. |

### `cameras[]`

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | id | e.g. `phone-main`. Unique. |
| `model` | `opencv` | The projection model; it fixes the length of `distortion`. v1 has only `opencv` (below). |
| `width`, `height` | integer px | The image size the intrinsics hold for. |
| `fx`, `fy` | > 0 px | Focal lengths. |
| `cx`, `cy` | px | Principal point, in the image frame above. |
| `distortion` | number[] | `opencv`: `[k1, k2, p1, p2, k3]`. Five zeros for a camera without distortion. |
| `source` | `profile` \| `board` \| `self` \| `exif-estimate` | A stored profile, a board calibration (#188), self-calibration in the solve, or a rough estimate from EXIF. |
| `rmsPx` | px, optional | RMS reprojection error of the calibration that produced them. |
| `stddev` | optional | 1σ of `fx`, `fy`, `cx`, `cy` and of each `distortion` coefficient (same length). |
| `device` | label, optional | Display only, e.g. `Pixel 8, main 1×`. |

**One camera model in v1.** Photos come from the phone's main lens (owner decision on #181, question 6). So `opencv` is the
only model: the pinhole projection with OpenCV's radial-tangential distortion, `cv::calibrateCamera`'s five coefficients. There
is no fisheye model. A later model, such as `opencv-fisheye` (`[k1, k2, k3, k4]`), is a non-breaking addition: a new allowed
value with its own `distortion` length.

In COLMAP, `opencv` is `FULL_OPENCV` with k4–k6 = 0, or `OPENCV` when k3 = 0.

The cameras come from `cfcal intrinsics` (`tools/calibration/README.md`, "cfcal intrinsics", and the `camera-calibration`
skill): `board` calibrates from photos of a printed marker sheet, whose sheet layout JSON is the known board; a saved
**profile** is applied only to photos that match its fingerprint (resolution, orientation, EXIF focal length, zoom, device);
an `exif-estimate` is a low-confidence fallback, never a calibration.

### `images[]`

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | id | e.g. `IMG_0012`. Unique. |
| `file` | relative path | Relative to the session document's directory. No absolute paths and no `..`. |
| `sha256` | 64 hex, optional | The file's digest. |
| `cameraId` | id | The camera; `width` × `height` equal its. |
| `width`, `height` | integer px | As stored, after EXIF rotation. |
| `capturedAt` | date-time, optional | From EXIF. |
| `quality` | optional | `sharpness` (variance of the Laplacian), `meanLuma` (0–255). |
| `used` | boolean, optional | `false` excludes the image from the solve. Default `true`. |

### `observations[]`

| Field | Type | Meaning |
| --- | --- | --- |
| `imageId` | id | The image. |
| `family`, `markerId` | | The marker. `(imageId, family, markerId)` is unique. |
| `corners` | 4 × [u, v] px | c0..c3, in the [canonical order](#canonical-corner-order), clockwise in the image. |
| `cornerSigmaPx` | px, optional | The corners' 1σ, for weighting. |
| `decisionMargin` | optional | AprilTag's decision margin. |
| `hamming` | integer 0–5, optional | Bits the detector corrected. |
| `edgePx` | px, optional | Mean edge of the detected square. |
| `flags` | optional | Any of `blurry`, `small`, `oblique`, `edge-of-image`, `low-margin`, `hamming`, `outlier`, `occluded`, `cross-check-disagrees`, each at most once. With `used: false`, `occluded` (detect) or `outlier` (solve) says why; a `hamming` observation with more than 1 corrected bit may be set aside too. |
| `used` | boolean | Whether the solve uses it. |

### `solution`

| Field | Type | Meaning |
| --- | --- | --- |
| `solver` | object | `tool`, `version`; optional `loss` (`linear` \| `huber` \| `soft_l1` \| `cauchy`), `lossScalePx`, `refinedIntrinsics`, `squarePixels` (with refined intrinsics: fx = fy was tied), `iterations`, `converged`. |
| `gauge` | object | `kind: "anchor-marker"`; `ground: "none" \| "anchor-on-support" \| "fitted-support-plane"`; with the last, `support` (the fitted support plane, #226) ([World frame](#world-frame-gauge-and-ground)). |
| `components[]` | ≥ 1 | `id` (0-based), `anchor` (a marker ref), `imageIds`, `markers` (marker refs). Components share no image or marker. |
| `cameraPoses[]` | | `imageId`, `componentId`, `worldFromCamera` (pose), optional `sigma`. One per image. |
| `markerPoses[]` | | `family`, `markerId`, `componentId`, `worldFromMarker` (pose), optional `sigma`, optional `scaleFactor`. One per marker. |
| `residuals` | object | `rmsPx`; optional `p95Px`, `maxPx`, `count` (corner residuals). |
| `issues[]` | | `code` (slug), `severity` (`info` \| `warning` \| `error`), `message`, optional `imageId`, `marker`. |

- A **pose** is `{ q: [w, x, y, z], tMm: [x, y, z] }` ([Transforms](#transforms)).
- A **marker ref** is `{ family, markerId }`.
- **`sigma`** is the pose's 1σ: `rotationRad` is the σ of a small rotation vector δ about the world axes (R = exp([δ]×)·R̂),
  and `translationMm` the σ of `t` along them.
- **`scaleFactor`** is the per-marker free-scale diagnostic: the size the views suggest, over the size used. A value far from
  1 flags a mis-printed or mis-registered size.

### `reconstruction`

| Field | Type | Meaning |
| --- | --- | --- |
| `componentId` | integer | The component whose world frame the result is in. |
| `pipeline[]` | ≤ 32 | The dense steps in order: `tool` (e.g. `colmap mapper`), optional `version`, `args`. |
| `alignment` | optional | `method` (`sim3-camera-centres` \| `fixed-marker-triangulation` \| `joint-ba`, the epic's A, B and C), optional `worldFromModel` (`q`, `tMm`, `scale`: p_world = scale·R·p_model + t), `rmsMm`, optional `count`. |
| `mesh` | optional | `file` (relative path), optional `sha256`, `frame: "world"`, `units: "mm"`, optional `triangles`, `bboxMm` (`min`, `max`). |

### `validation`

`checks[]`, at most 200, with unique `id`s:

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | slug | e.g. `marker-edge-length`, `bbox-x`. |
| `status` | `pass` \| `fail` \| `not_checked` | A check that could not run is `not_checked`, never `pass`. |
| `value`, `tolerance` | optional | The measured value and the tolerance it is judged against. |
| `unit` | `mm` \| `%` \| `px` \| `rad` \| `count` \| `ratio`, optional | Of `value` and `tolerance`. |
| `message` | text, optional | What was checked and against what. |

`cfcal validate -o` (#192) writes these checks for a reconstruction: `marker-edge-length`, `marker-edge-length-max`,
`holdout-marker-distance`, `reprojection`, `reprojection-dense`, `alignment`, `mesh-integrity` (CanFactory's own mesh gate),
`bbox` with `bbox-x`/`-y`/`-z`, and `completeness`, judged by default against the owner's accuracy target (±0.3 mm on features
under 50 mm, ±0.5 % overall), and a Markdown report beside the session. What each means, and when a result must not be used:
[tools/calibration/README.md, "cfcal validate"](../tools/calibration/README.md#cfcal-validate) and the
`reconstruction-validation` skill.

A validated reconstruction (verdict PASS) enters CanFactory as a part with `measured` dimensions. `cfcal bundle` writes its
**reconstruction bundle**: the STL, this document reduced (without `observations`) as `<name>.calibration.json`, and the
report. See [adding-parts.md, "Measured dimensions"](adding-parts.md#measured-dimensions).

### `provenance[]`

`tool` (e.g. `canfactory-web`, `cfcal`), `version`, `step` (a slug: `inventory`, `detect`, `intrinsics`, `solve`, `dense`,
`validate`, `export`, …), optional `at` (date-time), `args`, `notes`. A tool appends one entry per run.

### `extensions`

An object of at most 32 keys, each a namespaced slug such as `cfcal.debug`. Its values may be anything JSON. It is the only
place unknown properties are allowed. Data that every reader needs belongs in the schema, in a new version, not here.

## Validation

`validateCalibrationSession(value: unknown): { path, message }[]` is one pure function, the same shape as the wire guide's.
`path` is the JSON Pointer of the field the issue is about (`/observations/3/corners`, or empty for the whole document). An
empty list means the document is valid. It returns at most 100 issues.

1. **Size:** a document is at most 10 MB as JSON. A larger one gets that issue only.
2. **Schema:** a document that doesn't match the schema gets the schema's issues only. Besides the shape and bounds, the schema
   enforces:
   - canonical quaternions (w is bounded to [0, 1]);
   - `corners` as exactly 4 points of 2 numbers, all finite (TypeBox refuses `NaN` and `Infinity`; JSON cannot hold them);
   - validation `status` as one of `pass`, `fail`, `not_checked`.
3. **Inventory:** a `canfactory.marker-inventory` holds no `cameras`, `images`, `observations`, `solution`, `reconstruction` or
   `validation`.
4. **Unique:** `(family, id)` in `markers`; camera ids; image ids; `(imageId, family, markerId)` in `observations`; component
   ids; one camera pose per image; one marker pose per marker; validation check ids.
5. **Cameras:** `distortion` has the length the model takes (5 for `opencv`), and so has `stddev.distortion` when given.
6. **Images:** each references a known camera and has its `width` × `height`.
7. **Observations:**
   - each references a known image and a known marker;
   - its 4 corners are finite and run clockwise in the image (positive area with v down). An anticlockwise quadrilateral is
     a corner-order bug, and a degenerate one a broken detection.
8. **Solution:**
   - every image and marker a component lists exists, and is in no other component;
   - each component's anchor is one of its markers;
   - every pose references a known image or marker, an existing component, and the component it is in;
   - every quaternion has unit length (±1e-6);
   - each anchor's pose is the identity.
9. **Reconstruction:** its `componentId` exists, and the alignment's quaternion is unit length.

## Example

[`docs/schemas/examples/calibration-session.json`](schemas/examples/calibration-session.json) is a complete, small session:
three markers (100, 50 and 75 mm) on a bench, one phone camera with OpenCV distortion, two photos, five detections, a solution
with one component anchored on marker 0 (declared flat on the bench), a reconstruction, validation checks and provenance.

It is synthetic and noise-free. Every corner is the projection of the solution's poses under exactly the conventions above,
rounded to 0.001 px, and a unit test reprojects it to keep it so. That makes it a worked example of the conventions as well as
of the format. An abridged view:

```jsonc
{
  "schemaVersion": 1, "kind": "canfactory.calibration-session", "conventions": "canfactory-calibration-v1",
  "units": { "length": "mm", "angle": "rad", "image": "px" },
  "session": { "id": "example-bench", "title": "Example: three markers on a bench", … },
  "markers": [
    { "family": "tag36h11", "id": 0, "sizeMm": 100, "measuredSizeMm": 99.8, "inventoryId": "CF-A-000", "notes": "Anchor, flat on the bench." },
    { "family": "tag36h11", "id": 1, "sizeMm": 50, "inventoryId": "CF-B-001" },
    { "family": "tag36h11", "id": 2, "sizeMm": 75, "inventoryId": "CF-C-002" }
  ],
  "cameras": [{ "id": "phone-main", "model": "opencv", "width": 4000, "height": 3000, "fx": 3200, "fy": 3200,
                "cx": 1999.5, "cy": 1499.5, "distortion": [0.04, -0.08, 0.0005, -0.0003, 0.01], "source": "board", … }],
  "images": [{ "id": "IMG_0012", "file": "photos/IMG_0012.jpg", "cameraId": "phone-main", "width": 4000, "height": 3000, … }, …],
  "observations": [{ "imageId": "IMG_0012", "family": "tag36h11", "markerId": 0,
                     "corners": [[1305.1, 1558.823], …], "cornerSigmaPx": 0.25, "used": true, … }, …],
  "solution": {
    "solver": { "tool": "cfcal solve", "version": "0.1.0", "loss": "huber", … },
    "gauge": { "kind": "anchor-marker", "ground": "anchor-on-support" },
    "components": [{ "id": 0, "anchor": { "family": "tag36h11", "markerId": 0 }, "imageIds": ["IMG_0012", "IMG_0013"], "markers": [ … ] }],
    "cameraPoses": [{ "imageId": "IMG_0012", "componentId": 0,
                      "worldFromCamera": { "q": [0.393533580437, -0.91902970092, 0.020876261029, -0.00893932997], "tMm": [60, -380, 420] }, … }, …],
    "markerPoses": [{ "family": "tag36h11", "markerId": 0, "componentId": 0, "worldFromMarker": { "q": [1, 0, 0, 0], "tMm": [0, 0, 0] } },
                    { "family": "tag36h11", "markerId": 1, "componentId": 0,
                      "worldFromMarker": { "q": [0.965925826289, 0, 0, 0.258819045103], "tMm": [160, 30, 0] }, "scaleFactor": 1, … }, …],
    "residuals": { "rmsPx": 0.0006, … }, "issues": [ … ]
  },
  "reconstruction": { "componentId": 0, "pipeline": [ … ], "alignment": { "method": "sim3-camera-centres", "rmsMm": 0.4, … }, "mesh": { "file": "object.stl", "frame": "world", "units": "mm", … } },
  "validation": { "checks": [{ "id": "marker-edge-length", "status": "pass", "value": 0.2, "tolerance": 1, "unit": "%" }, …,
                             { "id": "held-out-distance", "status": "not_checked", … }] },
  "provenance": [{ "tool": "canfactory-web", "version": "1.0.0", "step": "inventory", … }, …],
  "extensions": { "cfcal.example": { … } }
}
```

Marker 1's pose reads: its centre is at (160, 30, 0) mm in the anchor's frame, turned 30° about world z (q = [cos 15°, 0, 0,
sin 15°]). The first camera is 420 mm above the bench, looking down at the markers from the −y side.

[`docs/schemas/examples/marker-inventory.json`](schemas/examples/marker-inventory.json) is the same three markers as an
inventory export.

## Changes from the epic's proposal

The epic (#181) proposed the document's shape; this is v1 as built. The changes:

- **Gauge per component.** The epic put the anchor in `solution.gauge`. Since components are never merged, each needs its own
  frame, so the anchor moved to `components[].anchor`. `solution.gauge` keeps `kind` and gains `ground`, which records the
  "anchor flat on the support" assumption.
- **Markers by (family, id) everywhere.** `components[].markerIds` became `markers: [{ family, markerId }]`, and `markerPoses`
  gained `family`, so that a second family later needs no change of shape.
- **Camera model named.** `model` is `opencv` only, with a fixed `distortion` length (no fisheye in v1, #181 question 6). `fx`, `fy`
  must be positive (the epic's sample had placeholder zeros). `stddev` has named fields instead of a free object, and `device`
  is added for display.
- **Images:** `sha256` is optional, since an agent may not hash every photo; `used` and `quality.meanLuma` are added.
- **Observations:** `flags` is a fixed set. `occluded` and `cross-check-disagrees` were added (#215), so the reason an observation is unused is on it, not only in `extensions["cfcal.detect"]`; readers of older documents are unaffected.
- **Solution:** `solver` has named fields (`tool`, `version`, `loss`, …); `sigma` is `rotationRad` and `translationMm`;
  `issues` are `{ code, severity, message, imageId?, marker? }`; `residuals` gained optional `maxPx` and `count`.
- **Reconstruction:** gained `componentId`. `pipeline` entries are `{ tool, version?, args? }`. `alignment.method` is one of
  the epic's three methods, with an optional `worldFromModel` similarity. `mesh` gained `sha256`, `triangles` and `bboxMm`.
- **Validation:** `unit` is a fixed set, and `message` is added.
- **Provenance:** entries are `{ tool, version, step, at?, args?, notes? }`.
- **Session:** `{ id, title?, createdAt?, subject?, notes? }`.
- **Extensions:** keys are namespaced slugs.
