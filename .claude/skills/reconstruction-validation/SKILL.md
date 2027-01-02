---
name: reconstruction-validation
description: Clean a reconstructed mesh with `cfcal mesh-clean` (largest component or crop box, support plane and marker cards removed, small holes filled, winding fixed, STL in mm) and validate it metrically with `cfcal validate -o` — validation.checks[] (pass / fail / not_checked with value, tolerance and unit) and a Markdown report — then read the verdict honestly. Use before an STL from a calibration session is used (Calibration epic #181, issue #192), when asked how accurate a scanned or reconstructed mesh is, whether it may be marked `measured`, or why a check failed or was not checked.
---

# Reconstruction validation (`cfcal mesh-clean`, `cfcal validate`)

Before a reconstructed STL is used, it gets an explicit, machine-readable verdict. **Nothing is reported as validated that was
not checked**: a check that could not run is `not_checked`, never `pass`.

Full reference: `tools/calibration/README.md`, sections "cfcal mesh-clean" and "cfcal validate". Before it: the
`marker-reconstruction` skill (`cfcal solve`) and `dense-reconstruction` (`cfcal dense`, #190, whose
`extensions["cfcal.dense"].validateModel` is the `--model` to pass).

## Run it

```sh
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal mesh-clean session.json -o session.json \
  --stl object.stl --remove-support --remove-skirt --remove-markers --cap-support
PYTHONPATH=tools/calibration ao-heavy .data/calibration-tools/bin/python -m cfcal validate session.json -o session.json \
  --model dense/sparse --expect x=34±0.3 --expect z=21
```

- `mesh-clean` logs every operation in `provenance` and `extensions["cfcal.mesh-clean"]`. It judges nothing; holes over
  `--max-hole-mm` (20 mm of perimeter) stay open and are listed. `--remove-support` and `--cap-support` need the support
  plane. Markers stand round the object at mixed heights and angles, so no marker is assumed to lie on the support: by
  default mesh-clean **fits the plane to the mesh** (#226) and logs it first (`support-plane: fitted the support plane …:
  RMS …, … % of the surface near the object on it, …° from world z, its quarters within … mm`). Read it: a `WARNING`
  `support-not-planar` (RMS over 0.5 mm: a carpet or cloth) means where the object meets the support is uncertain by about the
  RMS, so say so next to the height; `support-small` means check the plane is the table. It is recorded in
  `solution.gauge` (`ground: fitted-support-plane`, `support`). Overrides, only on the user's word: `--support-z Z` (world
  mm), or the anchor declared flat on the support (`cfcal solve --ground-anchor`, z = 0; `--fit-support` fits anyway).
  When the fit finds no plane with every camera above it (a mesh of the object alone), mesh-clean refuses: ask for
  `--support-z`.
  `--remove-support` cuts the mesh with the plane 1 mm above it and carries the cut straight down, so the footprint is a
  flat loop on the plane; `--cap-support` closes it (`capped N footprint loop(s) (P points)`, N ≥ 1). The cap is ear
  clipping, about O(P²): a dense real footprint of 10 000+ points can take seconds to tens of seconds (`footprintPoints`).
  On a soft surface under the object, where it meets the support is uncertain by about the fitted plane's RMS (workflow
  doc, "The object's support").
- **A soft support (a carpet, a cloth) needs manual cleanup**, and that is an accepted path (the owner, #234). The pile
  that stands above the 1 mm cut stays joined to the object, so the largest component is the object with the carpet, and
  there is no footprint to cap: the second real-photo trial kept 91 % of the surface (about 1 m² of carpet and a furniture
  leg) and failed `mesh-integrity` with 11 686 open edges. Clean it with a crop box chosen from horizontal slices of the raw
  mesh (`cfcal run … --from mesh-clean --force --crop=…`), or edit a copy of `mesh.stl` by hand without moving or scaling it
  and pass it as `--mesh EDITED.stl`, then validate as before (workflow doc, "A soft support: manual cleanup", has the
  slice snippet). `crop-cuts-footprint` names the loops that end at the crop walls. **`mesh-integrity` may still fail**
  (the trial's crop: 928 open edges, 3 holes at the walls): report it as a FAIL, with which cleanup was done (the box's
  numbers or "edited by hand"), the open edges and loops, the `support-not-planar` RMS and `mesh-cleaned.png`; never loosen
  the tolerance. A hard support (a table, a board) stays the capture tip.
  `--remove-skirt` (with `--remove-support`) cuts off the skirt where the dense surface blends into the table: at the
  height where the cross-section stops shrinking, the cut carried straight down to the support plane. Read its line
  (`cut the mesh H mm above the support plane …, the skirt reaching W mm out`); "no base edge found … nothing cut" means
  the object tapers all the way up (report it: the base skirt, if any, is still there).
  The support plane goes first, so marker cards flat on the table go with it: `removed 0 faces on 0 marker card(s);
  N of the N markers lie on the support plane` is then expected (`onSupport` lists them). Propped and raised cards are
  removed by `remove-markers` from their solved poses.
- `validate -o` needs `npm ci` done in the repository (the mesh gate is CanFactory's own, run through Node). Exit codes:
  0 pass, 1 fail, 2 bad arguments, 3 incomplete. Without `-o`, `cfcal validate FILE…` only checks the schema, as before.
- Give `--model` (the dense model's COLMAP text model: `cameras.txt`, `images.txt`) whenever the reconstruction has an
  `alignment`. Without it the checks in the mesh's frame are `not_checked`.
- Ask the user for reference dimensions (calipers on the real object) and pass them as `--expect`. `--bbox-frame upright`
  measures the smallest box upright on the support (x the longer side). With a fitted support plane the default is the
  support frame (z its normal); `world` means the anchor's axes, which a propped anchor tilts.

## What each check means

| Check | Required | Measures | Default tolerance |
| --- | --- | --- | --- |
| `marker-edge-length` | yes | Marker corners **triangulated** with the cameras of the mesh's frame; the mean relative error of their edges against the known sizes: the scale error of the mesh. | ±0.5 % |
| `marker-edge-length-max` | yes | The worst single edge of the same. Catches one mis-sized or mis-printed marker. | 0.3 mm under 50 mm, else 0.5 % |
| `holdout-marker-distance` | yes | Each of `--holdout` markers (5) left out of a re-solve (with the original solve's options: anchor, ground, intrinsics refinement), its pose predicted from the other markers' cameras; how far its corners land from the solution. | the length rule on its distance to the anchor |
| `reprojection` | yes | The solution's corner reprojection, recomputed. A consistency check of the solve, not of the mesh. | 1 px RMS |
| `reprojection-dense` | no | The dense model's mean feature-track reprojection, as `cfcal dense` recorded it (`extensions["cfcal.dense"].sparse.meanReprojectionErrorPx`). `not_checked` without a dense step. Optional, but a fail fails the verdict, as every check that runs. | 1 px |
| `alignment` | yes (A) | The Sim3's RMS against #189's camera centres (recomputed with `--model`, else as recorded), and ≥ 3 points. Weak-pose cameras (σ\|t\| above the tolerance and 3 × the median; a single-tag photo) are left out and named; a median above 80 % of the tolerance is named as the likely cause ("SOLVE POSE UNCERTAINTY NEAR THE ALIGNMENT TOLERANCE"), a median camera σ above the tolerance fails it ("SOLVE POSE UNCERTAINTY EXCEEDS THE ALIGNMENT TOLERANCE": improve the poses). Under fallback B it is `not_checked` (it would compare the solve's cameras with themselves) and `reprojection-dense` is required instead: B is never a remedy for a failed `alignment`. Report this value, not the `cfcal dense` log's inlier RMS; `details.alignment.allCamerasRmsMm` has every camera. | 0.5 % of the cameras' spread |
| `mesh-integrity` | yes | CanFactory's mesh gate, exactly as the worker runs it: `npm run stl-scad -- inspect` → `inspectStl`. One closed, consistently wound solid. | must pass |
| `bbox`, `bbox-x/y/z` | no | The mesh's size against the user's `--expect` reference dimensions. `not_checked` without them. | as given, else the length rule |
| `completeness` | yes | The share of the surface (inside `--crop`, faces on the support left out) seen from two or more cameras, plus the open holes. Unseen surface was invented by the mesher. | ≥ 0.9 |

The **length rule** is the owner's accuracy target (#181, question 9): ±0.3 mm on features under 50 mm and ±0.5 % overall,
read literally (from 50 mm on, 0.5 % applies even where it is tighter than 0.3 mm).

**Never loosen a tolerance silently** (as in `stl-to-scad`). `--tolerance ID=VALUE` and an `--expect` tolerance are recorded,
flagged `LOOSER THAN THE DEFAULT` in the check's message when they are (always judged against the default, never against
another override), and listed at the top of the report. Only loosen one
when the user asks, and tell them.

## Read the verdict

- **PASS**: no check failed and every required check passed. Only then may the mesh be used, and only dimensions along an axis
  whose `bbox-*` check passed may be marked `measured` (#193; `measured.ts` enforces it). **A PASS is not dimensional accuracy
  by itself**: the required checks cover the scale, the alignment and the mesh's integrity, not its size. Without `--expect`
  (or with it failing) the report and the CLI say **DIMENSIONS UNVERIFIED** (`extensions["cfcal.validate"].dimensions`), and
  `cfcal bundle` repeats it: say so to the user, and mark nothing measured. `bbox-*` measures each side from planes fitted
  to its outermost faces (a trimmed percentile where a side has none); the message and `extensions["cfcal.validate"].bbox`
  also give the raw extremes of the vertices (`rawSizeMm`), which read about 1 px of noise large: quote the checked size,
  never the raw one.
- **FAIL**: a check failed. Report which, with its value and tolerance, and do not use the mesh as measured.
- **INCOMPLETE**: nothing failed but a required check is `not_checked` (no dense step yet, no `--model`, no Node). It is
  **not** validated. Say what is missing.

Report the verdict and the table from `<name>.validation.md` (written beside the session) to the user; put it in the PR.

**From a `cfcal run`** (the one-command path, #230), the run ends with `cfcal preview` and `cfcal report`, also after a stop:
`WORK/report.md` has the verdict table (each check, status, value, tolerance), the camera and how `--camera auto` chose it
("not calibrated: EXIF estimate" when it is), any re-saved photos, the detect, solve, dense and mesh-clean summaries, the
warnings, the size (**UNVERIFIED** unless `bbox` passed) and the previews (`WORK/preview/`: the raw and cleaned meshes from
four sides and tight marker crops, **never a full frame**). Start from it, then read the checks yourself: the report only
restates the subcommands' judgements. `cfcal report WORK --compare OTHER_WORK` adds a before/after column (e.g. a re-run
with a crop box). When mesh-clean kept part of a soft support or left the footprint open, the report's "Mesh cleanup"
section gives the manual path (a crop box via `--from mesh-clean --force --crop=…`, or a hand-edited mesh through `cfcal
mesh-clean … --mesh EDITED.stl` and `--from validate`): an accepted path, validated as before, not a dead end. Nothing is
published by the tools; a report leaves the machine only when the owner decides.

On PASS, `cfcal bundle <session> --name <part-id> --out parts/<directory>/references` writes the reconstruction bundle to
commit: the STL, the reduced session and the report. It refuses any other verdict. Then follow
[docs/adding-parts.md, "Measured dimensions"](../../../docs/adding-parts.md#measured-dimensions) and the `stl-to-scad` skill.

## When a result must not be used

- Any `fail`, or an `incomplete` verdict.
- An overridden tolerance the user did not ask for.
- `completeness` passes but the open holes or the unseen surface sit on a feature the user needs: say so.
- The mesh's sha256 differs from `reconstruction.mesh.sha256`: `validate` refuses it; re-run `mesh-clean`, do not edit the hash.

## The solver's σ is not evidence

#189's pose covariance is optimistic on detected corners: the real errors are small (under 0.5 mm in `tests/test_solve.py`'s
end-to-end test, 0.23 mm measured) but sit 7–10 σ from the reported σ, so σ is a **lower bound**. `validate` quotes σ only next to the held-out errors, labelled as such, and
no pass or fail depends on it. Never present σ as the accuracy; the accuracy is what the checks above measured. The same
holds for a self-calibrated camera's σ (`--refine-intrinsics`): the two real-photo trials moved fx by 9 px and cy by 14 px
against a stated 1–2 px.
