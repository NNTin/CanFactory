"""Scene specs: what `cfcal synth` generates. A spec is JSON; a preset is a full spec, and a user spec overrides parts of one.

Lengths are mm, angles degrees, image quantities px. Every key is listed in the presets below; an unknown key is an error, so
that a typo never silently falls back to a default.
"""
from __future__ import annotations

import copy
import json
import math

#: The marker layouts and the keys each takes.
LAYOUT_KEYS = {
    # Markers lying flat on the support surface (z = 0), around the object.
    'plane': {'layout', 'count', 'sizesMm', 'radiusMm'},
    # Support boxes on the surface, each with a marker on its top and on two sides.
    'box': {'layout', 'count', 'sizesMm', 'radiusMm', 'boxMm'},
    # Markers on cards at random heights and tilts, as on stands.
    'scattered': {'layout', 'count', 'sizesMm', 'radiusMm', 'heightMm', 'maxTiltDeg'},
}

_RING = {
    'image': {'width': 640, 'height': 480},
    # fx = fy = focalPx; the principal point is the image centre plus principalOffsetPx.
    'camera': {'focalPx': 560, 'principalOffsetPx': [3.2, -2.1], 'distortion': [-0.08, 0.05, 0.0004, -0.0003, 0.0]},
    # tag36h11 ids: 'random' (distinct ids drawn from 0–586) or an explicit list, one per marker in order.
    'ids': 'random',
    'markers': [{'layout': 'plane', 'count': 8, 'sizesMm': [40, 50, 60], 'radiusMm': [95, 250]}],
    # The object proxy: a box (sizeMm [x, y, z]) or a cylinder (radiusMm, heightMm, facets), standing at the origin.
    'object': {'shape': 'box', 'sizeMm': [60, 45, 50], 'radiusMm': 30, 'heightMm': 60, 'facets': 48},
    # Cameras on a ring around targetMm, looking at it, evenly spaced over arcDeg from a random start.
    'cameras': {'count': 8, 'radiusMm': 430, 'heightMm': 340, 'jitterMm': 15, 'rollDeg': 8, 'arcDeg': 360, 'targetMm': [0, 0, 15]},
    'degradations': {
        # Gaussian noise, σ in grey levels (0–255).
        'noiseSigma': 0,
        # Linear motion blur of lengthPx on a fraction of the images, at a random angle.
        'blur': {'lengthPx': 0, 'fraction': 0},
        # A disc over part of a fraction of the observed tags, covering `coverage` of its black square.
        'occlusion': {'fraction': 0, 'coverage': [0.15, 0.35]},
    },
    # A second group of markers and images, offsetMm away along x, that shares nothing with the first.
    'disconnected': {'markers': 0, 'images': 0, 'offsetMm': 6000, 'sizesMm': [50]},
    # supersample² rays per pixel; quietCells of white margin round the black square (tag cells).
    'render': {'supersample': 6, 'quietCells': 2},
}

PRESETS: dict[str, dict] = {
    'ring': _RING,
    # Every layout and mixed sizes, a cylinder proxy, mild noise.
    'mixed': {**copy.deepcopy(_RING),
              'markers': [{'layout': 'plane', 'count': 5, 'sizesMm': [35, 50, 70], 'radiusMm': [90, 250]},
                          {'layout': 'box', 'count': 2, 'sizesMm': [30, 40], 'radiusMm': [170, 290], 'boxMm': [95, 120]},
                          {'layout': 'scattered', 'count': 4, 'sizesMm': [30, 45], 'radiusMm': [100, 250], 'heightMm': [30, 110], 'maxTiltDeg': 45}],
              'object': {'shape': 'cylinder', 'sizeMm': [60, 45, 50], 'radiusMm': 32, 'heightMm': 70, 'facets': 48},
              'cameras': {**_RING['cameras'], 'count': 10},
              'degradations': {**_RING['degradations'], 'noiseSigma': 2}},
    # Everything that makes detection hard: small and oblique tags, noise, blur, occlusion, a disconnected image group.
    'degraded': {**copy.deepcopy(_RING),
                 'markers': [{'layout': 'plane', 'count': 6, 'sizesMm': [18, 25, 60], 'radiusMm': [95, 240]},
                             {'layout': 'scattered', 'count': 4, 'sizesMm': [40], 'radiusMm': [110, 240], 'heightMm': [20, 60], 'maxTiltDeg': 75}],
                 'object': {'shape': 'cylinder', 'sizeMm': [60, 45, 50], 'radiusMm': 28, 'heightMm': 55, 'facets': 48},
                 'cameras': {**_RING['cameras'], 'count': 6},
                 'degradations': {'noiseSigma': 6, 'blur': {'lengthPx': 7, 'fraction': 0.5},
                                  'occlusion': {'fraction': 0.3, 'coverage': [0.15, 0.35]}},
                 'disconnected': {'markers': 3, 'images': 2, 'offsetMm': 6000, 'sizesMm': [50]}},
}


class SpecError(ValueError):
    pass


class PlacementError(SpecError):
    """A layout that this attempt could not place without overlap; `generate` retries with another derived seed."""


def resolve_spec(preset: str = 'ring', override: dict | None = None) -> dict:
    """The preset with `override` merged over it (objects merge key by key; arrays and the marker list are replaced), checked."""
    if preset not in PRESETS:
        raise SpecError(f"Unknown preset {preset!r}; the presets are {', '.join(PRESETS)}.")
    spec = copy.deepcopy(PRESETS[preset])
    if override:
        _merge(spec, override, '')
    check_spec(spec)
    return spec


def load_spec_file(path) -> dict:
    def refuse(name):
        raise SpecError(f'{path}: JSON cannot hold {name}.')

    with open(path, encoding='utf-8') as file:
        try:
            value = json.load(file, parse_constant=refuse)
        except json.JSONDecodeError as error:
            raise SpecError(f'{path} is not JSON: {error}') from None
    if not isinstance(value, dict):
        raise SpecError(f'{path}: a scene spec is a JSON object.')
    return value


def _merge(base: dict, override: dict, path: str) -> None:
    for key, value in override.items():
        where = f'{path}.{key}' if path else key
        if key not in base:
            raise SpecError(f'Unknown spec key {where!r}.')
        if isinstance(base[key], dict):
            if not isinstance(value, dict):
                raise SpecError(f'{where} is an object of settings; got {value!r}.')
            _merge(base[key], value, where)
        else:
            base[key] = copy.deepcopy(value)


def _number(value, where: str, low: float | None = None, high: float | None = None, integer: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and not isinstance(value, int)):
        raise SpecError(f'{where} must be {"an integer" if integer else "a number"}, not {value!r}.')
    if not math.isfinite(value):
        raise SpecError(f'{where} must be finite, not {value}.')
    if (low is not None and value < low) or (high is not None and value > high):
        raise SpecError(f'{where} must be in [{low}, {high}], not {value}.')


def _range(value, where: str, low: float, high: float) -> None:
    if not isinstance(value, list) or len(value) != 2:
        raise SpecError(f'{where} must be [min, max].')
    for v in value:
        _number(v, where, low, high)
    if value[0] > value[1]:
        raise SpecError(f'{where} must be [min, max] with min ≤ max.')


def _sizes(value, where: str) -> None:
    if not isinstance(value, list) or not value:
        raise SpecError(f'{where} must be a non-empty list of black-square sizes (mm).')
    for v in value:
        _number(v, where, 4, 1000)


def check_spec(spec: dict) -> None:
    image = spec['image']
    _number(image['width'], 'image.width', 64, 8000, integer=True)
    _number(image['height'], 'image.height', 64, 8000, integer=True)
    camera = spec['camera']
    _number(camera['focalPx'], 'camera.focalPx', 10, 100_000)
    if not isinstance(camera['principalOffsetPx'], list) or len(camera['principalOffsetPx']) != 2:
        raise SpecError('camera.principalOffsetPx must be [du, dv].')
    if not isinstance(camera['distortion'], list) or len(camera['distortion']) != 5:
        raise SpecError('camera.distortion must be the opencv model’s [k1, k2, p1, p2, k3].')
    for v in [*camera['principalOffsetPx'], *camera['distortion']]:
        _number(v, 'camera', -1000, 1000)
    if not isinstance(spec['markers'], list) or not spec['markers']:
        raise SpecError('markers must be a non-empty list of layout groups.')
    for index, group in enumerate(spec['markers']):
        where = f'markers[{index}]'
        if not isinstance(group, dict) or group.get('layout') not in LAYOUT_KEYS:
            raise SpecError(f"{where}.layout must be one of {', '.join(LAYOUT_KEYS)}.")
        keys = LAYOUT_KEYS[group['layout']]
        if set(group) != keys:
            raise SpecError(f"{where} ({group['layout']}) takes exactly {sorted(keys)}; got {sorted(group)}.")
        _number(group['count'], f'{where}.count', 1, 200, integer=True)
        _sizes(group['sizesMm'], f'{where}.sizesMm')
        _range(group['radiusMm'], f'{where}.radiusMm', 0, 5000)
        if 'boxMm' in group:
            _range(group['boxMm'], f'{where}.boxMm', 10, 1000)
        if 'heightMm' in group:
            _range(group['heightMm'], f'{where}.heightMm', 0, 2000)
        if 'maxTiltDeg' in group:
            _number(group['maxTiltDeg'], f'{where}.maxTiltDeg', 0, 85)
    obj = spec['object']
    if obj['shape'] not in ('box', 'cylinder'):
        raise SpecError("object.shape must be 'box' or 'cylinder'.")
    if not isinstance(obj['sizeMm'], list) or len(obj['sizeMm']) != 3:
        raise SpecError('object.sizeMm must be [x, y, z].')
    for v in obj['sizeMm']:
        _number(v, 'object.sizeMm', 1, 2000)
    _number(obj['radiusMm'], 'object.radiusMm', 1, 2000)
    _number(obj['heightMm'], 'object.heightMm', 1, 2000)
    _number(obj['facets'], 'object.facets', 6, 256, integer=True)
    cams = spec['cameras']
    _number(cams['count'], 'cameras.count', 1, 500, integer=True)
    for key in ('radiusMm', 'heightMm'):
        _number(cams[key], f'cameras.{key}', 1, 10_000)
    _number(cams['jitterMm'], 'cameras.jitterMm', 0, 1000)
    _number(cams['rollDeg'], 'cameras.rollDeg', 0, 180)
    _number(cams['arcDeg'], 'cameras.arcDeg', 0, 360)
    if not isinstance(cams['targetMm'], list) or len(cams['targetMm']) != 3:
        raise SpecError('cameras.targetMm must be [x, y, z].')
    for v in cams['targetMm']:
        _number(v, 'cameras.targetMm', -10_000, 10_000)
    deg = spec['degradations']
    _number(deg['noiseSigma'], 'degradations.noiseSigma', 0, 100)
    _number(deg['blur']['lengthPx'], 'degradations.blur.lengthPx', 0, 100)
    _number(deg['blur']['fraction'], 'degradations.blur.fraction', 0, 1)
    _number(deg['occlusion']['fraction'], 'degradations.occlusion.fraction', 0, 1)
    _range(deg['occlusion']['coverage'], 'degradations.occlusion.coverage', 0, 1)
    dis = spec['disconnected']
    _number(dis['markers'], 'disconnected.markers', 0, 100, integer=True)
    _number(dis['images'], 'disconnected.images', 0, 100, integer=True)
    _number(dis['offsetMm'], 'disconnected.offsetMm', 1000, 9000)
    _sizes(dis['sizesMm'], 'disconnected.sizesMm')
    if (dis['markers'] == 0) != (dis['images'] == 0):
        raise SpecError('disconnected needs both markers and images, or neither.')
    render = spec['render']
    _number(render['supersample'], 'render.supersample', 1, 8, integer=True)
    _number(render['quietCells'], 'render.quietCells', 1, 4, integer=True)
    samples = image['width'] * image['height'] * render['supersample'] ** 2
    if samples > 24_000_000:
        raise SpecError(f'{samples} rays per image is too many (at most 24 000 000): lower render.supersample or the image size.')
    total = sum(g['count'] * (3 if g['layout'] == 'box' else 1) for g in spec['markers']) + dis['markers']
    if total > 587:
        raise SpecError(f'{total} markers is more than tag36h11’s 587 ids.')
    ids = spec['ids']
    if ids != 'random':
        if not isinstance(ids, list) or len(ids) != total or len(set(ids)) != total:
            raise SpecError(f"ids must be 'random' or {total} distinct tag36h11 ids, one per marker.")
        for v in ids:
            _number(v, 'ids', 0, 586, integer=True)
