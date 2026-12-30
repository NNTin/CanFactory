"""Reading, validating and writing CalibrationSession documents (docs/calibration.md, "Validation").

`validate` mirrors `validateCalibrationSession` in packages/contracts/src/calibration/validate.ts: the size gate, then the JSON
Schema (docs/schemas/calibration-session.schema.json, the one the TypeBox schema generates), then the same referential checks,
at most 100 issues. Paths are JSON Pointers. The messages are worded like the TypeScript ones but schema messages come from
`jsonschema`, not TypeBox, so they differ in wording; a document gets issues on the same paths from both.

Two differences from the TypeScript validator, both deliberate:

- **Size:** the TypeScript gate is `JSON.stringify(value).length`, which counts UTF-16 code units of compact JSON, not UTF-8
  bytes. `json_length` reproduces exactly that count (ECMAScript number formatting, the same escapes, astral characters as two
  units), so both sides refuse the same documents. It is the size limit of the schema, `CALIBRATION_LIMITS.bytes`, despite its
  name: a document of non-ASCII text can be larger than 10 MB as UTF-8 and still pass.
- **Extensions:** the schema only requires each `extensions` key to be a slug. `extension_warnings` also reports keys without a
  namespace (`cfcal.debug`, not `debug`); they are warnings, not issues, so that a document the browser accepts is accepted
  here. cfcal writes only `cfcal.*` keys.

Patterns are the schema's ECMAScript regular expressions, run with the `u` flag as TypeBox runs them; `js_pattern` translates
them so that Python's `re` matches the same strings (`$`, `.`, `\\s`, ASCII `\\d`; see its docstring), and a differential test
checks it against Node.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, NamedTuple

import jsonschema

from cfcal import __version__
from cfcal.markers import marker_key, signed_area

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_PATH = Path(os.environ.get('CFCAL_SCHEMA', REPO_ROOT / 'docs' / 'schemas' / 'calibration-session.schema.json'))

#: CALIBRATION_LIMITS in packages/contracts/src/calibration/schema.ts, the ones the checks beyond the schema use.
MAX_LENGTH = 10_000_000
MAX_ISSUES = 100
QUATERNION_TOLERANCE = 1e-6
MAX_PROVENANCE = 100
DISTORTION_LENGTHS = {'opencv': 5}
SESSION_ONLY = ('cameras', 'images', 'observations', 'solution', 'reconstruction', 'validation')


class Issue(NamedTuple):
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path or '/'}: {self.message}"


class SessionError(Exception):
    """A document that is not a valid session, with its issues."""

    def __init__(self, what: str, issues: list[Issue]):
        self.issues = issues
        shown = '\n'.join(f'  {issue}' for issue in issues[:20])
        more = f'\n  … and {len(issues) - 20} more' if len(issues) > 20 else ''
        super().__init__(f'{what} is not a valid calibration session:\n{shown}{more}')


@lru_cache(maxsize=None)
def _validator(path: Path = SCHEMA_PATH) -> jsonschema.Draft7Validator:
    schema = json.loads(path.read_text(encoding='utf-8'))
    jsonschema.Draft7Validator.check_schema(schema)
    return jsonschema.Draft7Validator(_js_patterns(schema))


#: JavaScript's `.` without the `s` flag: anything but a line terminator. Python's `.` excludes only `\\n`.
JS_DOT = '[^\\n\\r\\u2028\\u2029]'
#: The members of JavaScript's `\\s`: WhiteSpace and LineTerminator, Unicode's Zs included. Python's, with `(?a)`, is ASCII.
JS_SPACE = '\\t\\n\\v\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff'
_HEX4 = frozenset('0123456789abcdefABCDEF')


def js_pattern(pattern: str) -> str:
    """A JSON Schema `pattern` as TypeBox runs it (`new RegExp(pattern, 'u')`) as a Python `re` pattern that matches the same
    strings.

    With the `u` flag JavaScript, like Python, matches code points, and its `\\d`, `\\w` and `\\b` are ASCII; Python's `$`
    also matches just before a trailing newline, its `.` excludes only `\\n` and its `\\s` (ASCII under `(?a)`) misses
    JavaScript's Unicode spaces. So `(?a)` makes `\\d`, `\\w` and `\\b` ASCII and, outside a character class, every `$` anchor
    becomes `\\Z` (the true end of the string) and every `.` becomes `JS_DOT`; `\\s` and `\\S` become JavaScript's set
    `JS_SPACE`. `[`, `&`, `~` and `|` in a class are escaped: literal in JavaScript, set operators to come in Python.

    What Python cannot mirror is refused with a ValueError rather than matched differently: `\\p{…}`, `\\k<…>`, `\\cX`,
    `\\u{…}`, a surrogate `\\uXXXX` (a pair is one code point in JavaScript, two in Python), named groups, inline flags, `\\S`
    in a class, and the empty classes `[]` and `[^]`. Without the translation, `"IMG_0001\\n"`, a sha256 with a trailing
    newline or a file name with a `\\r` would pass here and fail in the browser.
    """
    def refuse(what: str):
        raise ValueError(f'Pattern {pattern!r}: {what} has no Python equivalent.')

    out, i, n, in_class = [], 0, len(pattern), False
    while i < n:
        ch = pattern[i]
        if ch == '\\':
            if i + 1 == n:
                refuse('a trailing backslash')
            e = pattern[i + 1]
            if e in 'pPkc':
                refuse(f'\\{e}')
            if e == 'u':
                digits = pattern[i + 2:i + 6]
                if len(digits) < 4 or not set(digits) <= _HEX4:
                    refuse('\\u{…} or a short \\u escape')
                if 0xD800 <= int(digits, 16) <= 0xDFFF:
                    refuse('a surrogate \\u escape')
                out.append(pattern[i:i + 6]); i += 6
                continue
            if e == 's':
                out.append(JS_SPACE if in_class else f'[{JS_SPACE}]')
            elif e == 'S':
                if in_class:
                    refuse('\\S in a character class')
                out.append(f'[^{JS_SPACE}]')
            else:
                out.append(ch + e)
            i += 2
            continue
        if in_class:
            if ch == ']':
                in_class = False
                out.append(ch)
            else:
                out.append('\\' + ch if ch in '[&~|' else ch)
        elif ch == '[':
            j = i + 2 if pattern.startswith('[^', i) else i + 1
            if j < n and pattern[j] == ']':
                refuse('an empty class')
            out.append(pattern[i:j]); in_class = True; i = j
            continue
        elif ch == '(' and pattern.startswith('(?', i) and not pattern.startswith(('(?:', '(?=', '(?!', '(?<=', '(?<!'), i):
            refuse('a named group or inline flags')
        elif ch == '$':
            out.append('\\Z')
        elif ch == '.':
            out.append(JS_DOT)
        else:
            out.append(ch)
        i += 1
    return '(?a)' + ''.join(out)


def _js_patterns(node):
    """The schema with every `pattern` and `patternProperties` key translated by `js_pattern`."""
    if isinstance(node, list):
        return [_js_patterns(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key == 'pattern' and isinstance(value, str):
            out[key] = js_pattern(value)
        elif key == 'patternProperties' and isinstance(value, dict):
            out[key] = {js_pattern(k): _js_patterns(v) for k, v in value.items()}
        else:
            out[key] = _js_patterns(value)
    return out


# --- size, as the TypeScript validator measures it -------------------------------------------------------------------


def js_number(value: float) -> str:
    """A finite number as ECMAScript's Number::toString writes it (what JSON.stringify writes)."""
    if isinstance(value, bool):
        raise TypeError('A boolean is not a number.')
    if isinstance(value, int) and abs(value) < 2**53:
        return str(value)
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('JSON cannot hold NaN or Infinity.')
    if value == 0:
        return '0'
    sign = '-' if value < 0 else ''
    # repr gives the shortest digits that round-trip, as ECMAScript requires.
    _, digits, exponent = Decimal(repr(abs(value))).as_tuple()
    text = ''.join(map(str, digits)).rstrip('0')
    exponent += len(digits) - len(text)
    k = len(text)
    n = k + exponent  # value = 0.text × 10^n
    if k <= n <= 21:
        body = text + '0' * (n - k)
    elif 0 < n <= 21:
        body = text[:n] + '.' + text[n:]
    elif -6 < n <= 0:
        body = '0.' + '0' * (-n) + text
    else:
        e = n - 1
        body = (text if k == 1 else text[0] + '.' + text[1:]) + 'e' + ('+' if e >= 0 else '-') + str(abs(e))
    return sign + body


def json_length(value: Any) -> int:
    """`JSON.stringify(value).length`: UTF-16 code units of compact JSON, as validate.ts's size gate counts."""
    def length(v: Any) -> int:
        if v is None or v is True or v is False:
            return 4 if v is not False else 5
        if isinstance(v, (int, float)):
            return len(js_number(v))
        if isinstance(v, str):
            return _string_length(v)
        if isinstance(v, (list, tuple)):
            return 2 + max(len(v) - 1, 0) + sum(length(item) for item in v)
        if isinstance(v, dict):
            return 2 + max(len(v) - 1, 0) + sum(_string_length(str(k)) + 1 + length(item) for k, item in v.items())
        raise TypeError(f'{type(v).__name__} is not JSON.')
    return length(value)


def _string_length(text: str) -> int:
    encoded = json.dumps(text, ensure_ascii=False)
    return len(encoded.encode('utf-16-le')) // 2


# --- validation ------------------------------------------------------------------------------------------------------


def validate(doc: Any) -> list[Issue]:
    """Every problem with a session or inventory, as (JSON Pointer, message) issues; empty when it is valid."""
    try:
        size = json_length(doc)
    except (TypeError, ValueError):
        return [Issue('', 'The document is not JSON.')]
    if size > MAX_LENGTH:
        return [Issue('', f'The document is {math.ceil(size / 1_000_000)} MB as JSON; a session is at most {MAX_LENGTH // 1_000_000} MB.')]
    errors = list(_validator().iter_errors(doc))
    if errors:
        seen: set[tuple[str, str]] = set()
        issues: list[Issue] = []
        for error in sorted(errors, key=lambda e: [str(p) for p in e.absolute_path]):
            issue = Issue(_pointer(error.absolute_path), error.message)
            if (issue.path, issue.message) in seen:
                continue
            seen.add((issue.path, issue.message))
            issues.append(issue)
            if len(issues) >= MAX_ISSUES:
                break
        return issues
    issues = []
    try:
        _session_issues(doc, issues)
    except _Enough:
        pass
    return issues


def extension_warnings(doc: dict) -> list[Issue]:
    """`extensions` keys without a namespace (`cfcal.debug`, not `debug`). Not errors: see the module docstring."""
    return [Issue(f'/extensions/{_escape(key)}', f'Extension key {key!r} has no namespace; use e.g. "<tool>.{key}".')
            for key in (doc.get('extensions') or {}) if '.' not in key]


class _Enough(Exception):
    pass


def _pointer(parts) -> str:
    return ''.join(f'/{_escape(str(p))}' for p in parts)


def _escape(token: str) -> str:
    return token.replace('~', '~0').replace('/', '~1')


def _show(ref: dict) -> str:
    return f"{ref['family']} {ref['markerId']}"


def _quaternion_issue(q) -> str | None:
    norm = math.sqrt(sum(c * c for c in q))
    if abs(norm - 1) > QUATERNION_TOLERANCE:
        return f'The quaternion’s norm is {norm}; it must be 1 (±{QUATERNION_TOLERANCE}).'
    return None


def _is_identity(pose: dict) -> bool:
    q, t = pose['q'], pose['tMm']
    return (abs(q[0] - 1) <= QUATERNION_TOLERANCE and all(abs(c) <= QUATERNION_TOLERANCE for c in q[1:])
            and all(abs(c) <= 1e-6 for c in t))


def _session_issues(doc: dict, issues: list[Issue]) -> None:
    """The checks beyond the schema, in the order validate.ts makes them."""
    def issue(path: str, message: str) -> None:
        issues.append(Issue(path, message))
        if len(issues) >= MAX_ISSUES:
            raise _Enough

    def unique(items: list, key_of: Callable, path: Callable[[int], str], what: Callable) -> dict:
        first: dict = {}
        for index, item in enumerate(items):
            key = key_of(item)
            if key in first:
                issue(path(index), f'{what(item)} is listed twice (also at index {first[key]}).')
            else:
                first[key] = index
        return first

    if doc['kind'] == 'canfactory.marker-inventory':
        for section in SESSION_ONLY:
            if section in doc:
                issue(f'/{section}', f'A marker inventory holds only markers: remove {section}, or make the document a canfactory.calibration-session.')

    markers = unique(doc['markers'], marker_key, lambda i: f'/markers/{i}/id', lambda m: f"Marker {m['family']} {m['id']}")

    cameras = doc.get('cameras', [])
    camera_index = unique(cameras, lambda c: c['id'], lambda i: f'/cameras/{i}/id', lambda c: f"Camera {c['id']}")
    for index, camera in enumerate(cameras):
        length = DISTORTION_LENGTHS[camera['model']]
        if len(camera['distortion']) != length:
            issue(f'/cameras/{index}/distortion', f"The {camera['model']} model has {length} distortion coefficients, not {len(camera['distortion'])}.")
        sigma = (camera.get('stddev') or {}).get('distortion')
        if sigma is not None and len(sigma) != length:
            issue(f'/cameras/{index}/stddev/distortion', f"The {camera['model']} model has {length} distortion coefficients, so {length} σ, not {len(sigma)}.")

    images = doc.get('images', [])
    image_index = unique(images, lambda i: i['id'], lambda i: f'/images/{i}/id', lambda i: f"Image {i['id']}")
    for index, image in enumerate(images):
        at = camera_index.get(image['cameraId'])
        if at is None:
            issue(f'/images/{index}/cameraId', f"Image {image['id']} references camera {image['cameraId']}, which is not in cameras.")
            continue
        camera = cameras[at]
        if (camera['width'], camera['height']) != (image['width'], image['height']):
            issue(f'/images/{index}', f"Image {image['id']} is {image['width']} × {image['height']} px, but camera {camera['id']} is "
                  f"{camera['width']} × {camera['height']} px: intrinsics hold for one size and orientation.")

    observations = doc.get('observations', [])
    unique(observations, lambda o: f"{o['imageId']}\n{marker_key(o)}", lambda i: f'/observations/{i}',
           lambda o: f"The observation of {_show(o)} in image {o['imageId']}")
    for index, o in enumerate(observations):
        path = f'/observations/{index}'
        if o['imageId'] not in image_index:
            issue(f'{path}/imageId', f"The observation references image {o['imageId']}, which is not in images.")
        if marker_key(o) not in markers:
            issue(f'{path}/markerId', f'The observation references marker {_show(o)}, which is not in markers.')
        corners = o['corners']
        if len(corners) != 4 or not all(isinstance(p, list) and len(p) == 2 and all(math.isfinite(c) for c in p) for p in corners):
            issue(f'{path}/corners', 'corners must be exactly 4 finite points [u, v].')
            continue
        area = signed_area(corners)
        if area <= 0:
            issue(f'{path}/corners', 'The corners enclose no area.' if area == 0 else
                  'The corners run anticlockwise in the image: c0..c3 are the black square’s TL, TR, BR, BL as printed, '
                  'clockwise in the image (OpenCV ArUco order).')

    solution = doc.get('solution')
    if solution is not None:
        components = solution['components']
        component_index = unique(components, lambda c: c['id'], lambda i: f'/solution/components/{i}/id', lambda c: f"Component {c['id']}")
        image_component: dict[str, int] = {}
        marker_component: dict[str, int] = {}
        for c, component in enumerate(components):
            path = f'/solution/components/{c}'
            for i, image_id in enumerate(component['imageIds']):
                if image_id not in image_index:
                    issue(f'{path}/imageIds/{i}', f"Component {component['id']} lists image {image_id}, which is not in images.")
                if image_id in image_component:
                    issue(f'{path}/imageIds/{i}', f'Image {image_id} is also in component {image_component[image_id]}: components don’t share images.')
                else:
                    image_component[image_id] = component['id']
            for m, ref in enumerate(component['markers']):
                key = marker_key(ref)
                if key not in markers:
                    issue(f'{path}/markers/{m}', f"Component {component['id']} lists marker {_show(ref)}, which is not in markers.")
                if key in marker_component:
                    issue(f'{path}/markers/{m}', f'Marker {_show(ref)} is also in component {marker_component[key]}: components don’t share markers.')
                else:
                    marker_component[key] = component['id']
            if not any(marker_key(ref) == marker_key(component['anchor']) for ref in component['markers']):
                issue(f'{path}/anchor', f"Component {component['id']}’s anchor {_show(component['anchor'])} is not one of its markers.")
        anchors = {marker_key(c['anchor']) for c in components}

        poses = solution['cameraPoses']
        unique(poses, lambda p: p['imageId'], lambda i: f'/solution/cameraPoses/{i}', lambda p: f"The pose of image {p['imageId']}")
        for index, pose in enumerate(poses):
            path = f'/solution/cameraPoses/{index}'
            if pose['imageId'] not in image_index:
                issue(f'{path}/imageId', f"The pose references image {pose['imageId']}, which is not in images.")
            if pose['componentId'] not in component_index:
                issue(f'{path}/componentId', f"The pose references component {pose['componentId']}, which is not in solution.components.")
            elif image_component.get(pose['imageId']) != pose['componentId']:
                issue(f'{path}/componentId', f"Image {pose['imageId']} is not in component {pose['componentId']}.")
            q = _quaternion_issue(pose['worldFromCamera']['q'])
            if q:
                issue(f'{path}/worldFromCamera/q', q)

        poses = solution['markerPoses']
        unique(poses, marker_key, lambda i: f'/solution/markerPoses/{i}', lambda p: f'The pose of marker {_show(p)}')
        for index, pose in enumerate(poses):
            path = f'/solution/markerPoses/{index}'
            key = marker_key(pose)
            if key not in markers:
                issue(f'{path}/markerId', f'The pose references marker {_show(pose)}, which is not in markers.')
            if pose['componentId'] not in component_index:
                issue(f'{path}/componentId', f"The pose references component {pose['componentId']}, which is not in solution.components.")
            elif marker_component.get(key) != pose['componentId']:
                issue(f'{path}/componentId', f"Marker {_show(pose)} is not in component {pose['componentId']}.")
            q = _quaternion_issue(pose['worldFromMarker']['q'])
            if q:
                issue(f'{path}/worldFromMarker/q', q)
            elif key in anchors and not _is_identity(pose['worldFromMarker']):
                issue(f'{path}/worldFromMarker', f'Marker {_show(pose)} is its component’s anchor, so its pose is the identity: q [1, 0, 0, 0], tMm [0, 0, 0].')

    reconstruction = doc.get('reconstruction')
    if reconstruction is not None:
        if not any(c['id'] == reconstruction['componentId'] for c in (solution or {}).get('components', [])):
            issue('/reconstruction/componentId', f"The reconstruction references component {reconstruction['componentId']}, which is not in solution.components.")
        sim3 = (reconstruction.get('alignment') or {}).get('worldFromModel')
        q = sim3 and _quaternion_issue(sim3['q'])
        if q:
            issue('/reconstruction/alignment/worldFromModel/q', q)

    unique((doc.get('validation') or {}).get('checks', []), lambda c: c['id'], lambda i: f'/validation/checks/{i}/id', lambda c: f"Check {c['id']}")


# --- reading and writing ---------------------------------------------------------------------------------------------


def _refuse_constant(name: str):
    raise ValueError(f'JSON cannot hold {name}.')


def parse(text: str) -> Any:
    """JSON as JSON.parse reads it: NaN and Infinity, which Python's json accepts, are refused."""
    return json.loads(text, parse_constant=_refuse_constant)


def dumps(doc: Any) -> str:
    """The document as cfcal writes it: 2-space indent, keys in insertion order, UTF-8, a final newline. Stable for equal input."""
    return json.dumps(doc, indent=2, ensure_ascii=False, allow_nan=False) + '\n'


def read_session(path: Path | str) -> dict:
    """A session from a file, validated. Raises SessionError when it is not valid."""
    path = Path(path)
    try:
        doc = parse(path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeDecodeError) as error:
        raise SessionError(str(path), [Issue('', f'The file is not JSON: {error}')]) from None
    issues = validate(doc)
    if issues:
        raise SessionError(str(path), issues)
    return doc


def write_session(path: Path | str, doc: dict) -> None:
    """Validate, then write. A tool never writes an invalid session."""
    issues = validate(doc)
    if issues:
        raise SessionError(f'The session for {path}', issues)
    Path(path).write_text(dumps(doc), encoding='utf-8')


def provenance_entry(step: str, args: list[str] | None = None, at: _dt.datetime | None | bool = True, notes: str | None = None) -> dict:
    """cfcal's provenance entry. `at=True` stamps the current UTC time; `at=None` leaves it out (for reproducible output)."""
    entry: dict = {'tool': 'cfcal', 'version': __version__, 'step': step}
    if at is True:
        at = _dt.datetime.now(_dt.timezone.utc)
    if isinstance(at, _dt.datetime):
        entry['at'] = at.astimezone(_dt.timezone.utc).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')
    if args is not None:
        entry['args'] = [str(a)[:256] for a in args][:64]
    if notes:
        entry['notes'] = notes[:2000]
    return entry


def append_provenance(doc: dict, entry: dict) -> dict:
    provenance = doc.setdefault('provenance', [])
    if len(provenance) >= MAX_PROVENANCE:
        raise SessionError('The session', [Issue('/provenance', f'The provenance is full ({MAX_PROVENANCE} steps); start a new session from this one.')])
    provenance.append(entry)
    return doc


def run_step(source: Path | str, target: Path | str, step: str, args: list[str], transform: Callable[[dict], dict | None]) -> dict:
    """The shape of every session command: read and validate `source`, transform it, append provenance, validate, write `target`."""
    doc = read_session(source)
    result = transform(doc)
    doc = doc if result is None else result
    append_provenance(doc, provenance_entry(step, args))
    write_session(target, doc)
    return doc
