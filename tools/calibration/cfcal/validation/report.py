"""The short Markdown report `cfcal validate` writes next to the session, for humans and PRs (`<name>.validation.md`)."""
from __future__ import annotations

from cfcal.validation import REQUIRED, dimensions

ICON = {'pass': 'pass', 'fail': '**FAIL**', 'not_checked': '*not checked*'}
VERDICT = {
    'pass': 'PASS: every required check passed.',
    'fail': 'FAIL: at least one check failed. Do not use this mesh as measured.',
    'incomplete': 'INCOMPLETE: nothing failed, but a required check was not run. Not validated: do not use this mesh as measured.',
}


def _cell(text) -> str:
    return str(text).replace('|', '\\|').replace('\n', ' ')


def markdown(doc: dict, checks: list[dict], details: dict) -> str:
    session = doc.get('session') or {}
    title = session.get('title') or session.get('id') or 'calibration session'
    verdict = details['verdict']
    mesh = details['mesh']
    lines = [f'# Validation: {title}', '', f'**{VERDICT[verdict]}**', '', f'**{dimensions(checks)["message"]}**', '',
             f'- Mesh: `{mesh["file"]}`, {mesh["triangles"]} triangles, sha256 `{mesh["sha256"][:16]}…`',
             f'- Measured in: {details["meshFrame"]}',
             (f'- Session: `{session["id"]}`' if session.get('id') else
              '- Session: no id (the marker inventory has no `session` block; add one to name the session)')
             + '; written by cfcal validate (see the session’s provenance)', '']
    overrides = details['tolerances']['overrides']
    if overrides:
        lines += ['> **Tolerances overridden:** ' + ', '.join(f'`{k}` = {v:g}' for k, v in sorted(overrides.items()))
                  + '. Each check says whether that is looser than the default.', '']
    looser = [c['id'] for c in checks if 'LOOSER THAN THE DEFAULT' in c.get('message', '')]
    if looser:
        lines += ['> **Looser than the default tolerance:** ' + ', '.join(f'`{c}`' for c in looser)
                  + '. A pass there is weaker than the owner’s target (±0.3 mm under 50 mm, ±0.5 % overall).', '']
    lines += ['| Check | Status | Value | Tolerance | Unit | Required |', '| --- | --- | ---: | ---: | --- | --- |']
    for c in checks:
        lines.append(f'| `{c["id"]}` | {ICON[c["status"]]} | {c.get("value", "")} | {c.get("tolerance", "")} | {c.get("unit", "")} '
                     f'| {"yes" if c["id"] in details.get("required", REQUIRED) else "no"} |')
    lines += ['', '## What each result says', '']
    for c in checks:
        lines.append(f'- `{c["id"]}` ({c["status"]}): {_cell(c.get("message", ""))}')

    edges = (details.get('markerEdges') or {}).get('markers') or []
    if edges:
        lines += ['', '## Marker edges (triangulated in the mesh’s frame)', '',
                  '| Marker | Known (mm) | Views | Edges (mm) | Worst error (mm) |', '| --- | ---: | ---: | --- | ---: |']
        for r in sorted(edges, key=lambda r: -max(abs(e) for e in r['errorMm']))[:15]:
            lines.append(f'| {r["marker"]} | {r["knownMm"]} | {r["views"]} | {", ".join(str(e) for e in r["edgesMm"])} '
                         f'| {max(r["errorMm"], key=abs):+} |')
    held = (details.get('holdout') or {}).get('heldOut') or []
    if held:
        lines += ['', '## Held-out markers', '', '| Marker | Views | Error (mm) | Tolerance (mm) | From anchor (mm) | Solver σ (mm, a lower bound) |',
                  '| --- | ---: | ---: | ---: | ---: | ---: |']
        for r in held:
            lines.append(f'| {r["marker"]} | {r["views"]} | {r["errorMm"]} | {r["toleranceMm"]} | {r["distanceToAnchorMm"]} '
                         f'| {r.get("solverSigmaMmLowerBound", "–")} |')
    expect = (details.get('bbox') or {}).get('expect') or []
    if expect:
        lines += ['', '## Reference dimensions', '', '| Axis | Reference (mm) | Measured (mm) | Error (mm) | Tolerance (mm) |',
                  '| --- | ---: | ---: | ---: | ---: |']
        for e in expect:
            lines.append(f'| {e["axis"]} | {e["referenceMm"]:g} | {e["measuredMm"]} | {e["errorMm"]:+} | ±{e["toleranceMm"]}'
                         f'{" (looser than the default)" if e["looser"] else ""} |')

    lines += ['', '## Before using it', '',
              '- Use a mesh as measured only when the verdict is PASS. `not_checked` is never a pass.',
              '- The solver’s σ is a lower bound (#189: real errors sat 7–10 σ out); no result here rests on it.',
              '- The default tolerances are the owner’s target (#181): ±0.3 mm under 50 mm, ±0.5 % overall. They are never '
              'loosened silently; an override is listed above.',
              '- Dimensions from this mesh may be marked `measured` only from checks that passed (#193), and only along an '
              'axis whose `bbox-*` check passed against an independent reference: the scale checks alone never back one (#194).', '']
    return '\n'.join(lines)
