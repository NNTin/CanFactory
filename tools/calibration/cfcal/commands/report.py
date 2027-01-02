"""cfcal report: report.md from a `cfcal run` work directory (README.md, "cfcal report"; #230).

It reads what the run left (run.json, detect.json, solve.json, dense/session.json, cleaned.json, validated.json, preview/) and
writes, in the order docs/calibration-workflow.md, "What to report to the user", asks for: the verdict and the checks table
(each check, status, value, tolerance), the camera and how it was chosen, the re-saved photos, the detect, solve, dense and
mesh-clean summaries, the warnings, the markers to reprint (#235), the size (UNVERIFIED unless `bbox` passed), the previews linked relatively, and each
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
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cfcal.session import SessionError, read_session

NAME = 'report'
HELP = ('Write report.md from a cfcal run work directory: the verdict table, camera, detect/solve/dense/mesh-clean summaries, '
        'warnings, the size (UNVERIFIED unless bbox passed) and the previews; --compare adds a before/after column.')
STEPS = ('detect', 'intrinsics', 'solve', 'dense', 'mesh-clean', 'validate', 'bundle', 'markers', 'preview', 'report')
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


def stale(work: Path, run: dict, path: Path, step: str) -> bool:
    """Whether `path`, the output of `step`, is left from an earlier invocation after this one stopped: the stop came at or
    before `step`, and the file is older than this invocation's start. Outputs of the steps before the stop are kept (a
    resumed run reads them); so is anything the stop step itself wrote (validate writes its FAIL, detect its session)."""
    stopped = (run or {}).get('stopped') or {}
    started = (run or {}).get('startedAt')
    if not stopped.get('step') in STEPS or step not in STEPS or STEPS.index(step) < STEPS.index(stopped['step']):
        return False
    if not path.exists():
        return False
    try:
        import datetime as dt
        start = dt.datetime.fromisoformat(started.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return True  # a stop with no start time: nothing at or after it can be vouched for
    return path.stat().st_mtime < start - 0.001


#: Each output the report reads, and the step that writes it.
OUTPUTS = (('detect', 'detect.json', 'detect'), ('intrinsics', 'intrinsics.json', 'intrinsics'), ('solve', 'solve.json', 'solve'),
           ('dense', 'dense/session.json', 'dense'), ('cleaned', 'RECON/cleaned.json', 'mesh-clean'),
           ('validated', 'RECON/validated.json', 'validate'))


def gather(work: Path) -> dict:
    """What a work directory holds, as the report needs it. After a stop, an output of the stop step or a later one that is
    older than this invocation is left out and named in `stale`: it is not this run's."""
    recon = work / 'dense' if (work / 'dense').is_dir() else work
    run = _json(work / 'run.json') or {}
    info: dict = {'work': work, 'recon': recon, 'run': run, 'stopped': run.get('stopped'), 'stale': []}
    for key, name, step in OUTPUTS:
        path = recon / name[len('RECON/'):] if name.startswith('RECON/') else work / name
        if stale(work, run, path, step):
            info[key] = None
            info['stale'].append(path.relative_to(work).as_posix())
        else:
            info[key] = _session(path)
    info['staleValidation'] = any(n.endswith('validated.json') for n in info['stale'])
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


def _pre_solve(info: dict, choice: dict | None) -> dict | None:
    """The session the solve read its cameras from: intrinsics.json when a profile was applied, else detect.json."""
    if choice is not None:
        return info['intrinsics'] if choice.get('mode') == 'profile' else info['detect']
    return info['intrinsics'] or info['detect']


def camera(info: dict) -> tuple[str, list[str]]:
    """(the headline, the details): whether the camera is calibrated, how it was chosen, and what the solve made of it.

    Calibrated or not comes from the cameras **before** the solve (or the recorded choice): the solve rewrites every camera it
    refines to `source: self`, whatever it started from (a profile refined with --refine-intrinsics is still calibrated).
    `self` in the solve only adds "refined in the solve"."""
    choice = info['run'].get('camera') or info['runExtension'].get('camera')
    before = (_pre_solve(info, choice) or {}).get('cameras', [])
    sources = sorted({c.get('source') for c in before if c.get('source')})
    solved = (info['solve'] or {}).get('cameras', [])
    refined = any(c.get('source') == 'self' for c in solved)
    cams = solved or before
    if not sources and choice and choice.get('calibrated') is not None:
        sources = ['exif-estimate'] if choice['calibrated'] is False else [choice.get('mode', 'calibrated')]
    if sources and set(sources) <= {'exif-estimate'}:
        head = 'not calibrated: EXIF estimate'
    elif 'board' in sources:
        head = 'calibrated (board)'
    elif 'profile' in sources:
        head = 'calibrated (profile ' + ', '.join(c['id'] for c in before if c.get('source') == 'profile') + ')'
    elif sources:
        head = 'source ' + ', '.join(sources)
    elif refined:
        head = 'self-calibrated in the solve, from a camera of unknown origin'
    else:
        head = 'unknown (no session with cameras)'
    if refined and sources:
        head += ', self-calibrated in the solve' if set(sources) <= {'exif-estimate'} else ', refined in the solve'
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


@dataclass
class Context:
    """What every section reads: this run, the report's path (links are relative to it) and the run compared with."""
    info: dict
    out: Path
    other: dict | None = None
    title: str | None = None

    @property
    def dims(self) -> dict:
        return ((self.info['validated'] or {}).get('extensions', {}).get('cfcal.validate') or {}).get('dimensions') or {}


def _head(ctx: Context) -> list[str]:
    info, other = ctx.info, ctx.other
    latest = info['latest'] or {}
    session = latest.get('session') or {}
    title = ctx.title or session.get('title') or session.get('id') or info['work'].name
    v = verdict(info)
    lines = [f'# Calibration run: {title}', '', f'**Verdict: {v}**', '']
    if info['stopped']:
        s = info['stopped']
        lines += [f'> Stopped at **{s["step"]}** (exit {s.get("exit")}): {_cell(s.get("reason", ""))}'
                  + (f' Next: {_cell(s["next"])}' if s.get('next') else ''), '']
    if info['stale']:
        lines += ['> Left from an earlier invocation, and not reported: ' + ', '.join(f'`{n}`' for n in info['stale'])
                  + f'. This run stopped at {info["stopped"]["step"]}, before it could write them again.', '']
    if v == 'PASS':
        lines += ['Every required check passed. ' + (ctx.dims.get('message') or ''), '']
    elif v in ('FAIL', 'INCOMPLETE'):
        lines += ['Do not use the mesh as measured. ' + (ctx.dims.get('message') or ''), '']
    if other is not None:
        lines += [f'Compared with: `{other["work"]}` (verdict {verdict(other)}).', '']
    return lines


def _checks(ctx: Context) -> list[str]:
    info, other = ctx.info, ctx.other
    table = checks(info)
    theirs = checks(other) if other else {}
    if not (table or theirs):
        return []
    lines = ['## Checks', '']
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
        lines += [f'The full validation report: [{report.name}]({_rel(report, ctx.out)}).', '']
    return lines


def _camera(ctx: Context) -> list[str]:
    head, details = camera(ctx.info)
    lines = ['## Camera', '', f'**{head}**', ''] + [f'- {d}' for d in details]
    if ctx.other is not None:
        lines.append(f'- Before: {camera(ctx.other)[0]}')
    return lines + ['']


def _photos(ctx: Context) -> list[str]:
    info = ctx.info
    harmonised = info['run'].get('harmonised') or info['runExtension'].get('harmonised')
    lines = ['## Photos', '']
    if harmonised and harmonised.get('harmonised'):
        w, h = harmonised['targetSize']
        lines.append(f'- **Re-saved**: {len(harmonised["resaved"])} photo(s) downscaled to {w}×{h} by the exact factor '
                     f'({harmonised["interpolation"]}, lossless PNG in the work directory; the originals untouched): '
                     + ', '.join(f'{r["file"]} ({r["fromSize"][0]}×{r["fromSize"][1]})' for r in harmonised['resaved'][:12])
                     + (' …' if len(harmonised['resaved']) > 12 else '') + '.')
    else:
        lines.append('- One image size: nothing was re-saved.')
    return lines + ['']


def _summary(ctx: Context) -> list[str]:
    mine, before = numbers(ctx.info), numbers(ctx.other) if ctx.other else {}
    if not (mine or before):
        return []
    lines = ['## Summary', '']
    if ctx.other is not None:
        lines += ['| | This run | Before | Change |', '| --- | ---: | ---: | ---: |']
        for key in list(mine) + [k for k in before if k not in mine]:
            lines.append(f'| {key} | {_fmt(mine.get(key))} | {_fmt(before.get(key))} | {_change(mine.get(key), before.get(key))} |')
    else:
        lines += ['| | Value |', '| --- | ---: |'] + [f'| {k} | {_fmt(val)} |' for k, val in mine.items()]
    return lines + ['']


def cleanup_signs(info: dict) -> list[str]:
    """Why the cleaned mesh may still hold the support, or its footprint be open: mesh-clean's own records and validate's
    mesh-integrity. Empty when nothing says so."""
    cleaned = info['cleaned']
    if not cleaned:
        return []
    signs = []
    solve_codes = {i.get('code') for i in ((info['solve'] or {}).get('solution') or {}).get('issues', [])}
    for issue in (cleaned.get('solution') or {}).get('issues', []):
        if issue.get('severity') in ('warning', 'error') and issue.get('code') not in solve_codes:
            signs.append(f'mesh-clean warned `{issue["code"]}`: {_cell(issue.get("message", ""))}')
    for op in (cleaned.get('extensions', {}).get('cfcal.mesh-clean') or {}).get('operations', []):
        if op.get('op') == 'fill-holes' and (op.get('leftOpen') or op.get('strayBoundaryEdges')):
            signs.append(f'fill-holes left {len(op.get("leftOpen") or [])} hole(s) open'
                         + (f' (largest {max(op["leftOpen"]):g} mm of perimeter)' if op.get('leftOpen') else '')
                         + (f' and {op["strayBoundaryEdges"]} boundary edges that are not simple loops'
                            if op.get('strayBoundaryEdges') else ''))
        if op.get('op') == 'remove-skirt' and str(op.get('summary', '')).startswith('no base edge'):
            signs.append('remove-skirt found no base edge: the surface may run on into the support')
    integrity = checks(info).get('mesh-integrity', {})
    if integrity.get('status') == 'fail':
        signs.append(f'`mesh-integrity` failed: {_cell(integrity.get("message", ""))}')
    return signs


def _cleanup(ctx: Context) -> list[str]:
    """When mesh-clean kept the support or left the footprint open (a soft support such as a carpet), the manual path: a crop
    box, or a hand-edited mesh, both validated exactly as before. Never a dead end, and never a looser tolerance."""
    signs = cleanup_signs(ctx.info)
    if not signs:
        return []
    work = ctx.info['work']
    recon = ctx.info['recon']
    bbox = (((ctx.info['cleaned'] or {}).get('reconstruction') or {}).get('mesh') or {}).get('bboxMm') or {}
    box = ''
    if bbox.get('min') and bbox.get('max'):
        box = (' The cleaned mesh spans ' + ', '.join(f'{a:g}' for a in bbox['min']) + ' … '
               + ', '.join(f'{a:g}' for a in bbox['max']) + ' mm (world): start the box from the object inside that.')
    lines = ['## Mesh cleanup', '', 'mesh-clean may have kept part of the support, or left the footprint open:', '']
    lines += [f'- {s}' for s in signs]
    lines += ['', 'On a soft support (a carpet, a cloth) this is expected, and **manual cleanup is an accepted path**; the checks '
              'then judge the result exactly as before, with the same tolerances:', '',
              '1. **A crop box** round the object (world mm), from the previews or the mesh: re-run from mesh-clean, '
              f'`cfcal run PHOTOS --inventory INV -o {work} --from mesh-clean --force --crop=XMIN,YMIN,ZMIN,XMAX,YMAX,ZMAX`.'
              + box,
              f'2. **A hand-edited mesh**: edit a copy of `{recon / "mesh.stl"}` in a mesh editor without moving or scaling '
              'it (the world frame, mm), then clean it and validate: '
              f'`cfcal mesh-clean {recon / "session.json"} -o {recon / "cleaned.json"} --stl {recon / "object.stl"} '
              '--mesh EDITED.stl --remove-markers --remove-support --remove-skirt --cap-support`, then '
              f'`cfcal run PHOTOS --inventory INV -o {work} --from validate`.', '',
              'Say in the report which was done. A hard support (a table, a board) under the object avoids it next time.', '']
    return lines


def _warnings(ctx: Context) -> list[str]:
    issues = ((ctx.info['latest'] or {}).get('solution') or {}).get('issues', [])
    warned = [i for i in issues if i.get('severity') in ('warning', 'error')]
    lines = ['## Warnings', '']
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
    return lines + ['']


def _size(ctx: Context) -> list[str]:
    lines = ['## Size', '']
    bbox = ((ctx.info['validated'] or {}).get('extensions', {}).get('cfcal.validate') or {}).get('bbox') or {}
    status = checks(ctx.info).get('bbox', {}).get('status')
    if bbox.get('sizeMm'):
        size = ' × '.join(f'{x:.1f}' for x in bbox['sizeMm'])
        if status == 'pass':
            lines.append(f'- {size} mm ({bbox.get("frame", "")} frame), **verified**: `bbox` passed against the reference '
                         'dimensions.')
        else:
            lines.append(f'- {size} mm ({bbox.get("frame", "")} frame): **UNVERIFIED** (`bbox` {status or "not run"}): an '
                         'estimate, not a measurement. ' + (ctx.dims.get('message') or ''))
    else:
        lines.append('- No size: the run did not reach validate. **UNVERIFIED.**')
    return lines + ['']


def _previews(ctx: Context) -> list[str]:
    work = ctx.info['work']
    shown = [(work / 'preview' / name, caption) for name, caption in PREVIEWS if (work / 'preview' / name).is_file()]
    if not shown:
        return []
    lines = ['## Previews', '']
    for path, caption in shown:
        lines += [f'![{caption}]({_rel(path, ctx.out)})', '', f'*{caption}.*', '']
    return lines


def _steps(ctx: Context) -> list[str]:
    run = ctx.info['run']
    steps = run.get('steps') or []
    if not steps:
        return []
    lines = ['## Steps', '', '| Step | Exit | Started (UTC) | Seconds |', '| --- | ---: | --- | ---: |']
    for s in steps:
        lines.append(f'| {s["step"]} | {s.get("exit")} | {s.get("startedAt", "")} | {_fmt(s.get("seconds"))} |')
    if run.get('seconds') is not None:
        lines.append(f'| **all** | | {run.get("startedAt", "")} | {_fmt(run["seconds"])} |')
    return lines + ['']


def _footer(ctx: Context) -> list[str]:
    return ['---', '', 'Written by `cfcal report` from the work directory. Every judgement above is the subcommands\' own; '
            'a PASS is needed before the mesh is used as measured, and a size is measured only when its `bbox-*` check '
            'passed. Nothing was published.', '']


#: The report's sections, in order: (name, function of the Context → Markdown lines, [] to leave it out). A later section
#: is added with `add_section` at its place, as #235's "Markers to reprint" (the per-tag ok / watch / reprint summary) is
#: after 'warnings' below; nothing else changes.
SECTIONS: list[tuple[str, Callable[[Context], list[str]]]] = [
    ('head', _head), ('checks', _checks), ('camera', _camera), ('photos', _photos), ('summary', _summary),
    ('steps-summaries', lambda ctx: _step_summaries(ctx.info)), ('cleanup', _cleanup), ('warnings', _warnings),
    ('size', _size), ('previews', _previews), ('steps', _steps), ('footer', _footer),
]


def add_section(name: str, function: Callable[[Context], list[str]], after: str) -> None:
    """Put a section into the report after the section `after` (replacing one of the same name)."""
    SECTIONS[:] = [s for s in SECTIONS if s[0] != name]
    index = next(k for k, (n, _) in enumerate(SECTIONS) if n == after)
    SECTIONS.insert(index + 1, (name, function))


def marker_summary(info: dict) -> dict | None:
    """The per-tag summary (#235) of this run's solve.json (else detect.json), always worked out from that session itself.
    A stored extensions["cfcal.markers"] is only a copy, and may describe an earlier stage (a detect-only summary carried into
    a later solve), so it is never read here; `summarise` is pure and cheap."""
    from cfcal import markerhealth
    for key in ('solve', 'detect'):
        doc = info.get(key)
        if doc and doc.get('observations'):
            return markerhealth.summarise(doc)
    return None


def _markers(ctx: Context) -> list[str]:
    from cfcal import markerhealth
    summary = marker_summary(ctx.info)
    return markerhealth.markdown(summary) if summary else []


add_section('markers', _markers, after='warnings')


def markdown(info: dict, out: Path, other: dict | None = None, title: str | None = None) -> str:
    ctx = Context(info, out, other, title)
    lines: list[str] = []
    for _, section in SECTIONS:
        lines += section(ctx)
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
