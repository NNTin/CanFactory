"""cfcal run: the whole chain, (harmonise) → detect → (intrinsics apply) → solve → dense → mesh-clean → validate → bundle, then
preview and report, stopping at the first failed gate with a message that says why and what to do (README.md, "cfcal run";
docs/calibration-workflow.md).

It is not a second implementation. Every step is the subcommand itself, called with the arguments printed before it runs (so
an agent can re-run any one by hand), and every judgement is the subcommand's: its exit code, the solve's issues, the
validation's verdict. `run` adds only the workflow's decisions (which camera, `--camera auto` by default; whether to go on past
disconnected components), the size harmonisation of a folder that holds one frame at several scales, and a log, `run.json`,
of what ran, when and for how long. After a stop, the preview and the report are still written, from what there is.

The work directory:

    WORK/photos -> PHOTOS         a link to the photo folder (none when PHOTOS is already inside WORK)
    WORK/harmonise.json           cfcal harmonise's record, and WORK/harmonised/ the photos detect reads (mixed sizes only)
    WORK/board/board.json         cfcal intrinsics board (--camera auto with --board-photos, and no profile holds)
    WORK/detect.json              cfcal detect
    WORK/intrinsics.json          cfcal intrinsics apply (with --profile only)
    WORK/solve.json               cfcal solve
    WORK/dense/                   cfcal dense's work directory (session.json, mesh.stl, colmap/, mvs/, logs/)
    R/cleaned.json, R/object.stl  cfcal mesh-clean            (R = WORK/dense, or WORK with --mesh)
    R/validated.json, R/validated.validation.md               cfcal validate -o
    BUNDLE/<name>.{stl,calibration.json,validation.md}        cfcal bundle (with --name and --bundle-out)
    WORK/solve.json (or detect.json)  + extensions["cfcal.markers"]: cfcal markers, the per-tag summary (ok / watch / reprint)
    WORK/preview/                 cfcal preview: the meshes from four sides and tight marker crops (never a full frame)
    WORK/report.md                cfcal report
    WORK/run.json                 this invocation's steps: each command, exit code, start, end and seconds; the camera chosen
                                  and why; what was re-saved; where and why it stopped
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from cfcal.session import SessionError, read_session, write_session
from cfcal.support import solve_ground

NAME = 'run'
HELP = ('Run the chain detect → intrinsics → solve → dense → mesh-clean → validate → bundle → markers → preview → report by calling each '
        'subcommand, and stop at the first failed gate with a clear message (README.md, "cfcal run").')

STEPS = ('detect', 'intrinsics', 'solve', 'dense', 'mesh-clean', 'validate', 'bundle', 'markers', 'preview', 'report')
#: Written after the chain, also after a stop: what there is to show and say (the per-tag summary, #235, among it).
AFTER = ('markers', 'preview', 'report')
AUTO = 'auto'
HARMONISE_RECORD = 'harmonise.json'
HARMONISED = 'harmonised'
EXTENSION = 'cfcal.run'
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
    camera = parser.add_argument_group('the camera: auto by default, or exactly one explicit choice (docs/calibration-workflow.md, '
                                       '"No profile")')
    camera.add_argument('--camera', default=AUTO, metavar='auto|FILE',
                        help='auto (the default): a saved profile that holds for these photos, else a board calibration of '
                             '--board-photos, else the EXIF estimate with --refine-intrinsics; or a camera file the photos were '
                             'taken with (a profile file or a session with cameras, cfcal detect --camera)')
    camera.add_argument('--profile', help='a saved profile name, applied after detection (cfcal intrinsics apply)')
    camera.add_argument('--exif-estimate', action='store_true',
                        help='accept the uncalibrated EXIF estimate (low confidence; add --refine-intrinsics)')
    camera.add_argument('--board-photos', type=Path, help='--camera auto: a folder of 15–30 photos of the printed marker sheet, '
                                                          'calibrated (cfcal intrinsics board) when no saved profile holds')
    camera.add_argument('--board-layout', type=Path, help='the sheet layout JSON of the printed sheet (with --board-photos)')
    camera.add_argument('--allow-missing-exif', action='store_true', help='passed to detect --camera / intrinsics apply, and '
                                                                          'used when --camera auto checks the saved profiles')
    sizes = parser.add_argument_group('image sizes')
    sizes.add_argument('--no-harmonise', action='store_true',
                       help='do not downscale photos that are one frame at a larger scale (cfcal harmonise): detect then makes '
                            'one camera per size')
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
    after = parser.add_argument_group('preview and report (written after the chain, also after a stop)')
    after.add_argument('--no-preview', action='store_true', help='skip cfcal preview (the mesh renders and the marker crops)')
    after.add_argument('--compare', type=Path, help='cfcal report --compare: another work directory, for a before/after column')
    flow = parser.add_argument_group('flow')
    flow.add_argument('--from', dest='start', choices=STEPS, default='detect',
                      help='start at this step, on the earlier steps\' outputs already in the work directory')
    flow.add_argument('--until', choices=STEPS, default='report', help='stop after this step')
    flow.add_argument('--force', action='store_true', help='replace earlier outputs (detect, dense and bundle refuse otherwise)')


class Stop(Exception):
    def __init__(self, step: str, code: int, reason: str, next_: str = ''):
        super().__init__(reason)
        self.step, self.code, self.reason, self.next = step, code, reason, next_


@dataclass
class Paths:
    work: Path
    photos: Path  # the photos detect and dense read: the folder (or its link), or WORK/harmonised after a re-save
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
    @property
    def harmonise_record(self) -> Path: return self.work / HARMONISE_RECORD
    @property
    def harmonised(self) -> Path: return self.work / HARMONISED
    @property
    def board(self) -> Path: return self.work / 'board' / 'board.json'


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


@dataclass
class Log:
    path: Path
    steps: list[dict] = field(default_factory=list)
    stopped: dict | None = None
    camera: dict | None = None
    harmonised: dict | None = None
    markers: dict | None = None
    started: str = field(default_factory=_now)
    clock: float = field(default_factory=time.monotonic)

    def write(self) -> None:
        doc = {'tool': 'cfcal run', 'startedAt': self.started, 'endedAt': _now(),
               'seconds': round(time.monotonic() - self.clock, 3), 'camera': self.camera, 'harmonised': self.harmonised,
               'markers': self.markers, 'steps': self.steps, 'stopped': self.stopped}
        self.path.write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')


def _call(log: Log, step: str, argv: list[str]) -> int:
    """Run one subcommand exactly as `python -m cfcal <argv>` would, after printing it."""
    from cfcal import cli
    print(f'\n$ cfcal {" ".join(_quote(a) for a in argv)}', flush=True)
    started, clock = _now(), time.monotonic()

    def record(code: int) -> None:
        log.steps.append({'step': step, 'argv': argv, 'exit': code, 'startedAt': started, 'endedAt': _now(),
                          'seconds': round(time.monotonic() - clock, 3)})
        log.write()
    try:
        code = cli.main(argv)
    except SystemExit as error:  # argparse rejected an argument: record it and stop, like any other failed step
        code = error.code if isinstance(error.code, int) else 2
        record(code)
        raise Stop(step, code or 2, f'cfcal {argv[0]} rejected its arguments (the message is above).',
                   f'fix the argument and re-run with --from {step}') from None
    record(code)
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


def _harmonise(args, paths: Paths, log: Log) -> None:
    """One image size for a folder that holds one frame at several scales (cfcal harmonise), before detect. Detect and dense
    then read WORK/harmonised; with one size (or --no-harmonise) they read the photos as they are."""
    from cfcal import harmonise
    images = _images(paths.photos)
    stale = [p for p in (paths.harmonise_record, paths.harmonised) if p.exists() or p.is_symlink()]
    try:
        several = len({p.upright for p in harmonise.plan(images)[1]}) > 1
    except harmonise.HarmoniseError as error:
        if not args.no_harmonise:
            raise Stop('detect', EXIT_GATE, f'Mixed image sizes: {error}', 'Fix the photo folder, or pass --no-harmonise.') from None
        several = True
    if not several or args.no_harmonise:
        if stale and not args.force and paths.detect.exists():
            return  # detect refuses to replace detect.json without --force; it says so
        for path in stale:
            shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
        if several:
            print('cfcal run: --no-harmonise: the photos keep their sizes, and detect makes one camera per size.', file=sys.stderr)
        return
    argv = ['harmonise', *map(str, images), '-o', str(paths.harmonised), '--record', str(paths.harmonise_record)]
    argv += ['--force'] * args.force
    code = _call(log, 'harmonise', argv)
    if code:
        raise Stop('detect', code, 'cfcal harmonise refused (its message is above).',
                   'Pass --force to replace an earlier harmonised set, fix the photo folder, or pass --no-harmonise.')
    log.harmonised = json.loads(paths.harmonise_record.read_text(encoding='utf-8'))
    paths.photos = paths.harmonised


def _harmonised_record(paths: Paths) -> dict | None:
    """The re-save of an earlier invocation, when its harmonised set is still what detect read."""
    if not paths.harmonise_record.is_file() or not paths.harmonised.is_dir():
        return None
    try:
        record = json.loads(paths.harmonise_record.read_text(encoding='utf-8'))
    except ValueError:
        return None
    return record if record.get('harmonised') else None


# --- the camera -------------------------------------------------------------------------------------------------------


def _explicit_camera(args) -> dict | None:
    if args.profile:
        return {'mode': 'profile', 'how': 'explicit', 'profile': args.profile, 'calibrated': True,
                'reason': f'--profile {args.profile} was given'}
    if args.camera != AUTO:
        return {'mode': 'camera-file', 'how': 'explicit', 'file': str(args.camera), 'calibrated': None,
                'reason': f'--camera {args.camera} was given'}
    if args.exif_estimate:
        return {'mode': 'exif-estimate', 'how': 'explicit', 'calibrated': False, 'refineIntrinsics': bool(args.refine_intrinsics),
                'reason': '--exif-estimate was given: not calibrated'}
    return None


def holding_profiles(images: list[Path], allow_missing_exif: bool = False) -> tuple[list[Path], list[str]]:
    """The saved profiles (local, then shared store) that hold for every photo, and why each of the others does not."""
    from cfcal.harmonise import _size
    from cfcal.intrinsics import profiles
    saved = []
    for directory in (profiles.local_dir(), profiles.SHARED_DIR):
        for path in profiles.entries(directory):
            try:
                saved.append((path, profiles.load(path)['extensions'][profiles.EXTENSION]['fingerprint']))
            except (ValueError, profiles.ProfileError, KeyError):
                continue
    holding, refused = [], []
    if not saved:
        return holding, refused
    photos = []
    for path in images:
        upright, _, info = _size(path)
        photos.append((path, profiles.fingerprint(*upright, info)))
    for path, fp in saved:
        bad = []
        for photo, photo_fp in photos:
            mismatches, _ = profiles.compare(fp, photo_fp, allow_missing_exif)
            bad += [f'{photo.name}: {m}' for m in mismatches]
        if bad:
            refused.append(f'{path.stem} ({bad[0]}{" …" if len(bad) > 1 else ""})')
        else:
            holding.append(path)
    return holding, refused


def _auto_camera(args, paths: Paths, images: list[Path], at_detect: bool) -> dict:
    """--camera auto: a saved profile that holds for every photo, else a board calibration of --board-photos, else the EXIF
    estimate with --refine-intrinsics (docs/calibration-workflow.md, "No profile")."""
    holding, refused = holding_profiles(images, args.allow_missing_exif)
    if len(holding) > 1:
        raise Stop('detect' if at_detect else 'intrinsics', EXIT_GATE,
                   f'--camera auto: {len(holding)} saved profiles hold for these photos: '
                   + ', '.join(str(p) for p in holding) + '.',
                   'Choose one with --profile NAME (or a profile file), or remove the wrong one (cfcal intrinsics list).')
    if holding:
        name = holding[0].stem
        return {'mode': 'profile', 'how': 'auto', 'profile': str(holding[0]), 'calibrated': True,
                'reason': f'calibrated: the saved profile {name} holds for all {len(images)} photos'}
    none = ('no saved profile holds for these photos' + (f' (refused: {"; ".join(refused[:3])})' if refused else '')
            if refused else 'no saved profile')
    if args.board_photos:
        return {'mode': 'board', 'how': 'auto', 'boardPhotos': str(args.board_photos), 'layout': str(args.board_layout),
                'calibrated': True, 'reason': f'calibrated from the board photos: {none}'}
    if not at_detect and paths.detect.is_file():
        sources = sorted({c.get('source') for c in _session(paths.detect, 'intrinsics').get('cameras', [])})
        if sources and 'exif-estimate' not in sources:
            return {'mode': 'detect-session', 'how': 'auto', 'sources': sources, 'calibrated': True,
                    'reason': f'the camera detect.json was detected with (source {", ".join(sources)})'}
    args.refine_intrinsics = True
    return {'mode': 'exif-estimate', 'how': 'auto', 'calibrated': False, 'refineIntrinsics': True,
            'reason': f'not calibrated: EXIF estimate ({none}, no --board-photos); the solve self-calibrates it '
                      '(--refine-intrinsics)'}


def _choose_camera(args, paths: Paths, log: Log, at_detect: bool) -> None:
    choice = _explicit_camera(args)
    if choice is None:
        if at_detect:
            images = _images(paths.photos)
        else:
            doc = _session(paths.detect, 'intrinsics')
            images = [paths.detect.parent / i['file'] for i in doc.get('images', [])]
        choice = _auto_camera(args, paths, images, at_detect)
        if choice['mode'] == 'profile':
            args.profile = choice['profile']
    log.camera = choice
    log.write()
    print(f'cfcal run: camera ({choice["how"]}): {choice["mode"]}: {choice["reason"]}.', file=sys.stderr)


def _board(args, paths: Paths, log: Log) -> None:
    """--camera auto with board photos and no profile: calibrate (cfcal intrinsics board); detect then uses that camera."""
    board_dir = paths.board.parent
    board_dir.mkdir(exist_ok=True)
    photos = _photos(args.board_photos, board_dir, args.force)
    argv = ['intrinsics', 'board', *map(str, _images(photos)), '--layout', str(args.board_layout), '-o', str(paths.board)]
    argv += ['--force'] * args.force
    code = _call(log, 'intrinsics', argv)
    if code:
        raise Stop('detect', code, 'The board calibration failed (its message is above).',
                   'Fix the board photos (camera-calibration skill), pass another camera, or leave --board-photos out to '
                   'go on with the EXIF estimate.')
    print(f'cfcal run: the board calibration is {paths.board}; keep it with cfcal intrinsics save {paths.board} --name NAME.',
          file=sys.stderr)


def _record_in_session(paths: Paths, log: Log) -> None:
    """The camera choice and any re-save, in detect.json's extensions["cfcal.run"]: every later session carries it, so the
    report (and a reader of a bundle) says how the camera was chosen and that photos were re-saved."""
    doc = _session(paths.detect, 'detect')
    record = {'camera': log.camera}
    if log.harmonised:
        record['harmonised'] = log.harmonised
    doc.setdefault('extensions', {})[EXTENSION] = record
    write_session(paths.detect, doc)


def _detect(args, paths: Paths, log: Log) -> None:
    _harmonise(args, paths, log)
    _choose_camera(args, paths, log, at_detect=True)
    argv = ['detect', *map(str, _images(paths.photos)), '--inventory', str(args.inventory), '-o', str(paths.detect)]
    camera = paths.board if log.camera['mode'] == 'board' else args.camera if log.camera['mode'] == 'camera-file' else None
    if log.camera['mode'] == 'board':
        _board(args, paths, log)
    if camera:
        argv += ['--camera', str(camera)]
        if args.allow_missing_exif:
            argv.append('--allow-missing-exif')
    if args.force:
        argv.append('--force')
    code = _call(log, 'detect', argv)
    if code:
        raise Stop('detect', code, 'cfcal detect failed (its message is above).',
                   'Fix the inventory or the photos (the apriltag-detection skill), or pass --force to replace detect.json.')
    _record_in_session(paths, log)
    doc = _session(paths.detect, 'detect')
    if not any(o.get('used') for o in doc.get('observations', [])):
        raise Stop('detect', EXIT_GATE, 'No usable marker observation in any photo.',
                   'Check that the inventory lists the printed ids and the photos show the tags (apriltag-detection skill).')


def _intrinsics(args, paths: Paths, log: Log) -> Path:
    """The session the solve reads: the detect session, or the profile applied to it."""
    if log.camera is None:
        _choose_camera(args, paths, log, at_detect=False)
    if not args.profile:
        doc = _session(paths.detect, 'intrinsics')
        sources = sorted({c.get('source') for c in doc.get('cameras', [])})
        if sources == ['exif-estimate'] and log.camera['mode'] not in ('exif-estimate',):
            raise Stop('intrinsics', EXIT_GATE, f'The camera is only an EXIF estimate, but {log.camera["reason"]}.',
                       'Re-run from detect (--force) with that camera, or pass --exif-estimate (with --refine-intrinsics) to '
                       'accept an uncalibrated camera and say so in the report (camera-calibration skill).')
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


def _markers(args, paths: Paths, log: Log) -> None:
    """cfcal markers on this invocation's freshest session (solve.json, else detect.json; never one left from an earlier
    invocation after a stop before it): the per-tag summary, written into that session, and its headline in run.json."""
    from cfcal import markerhealth
    from cfcal.commands.report import stale
    run_doc = {'stopped': log.stopped, 'startedAt': log.started}
    session = next((p for p, step in ((paths.solve, 'solve'), (paths.detect, 'detect'))
                    if p.is_file() and not stale(paths.work, run_doc, p, step)), None)
    if session is None:
        print('\ncfcal run: no detect.json or solve.json from this run, so no marker summary.')
        return
    code = _call(log, 'markers', ['markers', str(session)])
    if code:
        raise Stop('markers', code, 'cfcal markers failed (its message is above).', 'Re-run with --from markers.')
    summary = (read_session(session).get('extensions') or {}).get(markerhealth.EXTENSION) or {}
    if summary:
        log.markers = {'session': session.name, 'headline': markerhealth.headline(summary), 'counts': summary['counts'],
                       'reprint': summary['reprint']}
        log.write()


def _preview(args, paths: Paths, log: Log) -> None:
    if args.no_preview:
        print('\ncfcal run: --no-preview, so no preview.')
        return
    code = _call(log, 'preview', ['preview', str(paths.work), '-o', str(paths.work / 'preview')])
    if code:
        raise Stop('preview', code, 'cfcal preview failed (its message is above).', 'Re-run with --from preview.')


def _report(args, paths: Paths, log: Log) -> None:
    argv = ['report', str(paths.work), '-o', str(paths.work / 'report.md')]
    if args.compare:
        argv += ['--compare', str(args.compare)]
    code = _call(log, 'report', argv)
    if code:
        raise Stop('report', code, 'cfcal report failed (its message is above).', 'Re-run with --from report.')


def run(args: argparse.Namespace, argv: list[str]) -> int:
    chosen = [flag for flag, on in (('--camera', args.camera != AUTO), ('--profile', args.profile),
                                    ('--exif-estimate', args.exif_estimate)) if on]
    if len(chosen) > 1:
        raise ValueError(f'choose one camera: {", ".join(chosen)} were given.')
    if bool(args.board_photos) != bool(args.board_layout):
        raise ValueError('--board-photos and --board-layout go together: the board photos and the printed sheet\'s layout JSON.')
    if args.board_photos and chosen:
        raise ValueError(f'--board-photos is for --camera auto; {chosen[0]} chooses the camera already.')
    if args.camera != AUTO:
        args.camera = Path(args.camera)
    order = STEPS.index
    if order(args.start) > order(args.until):
        raise ValueError(f'--from {args.start} comes after --until {args.until}.')
    if args.name and not args.bundle_out:
        raise ValueError('--name needs --bundle-out, the directory the bundle is written to.')
    if args.mesh and (args.fixed_poses or args.refine or any(getattr(args, f) is not None for f in (
            'max_image_size', 'dense_max_image_size', 'resolution_level', 'max_resolution', 'refine_resolution_level', 'matcher'))):
        raise ValueError('--mesh skips cfcal dense, so its options mean nothing.')
    args.out.mkdir(parents=True, exist_ok=True)
    work = args.out.resolve()
    paths = Paths(work, _photos(args.photos, work, args.force), mesh_mode=args.mesh is not None)
    if args.mesh:
        args.mesh = args.mesh.resolve()
    log = Log(work / LOG)
    if args.start != 'detect':
        # Resumed: the photos detect read, re-saved by an earlier invocation when they were mixed sizes.
        log.harmonised = _harmonised_record(paths)
        if log.harmonised:
            paths.photos = paths.harmonised
    print(f'cfcal run: {", ".join(s for s in STEPS if order(args.start) <= order(s) <= order(args.until))} in {work}')
    state: dict = {}

    def solve() -> None:
        if log.camera is None:  # started at the solve: the camera was decided earlier, and is decided again the same way
            _choose_camera(args, paths, log, at_detect=False)
        _solve(args, paths, log, state.get('source') or (paths.intrinsics if args.profile else paths.detect))
    steps = {
        'detect': lambda: _detect(args, paths, log),
        'intrinsics': lambda: state.update(source=_intrinsics(args, paths, log)),
        'solve': solve,
        'dense': lambda: None if paths.mesh_mode else _dense(args, paths, log),
        'mesh-clean': lambda: _mesh_clean(args, paths, log),
        'validate': lambda: _validate(args, paths, log),
        'bundle': lambda: _bundle(args, paths, log),
        'markers': lambda: _markers(args, paths, log),
        'preview': lambda: _preview(args, paths, log),
        'report': lambda: _report(args, paths, log),
    }
    chain = [s for s in STEPS[order(args.start):order(args.until) + 1] if s not in AFTER]
    after = [s for s in STEPS[order(args.start):order(args.until) + 1] if s in AFTER]
    stopped: Stop | None = None
    try:
        for step in chain:
            steps[step]()
    except Stop as stop:
        stopped = stop
        log.stopped = {'step': stop.step, 'exit': stop.code, 'reason': stop.reason, 'next': stop.next}
        log.write()
        sys.stdout.flush()
        print(f'\ncfcal run: STOPPED at {stop.step}: {stop.reason}', file=sys.stderr)
        if stop.next:
            print(f'  next: {stop.next}', file=sys.stderr)
    # The preview and the report are written after a stop too: what there is to show, and the stop itself.
    after_failed: Stop | None = None
    for step in after:
        try:
            steps[step]()
        except Stop as stop:
            after_failed = after_failed or stop
            print(f'\ncfcal run: {stop.step} failed: {stop.reason}', file=sys.stderr)
    log.write()
    if log.markers:
        print(f'cfcal run: markers: {log.markers["headline"]}.', file=sys.stderr if stopped is not None else sys.stdout)
    if stopped is not None:
        if 'report' in after and (work / 'report.md').is_file():
            print(f'cfcal run: report: {work / "report.md"}', file=sys.stderr)
        return stopped.code
    if after_failed is not None:
        log.stopped = {'step': after_failed.step, 'exit': after_failed.code, 'reason': after_failed.reason,
                       'next': after_failed.next}
        log.write()
        return after_failed.code
    last = next(s for s in reversed(chain) if s != 'bundle' or args.name) if chain else args.until
    done = 'validation PASS' if chain and order(last) >= order('validate') else f'done through {args.until}'
    where = f'; validation report: {paths.report}' if chain and order(last) >= order('validate') else ''
    if last == 'bundle':
        where += f'; bundle: {args.bundle_out / args.name}.{{stl,calibration.json,validation.md}}'
    if 'report' in after:
        where += f'; report: {work / "report.md"}'
    print(f'\ncfcal run: {done}. Log: {work / LOG}{where}')
    return 0
