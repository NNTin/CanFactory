"""cfcal bundle: the reconstruction bundle an agent commits for a validated session (README.md, "cfcal bundle").

Three files, side by side, in the part's `references/` (or the model's `reference/`) directory:

- `<name>.stl`: the validated mesh, byte for byte (its sha256 is the session's `reconstruction.mesh.sha256`);
- `<name>.calibration.json`: the session reduced to markers, cameras, images (metadata, no photos), solution, reconstruction and
  validation, with `extensions["cfcal.validate"]` and the provenance; the per-image observations and every other extension
  (the bulky part) are dropped;
- `<name>.validation.md`: `cfcal validate`'s report, written again from the stored checks for the bundle's file names.

Only a session whose verdict is PASS is bundled: a failed or incomplete validation never becomes a source of measured
dimensions (docs/adding-parts.md, "Measured dimensions").
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from cfcal import meshes
from cfcal.session import SessionError, append_provenance, dumps, provenance_entry, read_session, write_session
from cfcal.validation import dimensions, required_checks, verdict
from cfcal.validation.report import markdown

NAME = 'bundle'
HELP = ('Write the reconstruction bundle of a validated session (verdict PASS): <name>.stl, a reduced <name>.calibration.json '
        'without the observations, and <name>.validation.md (README.md, "cfcal bundle").')
VALIDATE = 'cfcal.validate'
#: The top-level sections a bundle keeps, in order. `observations` is the one dropped; `extensions` keeps only cfcal.validate.
KEEP = ('schemaVersion', 'kind', 'conventions', 'units', 'session', 'markers', 'cameras', 'images', 'solution', 'reconstruction',
        'validation', 'provenance')
SLUG = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('session', type=Path, help='a session validated by cfcal validate -o, verdict PASS')
    parser.add_argument('--name', required=True, help='the bundle’s base name, usually the part id (lowercase, hyphens)')
    parser.add_argument('--out', type=Path, required=True, help='the directory to write to, e.g. parts/everyday-objects/references')
    parser.add_argument('--force', action='store_true', help='replace an existing bundle of that name')


def reduce(doc: dict, name: str) -> tuple[dict, dict]:
    """The bundle's session and the `cfcal.validate` details, with the mesh renamed to `<name>.stl`."""
    details = dict((doc.get('extensions') or {})[VALIDATE])
    reduced = {key: doc[key] for key in KEEP if key in doc}
    reduced['reconstruction'] = dict(doc['reconstruction'])
    reduced['reconstruction']['mesh'] = {**doc['reconstruction']['mesh'], 'file': f'{name}.stl'}
    details['mesh'] = {**details.get('mesh', {}), 'file': f'{name}.stl'}
    # Recomputed from the checks, not taken as recorded: what a measured dimension may cite (measured.ts enforces it).
    details['dimensions'] = dimensions(doc['validation']['checks'])
    reduced['extensions'] = {VALIDATE: details}
    dropped = sorted(k for k in (doc.get('extensions') or {}) if k != VALIDATE)
    notes = (f'Reconstruction bundle {name}: dropped {len(doc.get("observations") or [])} observations'
             + (f' and the extensions {", ".join(dropped)}' if dropped else '') + '.')
    append_provenance(reduced, provenance_entry('bundle', ['--name', name], notes=notes))
    return reduced, details


def run(args: argparse.Namespace, argv: list[str]) -> int:
    if not SLUG.match(args.name) or len(args.name) > 64:
        print('cfcal bundle: --name is lowercase letters, digits and single hyphens, e.g. the part id.', file=sys.stderr)
        return 2
    try:
        doc = read_session(args.session)
    except SessionError as error:
        print(f'cfcal bundle: {error}', file=sys.stderr)
        return 1
    checks = (doc.get('validation') or {}).get('checks')
    details = (doc.get('extensions') or {}).get(VALIDATE)
    mesh = (doc.get('reconstruction') or {}).get('mesh')
    if not checks or not details or not mesh:
        print('cfcal bundle: the session has no metric validation (validation.checks and extensions["cfcal.validate"]) or no '
              'reconstruction.mesh: run cfcal validate -o first.', file=sys.stderr)
        return 1
    # The verdict again from the checks, not only as recorded: a session edited after validate must not slip through.
    required = required_checks(doc)
    result = verdict(checks, required)
    if result != 'pass' or details.get('verdict') != 'pass':
        status = {c['id']: c['status'] for c in checks}
        missing = [r for r in required if status.get(r) != 'pass']
        print(f'cfcal bundle: the verdict is {result.upper()}, not PASS; only a validated reconstruction is bundled. '
              f'Not passed: {", ".join(f"{r} ({status.get(r, "absent")})" for r in missing) or "none required"}; '
              f'failed: {", ".join(k for k, s in status.items() if s == "fail") or "none"}.', file=sys.stderr)
        return 1
    source = args.session.resolve().parent / mesh['file']
    try:
        data = source.read_bytes()
    except OSError as error:
        print(f'cfcal bundle: {error}', file=sys.stderr)
        return 2
    if not mesh.get('sha256') or meshes.sha256(data) != mesh['sha256']:
        print(f'cfcal bundle: {source} is not the mesh the session validated (reconstruction.mesh.sha256).', file=sys.stderr)
        return 2

    out = args.out
    files = [out / f'{args.name}{suffix}' for suffix in ('.stl', '.calibration.json', '.validation.md')]
    if not args.force and any(f.exists() for f in files):
        print(f'cfcal bundle: {out} already holds a bundle named {args.name}; --force replaces it.', file=sys.stderr)
        return 2
    reduced, reduced_details = reduce(doc, args.name)
    out.mkdir(parents=True, exist_ok=True)
    files[0].write_bytes(data)
    write_session(files[1], reduced)
    files[2].write_text(markdown(reduced, checks, reduced_details), encoding='utf-8')
    for f in files:
        print(f'{f}: {f.stat().st_size} bytes')
    status = reduced_details['dimensions']
    if status['unverifiedAxes']:
        print(f'cfcal bundle: {status["message"]} A part citing this bundle may mark measured only dimensions along '
              f'{", ".join(status["axes"]) or "no axis"}; packages/contracts/src/parts/measured.ts refuses the rest.', file=sys.stderr)
    size = len(dumps(reduced).encode('utf-8'))
    if size > 1_000_000:
        print(f'cfcal bundle: the reduced session is {size / 1e6:.1f} MB; check what extensions["cfcal.validate"] holds before '
              'committing it.', file=sys.stderr)
    return 0
