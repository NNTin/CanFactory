---
name: apriltag-detection
description: Detect the tag36h11 calibration markers in a user's photos with `cfcal detect` and read the result honestly. It writes a calibration session with each marker's corners in the canonical c0..c3 order, a corner σ, quality flags and the sizes from the marker inventory. Use when a calibration session needs observations from photos (Calibration epic #181), before intrinsics (#188) or the solve (#189), or when asked why a marker or photo was not used.
---

# AprilTag detection (`cfcal detect`)

The first step from photos to measurements: find every tag36h11 marker in every photo and record **where its four
corners are in the image**, in the session's conventions (docs/calibration.md). It gives 2D corners, nothing more.
Poses, scale and 3D come from later steps.

Full reference: `tools/calibration/README.md`, section "cfcal detect". Conventions: `docs/calibration.md`.

## When to use it

- The user has photographed an object among printed markers and has the **marker inventory** (exported from CanFactory's
  Calibration page, or any session with `markers`). Run it before intrinsics (#188) or the solve (#189).
- Someone asks why a photo or marker was "not used". The flags and `extensions["cfcal.detect"]` answer it.
- Not for other tag families, ArUco boards or chessboards. v1 knows only tag36h11.

## Setup (once)

From the repository root (README.md, "Setup"):

```sh
uv venv .data/calibration-tools --python 3.12
uv pip install --python .data/calibration-tools/bin/python -r tools/calibration/requirements.txt
```

On the NUC, run detection through `ao-heavy` (one heavy job at a time; cfcal caps itself at two threads).

## Commands

```sh
PY=".data/calibration-tools/bin/python"; export PYTHONPATH=tools/calibration
ao-heavy $PY -m cfcal detect shoot/photos/*.jpg --inventory shoot/inventory.json -o shoot/session.json
ao-heavy $PY -m cfcal detect shoot/photos/*.jpg --inventory shoot/inventory.json -o shoot/session.json --cross-check --force
$PY -m cfcal validate shoot/session.json
```

| Option | Meaning |
| --- | --- |
| `--inventory FILE` | Required. Marker ids and sizes. **Sizes come only from here.** An id that is not in it is kept unused, with no size. |
| `-o FILE` | The session to write. The photos must be inside its folder, because `images[].file` is relative and has no `..`. |
| `--cross-check` | Also run OpenCV ArUco on each photo and compare the corners (tolerance 0.5 px). Slower; use it when results look odd. |
| `--camera FILE [--camera-id ID]` | Use a known camera (a session with `cameras`, e.g. a board calibration) instead of an EXIF estimate. |
| `--refine area-edges\|apriltag` | Corner refinement. The default `area-edges` is cfcal's own and the most accurate. |
| `--decimate N` | AprilTag `quad_decimate`. Keep 1 (the default); 2 is faster on 50 MP photos but misses small tags. |
| `--small-px`, `--border-px`, `--blur-px` | Flag thresholds (defaults 20 px, 10 px, 1.2 px). |
| `--force` | Replace an existing `-o`. |

Exit codes (tested): 0 written, 1 the inventory is not a valid document, 2 bad arguments or files. It prints markers per photo
and photos per marker (used / detected) and flag counts, and warns about any photo with **no usable marker**, any marker
never detected ("is in no image"), any marker detected but never used ("was detected 21 times, none used: occluded 21"), ids
that are not in the inventory, and ids that appear twice in one photo. "Photos per marker" counts images (a rejected
`duplicate-in-image` detection included); the warning counts detections. A marker set aside every time is in the photos:
look at why. `occluded` in one or two photos is a shadow, a finger or a fold: don't reprint it. `occluded` in **every**
photo is the print: its white border was cut inside the 2-cell quiet zone (the first real-photo trial's 100 mm marker:
`occludedFraction` 4.9–10.6 % in 21 of 21 detections, never used). Reprint it with the full quiet zone and cut outside it.
`cfcal markers DETECT.json` (or the solve's session, or `cfcal run`'s own summary, #235) says this per marker: reprint when a
marker is never used or set aside as `occluded`/`hamming` in more than half of 3 or more photos, watch from a quarter, with
the id and size to print from the Calibration page (workflow doc, "Markers to reprint").

## What the output means

`observations[]`, one per (photo, marker):

- `corners`: c0..c3 = the black square's printed TL, TR, BR, BL, **clockwise in the image**, with the origin at the centre
  of the top-left pixel. pupil-apriltags' own output is `[c1, c0, c3, c2]` with a pixel-corner origin; the tool converts it.
- `cornerSigmaPx`: the corners' 1σ per axis, from size, fitted blur and decision margin. It is fitted on synthetic
  renders, so it is a lower bound for real photos (print, focus and JPEG add error). The solve should rescale it from its
  residuals.
- `decisionMargin`, `hamming` (bits corrected), `edgePx` (mean edge of the square).
- `flags`: `small` (edge < 20 px), `edge-of-image` (a corner < 10 px from the border, possibly truncated), `blurry`
  (fitted blur σ > 1.2 px, in the fit's pixels of at most 8 px a cell), `oblique` (aspect < 0.5 or a corner > 30° from square), `low-margin` (< 40), `hamming` (> 0),
  `cross-check-disagrees` (with `--cross-check`: ArUco's corners differ by > 0.5 px). These flags are warnings: the
  observations are still `used: true`. `occluded` (below) is the flag that sets one aside.
- `used: false` when the tag looks **occluded** (flag `occluded`; more than 1.5 % of it does not match its code: a finger, a shadow edge, a
  fold, or a quiet zone cut too narrow, so the card edge and the background fall in the white ring the fit expects; its
  corners can be pixels off) or more than 1 bit was corrected, unless the tag is large and the template fit reads
  every cell of its code right (`codeMismatchCells` 0). The fit shrinks a tag to at most 8 px a cell first (`fitScale`), so
  print grain, halftone and JPEG texture at full phone resolution are not counted as occlusion or blur: send photos at
  their full resolution; there is no need to downscale them for detect. Photos sent through a messenger (WhatsApp: 0.4×,
  JPEG q ≈ 61, no EXIF) are not originals: workflow doc, "Photos from a messenger or re-saved".

`extensions["cfcal.detect"]` holds what the schema has no field for: per observation the refinement used, the local
sharpness (variance of the Laplacian over the tag), fitted blur σ, occluded fraction, contrast, aspect, skew,
`crossCheckPx`, and the full flag list, which adds `unknown-id` and `duplicate-in-image` (the session's observations carry
`occluded` and `cross-check-disagrees` themselves). Also `rejected[]`: detections with no observation, either an **unknown id** (not in the inventory)
or a **duplicate in one photo** (two physical markers share an id: reprint one). Plus each photo's EXIF and orientation,
detector failures, and the detector's settings.

Cameras: without `--camera`, each image size gets an `exif-estimate` camera: fx from EXIF's focal length and sensor width,
else its 35 mm-equivalent focal length (else 26 mm, a phone's main lens), principal point at the centre, no distortion. It
is rough, a guess. A folder of mixed sizes gets one camera per size (the summary's `cameras:` line lists them, `cameras[]` in the session; detect warns), and a camera in fewer than 5 images is
never self-calibrated: `cfcal run` harmonises one frame at several scales, else drop the minority (workflow doc, "Mixed resolutions"). With a profile as
`--camera`, every photo must match its fingerprint. For real intrinsics see the
`camera-calibration` skill (`cfcal intrinsics`).

## Thresholds and accuracy (on the #186 fixtures, `tests/test_detect.py`)

What the tests assert, with what was measured when they were written (README.md, "cfcal detect"):

- Detection: at least 99 % of the unoccluded tags of 20 px or more (measured: 79 of 79). Under 7 px motion blur small
  tags are often not found at all; at least half of the blurred observations that are found are flagged `blurry`, and no
  sharp one is.
- Corner error on the fixtures' unoccluded tags: median under 0.1 px, max under 0.3 px (measured: median 0.026 px, max
  0.08 px on the clean renders).
- No false ids: every detection is a marker of the scene, where the scene puts it.
- The cross-check's final corners agree within 0.5 px on the clean renders (measured: max 0.052 px).
- An occluded tag is flagged and set `used: false`; a duplicate id in one photo and an unknown id are rejected.

## What it cannot do

- **No 3D.** Detection gives 2D corners per photo. It does not know marker poses, the camera's pose, scale or the object's
  shape; those come from the solve (#189) using the inventory's sizes.
- It cannot tell which of two markers with the same id is which (it rejects both), and it cannot find a duplicate id
  across photos. That takes geometry (the solve's outliers).
- It cannot measure a marker's size. A wrong `sizeMm` in the inventory gives a wrong scale later, silently. Measure prints
  (`measuredSizeMm`).
- It does not calibrate the lens. The EXIF camera has no distortion; real intrinsics come from #188.
- Mirrored tags (seen through glass or a mirror) and tags of other families are not detected.
- The σ and the blur and occlusion thresholds are calibrated on synthetic renders. On real photos
  ([the first real-photo trial](https://gist.github.com/nntin-bot/df1b703bd515bba3f8e936fafc73a5d0), before #211) 66–100 of 360 observations were `occluded` and the solve's residuals
  were 11 × σ; no accuracy has been measured against a reference yet (workflow doc, "Real photos: the first trial").

## Pitfalls

- Photos outside `-o`'s folder are refused. Write the session next to (or above) the photos.
- Damaged EXIF in a photo is ignored with a warning (orientation 1, no focal length); the run goes on.
- The EXIF orientation is applied: corners and `width`/`height` are in the upright image, as the photo is meant to be
  seen. Don't rotate photos by hand afterwards.
- pupil-apriltags runs in a worker process because its own teardown corrupts the heap. A native crash fails that photo
  (`used: false`, with the reason in `extensions`) and the run goes on. Don't import pupil-apriltags into cfcal's process.
