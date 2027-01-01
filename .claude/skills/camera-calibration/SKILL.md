---
name: camera-calibration
description: Calibrate a phone camera's intrinsics and lens distortion from photos of a printed CanFactory marker sheet with `cfcal intrinsics board`, keep it as a profile (save, list, apply) and read its uncertainty honestly, or fall back to a low-confidence EXIF estimate. Use when a calibration session needs intrinsics (Calibration epic #181, before the solve #189), when deciding whether a board calibration is needed or an existing profile still holds, or when asked how good a camera calibration is.
---

# Camera calibration (`cfcal intrinsics`)

Intrinsics map a direction in the camera to a pixel: focal lengths `fx`, `fy`, the principal point `cx`, `cy`, and lens
distortion `[k1, k2, p1, p2, k3]`. Poses and metric scale (#189) are only as good as they are. v1 has **one model,
`opencv`** (pinhole with radial-tangential distortion) because the photos come from a phone's **main lens** (#181,
question 6). There is no fisheye model: do not use the ultra-wide lens.

Full reference: `tools/calibration/README.md`, section "cfcal intrinsics". Conventions: `docs/calibration.md`. Detection,
which `board` runs first: the `apriltag-detection` skill.

## Which intrinsics to use

| Situation | Do | `source` |
| --- | --- | --- |
| A profile exists for this phone, lens, resolution and orientation | `cfcal intrinsics apply` (or `detect --camera PROFILE`). It refuses photos it does not hold for. | `profile` |
| No profile, and accuracy matters (the PIXY pilot's ±0.3 mm) | Shoot a board and run `cfcal intrinsics board`; save it as a profile. | `board` |
| No profile, no board photos | `cfcal detect` already writes an EXIF estimate (`cfcal intrinsics estimate` redoes it). Say it is a guess. The solve (#189) must self-calibrate. | `exif-estimate` |

**Board calibration is needed** when there is no profile for this exact camera setup, when `apply` refuses one, after any
change listed under "What invalidates a profile", and whenever the solve's residuals look like distortion (errors that grow
towards the image's edges). It takes ten minutes; do it rather than rely on an estimate.

## Shooting the board

1. **Print** a sheet from CanFactory's Calibration page (Print markers), **at 100 %**, and download its **sheet layout
   JSON** with the PDF: that JSON is the board. Check the ruler. A uniform print scale does not affect the intrinsics,
   but a sheet that is not flat does: **glue or tape it flat** to something rigid (a board, a glass pane, a tabletop).
2. **Camera settings:** the main lens at **1×**, the resolution and aspect ratio you will use for the object, the
   **orientation** you will use (portrait and landscape are two cameras). **Lock focus** (and exposure) at about the
   distance of the object shoot (long-press on most phones). Turn off digital or electronic stabilisation, HDR merging
   tricks, "lens correction"/"ultra-wide correction", beauty filters, and zoom. Prefer the phone's RAW or least-processed
   mode if it has one.
3. **Take 15–30 photos** with the sheet:
   - **tilted** by 20–45° in different directions in most of them (some near-frontal ones are fine);
   - **filling the frame** in some, and in others placed so that it reaches **every edge and every corner** of the image
     (distortion is only measured where corners are);
   - rotated in the image in different ways;
   - sharp: good light, steady hands, no motion blur; every tag at least ~20 px.
4. Copy the photos unchanged (no editing, cropping or re-saving) into one folder with the layout JSON.

## Commands

```sh
PY=".data/calibration-tools/bin/python"; export PYTHONPATH=tools/calibration
ao-heavy $PY -m cfcal intrinsics board board/*.jpg --layout board/sheet-layout.json -o board/calibration.json --lens main-1x
$PY -m cfcal intrinsics save board/calibration.json --name pixel8-main-4080x3072     # local store; --shared only if the owner wants it
$PY -m cfcal intrinsics list
$PY -m cfcal intrinsics apply pixel8-main-4080x3072 shoot/session.json -o shoot/session-cal.json
$PY -m cfcal intrinsics estimate shoot/session.json -o shoot/session-est.json [--sensor-width-mm 9.8]
```

On the NUC run `board` through `ao-heavy` (it detects in every photo; cfcal caps itself at two threads). `--fix-k3` holds k3
at 0 (few views, or a lens with little distortion); `--zero-tangential` holds p1 = p2 = 0; `--square-pixels` ties fx = fy (default: both free, as a board determines them). Exit codes: 0 written, 1 an
invalid session, 2 refused (bad arguments, a mismatch, too few views).

**Profiles are local by default** (`~/.config/canfactory/calibration/profiles`, or `$CFCAL_PROFILE_DIR`). Only commit one to
`tools/calibration/profiles/` (`save --shared`) when the owner asks for shared profiles. Name it after the device, lens and
resolution.

## Reading the result

`board` prints each parameter with its σ, the RMS, the views used and the coverage, then its warnings. The camera in the
session has `rmsPx` and `stddev`; `extensions["cfcal.intrinsics"].board` has every view and the coverage.

- **RMS reprojection error (`rmsPx`):** well under 0.5 px is good for a phone; 0.5–1 px is usable but look for a bad view;
  over 1 px means something is wrong (a bent sheet, a refocus between photos, motion blur, stabilisation, a processed
  image). A low RMS alone does not prove a good calibration: few, similar views fit well and extrapolate badly.
- **σ (`stddev`):** the 1σ of each parameter from OpenCV (`stdDeviationsIntrinsics`), scaled by the residuals. Rules of
  thumb: σ(fx)/fx under 0.2 % is good, over 0.5 % is warned about; σ(cx), σ(cy) under 2 px. Report a value as fx = 3210.4
  ± 1.2 px (1σ). It assumes the model fits and the errors are independent, so it is a **lower bound**: on synthetic renders
  the true errors reached about 2σ for fx (measured, README.md "Board calibration"; `tests/test_intrinsics.py` holds fx, fy
  within 0.5 %, cx, cy within 2 px and k1, k2 within 3σ); on real photos expect worse. A fixed parameter (`fixed`) has σ 0 because it was
  assumed, not measured.
- **k1, k2:** a phone main lens usually has small values (|k1| ≲ 0.2). A coefficient whose |value| is under 2σ is not
  distinguishable from 0. k3 is strongly correlated with k1 and k2; a large k3 with a large σ means it is not determined:
  re-run with `--fix-k3`.
- **Coverage warnings:** "poorly spread" (under 60 % of an 8 × 6 grid holds a corner), "no corners near the … corner",
  "the rim is extrapolated" mean the distortion is only known in the middle: shoot more views reaching the edges and corners.
  "Only N views are tilted" means the focal length is poorly determined: shoot tilted views.
- **Dropped views** (outliers) and **left-out edge-of-image tags** are listed; look at the dropped photos.

Say plainly what was measured: "calibrated from 22 board views, RMS 0.31 px, fx = … ± … (1σ)", or "EXIF estimate, not
calibrated".

## What invalidates a profile

Intrinsics hold for **one device, lens, zoom, focus, orientation and resolution**. A profile no longer holds after:

- **zoom**, optical or **digital** (including "2×" crops of the main sensor), or another lens (wide, tele, macro);
- another **resolution or aspect ratio** (4:3 vs 16:9 crops), or the other **orientation** (portrait vs landscape, or the
  phone turned the other way round);
- **digital or electronic stabilisation** (EIS/OIS cropping and warping each frame differently), and **phone processing**
  that crops or warps the image: lens-distortion correction switched on or off, "ultra-wide correction", beauty or
  perspective filters, editing or re-saving the photos;
- **focus** at a very different distance (focus breathing changes f), a phone software update that changes processing, or
  a drop or repair.

`apply` refuses what EXIF can show: another resolution, orientation, focal length, digital zoom, make or model, or missing
EXIF (`--allow-missing-exif` accepts that, checking only the size). Messengers strip EXIF and downscale (WhatsApp: 0.4×):
ask for the originals (workflow doc, "Photos from a messenger or re-saved"). A profile is calibrated at one resolution, so
a photo downscaled to it is not covered.

A profile's fx ≠ fy is kept only if the solve does not refine it: `cfcal solve --refine-intrinsics` ties fx = fy at their
mean unless `--free-aspect` is given. It cannot see stabilisation, processing or focus: that
is your job. When in doubt, calibrate again.

## The EXIF fallback

Without a profile or board photos, the camera is an **`exif-estimate`**: fx = fy from the EXIF focal length and the sensor
width (when known: `--sensor-width-mm`, or EXIF's focal plane resolution), else from the 35 mm-equivalent focal length, else
26 mm equivalent; the principal point at the centre; **no distortion**; no σ. It is marked `confidence: "low"`. It is a
fallback for #189's self-calibration to refine, **never presented as calibrated**: do not quote measurements from it as
accurate, and say that the camera was not calibrated.

## Pitfalls

- Board photos of mixed sizes, orientations, zoom or lenses are refused: calibrate each camera setup separately.
- The photos must be inside `-o`'s folder (`images[].file` is relative).
- A chessboard or ChArUco board does not work: the board is a CanFactory marker sheet with its layout JSON.
- Do not save a calibration with warnings about coverage or RMS as a profile without saying so; fix the shoot instead.
