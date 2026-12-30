"""The Python validator mirrors validateCalibrationSession (packages/contracts/src/calibration/validate.ts): these are the
TypeScript tests' cases, with the same paths and, for the checks beyond the schema, the same messages."""
import copy
import json
import math
import shutil
import subprocess

import numpy as np
import pytest

from cfcal.camera import Camera
from cfcal.markers import corner_model, edge_mm
from cfcal.session import (JS_SPACE, REPO_ROOT, Issue, SessionError, extension_warnings, js_number, js_pattern, json_length, parse, read_session,
                           run_step, validate, write_session)
from cfcal.transforms import Pose

EXAMPLES = REPO_ROOT / 'docs' / 'schemas' / 'examples'


def example() -> dict:
    return json.loads((EXAMPLES / 'calibration-session.json').read_text())


def inventory() -> dict:
    return json.loads((EXAMPLES / 'marker-inventory.json').read_text())


def after(change) -> list[Issue]:
    doc = example()
    change(doc)
    return validate(doc)


def paths(change) -> list[str]:
    return [issue.path for issue in after(change)]


def test_accepts_the_examples_and_a_bare_inventory():
    assert validate(example()) == []
    assert validate(inventory()) == []
    bare = {'schemaVersion': 1, 'kind': 'canfactory.marker-inventory', 'conventions': 'canfactory-calibration-v1',
            'units': {'length': 'mm', 'angle': 'rad', 'image': 'px'}, 'markers': []}
    assert validate(bare) == []


def test_keeps_an_inventory_to_markers():
    doc = example()
    doc['kind'] = 'canfactory.marker-inventory'
    assert [i.path for i in validate(doc)] == ['/cameras', '/images', '/observations', '/solution', '/reconstruction', '/validation']


def set_path(doc, path, value):
    *head, last = path
    for key in head:
        doc = doc[key]
    doc[last] = value


@pytest.mark.parametrize('path, value, expected', [
    (['schemaVersion'], 2, '/schemaVersion'),
    (['kind'], 'canfactory.other', '/kind'),
    (['conventions'], 'opencv', '/conventions'),
    (['units', 'length'], 'in', '/units/length'),
    (['markers', 0, 'family'], 'tag25h9', '/markers/0/family'),
    (['markers', 0, 'id'], 587, '/markers/0/id'),
    (['markers', 0, 'id'], 1.5, '/markers/0/id'),
    (['markers', 0, 'sizeMm'], 0, '/markers/0/sizeMm'),
    (['markers', 0, 'sizeMm'], 1001, '/markers/0/sizeMm'),
    (['markers', 0, 'notes'], 'x' * 2001, '/markers/0/notes'),
    (['validation', 'checks', 0, 'status'], 'ok', '/validation/checks/0/status'),
    (['cameras', 0, 'width'], 20_001, '/cameras/0/width'),
    (['cameras', 0, 'fx'], 0, '/cameras/0/fx'),
    (['cameras', 0, 'distortion'], [0] * 9, '/cameras/0/distortion'),
    (['cameras', 0, 'model'], 'opencv-fisheye', '/cameras/0/model'),
    (['cameras', 0, 'model'], 'pinhole', '/cameras/0/model'),
    (['images', 0, 'id'], 'x' * 65, '/images/0/id'),
    (['images', 0, 'file'], '/etc/passwd', '/images/0/file'),
    (['images', 0, 'file'], 'photos/../../secret.jpg', '/images/0/file'),
    (['solution', 'cameraPoses', 0, 'worldFromCamera', 'tMm'], [10_001, 0, 0], '/solution/cameraPoses/0/worldFromCamera/tMm/0'),
])
def test_schema_problems_by_field(path, value, expected):
    assert expected in paths(lambda d: set_path(d, path, value))


def test_schema_problems_elsewhere():
    assert validate(None)[0].path == ''
    assert paths(lambda d: d.update(extra=1))
    assert any(p.startswith('/markers/0') for p in paths(lambda d: d['markers'][0].update(colour='red')))
    assert any(p.startswith('/solution/cameraPoses/0') for p in paths(lambda d: d['solution']['cameraPoses'][0]['worldFromCamera'].update(scale=1)))
    assert paths(lambda d: d.update(extensions={'cfcal.anything': {'nested': [1, {'deep': True}]}})) == []
    assert paths(lambda d: d.update(extensions={'Not A Namespace': 1}))
    assert '/extensions' in paths(lambda d: d.update(extensions={f'x{i}': i for i in range(33)}))
    assert any(p.startswith('/observations/0/corners') for p in paths(lambda d: d['observations'][0]['corners'].pop()))
    assert any(p.startswith('/observations/0/corners') for p in paths(lambda d: d['observations'][0]['corners'].append([0, 0])))
    # A reference problem is not reported while the schema fails.
    assert '/images/0/cameraId' not in paths(lambda d: (set_path(d, ['markers', 0, 'sizeMm'], 0), set_path(d, ['images', 0, 'cameraId'], 'nope')))


def test_limits():
    full = inventory()
    full['markers'] = [{'family': 'tag36h11', 'id': i, 'sizeMm': 50} for i in range(587)]
    assert validate(full) == []
    over = copy.deepcopy(full)
    over['markers'].append({'family': 'tag36h11', 'id': 0, 'sizeMm': 50})
    assert '/markers' in [i.path for i in validate(over)]
    many = inventory()
    many['markers'] = [{'family': 'tag36h11', 'id': 5, 'sizeMm': 50} for _ in range(300)]
    assert len(validate(many)) == 100


def test_size_gate_counts_like_json_stringify():
    huge = example()
    huge['extensions'] = {'cfcal.blob': 'x' * 10_000_000}
    length = len(json.dumps(huge, ensure_ascii=False, separators=(',', ':')))
    assert validate(huge) == [Issue('', f'The document is {math.ceil(length / 1_000_000)} MB as JSON; a session is at most 10 MB.')]
    # Code units, not bytes: 4 999 990 'é' are ~10 MB of UTF-8 but 5 MB of UTF-16, and pass, as in the browser.
    accented = example()
    accented['extensions'] = {'cfcal.blob': 'é' * 4_999_990}
    assert validate(accented) == []
    assert json_length('😀') == 4  # an astral character is two UTF-16 code units, plus the quotes


@pytest.mark.parametrize('value, text', [
    (0, '0'), (-0.0, '0'), (100.0, '100'), (1.5, '1.5'), (-2.25, '-2.25'), (0.1, '0.1'), (1e21, '1e+21'), (1e20, '100000000000000000000'),
    (123456789012345680000.0, '123456789012345680000'), (1e-6, '0.000001'), (1e-7, '1e-7'), (1.5e-7, '1.5e-7'), (5e-324, '5e-324'),
    (1.7976931348623157e308, '1.7976931348623157e+308'), (0.393533580437, '0.393533580437'), (2**53, '9007199254740992'),
])
def test_js_number(value, text):
    assert js_number(value) == text


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
def test_json_length_equals_node():
    docs = [example(), inventory(), {'a': [1e-7, 1e21, 100.0, -0.0, 0.1 + 0.2, 'é😀\n\t"\\\u2028\x01\x7f'], 'b': None, 'c': True, 'd': False}]
    for doc in docs:
        text = json.dumps(doc, ensure_ascii=False, allow_nan=False)
        result = subprocess.run(['node', '-e', 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>console.log(JSON.stringify(JSON.parse(s)).length))'],
                                input=text.encode(), capture_output=True, check=True)
        assert json_length(doc) == int(result.stdout)


def test_unique_ids():
    issues = after(lambda d: set_path(d, ['markers', 2, 'id'], 0))
    assert Issue('/markers/2/id', 'Marker tag36h11 0 is listed twice (also at index 0).') in issues
    assert '/cameras/1/id' in paths(lambda d: d['cameras'].append(dict(d['cameras'][0])))
    assert '/images/2/id' in paths(lambda d: d['images'].append(dict(d['images'][0])))
    assert '/observations/5' in paths(lambda d: d['observations'].append(copy.deepcopy(d['observations'][0])))
    assert '/validation/checks/3/id' in paths(lambda d: d['validation']['checks'].append({'id': 'marker-edge-length', 'status': 'not_checked'}))


def test_references():
    assert Issue('/observations/0/imageId', 'The observation references image IMG_9999, which is not in images.') in \
        after(lambda d: set_path(d, ['observations', 0, 'imageId'], 'IMG_9999'))
    assert Issue('/observations/0/markerId', 'The observation references marker tag36h11 42, which is not in markers.') in \
        after(lambda d: set_path(d, ['observations', 0, 'markerId'], 42))
    assert after(lambda d: set_path(d, ['images', 0, 'cameraId'], 'tablet')) == [
        Issue('/images/0/cameraId', 'Image IMG_0012 references camera tablet, which is not in cameras.')]
    assert after(lambda d: d['images'][0].update(width=3000, height=4000)) == [
        Issue('/images/0', 'Image IMG_0012 is 3000 × 4000 px, but camera phone-main is 4000 × 3000 px: intrinsics hold for one size and orientation.')]


def test_distortion_matches_the_model():
    assert after(lambda d: set_path(d, ['cameras', 0, 'distortion'], [0, 0, 0, 0])) == [
        Issue('/cameras/0/distortion', 'The opencv model has 5 distortion coefficients, not 4.')]
    assert paths(lambda d: set_path(d, ['cameras', 0, 'stddev'], {'distortion': [0.1]})) == ['/cameras/0/stddev/distortion']


def test_unit_canonical_quaternions():
    issues = after(lambda d: set_path(d, ['solution', 'cameraPoses', 0, 'worldFromCamera', 'q'], [0.5, 0.5, 0.5, 0.6]))
    assert [i.path for i in issues] == ['/solution/cameraPoses/0/worldFromCamera/q'] and 'it must be 1 (±1e-06)' in issues[0].message
    q = example()['solution']['markerPoses'][1]['worldFromMarker']['q']
    assert after(lambda d: set_path(d, ['solution', 'markerPoses', 1, 'worldFromMarker', 'q'], [q[0], q[1], q[2], q[3] * (1 + 1e-7)])) == []
    assert '/solution/markerPoses/1/worldFromMarker/q/0' in paths(lambda d: set_path(d, ['solution', 'markerPoses', 1, 'worldFromMarker', 'q'], [-c for c in q]))
    issues = after(lambda d: set_path(d, ['reconstruction', 'alignment', 'worldFromModel', 'q'], [0.9, 0, 0, 0]))
    assert [i.path for i in issues] == ['/reconstruction/alignment/worldFromModel/q'] and 'norm is 0.9' in issues[0].message


def test_components_and_anchors():
    assert after(lambda d: set_path(d, ['solution', 'cameraPoses', 0, 'componentId'], 3)) == [
        Issue('/solution/cameraPoses/0/componentId', 'The pose references component 3, which is not in solution.components.')]
    assert after(lambda d: set_path(d, ['reconstruction', 'componentId'], 1)) == [
        Issue('/reconstruction/componentId', 'The reconstruction references component 1, which is not in solution.components.')]
    split = after(lambda d: d['solution']['components'].append(
        {'id': 1, 'anchor': {'family': 'tag36h11', 'markerId': 2}, 'imageIds': [], 'markers': [{'family': 'tag36h11', 'markerId': 2}]}))
    assert split == [
        Issue('/solution/components/1/markers/0', 'Marker tag36h11 2 is also in component 0: components don’t share markers.'),
        Issue('/solution/markerPoses/2/worldFromMarker', 'Marker tag36h11 2 is its component’s anchor, so its pose is the identity: q [1, 0, 0, 0], tMm [0, 0, 0].')]
    assert after(lambda d: set_path(d, ['solution', 'components', 0, 'anchor', 'markerId'], 42)) == [
        Issue('/solution/components/0/anchor', 'Component 0’s anchor tag36h11 42 is not one of its markers.')]


def test_corners_clockwise():
    def reverse(d):
        c = d['observations'][0]['corners']
        d['observations'][0]['corners'] = [c[0], c[3], c[2], c[1]]
    issues = after(reverse)
    assert [i.path for i in issues] == ['/observations/0/corners'] and 'anticlockwise' in issues[0].message
    assert after(lambda d: set_path(d, ['observations', 0, 'corners'], [[1, 1]] * 4)) == [Issue('/observations/0/corners', 'The corners enclose no area.')]


def test_the_example_reprojects_under_the_conventions():
    """docs/calibration.md's example corners are the projections of its poses: our transforms, corner model and camera agree."""
    doc = example()
    camera = Camera.from_json(doc['cameras'][0])
    poses = {p['imageId']: Pose.from_json(p['worldFromCamera']) for p in doc['solution']['cameraPoses']}
    markers = {p['markerId']: Pose.from_json(p['worldFromMarker']) for p in doc['solution']['markerPoses']}
    sizes = {m['id']: edge_mm(m) for m in doc['markers']}
    for o in doc['observations']:
        projected = camera.project_world(poses[o['imageId']], markers[o['markerId']].apply(corner_model(sizes[o['markerId']])))
        assert np.abs(projected - np.array(o['corners'])).max() < 0.001


def test_parse_refuses_nan_and_infinity():
    for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}'):
        with pytest.raises(ValueError):
            parse(text)


def test_extension_warnings():
    doc = example()
    doc['extensions'] = {'cfcal.ok': 1, 'debug': 2}
    assert validate(doc) == []
    assert [w.path for w in extension_warnings(doc)] == ['/extensions/debug']


def test_run_step_validates_and_appends_provenance(tmp_path):
    source, target = tmp_path / 'in.json', tmp_path / 'out.json'
    source.write_text(json.dumps(example()))
    doc = run_step(source, target, 'test-step', ['test'], lambda d: d['markers'][0].update(notes='touched'))
    written = read_session(target)
    assert written == doc and written['markers'][0]['notes'] == 'touched'
    entry = written['provenance'][-1]
    assert entry['tool'] == 'cfcal' and entry['step'] == 'test-step' and entry['args'] == ['test'] and entry['at'].endswith('Z')
    # An invalid result is never written.
    with pytest.raises(SessionError):
        run_step(source, tmp_path / 'bad.json', 'test-step', [], lambda d: d['markers'][0].update(sizeMm=0))
    assert not (tmp_path / 'bad.json').exists()
    with pytest.raises(SessionError):
        write_session(tmp_path / 'bad.json', {'kind': 'nope'})
    # And an invalid input is refused before the step runs.
    source.write_text('{"schemaVersion": 1}')
    with pytest.raises(SessionError):
        run_step(source, target, 'test-step', [], lambda d: pytest.fail('ran on an invalid session'))


@pytest.mark.parametrize('path, value', [
    (['images', 0, 'sha256'], 'a' * 64 + '\n'),
    (['images', 0, 'id'], 'IMG_0012\n'),
    (['cameras', 0, 'id'], 'phone-main\n'),
    (['images', 0, 'file'], 'photos/IMG_0012.jpg\n'),
    (['images', 0, 'file'], 'photos/a\rb.jpg'),  # JavaScript's . excludes \r, U+2028 and U+2029 too
    (['reconstruction', 'mesh', 'file'], 'a\u2028b.stl'),
    (['provenance', 0, 'at'], '２０２６-12-29T18:00:00Z'),  # full-width digits: \d is ASCII in JavaScript
    (['provenance', 0, 'step'], 'inventory\n'),
])
def test_patterns_match_like_javascript(path, value):
    """jsonschema runs `pattern` with Python's re, where `$` matches before a trailing newline and `\\d` is any Unicode digit;
    TypeBox uses JavaScript's RegExp, which allows neither. The validator translates the schema's patterns to match."""
    assert paths(lambda d: set_path(d, path, value))


def test_extension_keys_match_like_javascript():
    assert paths(lambda d: d.update(extensions={'cfcal.synth\n': 1}))
    assert paths(lambda d: d.update(extensions={'cfcal.synth': 1})) == []


def test_js_pattern():
    assert js_pattern('^[0-9a-f]{64}$') == '(?a)^[0-9a-f]{64}\\Z'
    assert js_pattern('^a\\$b[$]$') == '(?a)^a\\$b[$]\\Z'  # an escaped $ and a $ in a class are literal
    assert js_pattern('^[\\]$]x$') == '(?a)^[\\]$]x\\Z'
    assert js_pattern('^a.b[.]\\.$') == '(?a)^a[^\\n\\r\\u2028\\u2029]b[.]\\.\\Z'
    assert js_pattern('\\s[\\s]\\S') == f'(?a)[{JS_SPACE}][{JS_SPACE}][^{JS_SPACE}]'
    assert js_pattern('[a[&&~~||]') == '(?a)[a\\[\\&\\&\\~\\~\\|\\|]'
    assert js_pattern('(?:a)(?=b)(?!c)(?<=d)(?<!e)\\u0041') == '(?a)(?:a)(?=b)(?!c)(?<=d)(?<!e)\\u0041'


@pytest.mark.parametrize('pattern', ['\\p{L}', '\\P{L}', '(?<n>a)\\k<n>', '\\cJ', '\\u{41}', '\\u41', '\\uD83D\\uDE00', '(?i:a)',
                                     '(?i)a', '[\\S]', '[]', '[^]', 'a\\'])
def test_js_pattern_refuses_what_python_cannot_mirror(pattern):
    with pytest.raises(ValueError, match='no Python equivalent'):
        js_pattern(pattern)


def schema_patterns() -> list[str]:
    schema = json.loads((REPO_ROOT / 'docs' / 'schemas' / 'calibration-session.schema.json').read_text())
    patterns = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == 'pattern':
                    patterns.add(value)
                elif key == 'patternProperties':
                    patterns.update(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
    walk(schema)
    return sorted(patterns)


def node(script: str, data):
    """`script` run by Node on `data`, with `input` the parsed JSON; it prints the result as JSON."""
    wrapped = f'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{{const input=JSON.parse(s);console.log(JSON.stringify({script}))}})'
    result = subprocess.run(['node', '-e', wrapped], input=json.dumps(data).encode(), capture_output=True, check=True)
    return json.loads(result.stdout)


#: Patterns that exercise each construct the translator handles, besides the schema's own.
STRESS_PATTERNS = ['^\\s+$', '^\\S+$', '^a\\sb$', '^[\\s]+$', '^[^\\s]+$', '^[\\s\\d]$', '^\\w+$', '^\\W$', '^[\\w.]+$', '\\bab\\b',
                   '\\Bb', '^\\d+$', '^\\D$', '^[\\d]+$', '^a.c$', '^.+$', '^[^x]$', '^a$|^b$', '(a|b$)', '^x*$', '^[a[b]$',
                   '^[a&&b]$', '^\\u0041$', '^(?:a|b)(?=c).(?<!x)$']
#: Strings valid for one pattern or another; each pattern must accept at least one of them.
VALID = ['IMG_0012', 'a' * 64, '0123456789abcdef' * 4, 'cfcal.synth', 'cfcal', 'photos/a.jpg', 'mesh/scene.stl', '2026-12-29T18:00:00Z',
         '2026-12-29T18:00:00.123+01:00', 'board-1', 'my_board.v2', 'a', 'b', 'ab', 'a b', 'abc', 'acx', 'x', 'xx', '1', '12', 'a_b',
         ' ', '\t', 'A']
#: What is inserted into each valid string: line terminators, spaces JavaScript's \s knows, non-ASCII digits and letters
#: (Kelvin sign, dotless i…), an astral character, a lone surrogate, controls and path punctuation.
INSERTS = ['\n', '\r', '\r\n', '\u2028', '\u2029', '\u0085', '\t', '\v', '\f', ' ', '\u00a0', '\ufeff', '\u3000', '\u1680', '\u200a',
           '\u202f', '\u205f', '\u180e', '\u0663', '\uff12', '\U0001d7d8', 'é', '\u212a', 'ß', 'ı', 'İ', '😀', '\ud800', '\x00', '\x1c',
           '/', '\\', '.', '..', '-', '_', 'A', '0']


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
def test_every_schema_pattern_matches_like_node():
    """A differential check against Node, with the `u` flag TypeBox uses: every schema pattern and patternProperties key, and
    the stress patterns, on each valid string, the empty string, and each valid string with an insert at its start, middle
    and end or with a space around it."""
    import re
    patterns = schema_patterns() + STRESS_PATTERNS
    cases = [[p, v] for p in patterns for v in VALID]
    valid = node('input.map(([p,v])=>new RegExp(p,"u").test(v))', cases)
    accepted = {p: [v for (q, v), ok in zip(cases, valid) if ok and q == p] for p in patterns}
    assert [p for p in schema_patterns() if not accepted[p]] == []

    cases = []
    for p in patterns:
        samples = {'', ' '}
        for v in accepted[p] or VALID:
            samples |= {' ' + v, v + ' '} | {x for c in INSERTS for x in (c + v, v[:len(v) // 2] + c + v[len(v) // 2:], v + c)}
        cases += [[p, v] for v in sorted(samples)]
    expected = node('input.map(([p,v])=>new RegExp(p,"u").test(v))', cases)
    compiled = {p: re.compile(js_pattern(p)) for p in patterns}
    actual = [compiled[p].search(v) is not None for p, v in cases]
    assert [c for c, a, e in zip(cases, actual, expected) if a != e] == []
    assert len(cases) > 20_000


@pytest.mark.skipif(shutil.which('node') is None, reason='node is not installed')
def test_pattern_atoms_match_like_node_on_every_character():
    """`.`, `\\s`, `\\d`, `\\w`, `\\b` and their complements on every BMP code point (surrogates included) and some astral ones."""
    import re
    atoms = ['^.$', '^\\s$', '^\\S$', '^[\\s]$', '^[^\\s]$', '^\\d$', '^\\D$', '^\\w$', '^\\W$', '^[^x]$', '\\b', '^\\B$']
    points = list(range(0x10000)) + [0x10000, 0x1D7D8, 0x1F600, 0xE0001, 0xF0000, 0x10FFFF]
    script = ('input.atoms.map(a=>{const r=new RegExp(a,"u");'
              'return input.points.map(c=>r.test(String.fromCodePoint(c))?"1":"0").join("")})')
    expected = node(script, {'atoms': atoms, 'points': points})
    for atom, want in zip(atoms, expected):
        r = re.compile(js_pattern(atom))
        got = ''.join('1' if r.search(chr(c)) else '0' for c in points)
        assert [f'U+{c:04X}' for c, g, w in zip(points, got, want) if g != w][:10] == [], atom
