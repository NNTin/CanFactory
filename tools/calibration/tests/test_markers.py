"""#235: the per-tag summary (cfcal.markerhealth, `cfcal markers`) — every verdict on a synthetic session, and the real path.

The verdict cases are sessions built here, in the shape detect and the solve write them: 10 photos of healthy markers, and
one marker made occluded-prone, outlier-heavy, scale-off, small in the frame or on a twisted card, each with the numbers of the
second real-photo trial (marker 1 occluded in 12 of 21, a 50 mm tag with most views rejected, marker 6 −0.46 %, 30 mm tags of
30–45 px). The real path detects a #186 fixture with one marker's inventory size 3 % off, solves it and runs `cfcal markers`.
"""
from __future__ import annotations

import json
import re
import shutil
import urllib.parse
from pathlib import Path

import pytest

from cfcal import markerhealth
from cfcal.cli import main
from cfcal.detect.quality import THRESHOLDS
from cfcal.session import read_session
from cfcal.solve import CARD_WARN_REL, SCALE_TOLERANCE

FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures'
#: Markers: id → size (mm). 1 is the 100 mm tag, 5–8 are 50 mm, 10 and 11 are 30 mm.
SIZES = {1: 100.0, 5: 50.0, 6: 50.0, 7: 50.0, 8: 50.0, 10: 30.0, 11: 30.0}


def session(images: int = 10, sizes: dict = SIZES, edge=lambda mid, n: 90.0) -> dict:
    """Every marker in every photo, used, 90 px across; scale 1 ± 0.0005, twist 0 ± 0.02 mm; all posed; no issues."""
    doc = {'markers': [{'family': 'tag36h11', 'id': i, 'sizeMm': s} for i, s in sizes.items()],
           'images': [{'id': f'p{n:02d}'} for n in range(images)], 'observations': [],
           'solution': {'issues': [], 'markerPoses': [{'family': 'tag36h11', 'markerId': i} for i in sizes]},
           'extensions': {'cfcal.detect': {'thresholds': dict(THRESHOLDS), 'observations': [], 'rejected': []},
                          'cfcal.solve': {'settings': {'scaleTolerance': SCALE_TOLERANCE, 'scaleSigmas': 3.0,
                                                       'cardWarnRel': CARD_WARN_REL, 'cardWarnSigmas': 3.0},
                                          'scale': {f'tag36h11:{i}': {'scaleFactor': 1.0, 'sigma': 0.0005, 'flagged': False}
                                                    for i in sizes},
                                          'cards': {f'tag36h11:{i}': {'twistMm': 0.0, 'sigmaMm': 0.02, 'flagged': False}
                                                    for i in sizes},
                                          'outliers': []}}}
    for n in range(images):
        for mid in sizes:
            doc['observations'].append({'imageId': f'p{n:02d}', 'family': 'tag36h11', 'markerId': mid, 'edgePx': edge(mid, n),
                                        'used': True})
            doc['extensions']['cfcal.detect']['observations'].append({'imageId': f'p{n:02d}', 'markerId': mid, 'flags': []})
    return doc


def observations(doc: dict, mid: int) -> list[tuple[dict, dict]]:
    ext = {(e['imageId'], e['markerId']): e for e in doc['extensions']['cfcal.detect']['observations']}
    return [(o, ext[(o['imageId'], o['markerId'])]) for o in doc['observations'] if o['markerId'] == mid]


def set_aside(doc: dict, mid: int, count: int, flag: str = 'occluded') -> None:
    """`count` of the marker's detections set aside in detect with `flag` (used: false, as detect writes them)."""
    for o, e in observations(doc, mid)[:count]:
        o.update(used=False, flags=[flag])
        e['flags'] = [flag]


def reject(doc: dict, mid: int, count: int) -> None:
    """`count` of the marker's views rejected by the solve's χ² test (flag `outlier`, used: false)."""
    for o, _ in observations(doc, mid)[:count]:
        o.update(used=False, flags=['outlier'])
        doc['extensions']['cfcal.solve']['outliers'].append({'imageId': o['imageId'], 'markerId': mid, 'reason': 'chi2'})


def issue(doc: dict, code: str, mid: int | None = None) -> None:
    doc['solution']['issues'].append({'code': code, 'severity': 'warning', 'message': code,
                                      **({'marker': {'family': 'tag36h11', 'markerId': mid}} if mid is not None else {})})


def record(summary: dict, mid: int) -> dict:
    return next(r for r in summary['markers'] if r['markerId'] == mid)


def codes(rec: dict, verdict: str | None = None) -> set[str]:
    return {x['code'] for x in rec['reasons'] if verdict is None or x['verdict'] == verdict}


def no_flat_advice(summary: dict) -> None:
    """Markers go at any height and angle: no action ever says to lay, put or place a marker flat."""
    for rec in summary['markers']:
        for x in rec['reasons']:
            text = x['action'].lower()
            assert not re.search(r'\b(lay|lie|lying|laid|put|place)\b[^.]*\bflat\b', text), x['action']
            assert 'flat on' not in text and 'lying flat' not in text, x['action']


# --- each verdict ---------------------------------------------------------------------------------------------------


def test_healthy_markers_are_ok():
    summary = markerhealth.summarise(session())
    assert summary['source'] == 'solve'
    assert summary['counts'] == {'ok': len(SIZES), 'watch': 0, 'reprint': 0} and summary['reprint'] == []
    rec = record(summary, 5)
    assert rec['verdict'] == 'ok' and rec['reasons'] == []
    assert (rec['detected'], rec['usedBySolve'], rec['rejected'], rec['setAside']) == (10, 10, 0, 0)
    assert rec['edgePx'] == {'median': 90.0, 'min': 90.0, 'max': 90.0} and rec['scaleFactor'] == 1.0 and rec['twistMm'] == 0.0
    assert rec['card'] == 'card 5' and rec['family'] == 'tag36h11' and rec['sizeMm'] == 50.0


def test_an_occluded_prone_tag_is_reprinted_with_its_id_and_size():
    """The trial's marker 1: 100 mm, set aside as `occluded` in 12 of 21 photos (its narrow white quiet zone)."""
    doc = session(images=21)
    set_aside(doc, 1, 12)
    summary = markerhealth.summarise(doc)
    rec = record(summary, 1)
    assert rec['verdict'] == 'reprint' and codes(rec) == {'set-aside-occluded'}
    assert (rec['detected'], rec['usedByDetect'], rec['setAside'], rec['setAsideReasons']) == (21, 9, 12, {'occluded': 12})
    action = rec['reasons'][0]['action']
    assert action.startswith('Reprint marker 1 at 100 mm from the Calibration page and cut outside its full white quiet zone')
    assert '12 of 21 photos' in action
    # The print list: by ID and size, as the Calibration page prints, with a link that fills in its generator.
    assert summary['reprint'] == [{'sizeMm': 100.0, 'ids': [1], 'idsText': '1', 'link': markerhealth.print_link([1], 100.0)}]
    query = urllib.parse.parse_qs(summary['reprint'][0]['link'].split('?', 1)[1])
    assert query == {'section': ['print-markers'], 'ids': ['1'], 'size': ['100']}
    assert all(record(summary, m)['verdict'] == 'ok' for m in SIZES if m != 1)
    no_flat_advice(summary)


def test_a_quarter_set_aside_is_watch_and_none_used_is_reprint():
    doc = session(images=20)
    set_aside(doc, 5, 6)  # 30 %: over WATCH_SET_ASIDE_SHARE, not over half
    set_aside(doc, 6, 20, 'hamming')  # detect's "none used"
    summary = markerhealth.summarise(doc)
    assert record(summary, 5)['verdict'] == 'watch' and codes(record(summary, 5)) == {'set-aside-occluded'}
    rec = record(summary, 6)
    assert rec['verdict'] == 'reprint' and codes(rec) == {'set-aside-hamming'} and 'none of its detections is used' in rec['reasons'][0]['message']
    # Below MIN_COUNT a share does not count: 2 of 4 occluded is nothing.
    doc = session(images=4)
    set_aside(doc, 7, 2)
    assert record(markerhealth.summarise(doc), 7)['verdict'] == 'ok'


def test_an_outlier_heavy_tag_is_reprinted_unless_the_rejections_follow_the_intrinsics():
    doc = session()
    reject(doc, 7, 7)
    summary = markerhealth.summarise(doc)
    rec = record(summary, 7)
    assert rec['verdict'] == 'reprint' and codes(rec) == {'outliers'}
    assert (rec['rejected'], rec['usedBySolve'], rec['rejectedReasons']) == (7, 3, {'chi2': 7})
    assert 'Reprint marker 7 at 50 mm on stiff card' in rec['reasons'][0]['action']
    assert {'sizeMm': 50.0, 'ids': [7], 'idsText': '7', 'link': markerhealth.print_link([7], 50.0)} in summary['reprint']
    no_flat_advice(summary)
    # The same with the solve's outliers-correlated warning: the camera, not the print, so watch, and no print list.
    issue(doc, 'outliers-correlated')
    summary = markerhealth.summarise(doc)
    rec = record(summary, 7)
    assert rec['verdict'] == 'watch' and 'Calibrate the camera' in rec['reasons'][0]['action'] and summary['reprint'] == []
    # A rate the outliers-correlated test would call concentrated (2 × the others' and 10 points more): watch.
    doc = session()
    reject(doc, 8, 4)
    assert record(markerhealth.summarise(doc), 8)['verdict'] == 'watch'


def test_a_scale_off_tag_is_reprinted_over_the_limit_and_watched_near_it():
    doc = session()
    scale = doc['extensions']['cfcal.solve']['scale']
    scale['tag36h11:6'] = {'scaleFactor': 0.9954, 'sigma': 0.0013, 'flagged': False}  # the trial's marker 6: −0.46 %
    scale['tag36h11:8'] = {'scaleFactor': 1.0081, 'sigma': 0.0010, 'flagged': True}  # +0.81 %: marker-scale
    scale['tag36h11:5'] = {'scaleFactor': 1.0028, 'sigma': 0.0013, 'flagged': False}  # +0.28 %: fine
    issue(doc, 'marker-scale', 8)
    summary = markerhealth.summarise(doc)
    rec = record(summary, 6)
    assert rec['verdict'] == 'watch' and codes(rec) == {'marker-scale'}
    assert rec['reasons'][0]['action'] == ("Marker 6's printed size is 0.46 % off: measure it with calipers (set measuredSizeMm) "
                                           'or reprint it at 50 mm.')
    rec = record(summary, 8)
    assert rec['verdict'] == 'reprint' and 'Measure marker 8' in rec['reasons'][0]['action'] and '50.41 mm' in rec['reasons'][0]['message']
    assert record(summary, 5)['verdict'] == 'ok'
    assert [g['ids'] for g in summary['reprint']] == [[8]]
    # Past WATCH_FRACTION of the limit but within 3σ: noise, not watch.
    scale['tag36h11:6']['sigma'] = 0.002
    assert record(markerhealth.summarise(doc), 6)['verdict'] == 'ok'


def test_small_in_frame_tags_are_watched_with_a_bigger_size_to_print():
    """The trial's 30 mm tags, 30–45 px across: watch, "use 50 mm tags or shoot closer"."""
    doc = session(edge=lambda mid, n: 30.0 + 15.0 * n / 9 if SIZES[mid] == 30 else 90.0)
    summary = markerhealth.summarise(doc)
    for mid in (10, 11):
        rec = record(summary, mid)
        assert rec['verdict'] == 'watch' and codes(rec) == {'small-in-frame'}
        assert rec['reasons'][0]['action'].startswith('30 mm tags are 30–45 px in these photos: use 50 mm tags')
        assert rec['reasons'][0]['action'].endswith('or shoot closer.')
    assert summary['reprint'] == []
    assert {'sizeMm': 30.0, 'edgePx': {'min': 30.0, 'max': 45.0, 'median': 37.5}} in summary['bySize']
    # Most of its detections flagged `small` (under smallEdgePx): reprint it larger, and the print list says at which size.
    doc = session(edge=lambda mid, n: 16.0 if mid == 10 else 90.0)
    for _, e in observations(doc, 10):
        e['flags'] = ['small']
    summary = markerhealth.summarise(doc)
    rec = record(summary, 10)
    assert rec['verdict'] == 'reprint' and rec['flags'] == {'small': 10}
    assert [(g['sizeMm'], g['ids']) for g in summary['reprint']] == [(100.0, [10])]  # 30 mm × 40 px / 16 px = 75 mm → the 100 mm size


def test_a_twisted_card_is_stiffened_never_laid_flat():
    doc = session()
    cards = doc['extensions']['cfcal.solve']['cards']
    cards['tag36h11:10'] = {'twistMm': -0.45, 'sigmaMm': 0.04, 'flagged': True}  # 1.5 % of 30 mm: card-not-flat
    cards['tag36h11:7'] = {'twistMm': 0.43, 'sigmaMm': 0.04, 'flagged': False}  # 0.86 % of 50 mm: past 0.8 of the limit
    doc['markers'][5]['inventoryId'] = 'CF-A-010'
    issue(doc, 'card-not-flat', 10)
    summary = markerhealth.summarise(doc)
    rec = record(summary, 10)
    assert rec['verdict'] == 'reprint' and codes(rec) == {'card-not-flat'} and rec['card'] == 'card 10 (CF-A-010)'
    action = rec['reasons'][0]['action']
    assert action.startswith('Card 10 (CF-A-010) is not flat (twist 0.9 mm): glue it to stiff board')
    assert 'any height and angle, rigid and stationary' in action
    rec = record(summary, 7)
    assert rec['verdict'] == 'watch' and 'glue it to stiff board' in rec['reasons'][0]['action']
    assert rec['twistMm'] == 0.43
    no_flat_advice(summary)


def test_single_view_and_duplicate_ids_come_from_the_solve():
    doc = session()
    issue(doc, 'marker-single-view', 5)
    issue(doc, 'duplicate-marker-id', 6)
    summary = markerhealth.summarise(doc)
    assert record(summary, 5)['verdict'] == 'watch' and 'another angle' in record(summary, 5)['reasons'][0]['action']
    rec = record(summary, 6)
    assert rec['verdict'] == 'reprint' and 'an id not in the inventory' in rec['reasons'][0]['action']
    assert summary['reprint'] == []  # a new id is the user's to choose: not in the print list


def test_a_detect_only_session_and_markers_not_seen():
    doc = session(images=6)
    del doc['extensions']['cfcal.solve'], doc['solution']
    doc['markers'].append({'family': 'tag36h11', 'id': 40, 'sizeMm': 50.0})
    set_aside(doc, 1, 4)
    summary = markerhealth.summarise(doc)
    assert summary['source'] == 'detect' and summary['notSeen'] == [40]
    rec = record(summary, 1)
    assert 'usedBySolve' not in rec and rec['usedByDetect'] == 2 and rec['verdict'] == 'reprint'
    assert all(r['markerId'] != 40 for r in summary['markers'])


def test_the_watch_thresholds_are_recorded_and_advisory():
    rules = markerhealth.summarise(session())['rules']
    assert rules['watchFraction'] == markerhealth.WATCH_FRACTION == 0.8
    assert rules['scaleTolerance'] == SCALE_TOLERANCE and rules['cardWarnRel'] == CARD_WARN_REL
    assert rules['smallEdgePx'] == THRESHOLDS['smallEdgePx'] and 'Advisory only' in rules['note']


def test_ids_and_links_in_the_calibration_pages_form():
    assert markerhealth.format_ids([8, 1, 2, 3, 6, 7]) == '1-3, 6-8'
    link = markerhealth.print_link([1, 2, 3, 6], 50)
    assert link.startswith('https://canfactory.nntin.xyz/#/calibration?section=print-markers&')
    assert urllib.parse.parse_qs(link.split('?', 1)[1]) == {'section': ['print-markers'], 'ids': ['1-3, 6'], 'size': ['50']}


def test_the_text_and_the_report_section():
    doc = session(images=21)
    set_aside(doc, 1, 12)
    summary = markerhealth.summarise(doc)
    text = '\n'.join(markerhealth.lines(summary))
    assert text.startswith('markers (solve): 1 to reprint or replace, 0 to watch, 6 ok (print: IDs 1 at 100 mm)')
    assert 'tag36h11:1 100 mm [reprint / replace]: detected 21, used 9, set aside 12 (occluded 12)' in text
    md = '\n'.join(markerhealth.markdown(summary))
    assert md.startswith('## Markers to reprint')
    assert f'- Tag IDs **1** at **100 mm**: [open in the Calibration page]({markerhealth.print_link([1], 100)})' in md
    assert '| tag36h11:1 | 100 mm | card 1 | reprint / replace | 21 / 9 / 0 / 12 | set aside: occluded 12; flags: occluded 12 |' in md


# --- the real path: detect → solve → cfcal markers ----------------------------------------------------------------------


@pytest.fixture(scope='module')
def solved(tmp_path_factory):
    """A #186 fixture detected with one marker's inventory size 3 % too large, then solved: the solve flags marker-scale."""
    tmp = tmp_path_factory.mktemp('markers')
    truth = read_session(FIXTURES / 'ring-seed-1' / 'session.json')
    markers = [dict(m) for m in truth['markers']]
    wrong = markers[1]
    wrong['sizeMm'] = round(wrong['sizeMm'] * 1.03, 3)
    inventory = tmp / 'inventory.json'
    inventory.write_text(json.dumps({'schemaVersion': 1, 'kind': 'canfactory.marker-inventory',
                                     'conventions': 'canfactory-calibration-v1',
                                     'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'},
                                     'markers': [{k: m[k] for k in ('family', 'id', 'sizeMm')} for m in markers]}))
    shutil.copytree(FIXTURES / 'ring-seed-1' / 'images', tmp / 'photos')
    images = sorted(str(p) for p in (tmp / 'photos').glob('*.png'))
    camera = tmp / 'camera.json'
    camera.write_text(json.dumps({**{k: truth[k] for k in ('schemaVersion', 'kind', 'conventions', 'units')},
                                  'markers': [], 'cameras': truth['cameras']}))
    assert main(['detect', *images, '--inventory', str(inventory), '--camera', str(camera), '--allow-missing-exif',
                 '-o', str(tmp / 'detect.json')]) == 0
    assert main(['solve', str(tmp / 'detect.json'), '-o', str(tmp / 'solve.json')]) == 0
    return tmp, wrong


def test_cfcal_markers_on_a_solved_session(solved, capsys):
    tmp, wrong = solved
    capsys.readouterr()
    assert main(['markers', str(tmp), '--json', str(tmp / 'markers.json')]) == 0
    out = capsys.readouterr().out
    assert out.startswith('markers (solve): ') and 'extensions["cfcal.markers"] written' in out
    doc = read_session(tmp / 'solve.json')
    summary = doc['extensions']['cfcal.markers']
    assert summary == json.loads((tmp / 'markers.json').read_text())
    rec = record(summary, wrong['id'])
    assert rec['verdict'] == 'reprint' and 'marker-scale' in codes(rec, 'reprint')
    assert f'reprint it at {wrong["sizeMm"]:g} mm' in next(x['action'] for x in rec['reasons'] if x['code'] == 'marker-scale')
    assert any(wrong['id'] in g['ids'] for g in summary['reprint'])
    assert sum(summary['counts'].values()) == len(summary['markers']) >= 4
    no_flat_advice(summary)
    # --no-write leaves the session as it was; detect.json alone gives the detect-only summary.
    before = (tmp / 'detect.json').read_bytes()
    assert main(['markers', str(tmp / 'detect.json'), '--no-write']) == 0
    assert (tmp / 'detect.json').read_bytes() == before and capsys.readouterr().out.startswith('markers (detect): ')


def test_a_stored_detect_only_summary_never_stands_for_a_later_solve(solved, tmp_path, capsys):
    """Review of #239: a run that stopped at the solve leaves a detect-only summary in detect.json (so does `cfcal markers
    detect.json` in place). The solve run afterwards drops it, and the report always works the summary out from the solved
    session itself, even from a solve.json that carries a stale copy: the solve-based reasons (marker-scale) are there."""
    from cfcal.commands import report
    from cfcal.session import write_session
    src, wrong = solved
    work = tmp_path / 'work'
    work.mkdir()
    shutil.copytree(src / 'photos', work / 'photos')
    shutil.copy(src / 'detect.json', work / 'detect.json')
    assert main(['markers', str(work / 'detect.json')]) == 0
    assert read_session(work / 'detect.json')['extensions']['cfcal.markers']['source'] == 'detect'
    assert main(['solve', str(work / 'detect.json'), '-o', str(work / 'solve.json')]) == 0
    solved_doc = read_session(work / 'solve.json')
    assert 'cfcal.markers' not in solved_doc['extensions']
    # A solve.json that still carries the detect-only copy (a solve from before this fix): the report ignores the copy.
    stale = read_session(work / 'detect.json')['extensions']['cfcal.markers']
    solved_doc['extensions']['cfcal.markers'] = stale
    write_session(work / 'solve.json', solved_doc)
    summary = report.marker_summary(report.gather(work))
    assert summary['source'] == 'solve'
    assert 'marker-scale' in codes(record(summary, wrong['id']), 'reprint')
    text = report.markdown(report.gather(work), work / 'report.md')
    assert "From solve's own records" in text and "From detect's own records" not in text
    capsys.readouterr()
