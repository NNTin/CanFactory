"""Which printed markers to reprint, replace or watch (#235; README.md, "cfcal markers").

A per-tag summary of what detect and the solve already recorded about every marker of a session, so that the user does not have
to assemble it from detect's summary, the solve's extensions and its issues: for each marker its id, family, size and card;
how often it was detected, used, rejected (χ²) and set aside in detect, with the reasons; its typical size in the photos (px);
its scale factor and its card's twist. Each marker gets a verdict, **ok**, **watch** or **reprint** (reprint or replace), with
the reasons and a concrete action that names the marker's id and size, so that it can be printed again from the Calibration
page (it prints by tag ID and size) — the summary lists them per size, with a link that fills in the page's generator.

It judges nothing new. **reprint** comes from a flag or a warning the tools already raise, with their own thresholds (read from
the session: extensions["cfcal.detect"].thresholds and extensions["cfcal.solve"].settings):

- `marker-scale` (the solve: the views suggest a size off by more than scaleTolerance, 0.5 %, and scaleSigmas σ);
- `card-not-flat` (the solve: a twist over cardWarnRel, 1 %, of the edge and cardWarnSigmas σ);
- `duplicate-marker-id` (the solve: two physical markers share the id);
- detect's "none used": a marker detected but set aside in every photo, for the print's sake (`occluded`: its code or white
  ring does not fit; `hamming`: more corrected bits than maxHammingUsed);
- most (more than half, and at least MIN_COUNT) of its detections set aside for the print's sake, flagged `small` (under
  smallEdgePx), or of its views rejected by the solve's χ² test — unless the solve's `outliers-correlated` warning says the
  rejections follow the camera's intrinsics, when reprinting would not help: that is **watch**, with the camera advice.

**watch** needs thresholds of its own. They are this summary's, advisory only: no check, gate or tolerance uses them, and none
is changed (docs/calibration-workflow.md, "Markers to reprint"):

- WATCH_FRACTION (0.8) of a tolerance: a scale off by more than 0.8 × scaleTolerance (0.4 %), or a twist over 0.8 ×
  cardWarnRel of the edge, and in both cases beyond the same number of σ as the flag — close to the limit, not over it;
- WATCH_SET_ASIDE_SHARE (a quarter) of its detections set aside for the print's sake;
- a χ² rejection rate the solve's outliers-correlated test would call concentrated: CORRELATION_RATIO (2) × the other tags'
  rate and CORRELATION_EXCESS (10 points) more;
- SMALL_WATCH_FACTOR (2) × smallEdgePx: a median edge under 40 px across. The remedy is a larger print or closer photos;
- the solve's `marker-single-view` warning (photograph it from another angle: nothing to reprint).

A share counts only with MIN_COUNT (3) affected photos or more. Markers go at any height and angle, rigid and stationary: no
action here says to lay a marker flat.
"""
from __future__ import annotations

import statistics
import urllib.parse
from collections import Counter, defaultdict

from cfcal.detect.quality import THRESHOLDS as DETECT_THRESHOLDS
from cfcal.markers import marker_key
from cfcal.solve import (CARD_WARN_REL, CARD_WARN_SIGMAS, CORRELATION_EXCESS, CORRELATION_RATIO, SCALE_SIGMAS,
                         SCALE_TOLERANCE)

EXTENSION = 'cfcal.markers'
#: The summary's own thresholds for **watch** (advisory; no check uses them).
WATCH_FRACTION = 0.8
WATCH_SET_ASIDE_SHARE = 0.25
SMALL_WATCH_FACTOR = 2.0
#: **reprint** on a share: more than this of its detections (or of its views in the solve).
REPRINT_SHARE = 0.5
#: A share counts only with at least this many affected photos.
MIN_COUNT = 3
#: The Calibration page (it prints tag36h11 by ID and size); `?ids=…&size=…` fills in its generator.
CALIBRATION_PAGE = 'https://canfactory.nntin.xyz/#/calibration'
#: Set-aside reasons that are the print's fault (a new print helps); the others are the photo's.
PRINT_REASONS = ('occluded', 'hamming')
VERDICTS = ('ok', 'watch', 'reprint')
LABELS = {'ok': 'ok', 'watch': 'watch', 'reprint': 'reprint / replace'}


def format_ids(ids: list[int]) -> str:
    """Ids as the Calibration page's "Tag IDs" field reads them, runs as ranges: [1, 2, 3, 6] → "1-3, 6"."""
    ids = sorted(set(ids))
    parts, k = [], 0
    while k < len(ids):
        j = k
        while j + 1 < len(ids) and ids[j + 1] == ids[j] + 1:
            j += 1
        parts.append(f'{ids[k]}-{ids[j]}' if j > k else str(ids[k]))
        k = j + 1
    return ', '.join(parts)


def print_link(ids: list[int], size_mm: float) -> str:
    """The Calibration page with its generator filled in with these ids at this size."""
    query = urllib.parse.urlencode({'section': 'print-markers', 'ids': format_ids(ids), 'size': f'{size_mm:g}'})
    return f'{CALIBRATION_PAGE}?{query}'


def _pct(x: float) -> str:
    return f'{x * 100:+.2f} %'


def _share(n: int, d: int) -> str:
    return f'{n} of {d}'


def summarise(doc: dict) -> dict:
    """The per-marker summary of a session (detect's, the solve's or a later one that carries them): extensions["cfcal.markers"]."""
    ext = doc.get('extensions') or {}
    det = ext.get('cfcal.detect') or {}
    sol = ext.get('cfcal.solve')
    solved = sol is not None and doc.get('solution') is not None
    thresholds = {**DETECT_THRESHOLDS, **(det.get('thresholds') or {})}
    settings = (sol or {}).get('settings') or {}
    scale_tol = settings.get('scaleTolerance', SCALE_TOLERANCE)
    scale_sigmas = settings.get('scaleSigmas', SCALE_SIGMAS)
    card_rel = settings.get('cardWarnRel', CARD_WARN_REL)
    card_sigmas = settings.get('cardWarnSigmas', CARD_WARN_SIGMAS)
    small_px = thresholds['smallEdgePx']

    markers = {marker_key(m): m for m in doc.get('markers', [])}
    unused_images = {i['id'] for i in doc.get('images', []) if i.get('used') is False}
    full_flags = {(e['imageId'], e['markerId']): e.get('flags', []) for e in det.get('observations', [])}
    outlier_reason = {(o['imageId'], o['markerId']): o.get('reason', 'chi2') for o in (sol or {}).get('outliers', [])}
    detections: dict[str, list[dict]] = defaultdict(list)
    for o in doc.get('observations', []):
        detections[marker_key(o)].append(o)
    for r in det.get('rejected', []):
        if r.get('reason') != 'unknown-id' and 'family' in r and marker_key(r) in markers:
            detections[marker_key(r)].append({**r, '_rejected': r['reason']})
    issues = (doc.get('solution') or {}).get('issues', []) if solved else []
    by_code: dict[str, set[str]] = defaultdict(set)
    for i in issues:
        if i.get('marker'):
            by_code[i['code']].add(marker_key(i['marker']))
    correlated = any(i.get('code') == 'outliers-correlated' for i in issues)
    posed = {marker_key(p) for p in (doc.get('solution') or {}).get('markerPoses', [])} if solved else set()
    scale = (sol or {}).get('scale') or {}
    cards = {k: v for k, v in ((sol or {}).get('cards') or {}).items() if isinstance(v, dict)}

    # Each marker's counts first: the χ² rule compares a tag's rejection rate with the other tags'.
    rows = {}
    for key, obs in detections.items():
        if key not in markers:
            continue
        set_aside, solve_reasons, flags = Counter(), Counter(), Counter()
        used = candidates = 0
        for o in obs:
            k = (o['imageId'], o['markerId'])
            flags.update(f for f in full_flags.get(k, o.get('flags', [])) if f != 'outlier')
            if o.get('_rejected'):
                set_aside[o['_rejected']] += 1
            elif 'outlier' in o.get('flags', []) and solved:
                candidates += 1
                solve_reasons[outlier_reason.get(k, 'chi2')] += 1
            elif not o.get('used'):
                fl = o.get('flags', [])
                set_aside[next((f for f in PRINT_REASONS if f in fl), 'other')] += 1
            elif o['imageId'] in unused_images:
                set_aside['image-not-used'] += 1
            else:
                candidates += 1
                used += 1
        edges = [o['edgePx'] for o in obs if isinstance(o.get('edgePx'), (int, float))]
        rows[key] = {'obs': obs, 'setAside': set_aside, 'solveReasons': solve_reasons, 'flags': flags, 'used': used,
                     'candidates': candidates, 'edges': edges}
    total_rejected = sum(sum(r['solveReasons'].values()) for r in rows.values())
    total_candidates = sum(r['candidates'] for r in rows.values())
    edges_by_size: dict[float, list[float]] = defaultdict(list)
    for key, r in rows.items():
        edges_by_size[float(markers[key]['sizeMm'])] += r['edges']
    sizes = sorted(edges_by_size)
    watch_px = SMALL_WATCH_FACTOR * small_px

    def weak(r: dict) -> bool:
        """Small in the frame: most detections flagged `small` (reprint), or a median edge under watch_px (watch)."""
        n_small, n = r['flags']['small'], len(r['obs'])
        return bool(r['edges']) and (n_small > REPRINT_SHARE * n and n_small >= MIN_COUNT or statistics.median(r['edges']) < watch_px)
    # One suggestion per size, from the weak tags of that size: the size whose tags would be watch_px across there.
    weak_edges: dict[float, list[float]] = defaultdict(list)
    for key, r in rows.items():
        if weak(r):
            weak_edges[float(markers[key]['sizeMm'])] += r['edges']

    records = []
    for key in sorted(rows, key=lambda k: (markers[k]['family'], markers[k]['id'])):
        r, m = rows[key], markers[key]
        mid, size = int(m['id']), float(m['sizeMm'])
        card = f'card {mid}' + (f' ({m["inventoryId"]})' if m.get('inventoryId') else '')
        name = f'marker {mid} ({size:g} mm)'
        detected = len(r['obs'])
        rejected = sum(r['solveReasons'].values())
        reasons: list[dict] = []

        def add(verdict, code, message, action, print_size=None):
            reasons.append({'verdict': verdict, 'code': code, 'message': message, 'action': action,
                            **({'printSizeMm': print_size} if print_size else {})})

        # --- detect: set aside for the print's sake ---------------------------------------------------------------------
        printed = sum(r['setAside'][f] for f in PRINT_REASONS)
        detect_used = detected - sum(r['setAside'].values())
        main_reason = max(PRINT_REASONS, key=lambda f: r['setAside'][f])
        what = {'occluded': 'reads as occluded (its code or white quiet zone does not fit)',
                'hamming': f'reads with more corrected bits than {thresholds["maxHammingUsed"]} (a smudged, faded or damaged print)'}
        if printed:
            share = printed / detected
            fix = ('cut outside its full white quiet zone (print it with a wider quiet zone if the cut came close), and check '
                   'nothing covers it' if main_reason == 'occluded' else 'print it sharp and clean, on matte paper')
            if detect_used == 0 or (share > REPRINT_SHARE and printed >= MIN_COUNT):
                add('reprint', f'set-aside-{main_reason}',
                    f'{name} {what[main_reason]} in {_share(printed, detected)} photos'
                    + (', and none of its detections is used' if detect_used == 0 else '') + '.',
                    f'Reprint marker {mid} at {size:g} mm from the Calibration page and {fix} (it {what[main_reason].split(" (")[0]} '
                    f'in {_share(printed, detected)} photos).', size)
            elif share >= WATCH_SET_ASIDE_SHARE and printed >= MIN_COUNT:
                add('watch', f'set-aside-{main_reason}', f'{name} {what[main_reason]} in {_share(printed, detected)} photos.',
                    f'Check marker {mid}\'s print: {fix}; reprint it at {size:g} mm if it keeps being set aside.')

        # --- detect: small in the frame -----------------------------------------------------------------------------------
        if r['edges']:
            median = statistics.median(r['edges'])
            group = edges_by_size[size]
            span = f'{min(group):.0f}–{max(group):.0f} px'
            n_small = r['flags']['small']
            if weak(r):
                # The smallest printed size (one of the inventory's, else the next 10 mm) whose tags would be watch_px
                # across at the median distance of this size's weak tags in these photos.
                needed = size * watch_px / statistics.median(weak_edges[size])
                needed = max(needed, size + 1)
                bigger = next((s for s in sizes if s >= needed), None) or float(-(-needed // 10) * 10)
                verdict = 'reprint' if n_small > REPRINT_SHARE * detected and n_small >= MIN_COUNT else 'watch'
                add(verdict, 'small-in-frame',
                    f'{name} is {median:.0f} px across in these photos (median; {size:g} mm tags: {span})'
                    + (f', under {small_px:g} px (`small`) in {_share(n_small, detected)}' if n_small else '')
                    + f'; under {watch_px:g} px its corners are weak.',
                    f'{size:g} mm tags are {span} in these photos: use {bigger:g} mm tags (reprint marker {mid} at {bigger:g} mm) '
                    'or shoot closer.', bigger if verdict == 'reprint' else None)

        # --- the solve --------------------------------------------------------------------------------------------------
        if solved:
            if key in by_code['duplicate-marker-id']:
                add('reprint', 'duplicate-marker-id', f'Two physical markers share id {mid}: the solve cannot explain it by one pose.',
                    f'Replace one of the two markers {mid} by a tag with an id not in the inventory (print it at {size:g} mm from '
                    'the Calibration page and add it to the inventory), or take one away.')
            if r['candidates'] and rejected >= MIN_COUNT:
                rate = rejected / r['candidates']
                rest_n = total_candidates - r['candidates']
                rest = (total_rejected - rejected) / rest_n if rest_n else 0.0
                text = (f'{rejected} of {name}\'s {r["candidates"]} views were rejected as χ² outliers '
                        f'({rate:.0%}, against {rest:.0%} of the other tags\').')
                if rate > REPRINT_SHARE and not correlated:
                    add('reprint', 'outliers', text + ' Its corners do not fit one rigid square of its size.',
                        f'Reprint marker {mid} at {size:g} mm on stiff card (or glue it to stiff board), check its print is '
                        'sharp, and keep it rigid and stationary until the last photo.', size)
                elif rate > REPRINT_SHARE or (rate >= CORRELATION_RATIO * rest and rate >= rest + CORRELATION_EXCESS):
                    add('watch', 'outliers', text + (' The solve\'s `outliers-correlated` warning says the rejections follow '
                                                     'the camera\'s intrinsics (the image\'s edge, the large tags).' if correlated else ''),
                        ('Calibrate the camera (cfcal intrinsics board, or a saved profile) before reprinting anything: '
                         f'marker {mid}\'s print is likely not the cause.') if correlated else
                        (f'Check marker {mid} is sharp, rigid and did not move between photos; reprint it at {size:g} mm on stiff '
                         'card if it keeps being rejected.'))
            info = scale.get(key) or {}
            lam, sd = info.get('scaleFactor'), info.get('sigma') or 0.0
            if lam is not None:
                off = lam - 1
                if info.get('flagged') or key in by_code['marker-scale']:
                    add('reprint', 'marker-scale',
                        f'{name}\'s printed size is {_pct(off)} off ({lam * size:.2f} mm, not {size:g} mm; σ {_pct(sd)[1:]}): over '
                        f'the {scale_tol:.1%} limit (`marker-scale`).',
                        f'Measure marker {mid}\'s black square with calipers and set measuredSizeMm, or reprint it at {size:g} mm '
                        'from the Calibration page (Actual size / 100 %).', size)
                elif abs(off) > WATCH_FRACTION * scale_tol and abs(off) > scale_sigmas * sd:
                    add('watch', 'marker-scale',
                        f'{name}\'s printed size is {_pct(off)} off ({lam * size:.2f} mm): inside the {scale_tol:.1%} limit, '
                        f'but past {WATCH_FRACTION:.0%} of it.',
                        f'Marker {mid}\'s printed size is {abs(off) * 100:.2f} % off: measure it with calipers (set '
                        f'measuredSizeMm) or reprint it at {size:g} mm.')
            c = cards.get(key)
            if c and c.get('twistMm') is not None:
                w, wsd = abs(c['twistMm']), c.get('sigmaMm') or 0.0
                edge = size * (lam or 1.0)
                twist = f'{card} is not flat (twist {2 * w:.2g} mm across it, its corners {w:.2g} ± {wsd:.1g} mm out of one plane)'
                if c.get('flagged') or key in by_code['card-not-flat']:
                    add('reprint', 'card-not-flat', f'{twist}: over {card_rel:.0%} of its edge (`card-not-flat`).',
                        f'{card[0].upper() + card[1:]} is not flat (twist {2 * w:.2g} mm): glue it to stiff board, or reprint '
                        f'marker {mid} at {size:g} mm on stiff card. It may stand at any height and angle, rigid and stationary.', size)
                elif w > WATCH_FRACTION * card_rel * edge and w > card_sigmas * wsd:
                    add('watch', 'card-not-flat', f'{twist}: inside {card_rel:.0%} of its edge, but past {WATCH_FRACTION:.0%} of it.',
                        f'Stiffen {card} (glue it to stiff board) so it stays rigid; it may stand at any height and angle.')
            if key in by_code['marker-single-view']:
                add('watch', 'marker-single-view', f'{name} is used in one photo only: its scale and pose are unchecked.',
                    f'Photograph marker {mid} from another angle too (nothing to reprint).')
            if key not in posed and detect_used and not reasons:
                add('watch', 'not-posed', f'{name} was detected but not posed by the solve.',
                    f'See the solve\'s issues for marker {mid}; photograph it with other markers in the same photos.')

        verdict = max((x['verdict'] for x in reasons), key=VERDICTS.index, default='ok')
        twist_rec = cards.get(key)
        records.append({
            'family': m['family'], 'markerId': mid, 'sizeMm': size,
            **({'measuredSizeMm': m['measuredSizeMm']} if 'measuredSizeMm' in m else {}),
            'card': card,
            'detected': detected, 'usedByDetect': detect_used,
            **({'usedBySolve': r['used'], 'rejected': rejected, 'rejectedReasons': dict(r['solveReasons']), 'posed': key in posed}
               if solved else {}),
            'setAside': sum(r['setAside'].values()), 'setAsideReasons': dict(r['setAside']),
            'flags': dict(sorted(r['flags'].items())),
            **({'edgePx': {'median': round(statistics.median(r['edges']), 1), 'min': round(min(r['edges']), 1),
                           'max': round(max(r['edges']), 1)}} if r['edges'] else {}),
            **({'scaleFactor': (scale.get(key) or {}).get('scaleFactor'), 'scaleSigma': (scale.get(key) or {}).get('sigma')}
               if (scale.get(key) or {}).get('scaleFactor') is not None else {}),
            **({'twistMm': twist_rec['twistMm'], 'twistSigmaMm': twist_rec.get('sigmaMm')} if twist_rec else {}),
            'verdict': verdict, 'reasons': reasons,
        })

    prints: dict[float, list[int]] = defaultdict(list)
    for rec in records:
        chosen = [x for x in rec['reasons'] if x['verdict'] == 'reprint' and x.get('printSizeMm')]
        if chosen:
            prints[max(x['printSizeMm'] for x in chosen)].append(rec['markerId'])
    reprint = [{'sizeMm': s, 'ids': sorted(ids), 'idsText': format_ids(ids), 'link': print_link(ids, s)}
               for s, ids in sorted(prints.items())]
    counts = Counter(rec['verdict'] for rec in records)
    return {
        'tool': 'cfcal markers', 'source': 'solve' if solved else 'detect',
        'counts': {v: counts.get(v, 0) for v in VERDICTS},
        'markers': records,
        'reprint': reprint,
        'bySize': [{'sizeMm': s, 'edgePx': {'min': round(min(e), 1), 'max': round(max(e), 1), 'median': round(statistics.median(e), 1)}}
                   for s, e in sorted(edges_by_size.items()) if e],
        'notSeen': sorted(int(m['id']) for k, m in markers.items() if k not in rows),
        'rules': {'reprint': 'a flag or warning the tools already raise (marker-scale, card-not-flat, duplicate-marker-id, detect\'s '
                             f'none used), or more than {REPRINT_SHARE:.0%} of its detections set aside for the print\'s sake, '
                             f'flagged small, or rejected (χ², when not outliers-correlated), in {MIN_COUNT} photos or more',
                  'watch': f'{WATCH_FRACTION:g} × the scale or twist tolerance (beyond the same σ); {WATCH_SET_ASIDE_SHARE:.0%} set '
                           f'aside; a rejection rate {CORRELATION_RATIO:g} × the others\' and {CORRELATION_EXCESS:.0%} more; a median '
                           f'edge under {SMALL_WATCH_FACTOR:g} × smallEdgePx; marker-single-view',
                  'watchFraction': WATCH_FRACTION, 'watchSetAsideShare': WATCH_SET_ASIDE_SHARE,
                  'smallWatchFactor': SMALL_WATCH_FACTOR, 'reprintShare': REPRINT_SHARE, 'minCount': MIN_COUNT,
                  'scaleTolerance': scale_tol, 'cardWarnRel': card_rel, 'smallEdgePx': small_px,
                  'note': 'Advisory only: no check, gate or tolerance uses these thresholds.'},
    }


# --- text ---------------------------------------------------------------------------------------------------------------


def _counts(rec: dict) -> str:
    parts = [f'detected {rec["detected"]}']
    if 'usedBySolve' in rec:
        parts.append(f'used {rec["usedBySolve"]}')
        if rec['rejected']:
            parts.append(f'rejected {rec["rejected"]} (' + ', '.join(f'{k} {v}' for k, v in rec['rejectedReasons'].items()) + ')')
    else:
        parts.append(f'used {rec["usedByDetect"]}')
    if rec['setAside']:
        parts.append(f'set aside {rec["setAside"]} (' + ', '.join(f'{k} {v}' for k, v in rec['setAsideReasons'].items()) + ')')
    return ', '.join(parts)


def _px(rec: dict) -> str:
    e = rec.get('edgePx')
    return f'{e["median"]:.0f} px ({e["min"]:.0f}–{e["max"]:.0f})' if e else '–'


def _scale(rec: dict) -> str:
    return f'{rec["scaleFactor"]:.4f}' if rec.get('scaleFactor') is not None else '–'


def _twist(rec: dict) -> str:
    return f'{rec["twistMm"]:+.2f} mm' if rec.get('twistMm') is not None else '–'


def headline(summary: dict) -> str:
    """One line: how many to reprint, to watch and ok, and the print list."""
    c = summary['counts']
    text = f'{c["reprint"]} to reprint or replace, {c["watch"]} to watch, {c["ok"]} ok'
    if summary['reprint']:
        text += ' (print: ' + '; '.join(f'IDs {g["idsText"]} at {g["sizeMm"]:g} mm' for g in summary['reprint']) + ')'
    return text


def lines(summary: dict) -> list[str]:
    """The summary as plain text (cfcal markers, cfcal run)."""
    out = [f'markers ({summary["source"]}): {headline(summary)}']
    for rec in summary['markers']:
        out.append(f'  {rec["family"]}:{rec["markerId"]} {rec["sizeMm"]:g} mm [{LABELS[rec["verdict"]]}]: {_counts(rec)}; '
                   f'{_px(rec)}; scale {_scale(rec)}; twist {_twist(rec)}')
        for x in rec['reasons']:
            out.append(f'    {LABELS[x["verdict"]]}: {x["action"]}')
    for g in summary['reprint']:
        out.append(f'  print from the Calibration page: Tag IDs {g["idsText"]}, size {g["sizeMm"]:g} mm: {g["link"]}')
    if summary['notSeen']:
        out.append(f'  not in these photos (no verdict): {format_ids(summary["notSeen"])}')
    return out


def _cell(text) -> str:
    return str(text).replace('|', '\\|').replace('\n', ' ')


def markdown(summary: dict) -> list[str]:
    """The report's "Markers to reprint" section."""
    out: list = ['## Markers to reprint', '', f'**{_cell(headline(summary))}.**', '']
    if summary['reprint']:
        out += ['Print these from the Calibration page (it prints by tag ID and size; each link fills in its generator):', '']
        out += [f'- Tag IDs **{g["idsText"]}** at **{g["sizeMm"]:g} mm**: [open in the Calibration page]({g["link"]})'
                for g in summary['reprint']]
        out.append('')
    actions = [(rec, x) for v in ('reprint', 'watch') for rec in summary['markers'] for x in rec['reasons'] if x['verdict'] == v]
    if actions:
        out += ['What to do:', '']
        small: dict[float, list[int]] = defaultdict(list)
        for rec, x in actions:
            if x['code'] == 'small-in-frame' and x['verdict'] == 'watch':
                if not small[rec['sizeMm']]:
                    out.append(None)  # the size's one bullet goes here
                small[rec['sizeMm']].append(rec['markerId'])
                continue
            out.append(f'- **{LABELS[x["verdict"]]}**, marker {rec["markerId"]} ({rec["sizeMm"]:g} mm): {_cell(x["action"])} '
                       f'*{_cell(x["message"][0].upper() + x["message"][1:])}*')
        for size, ids in small.items():
            action = next(x['action'] for rec in summary['markers'] if rec['markerId'] == ids[0]
                          for x in rec['reasons'] if x['code'] == 'small-in-frame')
            action = action.split(' (reprint marker')[0] + ' or shoot closer.'
            out[out.index(None)] = (f'- **watch**, {size:g} mm markers {format_ids(ids)}: {_cell(action)} *Their median edge is under '
                                    f'{summary["rules"]["smallWatchFactor"] * summary["rules"]["smallEdgePx"]:g} px, where the '
                                    'corners are weak.*')
        out.append('')
    if summary['markers']:
        out += ['| Marker | Size | Card | Verdict | Detected / used / rejected / set aside | Why set aside, rejected; flags | Size in photos | Scale | Twist |',
                '| --- | ---: | --- | --- | --- | --- | ---: | ---: | ---: |']
        for rec in summary['markers']:
            used = rec.get('usedBySolve', rec['usedByDetect'])
            parts = []
            if rec['setAside']:
                parts.append('set aside: ' + ', '.join(f'{k} {v}' for k, v in rec['setAsideReasons'].items()))
            if rec.get('rejected'):
                parts.append('rejected: ' + ', '.join(f'χ² {v}' if k == 'chi2' else f'{k} {v}'
                                                      for k, v in rec['rejectedReasons'].items()))
            if rec['flags']:
                parts.append('flags: ' + ', '.join(f'{k} {v}' for k, v in rec['flags'].items()))
            why = '; '.join(parts) or '–'
            out.append(f'| {rec["family"]}:{rec["markerId"]} | {rec["sizeMm"]:g} mm | {_cell(rec["card"])} | {LABELS[rec["verdict"]]} | '
                       f'{rec["detected"]} / {used} / {rec.get("rejected", "–")} / {rec["setAside"]} | {_cell(why)} | {_px(rec)} | '
                       f'{_scale(rec)} | {_twist(rec)} |')
        out.append('')
    if summary['bySize']:
        out.append('By size: ' + '; '.join(f'{g["sizeMm"]:g} mm tags {g["edgePx"]["min"]:.0f}–{g["edgePx"]["max"]:.0f} px across '
                                          f'(median {g["edgePx"]["median"]:.0f})' for g in summary['bySize']) + '.')
        out.append('')
    if summary['notSeen']:
        out += [f'In the inventory but not in these photos (no verdict): {format_ids(summary["notSeen"])}.', '']
    out += [f'*From {summary["source"]}\'s own records. **reprint / replace** comes from a flag or warning the tools raise '
            '(marker-scale, card-not-flat, duplicate-marker-id, detect\'s none used) or from most of a tag\'s photos; **watch** '
            'thresholds are this summary\'s own and advisory (docs/calibration-workflow.md, "Markers to reprint"). Markers go '
            'at any height and angle, rigid and stationary.*', '']
    return out
