"""cfcal run: the whole chain, detect → (intrinsics apply) → solve → dense → mesh-clean → validate → bundle, stopping at the first
failed gate with a message that says why and what to do (README.md, "cfcal run"; docs/calibration-workflow.md).

It is not a second implementation. Every step is the subcommand itself, called with the arguments printed before it runs (so
an agent can re-run any one by hand), and every judgement is the subcommand's: its exit code, the solve's issues, the
validation's verdict. `run` adds only the decisions the workflow asks the agent to make explicitly (which camera; whether to go
on past disconnected components) and a log, `run.json`, of what ran.

The work directory:

    WORK/photos -> PHOTOS         a link to the photo folder (none when PHOTOS is already inside WORK)
    WORK/detect.json              cfcal detect
    WORK/intrinsics.json          cfcal intrinsics apply (with --profile only)
    WORK/solve.json               cfcal solve
    WORK/dense/                   cfcal dense's work directory (session.json, mesh.stl, colmap/, mvs/, logs/)
    R/cleaned.json, R/object.stl  cfcal mesh-clean            (R = WORK/dense, or WORK with --mesh)
    R/validated.json, R/validated.validation.md               cfcal validate -o
    BUNDLE/<name>.{stl,calibration.json,validation.md}        cfcal bundle (with --name and --bundle-out)
    WORK/run.json                 this invocation's steps: each command and exit code, and where and why it stopped
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from cfcal.session import SessionError, read_session
from cfcal.support import solve_ground

NAME = 'run'
HELP = ('Run the chain detect → intrinsics → solve → dense → mesh-clean → validate → bundle by calling each subcommand, and stop at '
        'the first failed gate with a clear message (README.md, "cfcal run").')

STEPS = ('detect', 'intrinsics', 'solve', 'dense', 'mesh-clean', 'validate', 'bundle')
IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png'}
#: Exit code when a gate of `run`'s own stops the chain (a subcommand that fails stops it with its own exit code).
EXIT_GATE = 4
LOG = 'run.json'


def _checked(parse):
    """An argparse type that checks a value with a subcommand's own parser when `run` starts (so a typo cannot stop the chain
    after the dense step) and keeps the text, which is passed on unchanged."""
    def check(text: str) -> str:
        parse(text)
        return text
    check.__name__ = parse.__name__.lstrip('_')
    return check


def configure(parser: argparse.ArgumentParser) -> None:
    from cfcal.commands import mesh_clean as mesh_clean_command
    from cfcal.commands import validate as validate_command
    parser.add_argument('photos', type=Path, help='the folder of photos (JPEG or PNG; not searched recursively)')
    parser.add_argument('--inventory', type=Path, required=True, help='the marker inventory JSON (sizes come only from here)')
    parser.add_argument('-o', '--out', type=Path, required=True, help='the work directory (README.md, "cfcal run")')
    camera = parser.add_argument_group('the camera: choose exactly one (docs/calibration-workflow.md, "No profile")')
    camera.add_argument('--camera', type=Path, help='a camera the photos were taken with: a profile file or a session with '
                                                    'cameras (cfcal detect --camera)')
    camera.add_argument('--profile', help='a saved profile name, applied after detection (cfcal intrinsics apply)')
    camera.add_argument('--exif-estimate', action='store_true',
                        help='accept the uncalibrated EXIF estimate (low confidence; add --refine-intrinsics)')
    camera.add_argument('--allow-missing-exif', action='store_true', help='passed to detect --camera / intrinsics apply')
    solve = parser.add_argument_group('solve')
    solve.add_argument('--anchor', type=int, help='cfcal solve --anchor')
    solve.add_argument('--ground-anchor', action='store_true', help='cfcal solve --ground-anchor: the user says the anchor lies '
                                                                    'flat on the support (an override: by default the support '
                                                                    'plane is fitted to the mesh)')
    solve.add_argument('--refine-intrinsics', action='store_true', help='cfcal solve --refine-intrinsics')
    solve.add_argument('--free-aspect', action='store_true', help='cfcal solve --free-aspect (fx and fy refined apart)')
    solve.add_argument('--rigid-cards', action='store_true', help='cfcal solve --rigid-cards (every card held flat, no twist)')
    solve.add_argument('--allow-disconnected', action='store_true',
                       help='go on when the solve finds several components: only one (dense --component, default the largest) '
                            'is reconstructed; the others are reported, never merged')
    dense = parser.add_argument_group('dense (cfcal dense; README.md, "Downscaling")')
    dense.add_argument('--mesh', type=Path, help='skip cfcal dense: clean and validate this STL, already in the solve\'s world '
                                                 'frame, in mm (no alignment, so the verdict cannot be PASS)')
    dense.add_argument('--fixed-poses', action='store_true', help='fallback B: cfcal dense --fixed-poses')
    dense.add_argument('--component', type=int, help='the solution component to reconstruct (default: the one with most images)')
    for flag, kind in (('--max-image-size', int), ('--dense-max-image-size', int), ('--resolution-level', int),
                       ('--max-resolution', int), ('--refine-resolution-level', int), ('--timeout', float)):
        dense.add_argument(flag, type=kind, help=f'cfcal dense {flag}')
    dense.add_argument('--matcher', choices=['exhaustive', 'sequential'], help='cfcal dense --matcher')
    dense.add_argument('--refine', action='store_true', help='cfcal dense --refine (opt-in RefineMesh; README.md, "RefineMesh")')
    dense.add_argument('--no-refine', action='store_true', help='cfcal dense --no-refine (the default)')
    clean = parser.add_argument_group('mesh-clean')
    clean.add_argument('--crop', type=_checked(mesh_clean_command._box),
                       help='cfcal mesh-clean --crop and validate --crop: xmin,ymin,zmin,xmax,ymax,zmax (world mm)')
    clean.add_argument('--support-z', type=float, help='cfcal mesh-clean --support-z: the support plane z = this (world mm), '
                                                       'an override of the plane fitted to the mesh')
    validate = parser.add_argument_group('validate')
    validate.add_argument('--expect', action='append', default=[], type=_checked(validate_command._expect),
                          metavar='AXIS=MM[±MM]', help='cfcal validate --expect')
    validate.add_argument('--bbox-frame', choices=('world', 'support', 'upright'), help='cfcal validate --bbox-frame')
    validate.add_argument('--holdout', type=int, help='cfcal validate --holdout')
    validate.add_argument('--tolerance', action='append', default=[], type=_checked(validate_command._tolerance),
                          metavar='ID=VALUE',
                          help='cfcal validate --tolerance (recorded, flagged when looser; only when the user asks)')
    bundle = parser.add_argument_group('bundle (only after a PASS)')
    bundle.add_argument('--name', help='the bundle\'s base name (the part id); without it the run ends after validate')
    bundle.add_argument('--bundle-out', type=Path, help='the bundle\'s directory, e.g. parts/everyday-objects/references')
    flow = parser.add_argument_group('flow')
    flow.add_argument('--from', dest='start', choices=STEPS, default='detect',
                      help='start at this step, on the earlier steps\' outputs already in the work directory')
    flow.add_argument('--until', choices=STEPS, default='bundle', help='stop after this step')
    flow.add_argument('--force', action='store_true', help='replace earlier outputs (detect, dense and bundle refuse otherwise)')


class Stop(Exception):
    def __init__(self, step: str, code: int, reason: str, next_: str = ''):
        super().__init__(reason)
        self.step, self.code, self.reason, self.next = step, code, reason, next_


@dataclass
class Paths:
    work: Path
    photos: Path
    mesh_mode: bool

    @property
    def detect(self) -> Path: return self.work / 'detect.json'
    @property
    def intrinsics(self) -> Path: return self.work / 'intrinsics.json'
    @property
    def solve(self) -> Path: return self.work / 'solve.json'
    @property
    def dense(self) -> Path: return self.work / 'dense'
    @property
    def recon(self) -> Path: return self.work if self.mesh_mode else self.dense
    @property
    def cleaned(self) -> Path: return self.recon / 'cleaned.json'
    @property
    def stl(self) -> Path: return self.recon / 'object.stl'
    @property
    def validated(self) -> Path: return self.recon / 'validated.json'
    @property
    def report(self) -> Path: return self.recon / 'validated.validation.md'


@dataclass
class Log:
    path: Path
    steps: list[dict] = field(default_factory=list)
    stopped: dict | None = None

    def write(self) -> None:
        self.path.write_text(json.dumps({'tool': 'cfcal run', 'steps': self.steps, 'stopped': self.stopped}, indent=2) + '\n',
                             encoding='utf-8')


def _call(log: Log, step: str, argv: list[str]) -> int:
    """Run one subcommand exactly as `python -m cfcal <argv>` would, after printing it."""
    from cfcal.cli import main
    print(f'\n$ cfcal {" ".join(_quote(a) for a in argv)}', flush=True)
    try:
        code = main(argv)
    except SystemExit as error:  # argparse rejected an argument: record it and stop, like any other failed step
        code = error.code if isinstance(error.code, int) else 2
        log.steps.append({'step': step, 'argv': argv, 'exit': code})
        log.write()
        raise Stop(step, code or 2, f'cfcal {argv[0]} rejected its arguments (the message is above).',
                   f'fix the argument and re-run with --from {step}') from None
    log.steps.append({'step': step, 'argv': argv, 'exit': code})
    log.write()
    return code


def _quote(arg: str) -> str:
    return arg if arg and all(c.isalnum() or c in '-_./=:,±+@' for c in arg) else "'" + arg.replace("'", "'\\''") + "'"


def _photos(photos: Path, work: Path, force: bool) -> Path:
    """The photo folder as seen from the work directory: itself when inside it, else WORK/photos, a link to it."""
    real = photos.resolve()
    if not real.is_dir():
        raise FileNotFoundError(f'{photos}: no such photo folder.')
    work = work.resolve()
    if real == work or work in real.parents:
        return real
    link = work / 'photos'
    if link.is_symlink() or link.exists():
        if link.is_symlink() and link.resolve() == real:
            return link
        if not (force and link.is_symlink()):
            raise FileExistsError(f'{link} exists and is not a link to {photos}; pass --force to replace the link, or use '
                                  'another work directory.')
        link.unlink()
    link.symlink_to(real, target_is_directory=True)
    return link


def _images(folder: Path) -> list[Path]:
    images = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file())
    if not images:
        raise FileNotFoundError(f'{folder}: no JPEG or PNG photos in it.')
    return images


def _session(path: Path, step: str) -> dict:
    try:
        return read_session(path)
    except (OSError, SessionError) as error:
        raise Stop(step, 2, f'{path} is missing or invalid ({error}).',
                   'Run the earlier steps first (drop --from), or start from the step that writes it.') from None


def _main_component(doc: dict) -> int:
    counts: dict[int, int] = {}
    for pose in doc.get('solution', {}).get('cameraPoses', []):
        counts[pose['componentId']] = counts.get(pose['componentId'], 0) + 1
    return max(sorted(counts), key=lambda c: counts[c]) if counts else 0


# --- the steps --------------------------------------------------------------------------------------------------------


def _detect(args, paths: Paths, log: Log) -> None:
    argv = ['detect', *map(str, _images(paths.photos)), '--inventory', str(args.inventory), '-o', str(paths.detect)]
    if args.camera:
        argv += ['--camera', str(args.camera)]
        if args.allow_missing_exif:
            argv.append('--allow-missing-exif')
    if args.force:
        argv.append('--force')
    code = _call(log, 'detect', argv)
    if code:
        raise Stop('detect', code, 'cfcal detect failed (its message is above).',
                   'Fix the inventory or the photos (the apriltag-detection skill), or pass --force to replace detect.json.')
    doc = _session(paths.detect, 'detect')
    if not any(o.get('used') for o in doc.get('observations', [])):
        raise Stop('detect', EXIT_GATE, 'No usable marker observation in any photo.',
                   'Check that the inventory lists the printed ids and the photos show the tags (apriltag-detection skill).')


def _intrinsics(args, paths: Paths, log: Log) -> Path:
    """The session the solve reads: the detect session, or the profile applied to it."""
    if not args.profile:
        doc = _session(paths.detect, 'intrinsics')
        sources = sorted({c.get('source') for c in doc.get('cameras', [])})
        if sources == ['exif-estimate'] and not args.exif_estimate:
            raise Stop('intrinsics', EXIT_GATE, 'The camera is only an EXIF estimate, and no choice was made.',
                       'Pass --camera or --profile, or --exif-estimate (with --refine-intrinsics) to accept an uncalibrated '
                       'camera and say so in the report (camera-calibration skill).')
        return paths.detect
    argv = ['intrinsics', 'apply', args.profile, str(paths.detect), '-o', str(paths.intrinsics), '--force']
    if args.allow_missing_exif:
        argv.append('--allow-missing-exif')
    code = _call(log, 'intrinsics', argv)
    if code:
        raise Stop('intrinsics', code, f'The profile {args.profile} does not hold for these photos (the reason is above).',
                   'Calibrate this camera setup (cfcal intrinsics board), or choose another camera (camera-calibration skill).')
    return paths.intrinsics


def _solve(args, paths: Paths, log: Log, source: Path) -> None:
    argv = ['solve', str(source), '-o', str(paths.solve)]
    if args.anchor is not None:
        argv += ['--anchor', str(args.anchor)]
    argv += ['--ground-anchor'] * args.ground_anchor + ['--refine-intrinsics'] * args.refine_intrinsics
    argv += ['--free-aspect'] * args.free_aspect + ['--rigid-cards'] * args.rigid_cards
    code = _call(log, 'solve', argv)
    if code:
        raise Stop('solve', code, 'cfcal solve failed (its message is above).', 'See the marker-reconstruction skill.')
    issues = _session(paths.solve, 'solve').get('solution', {}).get('issues', [])
    errors = [i for i in issues if i.get('severity') == 'error']
    if errors:
        raise Stop('solve', EXIT_GATE, 'The solve reports errors: ' + '; '.join(f"{i['code']}: {i['message']}" for i in errors),
                   'Fix the cause (marker-reconstruction skill, "Failure modes"), then run again.')
    if any(i.get('code') == 'disconnected-components' for i in issues) and not args.allow_disconnected:
        message = next(i['message'] for i in issues if i.get('code') == 'disconnected-components')
        raise Stop('solve', EXIT_GATE, f'Disconnected components: {message}',
                   'Shoot photos that see markers of both groups and run again; or, if the object is wholly in one group, '
                   'pass --allow-disconnected (and --component) to reconstruct that one, and report the others.')


def _dense(args, paths: Paths, log: Log) -> None:
    argv = ['dense', str(paths.solve), '--images', str(paths.photos), '-o', str(paths.dense)]
    for flag in ('component', 'max_image_size', 'dense_max_image_size', 'resolution_level', 'max_resolution',
                 'refine_resolution_level', 'timeout', 'matcher'):
        value = getattr(args, flag)
        if value is not None:
            argv += [f'--{flag.replace("_", "-")}', str(value)]
    argv += ['--fixed-poses'] * args.fixed_poses + ['--refine'] * args.refine + ['--no-refine'] * args.no_refine + ['--force'] * args.force
    code = _call(log, 'dense', argv)
    if code:
        hint = ('Fallback B is already on: the scene needs texture (dense-reconstruction skill, "Failure modes").' if args.fixed_poses
                else 'If SfM registered too few images or the alignment failed, re-run from dense with --fixed-poses (fallback '
                     'B); see the dense-reconstruction skill, "Failure modes".')
        raise Stop('dense', code, 'cfcal dense failed (its message is above).', hint + ' Re-run with --from dense --force.')


def _mesh_clean(args, paths: Paths, log: Log) -> None:
    if paths.mesh_mode:
        source = paths.solve
        doc = _session(source, 'mesh-clean')
        argv = ['mesh-clean', str(source), '-o', str(paths.cleaned), '--stl', str(paths.stl), '--mesh', str(args.mesh),
                '--component', str(args.component if args.component is not None else _main_component(doc))]
    else:
        source = paths.dense / 'session.json'
        doc = _session(source, 'mesh-clean')
        argv = ['mesh-clean', str(source), '-o', str(paths.cleaned), '--stl', str(paths.stl)]
    argv.append('--remove-markers')
    # The support plane: fitted to the mesh by default (#226: no marker is assumed to lie on the support). The anchor declared
    # on it is read from the session, so that a resumed run (--from mesh-clean) uses it as the full run does, without
    # --ground-anchor repeated; --support-z overrides both.
    on_support = solve_ground(doc) == 'anchor-on-support'
    if args.ground_anchor and not on_support and args.support_z is None:
        raise Stop('mesh-clean', EXIT_GATE, f'--ground-anchor was given, but {source.name} was not solved with it, so its '
                   'world frame does not put the support plane at z = 0.',
                   'Re-run from the solve with it (--from solve --force), give the plane\'s height with --support-z, or leave '
                   '--ground-anchor out to fit the support plane to the mesh.')
    argv += ['--remove-support', '--remove-skirt', '--cap-support']
    if args.support_z is not None:
        argv += ['--support-z', str(args.support_z)]
    elif not on_support:
        print('cfcal run: no marker is declared on the support: mesh-clean fits the support plane to the mesh.', file=sys.stderr)
    if args.crop:
        argv += [f'--crop={args.crop}']  # one token: a box starting with a minus would read as an option
    code = _call(log, 'mesh-clean', argv)
    if code:
        raise Stop('mesh-clean', code, 'cfcal mesh-clean failed (its message is above).',
                   'If the support plane was not found in the mesh, give it with --support-z (world mm), or --ground-anchor '
                   'when the anchor lies flat on the support; see the reconstruction-validation skill.')


#: What each required check needs when it could not run, for the INCOMPLETE stop's hint.
MISSING_HINTS = {
    'alignment': 'a dense step (cfcal dense, option A) for alignment',
    # Required in alignment's place under fallback B (#213): the dense step must record its feature tracks' reprojection.
    'reprojection-dense': ('a dense step that records its feature tracks\' reprojection error for reprojection-dense '
                           '(required under fallback B; extensions["cfcal.dense"].sparse.meanReprojectionErrorPx: re-run '
                           'from dense)'),
    'mesh-integrity': 'npm ci for mesh-integrity',
    'completeness': 'a dense model (--model) for completeness',
}


def incomplete_hint(missing: list[str]) -> str:
    """The INCOMPLETE stop's advice, naming what only the missing required checks need."""
    needs = [MISSING_HINTS.get(c, f'what {c} needs (its message in the report)') for c in missing]
    return ('It is not validated. Supply what is missing (' + ('; '.join(needs) or 'see the report') +
            ') and run again from the step that provides it.')


def _validate(args, paths: Paths, log: Log) -> None:
    doc = _session(paths.cleaned, 'validate')
    argv = ['validate', str(paths.cleaned), '-o', str(paths.validated)]
    model = (doc.get('extensions', {}).get('cfcal.dense') or {}).get('validateModel')
    if model:
        argv += ['--model', str(paths.cleaned.parent / model)]
    for expect in args.expect:
        argv += [f'--expect={expect}']
    for tolerance in args.tolerance:
        argv += [f'--tolerance={tolerance}']
    if args.bbox_frame:
        argv += ['--bbox-frame', args.bbox_frame]
    if args.holdout is not None:
        argv += ['--holdout', str(args.holdout)]
    if args.crop:
        argv += [f'--crop={args.crop}']  # one token: a box starting with a minus would read as an option
    if args.support_z is not None:
        argv += ['--support-z', str(args.support_z)]
    for stale in (paths.validated, paths.report):  # a gate must never read an earlier run's verdict
        stale.unlink(missing_ok=True)
    code = _call(log, 'validate', argv)
    if code in (1, 3) and paths.validated.is_file():
        validated = _session(paths.validated, 'validate')
        checks = validated.get('validation', {}).get('checks', [])
        from cfcal.validation import required_checks
        if code == 1:
            failed = [f"{c['id']} ({c.get('value', '?')} {c.get('unit', '')} against {c.get('tolerance', '?')})".replace(' )', ')')
                      for c in checks if c['status'] == 'fail']
            raise Stop('validate', 1, 'Validation FAILED: ' + ', '.join(failed) + f'. Report: {paths.report}',
                       'Do not use the mesh as measured. Report the failed checks (reconstruction-validation skill, '
                       '"When a result must not be used").')
        missing = [c['id'] for c in checks if c['status'] == 'not_checked' and c['id'] in required_checks(validated)]
        raise Stop('validate', 3, 'Validation INCOMPLETE: required checks not_checked: ' + ', '.join(missing) +
                   f'. Report: {paths.report}', incomplete_hint(missing))
    if code:
        raise Stop('validate', code, 'cfcal validate could not run (its message is above).', '')


def _bundle(args, paths: Paths, log: Log) -> None:
    if not args.name:
        print('\ncfcal run: no --name, so no bundle (cfcal bundle needs the part id).')
        return
    argv = ['bundle', str(paths.validated), '--name', args.name, '--out', str(args.bundle_out)] + ['--force'] * args.force
    code = _call(log, 'bundle', argv)
    if code:
        raise Stop('bundle', code, 'cfcal bundle refused (its message is above).', '')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    chosen = [flag for flag, on in (('--camera', args.camera), ('--profile', args.profile), ('--exif-estimate', args.exif_estimate)) if on]
    if len(chosen) > 1:
        raise ValueError(f'choose one camera: {", ".join(chosen)} were given.')
    order = STEPS.index
    if order(args.start) > order(args.until):
        raise ValueError(f'--from {args.start} comes after --until {args.until}.')
    if args.name and not args.bundle_out:
        raise ValueError('--name needs --bundle-out, the directory the bundle is written to.')
    if args.mesh and (args.fixed_poses or args.refine or any(getattr(args, f) is not None for f in (
            'max_image_size', 'dense_max_image_size', 'resolution_level', 'max_resolution', 'refine_resolution_level', 'matcher'))):
        raise ValueError('--mesh skips cfcal dense, so its options mean nothing.')
    if args.start == 'detect' and not chosen:
        raise ValueError('choose the camera: --camera FILE, --profile NAME, or --exif-estimate (an uncalibrated guess). '
                         'docs/calibration-workflow.md, "No profile", says which.')
    args.out.mkdir(parents=True, exist_ok=True)
    work = args.out.resolve()
    paths = Paths(work, _photos(args.photos, work, args.force), mesh_mode=args.mesh is not None)
    if args.mesh:
        args.mesh = args.mesh.resolve()
    log = Log(work / LOG)
    print(f'cfcal run: {", ".join(s for s in STEPS if order(args.start) <= order(s) <= order(args.until))} in {work}')
    state: dict = {}
    steps = {
        'detect': lambda: _detect(args, paths, log),
        'intrinsics': lambda: state.update(source=_intrinsics(args, paths, log)),
        # Started at the solve, the camera was decided earlier: the profile's session if one was applied, else detect's.
        'solve': lambda: _solve(args, paths, log, state.get('source') or (paths.intrinsics if args.profile else paths.detect)),
        'dense': lambda: None if paths.mesh_mode else _dense(args, paths, log),
        'mesh-clean': lambda: _mesh_clean(args, paths, log),
        'validate': lambda: _validate(args, paths, log),
        'bundle': lambda: _bundle(args, paths, log),
    }
    try:
        for step in STEPS[order(args.start):order(args.until) + 1]:
            steps[step]()
    except Stop as stop:
        log.stopped = {'step': stop.step, 'exit': stop.code, 'reason': stop.reason, 'next': stop.next}
        log.write()
        sys.stdout.flush()
        print(f'\ncfcal run: STOPPED at {stop.step}: {stop.reason}', file=sys.stderr)
        if stop.next:
            print(f'  next: {stop.next}', file=sys.stderr)
        return stop.code
    log.write()
    last = args.until if args.until != 'bundle' or args.name else 'validate'
    done = 'validation PASS' if order(last) >= order('validate') else f'done through {last}'
    where = f'; report: {paths.report}' if order(last) >= order('validate') else ''
    if last == 'bundle':
        where += f'; bundle: {args.bundle_out / args.name}.{{stl,calibration.json,validation.md}}'
    print(f'\ncfcal run: {done}. Log: {work / LOG}{where}')
    return 0
