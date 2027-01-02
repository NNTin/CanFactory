---
name: photo-reconstruction
description: The whole calibration workflow, from a user's photo folder and marker inventory to a validated, metric STL and a measured part — the index of the per-step skills (detect, intrinsics, solve, dense, mesh-clean and validate, bundle, stl-to-scad) and `cfcal run`, the chain that stops at the first failed gate. Use when handed photos of an object among printed tag36h11 markers (Calibration epic #181), when asked to measure, scan or reconstruct an object from photos, or to say which step comes next and when to stop.
---

# Photo reconstruction: the whole workflow

The procedure is **[docs/calibration-workflow.md](../../../docs/calibration-workflow.md)**. Read it first and follow it: the
inputs to ask for, the setup (`ao-heavy tools/calibration/setup.sh`: the uv venv, then `cfcal doctor` checks `npm ci` and
the COLMAP and OpenMVS CPU builds in `~/.local/opt/calibration-engines`; no Docker, no system packages), the decision points
and what to report. This skill is its index.

**One command from a photo folder to a bundle or a FAIL report, plus previews** (#230): `cfcal run` calls the steps below in
order, prints each command, and stops at the first failed gate with what failed and what to do next (workflow doc, "One
command"). It is not a second implementation: re-run any step by hand with the command it printed.

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal run PHOTOS --inventory INV -o WORK \
  [--expect x=…] [--name PART --bundle-out DIR]
```

- **The camera is `--camera auto` by default**: a saved profile that holds for every photo, else a board calibration when
  `--board-photos DIR --board-layout LAYOUT` are given, else the EXIF estimate with `--refine-intrinsics` ("not calibrated:
  EXIF estimate"). The choice and why are printed and recorded (`run.json` `camera`, and `extensions["cfcal.run"]` in every
  session). An explicit `--camera FILE`, `--profile NAME` or `--exif-estimate` still wins.
- **Mixed sizes are harmonised** when they are one frame scaled (same aspect ratio, exact factor): the larger photos are
  downscaled (INTER_AREA) to lossless PNG in `WORK/harmonised/`, the originals untouched, and the re-save is recorded and
  reported. Other aspect ratios or orientations stop the run (exit 4) with the workflow's advice; `--no-harmonise` opts out.
- **After the chain, also after a stop**: `cfcal preview` writes `WORK/preview/` (the raw and cleaned meshes from four sides,
  tight marker crops; **crops only, never a full frame**: the photos can be private; `--no-preview` skips it) and `cfcal
  report` writes `WORK/report.md` (the verdict table, camera, summaries, warnings, the size UNVERIFIED unless `bbox` passed,
  the previews; `--compare OTHER_WORK` adds a before/after column). `run.json` has each step's start, end and seconds.
- **Markers to reprint** (#235): after the chain, also after a stop, `cfcal markers` writes the per-tag summary into solve.json
  (else detect.json) as `extensions["cfcal.markers"]`, its headline into `run.json` and run's last lines, and the report's
  "Markers to reprint" section: each marker's counts and reasons, px, scale and twist, a verdict (ok, watch, reprint / replace)
  and an action naming its id and size, plus the print list per size for the Calibration page. Reprint verdicts come only from
  the tools' own flags and warnings or most of a tag's photos; watch thresholds are advisory (workflow doc, "Markers to
  reprint"). Pass the list on; never advise laying a marker flat. By hand: `cfcal markers WORK`.
- **Nothing is published.** There is no upload or gist step; publishing a report is the owner's deliberate manual act.

## Steps

Every step reads a schema-valid session and writes one (`cfcal validate FILE` checks any of them). `W` is `cfcal run`'s work
directory.

| # | Step | Command | Inputs | Outputs | Stop conditions | Skill |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | detect | `cfcal detect W/photos/* --inventory INV -o W/detect.json [--camera FILE]` | photos, inventory | observations, images, cameras | exit ≠ 0; no usable observation (run: exit 4) | [apriltag-detection](../apriltag-detection/SKILL.md) |
| 2 | intrinsics | `cfcal intrinsics apply PROFILE W/detect.json -o W/intrinsics.json`; or `board`; or `--camera`; or the EXIF estimate | W/detect.json | cameras | the profile does not hold (exit 2); an EXIF camera not accepted (run: exit 4) | [camera-calibration](../camera-calibration/SKILL.md) |
| 3 | solve | `cfcal solve W/detect.json -o W/solve.json [--anchor ID] [--ground-anchor] [--refine-intrinsics [--free-aspect]]` | observations, cameras | solution: poses, σ, issues | exit ≠ 0; an `error` issue; `disconnected-components` unless `--allow-disconnected` (run: exit 4) | [marker-reconstruction](../marker-reconstruction/SKILL.md) |
| 4 | dense | `cfcal dense W/solve.json --images W/photos -o W/dense [--fixed-poses]` | solution, photos | reconstruction (alignment, mesh), W/dense/mesh.stl | exit ≠ 0: try fallback B (`--fixed-poses`) once | [dense-reconstruction](../dense-reconstruction/SKILL.md) |
| 5 | mesh-clean | `cfcal mesh-clean W/dense/session.json -o W/dense/cleaned.json --stl W/dense/object.stl --remove-markers --remove-support --remove-skirt --cap-support` (the support plane fitted to the mesh; `--support-z` or `--ground-anchor` only as overrides, #226) | reconstruction.mesh | the cleaned STL in reconstruction.mesh | exit ≠ 0 | [reconstruction-validation](../reconstruction-validation/SKILL.md) |
| 6 | validate | `cfcal validate W/dense/cleaned.json -o W/dense/validated.json --model W/dense/<validateModel> [--expect …]` | all of the above | validation.checks[], the report | exit 1 FAIL, 3 INCOMPLETE: not validated | [reconstruction-validation](../reconstruction-validation/SKILL.md) |
| 7 | bundle | `cfcal bundle W/dense/validated.json --name PART --out parts/<dir>/references` | a PASS session | PART.stl, .calibration.json, .validation.md | exit ≠ 0 (only a PASS is bundled) | [reconstruction-validation](../reconstruction-validation/SKILL.md) |
| 8 | SCAD | the `stl-to-scad` skill, "From a reconstruction bundle"; then docs/adding-parts.md, "Measured dimensions" | the bundle | the part's SCAD and measured dimensions | the report is not PASS; verify fails | [stl-to-scad](../stl-to-scad/SKILL.md) |

## Rules that hold at every step

- **Heavy steps run through `ao-heavy`**, one at a time, in the foreground, on two threads. The dense step takes about 20
  minutes per scene; downscale phone photos (`--max-image-size 2000 --dense-max-image-size 2000`).
- **Check the inputs first** (workflow doc, "Decision points"): originals, not messenger copies; one image size or one frame
  at several scales (`cfcal run` harmonises those; drop any other minority); rigid, stationary markers (any height or angle). The
  [first real-photo trial](https://gist.github.com/nntin-bot/df1b703bd515bba3f8e936fafc73a5d0) hit the first two.
  mesh-clean fits the support plane to the dense mesh (#226), so no marker needs to lie on the support; `--ground-anchor`
  (only if the user says the anchor lies on the object's support) and `--support-z` are overrides (workflow doc, "The
  object's support").
- **On a soft support (a carpet, a cloth), expect manual cleanup**: an accepted path, not a dead end. mesh-clean keeps the
  pile joined to the object (the
  [second real-photo trial](https://gist.github.com/nntin-bot/e808dee3a5a7defbd2a578f99701e271): 11 686 open edges by
  default, 928 with a crop box). Clean it with a crop box (`--from mesh-clean --force --crop=…`) or a hand-edited mesh,
  validate as before, and if `mesh-integrity` still fails, report the FAIL with the cleanup that was done (workflow doc,
  "A soft support: manual cleanup"; the `reconstruction-validation` skill). A hard support stays the capture tip.
- **σ is a lower bound, never proof**, the poses' and a self-calibrated camera's alike (fx moved 9 px between the two
  trials against a stated 1–2 px). Pass and fail come from `cfcal validate`'s measured checks only.
- **Never loosen a tolerance silently**, never edit a session or a hash by hand, never merge components, never assume the
  anchor lies on the table (the fitted plane does not need it).
- **The mesh is ReconstructMesh's, unrefined** (#209). OpenMVS RefineMesh is opt-in (`--refine`): on the phone-resolution
  rehearsal it moved the surface outwards by 0.7–1.4 mm (also at `--refine-resolution-level 2`) while the dense points and the
  unrefined mesh measured 59.95 × 44.92 × 50.04 mm against 60 × 45 × 50 (MAD 0.02 mm). Use it only to compare, and say so; a
  refined mesh must still pass `bbox-*` like any other (README.md, "RefineMesh (opt-in)").
- **Nothing is validated without a PASS.** Report FAIL and INCOMPLETE as they are (workflow doc, "What to report").

Rehearse the whole chain on a synthetic scene with a known answer: workflow doc, "Rehearse on a synthetic scene".
