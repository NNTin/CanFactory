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
    # Cards propped up on the support (#226): the card's lower edge on the surface, its plane tiltDeg [min, max] from the
    # surface (0 flat, 90 upright), facing outwards within ±30°. None of them lies flat on the support.
    'propped': {'layout', 'count', 'sizesMm', 'radiusMm', 'tiltDeg'},
    # Cards raised on blocks (#226): a block of heightMm [min, max] as wide as the card, the card on its top, tilted up to
    # maxTiltDeg (a wedge). Parallel to the support at most, never on it.
    'raised': {'layout', 'count', 'sizesMm', 'radiusMm', 'heightMm', 'maxTiltDeg'},
}

_RING = {
    'image': {'width': 640, 'height': 480},
    # fx = fy = focalPx; the principal point is the image centre plus principalOffsetPx.
    'camera': {'focalPx': 560, 'principalOffsetPx': [3.2, -2.1], 'distortion': [-0.08, 0.05, 0.0004, -0.0003, 0.0]},
    # tag36h11 ids: 'random' (distinct ids drawn from 0–586) or an explicit list, one per marker in order.
    'ids': 'random',
    'markers': [{'layout': 'plane', 'count': 8, 'sizesMm': [40, 50, 60], 'radiusMm': [95, 250]}],
    # The object proxy: a box (sizeMm [x, y, z]), a cylinder (radiusMm, heightMm, facets) or a stepped block (sizeMm overall: a
    # base with a smaller block on it, scene.stepped_parts), standing at the origin.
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

#: The most rays the renderer traces for one image: every ray holds a few float64 arrays at once, so this bounds the memory.
#: 50 M is a phone's 4032 × 3024 frame at supersample 2 (48.8 M rays, #209's phone-resolution rehearsal), 11 GB at the
#: peak; supersample 1 there leaves the tags' edges aliased, which the detector rightly flags as occluded.
MAX_RAYS = 50_000_000

#: Optional top-level keys, absent from the original presets so that their scenes (and the fixtures) stay byte for byte the
#: same: a spec that leaves them out gets these defaults. They serve the solve's tests (#189), at phone resolution, where
#: rendering every pixel would cost minutes per image.
OPTIONAL: dict[str, object] = {
    'observations': {
        # False: render no images; an observation is the exact projection of a marker the camera sees, decided geometrically
        # (faces the camera, corners in the image, edge ≥ 8 px, at least half of a 6 × 6 grid on its black square unhidden).
        'render': True,
        # Gaussian noise added to every observed corner, σ per axis (px); written as the observations' cornerSigmaPx.
        'cornerNoisePx': 0,
        # A fraction of the observations made outliers, as a covered tag that a detector misses would be: one corner moved
        # by a random shiftPx in a random direction. Not flagged: finding them is the solve's job.
        'outliers': {'fraction': 0, 'shiftPx': [1, 7]},
        # > 0: no camera sees a marker farther than this (mm), as walls or separate rooms would hide it.
        'maxDistanceMm': 0,
    },
    # Markers printed at another size than the inventory says: {marker: its index in placement order, printedMm}. The
    # session's sizeMm stays the registered size; the scene (and every projection) uses printedMm.
    'misprinted': [],
    # What a real print and a phone add (#211), all off by default. Print: the paper and toner grain, a peak-to-peak
    # fraction of the black–white contrast at a scale of grainMm on the paper, and the black printed as a 45° halftone screen
    # of halftonePitchMm with inkCoverage of each screen cell inked (1: solid). Phone: an unsharp mask of sharpenAmount at
    # sharpenSigmaPx (the halo a phone's sharpening leaves at edges), then a JPEG round trip at jpegQuality (0: none).
    'realism': {'printGrain': 0, 'grainMm': 0.08, 'halftonePitchMm': 0, 'inkCoverage': 1, 'sharpenAmount': 0,
                'sharpenSigmaPx': 1.0, 'jpegQuality': 0},
    # A real shoot's corner errors (#212), for the observations-only mode: what makes its corners fit worse than their stated
    # σ, and worse on the large tags than on the small ones (the rendered mode's print and phone effects are `realism`).
    'cornerErrors': {
        # How the observations state their corner σ: 'noise' (cornerSigmaPx = cornerNoisePx for every tag) or 'detect' (cfcal
        # detect's model: σ ∝ 1/√edge, cornerNoisePx at a 30 px edge). With 'detect' each tag's corner noise is its stated σ.
        'statedSigma': 'noise',
        # Unmodelled corner error (px per axis), not in cornerSigmaPx: JPEG blocking, print grain, halftone. It does not shrink
        # with the tag's size, so it is many × the stated σ of a large tag.
        'floorPx': 0,
        # Cards that are not flat (soft or uneven supports, paper lifting off the card): each marker's corners are moved out of
        # its plane by a twist, c0 and c2 by +h, c1 and c3 by −h, h uniform in ±warpMm per marker. No plane absorbs it.
        'warpMm': 0,
        # Bent cards (#227): each card bent as a cylinder, as paper on card bends, about an axis through its centre at a random
        # angle; its corners farthest from the axis sag by d, uniform in ±bendMm per marker, and the paper's length is kept (the
        # corners draw in). Given relative to the corners' mean plane: along an edge it draws the square in, along a diagonal it
        # also twists it.
        'bendMm': 0,
    },
    # A stand-in for the dense step's mesh (#226), written as scene.stl in the object's world frame when `write` is true: the
    # support and the object fused into one surface (a height field, in cellMm cells, over the markers' ring and marginMm
    # beyond), the blocks and the marker cards (0.5 mm thick) as their own bodies. The support is a hard table by default;
    # pileMm (σ of a random grain per cell) and waveMm (a smooth undulation of that amplitude) make it a carpet, and sunkMm
    # sinks the object into it. Only this mesh is uneven: the rendered images keep a flat ground.
    'sceneMesh': {'write': False, 'cellMm': 2.0, 'marginMm': 80.0, 'pileMm': 0, 'waveMm': 0, 'sunkMm': 0},
}

#: The reference edge (px) of the 'detect' σ model: a tag of this edge gets cornerNoisePx (cfcal.detect.quality.SIGMA_MODEL).
DETECT_REF_EDGE_PX = 30.0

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

#: A phone's main lens (4032 × 3024, 26 mm equivalent: f ≈ 26 / 43.27 × 5040 px), observations only, σ 0.25 px corners.
_PHONE = {'image': {'width': 4032, 'height': 3024},
          'camera': {'focalPx': 3030, 'principalOffsetPx': [9.5, -6.2], 'distortion': [0.06, -0.14, 0.0004, -0.0003, 0.05]},
          'observations': {'render': False, 'cornerNoisePx': 0.25, 'outliers': {'fraction': 0, 'shiftPx': [1, 7]}, 'maxDistanceMm': 0}}

PRESETS.update({
    # The solve's reference scene (#189): 100 mm tags flat round the object, seen from 0.5–1.5 m.
    'metric': {**copy.deepcopy(_RING), **copy.deepcopy(_PHONE),
               'markers': [{'layout': 'plane', 'count': 8, 'sizesMm': [100], 'radiusMm': [170, 380]}],
               'object': {'shape': 'box', 'sizeMm': [120, 90, 100], 'radiusMm': 30, 'heightMm': 60, 'facets': 48},
               'cameras': {'count': 24, 'radiusMm': [380, 1000], 'heightMm': [300, 750], 'jitterMm': 0, 'rollDeg': 10,
                           'arcDeg': 360, 'targetMm': [0, 0, 0]}},
    # Mixed sizes (50/100/150 mm) on every layout, from varied heights and distances.
    'metric-mixed': {**copy.deepcopy(_RING), **copy.deepcopy(_PHONE),
                     'markers': [{'layout': 'plane', 'count': 6, 'sizesMm': [50, 100, 150], 'radiusMm': [180, 480]},
                                 {'layout': 'box', 'count': 1, 'sizesMm': [50], 'radiusMm': [250, 400], 'boxMm': [150, 170]},
                                 {'layout': 'scattered', 'count': 4, 'sizesMm': [50, 100], 'radiusMm': [180, 450],
                                  'heightMm': [80, 200], 'maxTiltDeg': 50}],
                     'object': {'shape': 'cylinder', 'sizeMm': [60, 45, 50], 'radiusMm': 60, 'heightMm': 120, 'facets': 48},
                     'cameras': {'count': 30, 'radiusMm': [400, 1300], 'heightMm': [150, 900], 'jitterMm': 0, 'rollDeg': 25,
                                 'arcDeg': 360, 'targetMm': [0, 0, 30]}},
    # The planar-pose flip trap: small tags nearly facing cameras high above them, where both IPPE solutions fit a single
    # view about equally well, at a modest resolution.
    'ippe-trap': {**copy.deepcopy(_RING), **copy.deepcopy(_PHONE),
                  'image': {'width': 1280, 'height': 960},
                  'camera': {'focalPx': 1000, 'principalOffsetPx': [2.5, -1.5], 'distortion': [-0.05, 0.03, 0.0002, -0.0001, 0.0]},
                  'markers': [{'layout': 'plane', 'count': 8, 'sizesMm': [20, 25], 'radiusMm': [60, 220]}],
                  'object': {'shape': 'box', 'sizeMm': [40, 40, 20], 'radiusMm': 30, 'heightMm': 60, 'facets': 48},
                  'cameras': {'count': 12, 'radiusMm': [60, 160], 'heightMm': [650, 850], 'jitterMm': 0, 'rollDeg': 180,
                              'arcDeg': 360, 'targetMm': [0, 0, 0]}},
    # The size of a real shoot: 60 images, 20 markers.
    'large': {**copy.deepcopy(_RING), **copy.deepcopy(_PHONE),
              'markers': [{'layout': 'plane', 'count': 12, 'sizesMm': [50, 75, 100], 'radiusMm': [170, 600]},
                          {'layout': 'box', 'count': 1, 'sizesMm': [50], 'radiusMm': [300, 450], 'boxMm': [150, 170]},
                          {'layout': 'scattered', 'count': 5, 'sizesMm': [50, 75], 'radiusMm': [200, 550], 'heightMm': [80, 220],
                           'maxTiltDeg': 45}],
              'object': {'shape': 'box', 'sizeMm': [120, 90, 100], 'radiusMm': 30, 'heightMm': 60, 'facets': 48},
              'cameras': {'count': 60, 'radiusMm': [450, 1300], 'heightMm': [250, 900], 'jitterMm': 0, 'rollDeg': 20,
                          'arcDeg': 360, 'targetMm': [0, 0, 20]}},
})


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
        if not path and key not in base and key in OPTIONAL:
            base[key] = copy.deepcopy(OPTIONAL[key])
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


def option(spec: dict, key: str):
    """An OPTIONAL key's value: the spec's own, else the default."""
    return spec[key] if key in spec else copy.deepcopy(OPTIONAL[key])


def check_spec(spec: dict) -> None:
    for key in spec:
        if key not in _RING and key not in OPTIONAL:
            raise SpecError(f'Unknown spec key {key!r}.')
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
        if 'tiltDeg' in group:
            _range(group['tiltDeg'], f'{where}.tiltDeg', 5, 85)
    obj = spec['object']
    if obj['shape'] not in ('box', 'cylinder', 'stepped'):
        raise SpecError("object.shape must be 'box', 'cylinder' or 'stepped'.")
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
        # A number (each camera ± jitterMm), or [min, max]: each camera drawn uniformly in it.
        if isinstance(cams[key], list):
            _range(cams[key], f'cameras.{key}', 1, 10_000)
        else:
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
    obs = option(spec, 'observations')
    if not isinstance(obs, dict) or set(obs) != set(OPTIONAL['observations']):
        raise SpecError(f"observations takes exactly {sorted(OPTIONAL['observations'])}.")
    if not isinstance(obs['render'], bool):
        raise SpecError('observations.render must be true or false.')
    _number(obs['cornerNoisePx'], 'observations.cornerNoisePx', 0, 20)
    if not isinstance(obs['outliers'], dict) or set(obs['outliers']) != {'fraction', 'shiftPx'}:
        raise SpecError('observations.outliers takes exactly fraction and shiftPx.')
    _number(obs['outliers']['fraction'], 'observations.outliers.fraction', 0, 1)
    _range(obs['outliers']['shiftPx'], 'observations.outliers.shiftPx', 0, 1000)
    _number(obs['maxDistanceMm'], 'observations.maxDistanceMm', 0, 100_000)
    samples = image['width'] * image['height'] * render['supersample'] ** 2
    if obs['render'] and samples > MAX_RAYS:
        raise SpecError(f'{samples} rays per image is too many (at most {MAX_RAYS:,}): lower render.supersample or the image size.'
                        .replace(',', ' '))
    total = sum(g['count'] * (3 if g['layout'] == 'box' else 1) for g in spec['markers']) + dis['markers']
    if total > 587:
        raise SpecError(f'{total} markers is more than tag36h11’s 587 ids.')
    realism = option(spec, 'realism')
    if not isinstance(realism, dict) or set(realism) != set(OPTIONAL['realism']):
        raise SpecError(f"realism takes exactly {sorted(OPTIONAL['realism'])}.")
    _number(realism['printGrain'], 'realism.printGrain', 0, 1)
    _number(realism['grainMm'], 'realism.grainMm', 0.01, 10)
    _number(realism['halftonePitchMm'], 'realism.halftonePitchMm', 0, 5)
    _number(realism['inkCoverage'], 'realism.inkCoverage', 0.5, 1)
    _number(realism['sharpenAmount'], 'realism.sharpenAmount', 0, 5)
    _number(realism['sharpenSigmaPx'], 'realism.sharpenSigmaPx', 0.3, 10)
    _number(realism['jpegQuality'], 'realism.jpegQuality', 0, 100, integer=True)
    misprinted = option(spec, 'misprinted')
    if not isinstance(misprinted, list):
        raise SpecError('misprinted must be a list of {marker, printedMm}.')
    seen = set()
    for index, entry in enumerate(misprinted):
        if not isinstance(entry, dict) or set(entry) != {'marker', 'printedMm'}:
            raise SpecError(f'misprinted[{index}] takes exactly marker and printedMm.')
        _number(entry['marker'], f'misprinted[{index}].marker', 0, total - 1, integer=True)
        _number(entry['printedMm'], f'misprinted[{index}].printedMm', 4, 1000)
        if entry['marker'] in seen:
            raise SpecError(f"misprinted lists marker {entry['marker']} twice.")
        seen.add(entry['marker'])
    errors = option(spec, 'cornerErrors')
    if not isinstance(errors, dict) or set(errors) != set(OPTIONAL['cornerErrors']):
        raise SpecError(f"cornerErrors takes exactly {sorted(OPTIONAL['cornerErrors'])}.")
    if errors['statedSigma'] not in ('noise', 'detect'):
        raise SpecError("cornerErrors.statedSigma must be 'noise' or 'detect'.")
    _number(errors['floorPx'], 'cornerErrors.floorPx', 0, 20)
    _number(errors['warpMm'], 'cornerErrors.warpMm', 0, 50)
    _number(errors['bendMm'], 'cornerErrors.bendMm', 0, 50)
    if obs['render'] and errors != OPTIONAL['cornerErrors']:
        raise SpecError('cornerErrors applies to the observations-only mode (observations.render false).')
    mesh = option(spec, 'sceneMesh')
    if not isinstance(mesh, dict) or set(mesh) != set(OPTIONAL['sceneMesh']):
        raise SpecError(f"sceneMesh takes exactly {sorted(OPTIONAL['sceneMesh'])}.")
    if not isinstance(mesh['write'], bool):
        raise SpecError('sceneMesh.write must be true or false.')
    _number(mesh['cellMm'], 'sceneMesh.cellMm', 0.5, 20)
    _number(mesh['marginMm'], 'sceneMesh.marginMm', 0, 1000)
    _number(mesh['pileMm'], 'sceneMesh.pileMm', 0, 10)
    _number(mesh['waveMm'], 'sceneMesh.waveMm', 0, 20)
    _number(mesh['sunkMm'], 'sceneMesh.sunkMm', 0, 50)
    ids = spec['ids']
    if ids != 'random':
        if not isinstance(ids, list) or len(ids) != total or len(set(ids)) != total:
            raise SpecError(f"ids must be 'random' or {total} distinct tag36h11 ids, one per marker.")
        for v in ids:
            _number(v, 'ids', 0, 586, integer=True)
