"""cfcal validate: check sessions against the schema and the referential rules, as the browser does; with -o, validate a
reconstruction metrically and write validation.checks[] and a Markdown report (README.md, "cfcal validate")."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

from cfcal.commands.mesh_clean import _box
from cfcal.session import SessionError, append_provenance, extension_warnings, provenance_entry, read_session, write_session
from cfcal.validation import EXTENSION, HOLDOUT, Expect, Options, ValidateError, validate_reconstruction
from cfcal.validation.report import markdown
from cfcal.validation.tolerances import OVERRIDABLE, Tolerances

NAME = 'validate'
HELP = ('Validate calibration sessions or marker inventories (docs/calibration.md, "Validation"); with -o, validate a '
        'reconstruction metrically (validation.checks[] and a Markdown report, README.md "cfcal validate").')
#: Exit codes of the metric validation: 0 pass, 1 a check failed (or an invalid session), 2 bad arguments, 3 incomplete.
EXIT_INCOMPLETE = 3


def _expect(text: str) -> Expect:
    try:
        return Expect.parse(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _tolerance(text: str) -> tuple[str, float]:
    name, _, value = text.partition('=')
    try:
        number = float(value)
    except ValueError:
        number = float('nan')
    if name not in OVERRIDABLE or not np.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError(f'--tolerance ID=VALUE, ID one of {", ".join(OVERRIDABLE)}, VALUE ≥ 0 in the check’s unit')
    return name, number


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('files', nargs='+', type=Path, help='session JSON files (one with -o)')
    group = parser.add_argument_group('metric validation of a reconstruction (with -o)')
    group.add_argument('-o', '--out', type=Path, help='write the session with validation.checks[] here (may be the input)')
    group.add_argument('--report', type=Path, help='the Markdown report (default: <name>.validation.md beside --out)')
    group.add_argument('--mesh', type=Path, help='the STL to validate (default: reconstruction.mesh.file; must match its sha256)')
    group.add_argument('--model', type=Path, help='the dense model (a COLMAP text model: cameras.txt, images.txt) that '
                                                  'reconstruction.alignment.worldFromModel aligns: the cameras of the mesh’s frame')
    group.add_argument('--expect', type=_expect, action='append', default=[], metavar='AXIS=MM[±MM]',
                       help='a reference dimension of the object, e.g. x=34±0.3 (default tolerance: 0.3 mm under 50 mm, else '
                            '0.5 %%); repeat per axis')
    group.add_argument('--bbox-frame', choices=('world', 'support', 'upright'),
                       help='measure the size along the world axes, the support frame\'s (z the support plane\'s normal: the '
                            'default when mesh-clean fitted the plane, else world) or the smallest box upright on the support')
    group.add_argument('--holdout', type=int, default=HOLDOUT, help=f'markers to hold out, one re-solve each (default {HOLDOUT})')
    group.add_argument('--crop', type=_box, help='the region whose completeness counts: xmin,ymin,zmin,xmax,ymax,zmax (world mm)')
    group.add_argument('--support-z', type=float, help='the support plane (default 0 when the anchor is declared on the support)')
    group.add_argument('--tolerance', type=_tolerance, action='append', default=[], metavar='ID=VALUE',
                       help='override a default tolerance (recorded, and flagged when looser): ' + ', '.join(OVERRIDABLE))
    group.add_argument('--no-mesh-gate', action='store_true', help='skip CanFactory’s mesh gate (mesh-integrity: not_checked)')


def _report_path(out: Path) -> Path:
    name = out.name[:-5] if out.name.endswith('.json') else out.name
    for suffix in ('.calibration', '.session'):
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[:-len(suffix)]
    return out.parent / f'{name}.validation.md'


def run(args: argparse.Namespace, argv: list[str]) -> int:
    if args.out is None:
        given = [flag for flag, value in (('--report', args.report), ('--mesh', args.mesh), ('--model', args.model),
                                           ('--expect', args.expect), ('--crop', args.crop), ('--support-z', args.support_z),
                                           ('--tolerance', args.tolerance), ('--no-mesh-gate', args.no_mesh_gate),
                                           ('--bbox-frame', args.bbox_frame is not None), ('--holdout', args.holdout != HOLDOUT))
                 if value not in (None, [], False)]
        if given:
            print(f'cfcal validate: {", ".join(given)} need -o (the metric validation); without it only the schema is checked.',
                  file=sys.stderr)
            return 2
        return _schema(args)
    if len(args.files) != 1:
        print('cfcal validate -o: give exactly one session.', file=sys.stderr)
        return 2
    if args.holdout < 0:
        print('cfcal validate: --holdout cannot be negative.', file=sys.stderr)
        return 2
    source = args.files[0]
    doc = read_session(source)
    options = Options(mesh=args.mesh, model=args.model, expect=args.expect, bbox_frame=args.bbox_frame, holdout=args.holdout,
                      crop=args.crop, support_z=args.support_z, tolerances=Tolerances(dict(args.tolerance)),
                      mesh_gate=not args.no_mesh_gate)
    try:
        result = validate_reconstruction(doc, source.resolve().parent, options)
    except ValidateError as error:
        print(f'cfcal validate: {error}', file=sys.stderr)
        return 2
    # Both outputs' directories must exist before either is written: never a session without its report.
    report = args.report or _report_path(args.out)
    for target, flag in ((args.out, '-o'), (report, '--report')):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            print(f'cfcal validate: {flag} {target}: cannot create its directory ({error.strerror}).', file=sys.stderr)
            return 2
        if target.is_dir():
            print(f'cfcal validate: {flag} {target} is a directory; give a file.', file=sys.stderr)
            return 2
    doc['validation'] = {'checks': result.checks}
    doc.setdefault('extensions', {})[EXTENSION] = result.details
    counts = {s: sum(c['status'] == s for c in result.checks) for s in ('pass', 'fail', 'not_checked')}
    append_provenance(doc, provenance_entry('validate', argv, notes=f'verdict {result.verdict}: {counts["pass"]} pass, '
                                                                    f'{counts["fail"]} fail, {counts["not_checked"]} not checked'))
    write_session(args.out, doc)
    report.write_text(markdown(doc, result.checks, result.details), encoding='utf-8')
    width = max(len(c['id']) for c in result.checks)
    for c in result.checks:
        value = f"{c['value']:g} {c.get('unit', '')}".strip() if 'value' in c else ''
        limit = f" (tolerance {c['tolerance']:g})" if 'tolerance' in c else ''
        print(f"  {c['id']:<{width}}  {c['status']:<11}  {value}{limit}")
    print(f'{args.out}: verdict {result.verdict.upper()}; report {report}')
    print(f'  {result.details["dimensions"]["message"]}')
    return {'pass': 0, 'fail': 1}.get(result.verdict, EXIT_INCOMPLETE)


def _schema(args: argparse.Namespace) -> int:
    failed = 0
    for path in args.files:
        try:
            doc = read_session(path)
        except SessionError as error:
            print(error, file=sys.stderr)
            failed += 1
            continue
        for warning in extension_warnings(doc):
            print(f'{path}: warning: {warning}', file=sys.stderr)
        print(f'{path}: valid {doc["kind"]}')
    return 1 if failed else 0
