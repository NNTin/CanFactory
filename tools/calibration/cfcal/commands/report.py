"""cfcal report: report.md from a `cfcal run` work directory (README.md, "cfcal report"; #230).

It reads what the run left (run.json, detect.json, solve.json, dense/session.json, cleaned.json, validated.json, preview/) and
writes, in the order docs/calibration-workflow.md, "What to report to the user", asks for: the verdict and the checks table
(each check, status, value, tolerance), the camera and how it was chosen, the re-saved photos, the detect, solve, dense and
mesh-clean summaries, the warnings, the size (UNVERIFIED unless `bbox` passed), the previews linked relatively, and each
step's duration. `--compare OTHER` adds the other run's value and the change for every check and headline number.

It only reports: every judgement is the subcommands' (validate's verdict, the solve's issues). A run that stopped before
validate has no verdict, and the report says where and why it stopped; a validated.json left from an earlier invocation is
not read then. Nothing is published: the report stays in the work directory.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path

from cfcal.session import SessionError, read_session

NAME = 'report'
HELP = ('Write report.md from a cfcal run work directory: the verdict table, camera, detect/solve/dense/mesh-clean summaries, '
        'warnings, the size (UNVERIFIED unless bbox passed) and the previews; --compare adds a before/after column.')
STEPS = ('detect', 'intrinsics', 'solve', 'dense', 'mesh-clean', 'validate', 'bundle', 'preview', 'report')
VERDICTS = {'pass': 'PASS', 'fail': 'FAIL', 'incomplete': 'INCOMPLETE'}
PREVIEWS = (('mesh-cleaned.png', 'The cleaned mesh (object.stl) from four sides'),
            ('mesh-raw-near-object.png', 'The raw dense mesh near the object'),
            ('mesh-raw.png', 'The raw dense mesh'),
            ('detections.png', 'Marker detections (tight crops only): green used, orange rejected by the solve\'s χ² test, '
                               'red set aside in detect; c0 is ringed'))


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('work', type=Path, help='a cfcal run work directory')
    parser.add_argument('-o', '--out', type=Path, help='the report to write (default WORK/report.md)')
    parser.add_argument('--compare', type=Path, metavar='OTHER_WORK', help='another run\'s work directory: a before/after column')
    parser.add_argument('--title', help='the report\'s title (default: the session\'s title or id, else the work directory\'s name)')


# --- reading a work directory -----------------------------------------------------------------------------------------


def _session(path: Path) -> dict | None:
    try:
        return read_session(path) if path.is_file() else None
    except (OSError, SessionError, ValueError):
        return None


def _json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None
    except (OSError, ValueError):
        return None


def gather(work: Path) -> dict:
    """What a work directory holds, as the report needs it."""
    recon = work / 'dense' if (work / 'dense').is_dir() else work
    run = _json(work / 'run.json') or {}
    stopped = run.get('stopped')
    info: dict = {'work': work, 'recon': recon, 'run': run, 'stopped': stopped,
                  'detect': _session(work / 'detect.json'), 'intrinsics': _session(work / 'intrinsics.json'),
                  'solve': _session(work / 'solve.json'), 'dense': _session(work / 'dense' / 'session.json'),
                  'cleaned': _session(recon / 'cleaned.json'), 'validated': None, 'staleValidation': False}
    validated = _session(recon / 'validated.json')
    if validated is not None and stopped and stopped.get('step') in STEPS and STEPS.index(stopped['step']) < STEPS.index('validate'):
        info['staleValidation'] = True  # from an earlier invocation: this one stopped before validate
    else:
        info['validated'] = validated
    latest = next((d for d in (info['validated'], info['cleaned'], info['dense'], info['solve'], info['intrinsics'],
                               info['detect']) if d), None)
    info['latest'] = latest
    info['runExtension'] = ((latest or {}).get('extensions') or {}).get('cfcal.run') or {}
    return info


def verdict(info: dict) -> str:
    if info['validated']:
        return VERDICTS.get(info['validated'].get('extensions', {}).get('cfcal.validate', {}).get('verdict'), 'UNKNOWN')
    if info['stopped']:
        return f'STOPPED at {info["stopped"]["step"]}'
    return 'NOT VALIDATED'


def checks(info: dict) -> dict[str, dict]:
    return {c['id']: c for c in ((info['validated'] or {}).get('validation') or {}).get('checks', [])}


def camera(info: dict) -> tuple[str, list[str]]:
    """(the headline, the details): how the camera was chosen, and what the solve used."""
    choice = info['run'].get('camera') or info['runExtension'].get('camera')
    doc = info['solve'] or info['intrinsics'] or info['detect'] or {}
    cams = doc.get('cameras', [])
    sources = sorted({c.get('source') for c in cams})
    if sources and set(sources) <= {'exif-estimate', 'self'}:
        head = 'not calibrated: EXIF estimate' + (', self-calibrated in the solve' if 'self' in sources else '')
    elif 'board' in sources:
        head = 'calibrated (board)'
    elif 'profile' in sources:
        head = 'calibrated (profile ' + ', '.join(c['id'] for c in cams if c.get('source') == 'profile') + ')'
    elif sources:
        head = 'source ' + ', '.join(s for s in sources if s)
    else:
        head = 'unknown (no session with cameras)'
    lines = []
    if choice:
        lines.append(f'Chosen: {choice.get("how", "?")} → {choice.get("mode", "?")}: {choice.get("reason", "")}.')
    for c in cams:
        sd = c.get('stddev') or {}
        sigma = f' ± {sd["fx"]:.3g}' if isinstance(sd.get('fx'), (int, float)) else ''
        lines.append(f'`{c["id"]}` ({c.get("source")}): {c["width"]}×{c["height"]} px, fx {c["fx"]:.1f}{sigma}, fy {c["fy"]:.1f}, '
                     f'cx {c["cx"]:.1f}, cy {c["cy"]:.1f}, distortion {", ".join(f"{d:.3g}" for d in c.get("distortion", []))}')
    return head, lines


def numbers(info: dict) -> dict[str, float | str]:
    """Headline numbers, for the summaries and the comparison."""
    out: dict = {}
    if info['detect']:
        obs = info['detect'].get('observations', [])
        out['photos'] = len(info['detect'].get('images', []))
        out['observations detected'] = len(obs)
        out['observations used by detect'] = sum(bool(o.get('used')) for o in obs)
    if info['solve']:
        sol = info['solve'].get('solution') or {}
        obs = info['solve'].get('observations', [])
        out['components'] = len(sol.get('components', []))
        out['images posed'] = len(sol.get('cameraPoses', []))
        out['markers posed'] = len(sol.get('markerPoses', []))
        out['observations rejected (χ²)'] = sum('outlier' in o.get('flags', []) for o in obs)
        if (sol.get('residuals') or {}).get('rmsPx') is not None:
            out['corner RMS (px)'] = sol['residuals']['rmsPx']
    dense = ((info['dense'] or {}).get('extensions') or {}).get('cfcal.dense') or {}
    if dense:
        sparse = dense.get('sparse') or {}
        if 'registeredImages' in sparse:
            out['SfM registered'] = f'{sparse["registeredImages"]}/{sparse.get("images")}'
        if sparse.get('meanReprojectionErrorPx') is not None:
            out['SfM reprojection (px)'] = sparse['meanReprojectionErrorPx']
    mesh = ((info['cleaned'] or {}).get('reconstruction') or {}).get('mesh') or {}
    if mesh.get('triangles') is not None:
        out['cleaned triangles'] = mesh['triangles']
    out['run seconds'] = info['run'].get('seconds')
    return {k: v for k, v in out.items() if v is not None}


def _fmt(value) -> str:
    if isinstance(value, float):
        return f'{value:.6g}'
    return '' if value is None else str(value)


def _cell(text) -> str:
    return str(text).replace('|', '\\|').replace('\n', ' ')


def _change(a, b) -> str:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        d = a - b
        return f'{d:+.4g}' if d else 'same'
    return 'same' if a == b else ''


# --- the report -------------------------------------------------------------------------------------------------------


def markdown(info: dict, out: Path, other: dict | None = None, title: str | None = None) -> str:
    work = info['work']
    latest = info['latest'] or {}
    session = latest.get('session') or {}
    title = title or session.get('title') or session.get('id') or work.name
    v = verdict(info)
    lines = [f'# Calibration run: {title}', '', f'**Verdict: {v}**', '']
    if info['stopped']:
        s = info['stopped']
        lines += [f'> Stopped at **{s["step"]}** (exit {s.get("exit")}): {_cell(s.get("reason", ""))}'
                  + (f' Next: {_cell(s["next"])}' if s.get('next') else ''), '']
    if info['staleValidation']:
        lines += ['> A validated.json from an earlier invocation is in the work directory; this run stopped before validate, '
                  'so it is not reported.', '']
    dims = ((info['validated'] or {}).get('extensions', {}).get('cfcal.validate') or {}).get('dimensions') or {}
    if v == 'PASS':
        lines += ['Every required check passed. ' + (dims.get('message') or ''), '']
    elif v in ('FAIL', 'INCOMPLETE'):
        lines += ['Do not use the mesh as measured. ' + (dims.get('message') or ''), '']
    if other is not None:
        lines += [f'Compared with: `{other["work"]}` (verdict {verdict(other)}).', '']

    # The checks.
    table = checks(info)
    theirs = checks(other) if other else {}
    if table or theirs:
        lines += ['## Checks', '']
        head = '| Check | Status | Value | Tolerance | Unit |'
        rule = '| --- | --- | ---: | ---: | --- |'
        if other is not None:
            head += ' Before: status | Before: value | Change |'
            rule += ' --- | ---: | ---: |'
        lines += [head, rule]
        for cid in list(table) + [c for c in theirs if c not in table]:
            c = table.get(cid, {})
            row = (f'| `{cid}` | {c.get("status", "–")} | {_fmt(c.get("value"))} | {_fmt(c.get("tolerance"))} | '
                   f'{c.get("unit", "")} |')
            if other is not None:
                o = theirs.get(cid, {})
                row += f' {o.get("status", "–")} | {_fmt(o.get("value"))} | {_change(c.get("value"), o.get("value"))} |'
            lines.append(row)
        failed = [c for c in table.values() if c['status'] == 'fail']
        if failed:
            lines += ['', 'Failed:', ''] + [f'- `{c["id"]}`: {_cell(c.get("message", ""))}' for c in failed]
        lines.append('')
        report = info['recon'] / 'validated.validation.md'
        if report.is_file() and info['validated']:
            lines += [f'The full validation report: [{report.name}]({_rel(report, out)}).', '']

    # The camera.
    head, details = camera(info)
    lines += ['## Camera', '', f'**{head}**', ''] + [f'- {d}' for d in details]
    if other is not None:
        lines.append(f'- Before: {camera(other)[0]}')
    lines.append('')

    # The photos.
    harmonised = info['run'].get('harmonised') or info['runExtension'].get('harmonised')
    lines += ['## Photos', '']
    if harmonised and harmonised.get('harmonised'):
        w, h = harmonised['targetSize']
        lines.append(f'- **Re-saved**: {len(harmonised["resaved"])} photo(s) downscaled to {w}×{h} by the exact factor '
                     f'({harmonised["interpolation"]}, lossless PNG in the work directory; the originals untouched): '
                     + ', '.join(f'{r["file"]} ({r["fromSize"][0]}×{r["fromSize"][1]})' for r in harmonised['resaved'][:12])
                     + (' …' if len(harmonised['resaved']) > 12 else '') + '.')
    else:
        lines.append('- One image size: nothing was re-saved.')
    lines.append('')

    # Summaries, with the comparison.
    mine, before = numbers(info), numbers(other) if other else {}
    if mine or before:
        lines += ['## Summary', '']
        if other is not None:
            lines += ['| | This run | Before | Change |', '| --- | ---: | ---: | ---: |']
            for key in list(mine) + [k for k in before if k not in mine]:
                lines.append(f'| {key} | {_fmt(mine.get(key))} | {_fmt(before.get(key))} | {_change(mine.get(key), before.get(key))} |')
        else:
            lines += ['| | Value |', '| --- | ---: |'] + [f'| {k} | {_fmt(val)} |' for k, val in mine.items()]
        lines.append('')
    lines += _step_summaries(info)

    # Warnings.
    issues = ((info['latest'] or {}).get('solution') or {}).get('issues', [])
    warned = [i for i in issues if i.get('severity') in ('warning', 'error')]
    lines += ['## Warnings', '']
    if warned:
        counted = Counter(i['code'] for i in warned)
        shown = set()
        for i in warned:
            if i['code'] in shown:
                continue
            shown.add(i['code'])
            more = f' ({counted[i["code"]]} in all)' if counted[i['code']] > 1 else ''
            lines.append(f'- `{i["code"]}` ({i["severity"]}){more}: {_cell(i.get("message", ""))}')
    else:
        lines.append('- None from the solve or mesh-clean.')
    lines.append('')

    # The size.
    lines += ['## Size', '']
    bbox = ((info['validated'] or {}).get('extensions', {}).get('cfcal.validate') or {}).get('bbox') or {}
    status = table.get('bbox', {}).get('status')
    if bbox.get('sizeMm'):
        size = ' × '.join(f'{x:.1f}' for x in bbox['sizeMm'])
        if status == 'pass':
            lines.append(f'- {size} mm ({bbox.get("frame", "")} frame), **verified**: `bbox` passed against the reference '
                         'dimensions.')
        else:
            lines.append(f'- {size} mm ({bbox.get("frame", "")} frame): **UNVERIFIED** (`bbox` {status or "not run"}): an '
                         'estimate, not a measurement. ' + (dims.get('message') or ''))
    else:
        lines.append('- No size: the run did not reach validate. **UNVERIFIED.**')
    lines.append('')

    # Previews.
    shown = [(work / 'preview' / name, caption) for name, caption in PREVIEWS if (work / 'preview' / name).is_file()]
    if shown:
        lines += ['## Previews', '']
        for path, caption in shown:
            lines += [f'![{caption}]({_rel(path, out)})', '', f'*{caption}.*', '']

    # The steps.
    steps = info['run'].get('steps') or []
    if steps:
        lines += ['## Steps', '', '| Step | Exit | Started (UTC) | Seconds |', '| --- | ---: | --- | ---: |']
        for s in steps:
            lines.append(f'| {s["step"]} | {s.get("exit")} | {s.get("startedAt", "")} | {_fmt(s.get("seconds"))} |')
        if info['run'].get('seconds') is not None:
            lines.append(f'| **all** | | {info["run"].get("startedAt", "")} | {_fmt(info["run"]["seconds"])} |')
        lines.append('')
    lines += ['---', '', 'Written by `cfcal report` from the work directory. Every judgement above is the subcommands\' own; '
              'a PASS is needed before the mesh is used as measured, and a size is measured only when its `bbox-*` check '
              'passed. Nothing was published.', '']
    return '\n'.join(lines)


def _step_summaries(info: dict) -> list[str]:
    lines: list[str] = []
    if info['detect']:
        ext = info['detect'].get('extensions', {}).get('cfcal.detect', {})
        flags = Counter(f for o in ext.get('observations', []) for f in o.get('flags', []))
        used = sum(bool(o.get('used')) for o in info['detect'].get('observations', []))
        lines += ['## Detect', '', f'- {len(info["detect"].get("images", []))} photos, {len(info["detect"].get("observations", []))} '
                  f'observations, {used} used; cameras: ' + ', '.join(f'{c["id"]} ({c["width"]}×{c["height"]})'
                                                                       for c in info['detect'].get('cameras', [])) + '.']
        if flags:
            lines.append('- Flags: ' + ', '.join(f'{f} {n}' for f, n in flags.most_common()) + '.')
        lines.append('')
    if info['solve']:
        sol = info['solve'].get('solution') or {}
        res = sol.get('residuals') or {}
        rejected = sum('outlier' in o.get('flags', []) for o in info['solve'].get('observations', []))
        used = sum(bool(o.get('used')) for o in info['solve'].get('observations', []))
        lines += ['## Solve', '', f'- {len(sol.get("components", []))} component(s), {len(sol.get("cameraPoses", []))} images and '
                  f'{len(sol.get("markerPoses", []))} markers posed; {used} observations used, {rejected} rejected '
                  f'(χ²); corner RMS {_fmt(res.get("rmsPx"))} px (p95 {_fmt(res.get("p95Px"))}, max {_fmt(res.get("maxPx"))}).',
                  f'- Intrinsics refined in the solve: {"yes" if (sol.get("solver") or {}).get("refinedIntrinsics") else "no"}.', '']
    dense = ((info['dense'] or {}).get('extensions') or {}).get('cfcal.dense') or {}
    if dense:
        sparse, alignment = dense.get('sparse') or {}, (info['dense'].get('reconstruction') or {}).get('alignment') or {}
        runtime = (dense.get('runtime') or {}).get('totalSeconds')
        text = (f'- Mode {dense.get("mode")}; alignment {alignment.get("method")} (the dense log\'s RMS '
                f'{_fmt(alignment.get("rmsMm"))} mm over {alignment.get("count")}, a diagnostic: validate\'s `alignment` is the '
                'check)')
        if 'registeredImages' in sparse:
            text += (f'; SfM registered {sparse["registeredImages"]}/{sparse.get("images", "?")}, {sparse.get("points", "?")} '
                     f'points, reprojection {_fmt(sparse.get("meanReprojectionErrorPx"))} px')
        lines += ['## Dense', '', text + (f'; {runtime:.0f} s.' if isinstance(runtime, (int, float)) else '.'), '']
    if info['cleaned']:
        ops = (info['cleaned'].get('extensions', {}).get('cfcal.mesh-clean') or {}).get('operations', [])
        support = ((info['cleaned'].get('solution') or {}).get('gauge') or {}).get('support')
        lines += ['## Mesh-clean', ''] + [f'- {op["op"]}: {_cell(op.get("summary", ""))}' for op in ops]
        if support:
            lines.append(f'- Support plane fitted to the mesh: RMS {_fmt(support.get("rmsMm"))} mm, '
                         f'{_fmt(support.get("tiltFromWorldZDeg"))}° from world z, planar: {support.get("planar")}.')
        lines.append('')
    return lines


def _rel(path: Path, out: Path) -> str:
    return Path(os.path.relpath(path.resolve(), out.resolve().parent)).as_posix()


def run(args: argparse.Namespace, argv: list[str]) -> int:
    if not args.work.is_dir():
        raise FileNotFoundError(f'{args.work}: no such work directory.')
    if args.compare is not None and not args.compare.is_dir():
        raise FileNotFoundError(f'{args.compare}: no such work directory to compare with.')
    out = args.out or args.work / 'report.md'
    info = gather(args.work)
    other = gather(args.compare) if args.compare else None
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(markdown(info, out, other, args.title), encoding='utf-8')
    print(f'{out}: written (verdict {verdict(info)})')
    return 0
