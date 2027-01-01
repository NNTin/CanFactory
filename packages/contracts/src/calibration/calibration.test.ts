import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  CALIBRATION_LIMITS, CALIBRATION_OBSERVATION_FLAGS, calibrationSessionJsonSchema, validateCalibrationSession, type CalibrationMarker, type CalibrationSession,
} from '../index.ts';

const read = (name: string): unknown => JSON.parse(readFileSync(new URL(`../../../../docs/schemas/${name}`, import.meta.url), 'utf8'));
/** The checked-in example (docs/schemas/examples/calibration-session.json): three markers, one camera, two images, solved and validated. */
const example = () => read('examples/calibration-session.json') as CalibrationSession;
const inventory = () => read('examples/marker-inventory.json') as CalibrationSession;

/** The issues of the example after a change. */
function issuesAfter(change: (doc: CalibrationSession) => void) {
  const doc = example(); change(doc);
  return validateCalibrationSession(doc);
}
const paths = (change: (doc: CalibrationSession) => void) => issuesAfter(change).map(issue => issue.path);
const required = <T>(value: T | undefined): T => { if (value === undefined) throw new Error('missing'); return value; };
const solution = (doc: CalibrationSession) => required(doc.solution);

describe('calibration session', () => {
  it('accepts the example and the inventory-only document', () => {
    expect(validateCalibrationSession(example())).toEqual([]);
    expect(validateCalibrationSession(inventory())).toEqual([]);
    const bare = { schemaVersion: 1, kind: 'canfactory.marker-inventory', conventions: 'canfactory-calibration-v1', units: { length: 'mm', angle: 'rad', image: 'px' }, markers: [] };
    expect(validateCalibrationSession(bare)).toEqual([]);
  });

  it('keeps an inventory to markers', () => {
    const doc = example(); doc.kind = 'canfactory.marker-inventory';
    expect(validateCalibrationSession(doc).map(issue => issue.path)).toEqual(['/cameras', '/images', '/observations', '/solution', '/reconstruction', '/validation']);
  });

  it('reports schema problems by field, and checks nothing further', () => {
    expect(validateCalibrationSession(null)[0]?.path).toBe('');
    expect(paths(d => { (d as { schemaVersion: number }).schemaVersion = 2; })).toContain('/schemaVersion');
    expect(paths(d => { (d as { kind: string }).kind = 'canfactory.other'; })).toContain('/kind');
    expect(paths(d => { (d as { conventions: string }).conventions = 'opencv'; })).toContain('/conventions');
    expect(paths(d => { (d.units as { length: string }).length = 'in'; })).toContain('/units/length');
    // unknown properties are rejected everywhere but in extensions
    expect(paths(d => { (d as Record<string, unknown>)['extra'] = 1; }).length).toBeGreaterThan(0);
    expect(paths(d => { (required(d.markers[0]) as Record<string, unknown>)['colour'] = 'red'; }).some(path => path.startsWith('/markers/0'))).toBe(true);
    expect(paths(d => { (solution(d).cameraPoses[0]?.worldFromCamera as Record<string, unknown>)['scale'] = 1; }).some(path => path.startsWith('/solution/cameraPoses/0'))).toBe(true);
    expect(paths(d => { d.extensions = { 'cfcal.anything': { nested: [1, { deep: true }] } }; })).toEqual([]);
    expect(paths(d => { d.extensions = { 'Not A Namespace': 1 }; }).length).toBeGreaterThan(0);
    // families, ids and sizes
    expect(paths(d => { (required(d.markers[0]) as { family: string }).family = 'tag25h9'; })).toContain('/markers/0/family');
    expect(paths(d => { required(d.markers[0]).id = 587; })).toContain('/markers/0/id');
    expect(paths(d => { required(d.markers[0]).id = 1.5; })).toContain('/markers/0/id');
    expect(paths(d => { required(d.markers[0]).sizeMm = 0; })).toContain('/markers/0/sizeMm');
    expect(paths(d => { required(d.markers[0]).sizeMm = Number.NaN; })).toContain('/markers/0/sizeMm');
    // the validation status
    expect(paths(d => { (required(d.validation?.checks[0]) as { status: string }).status = 'ok'; })).toContain('/validation/checks/0/status');
    // corners: exactly 4 points of 2 numbers
    expect(paths(d => { (required(d.observations?.[0]) as { corners: unknown[] }).corners.pop(); }).some(path => path.startsWith('/observations/0/corners'))).toBe(true);
    expect(paths(d => { (required(d.observations?.[0]) as { corners: unknown[] }).corners.push([0, 0]); }).some(path => path.startsWith('/observations/0/corners'))).toBe(true);
    expect(paths(d => { (required(d.observations?.[0]?.corners[0]) as number[])[0] = Number.POSITIVE_INFINITY; }).some(path => path.startsWith('/observations/0/corners/0'))).toBe(true);
    // a reference problem is not reported while the schema fails
    expect(paths(d => { required(d.markers[0]).sizeMm = 0; required(d.images?.[0]).cameraId = 'nope'; })).not.toContain('/images/0/cameraId');
  });

  it('enforces the limits', () => {
    const marker = (id: number): CalibrationMarker => ({ family: 'tag36h11', id, sizeMm: 50 });
    const full = inventory(); full.markers = Array.from({ length: CALIBRATION_LIMITS.markers }, (_, id) => marker(id));
    expect(validateCalibrationSession(full)).toEqual([]);
    const over = inventory(); over.markers = [...full.markers, marker(0)];
    expect(validateCalibrationSession(over).map(issue => issue.path)).toContain('/markers');
    expect(paths(d => { required(d.markers[0]).sizeMm = CALIBRATION_LIMITS.maxSizeMm + 1; })).toContain('/markers/0/sizeMm');
    expect(paths(d => { required(d.markers[0]).notes = 'x'.repeat(CALIBRATION_LIMITS.text + 1); })).toContain('/markers/0/notes');
    expect(paths(d => { required(d.cameras?.[0]).width = CALIBRATION_LIMITS.imageSide + 1; })).toContain('/cameras/0/width');
    expect(paths(d => { required(d.cameras?.[0]).distortion = Array.from({ length: 9 }, () => 0); })).toContain('/cameras/0/distortion');
    expect(paths(d => { required(d.cameras?.[0]).fx = 0; })).toContain('/cameras/0/fx');
    expect(paths(d => { required(d.images?.[0]).id = 'x'.repeat(CALIBRATION_LIMITS.id + 1); })).toContain('/images/0/id');
    expect(paths(d => { required(d.images?.[0]).file = '/etc/passwd'; })).toContain('/images/0/file');
    expect(paths(d => { required(d.images?.[0]).file = 'photos/../../secret.jpg'; })).toContain('/images/0/file');
    expect(paths(d => { required(solution(d).cameraPoses[0]).worldFromCamera.tMm = [CALIBRATION_LIMITS.lengthMm + 1, 0, 0]; })).toContain('/solution/cameraPoses/0/worldFromCamera/tMm/0');
    expect(paths(d => { d.extensions = Object.fromEntries(Array.from({ length: CALIBRATION_LIMITS.extensions + 1 }, (_, i) => [`x${i}`, i])); })).toContain('/extensions');
    // the size as JSON
    const huge = example(); huge.extensions = { 'cfcal.blob': 'x'.repeat(CALIBRATION_LIMITS.bytes) };
    expect(validateCalibrationSession(huge)).toEqual([{ path: '', message: `The document is ${Math.ceil((JSON.stringify(huge).length) / 1_000_000)} MB as JSON; a session is at most 10 MB.` }]);
    // and the issues it returns
    const many = inventory(); many.markers = Array.from({ length: 300 }, () => marker(5));
    expect(validateCalibrationSession(many)).toHaveLength(CALIBRATION_LIMITS.validationIssues);
  });

  it('lets an observation say why it is unused: every detect flag that reaches observations[] is in the enum (#215)', () => {
    expect(CALIBRATION_OBSERVATION_FLAGS).toEqual(expect.arrayContaining(['occluded', 'cross-check-disagrees']));
    expect(issuesAfter(d => { const o = required(d.observations?.[0]); o.used = false; o.flags = [...CALIBRATION_OBSERVATION_FLAGS]; })).toEqual([]);
    expect(paths(d => { required(d.observations?.[0]).flags = ['occluded', 'occluded']; })).toContain('/observations/0/flags');
    expect(paths(d => { (required(d.observations?.[0]) as { flags: string[] }).flags = ['unknown-id']; })).toContain('/observations/0/flags/0');
  });

  it('keeps (family, id) unique in markers, and ids unique elsewhere', () => {
    expect(issuesAfter(d => { required(d.markers[2]).id = 0; }))
      .toContainEqual({ path: '/markers/2/id', message: 'Marker tag36h11 0 is listed twice (also at index 0).' });
    expect(paths(d => { d.cameras?.push({ ...required(d.cameras[0]) }); })).toContain('/cameras/1/id');
    expect(paths(d => { d.images?.push({ ...required(d.images[0]) }); })).toContain('/images/2/id');
    expect(paths(d => { d.observations?.push(structuredClone(required(d.observations[0]))); })).toContain('/observations/5');
    expect(paths(d => { d.validation?.checks.push({ id: 'marker-edge-length', status: 'not_checked' }); })).toContain('/validation/checks/3/id');
  });

  it('checks that observations reference a known image and marker', () => {
    expect(issuesAfter(d => { required(d.observations?.[0]).imageId = 'IMG_9999'; }))
      .toContainEqual({ path: '/observations/0/imageId', message: 'The observation references image IMG_9999, which is not in images.' });
    expect(issuesAfter(d => { required(d.observations?.[0]).markerId = 42; }))
      .toContainEqual({ path: '/observations/0/markerId', message: 'The observation references marker tag36h11 42, which is not in markers.' });
  });

  it('checks that images reference a known camera of their size', () => {
    expect(issuesAfter(d => { required(d.images?.[0]).cameraId = 'tablet'; }))
      .toEqual([{ path: '/images/0/cameraId', message: 'Image IMG_0012 references camera tablet, which is not in cameras.' }]);
    expect(issuesAfter(d => { const image = required(d.images?.[0]); [image.width, image.height] = [3000, 4000]; }))
      .toEqual([{ path: '/images/0', message: 'Image IMG_0012 is 3000 × 4000 px, but camera phone-main is 4000 × 3000 px: intrinsics hold for one size and orientation.' }]);
  });

  it('matches the distortion to the camera model, and has only opencv in v1', () => {
    expect(issuesAfter(d => { required(d.cameras?.[0]).distortion = [0, 0, 0, 0]; }))
      .toEqual([{ path: '/cameras/0/distortion', message: 'The opencv model has 5 distortion coefficients, not 4.' }]);
    expect(issuesAfter(d => { required(d.cameras?.[0]).distortion = []; }))
      .toEqual([{ path: '/cameras/0/distortion', message: 'The opencv model has 5 distortion coefficients, not 0.' }]);
    expect(issuesAfter(d => { const camera = required(d.cameras?.[0]); camera.distortion = [0, 0, 0, 0, 0]; delete camera.stddev; })).toEqual([]);
    expect(paths(d => { required(d.cameras?.[0]).stddev = { distortion: [0.1] }; })).toEqual(['/cameras/0/stddev/distortion']);
    // no fisheye or other model in v1 (#181, question 6)
    expect(paths(d => { (required(d.cameras?.[0]) as { model: string }).model = 'opencv-fisheye'; })).toContain('/cameras/0/model');
    expect(paths(d => { (required(d.cameras?.[0]) as { model: string }).model = 'pinhole'; })).toContain('/cameras/0/model');
  });

  it('wants unit, canonical quaternions', () => {
    expect(issuesAfter(d => { required(solution(d).cameraPoses[0]).worldFromCamera.q = [0.5, 0.5, 0.5, 0.6]; }))
      .toEqual([{ path: '/solution/cameraPoses/0/worldFromCamera/q', message: expect.stringContaining('it must be 1 (±0.000001)') as string }]);
    const q = required(example().solution?.markerPoses[1]).worldFromMarker.q;
    expect(issuesAfter(d => { required(solution(d).markerPoses[1]).worldFromMarker.q = [q[0], q[1], q[2], q[3] * (1 + 1e-7)]; })).toEqual([]);
    // canonical: w ≥ 0, so of q and −q only the one with w ≥ 0
    expect(paths(d => { required(solution(d).markerPoses[1]).worldFromMarker.q = [-q[0], -q[1], -q[2], -q[3]]; })).toContain('/solution/markerPoses/1/worldFromMarker/q/0');
    expect(issuesAfter(d => { required(d.reconstruction?.alignment?.worldFromModel).q = [0.9, 0, 0, 0]; }))
      .toEqual([{ path: '/reconstruction/alignment/worldFromModel/q', message: expect.stringContaining('norm is 0.9') as string }]);
  });

  it('checks that poses reference an existing component they belong to, and that the anchor is the identity', () => {
    expect(issuesAfter(d => { required(solution(d).cameraPoses[0]).componentId = 3; }))
      .toEqual([{ path: '/solution/cameraPoses/0/componentId', message: 'The pose references component 3, which is not in solution.components.' }]);
    expect(issuesAfter(d => { required(solution(d).markerPoses[1]).componentId = 3; }))
      .toEqual([{ path: '/solution/markerPoses/1/componentId', message: 'The pose references component 3, which is not in solution.components.' }]);
    expect(issuesAfter(d => { required(solution(d).cameraPoses[0]).imageId = 'IMG_9999'; }))
      .toContainEqual({ path: '/solution/cameraPoses/0/imageId', message: 'The pose references image IMG_9999, which is not in images.' });
    expect(issuesAfter(d => { required(d.reconstruction).componentId = 1; }))
      .toEqual([{ path: '/reconstruction/componentId', message: 'The reconstruction references component 1, which is not in solution.components.' }]);
    // a second component holding marker 2 (and no image): marker 2's pose now names the wrong component, and component 0 lists it too
    const split = issuesAfter(d => { solution(d).components.push({ id: 1, anchor: { family: 'tag36h11', markerId: 2 }, imageIds: [], markers: [{ family: 'tag36h11', markerId: 2 }] }); });
    expect(split).toEqual([
      { path: '/solution/components/1/markers/0', message: 'Marker tag36h11 2 is also in component 0: components don’t share markers.' },
      { path: '/solution/markerPoses/2/worldFromMarker', message: 'Marker tag36h11 2 is its component’s anchor, so its pose is the identity: q [1, 0, 0, 0], tMm [0, 0, 0].' },
    ]);
    expect(issuesAfter(d => { required(solution(d).components[0]).anchor.markerId = 42; }))
      .toEqual([{ path: '/solution/components/0/anchor', message: 'Component 0’s anchor tag36h11 42 is not one of its markers.' }]);
    expect(issuesAfter(d => { required(solution(d).markerPoses[0]).worldFromMarker.tMm = [1, 0, 0]; }))
      .toEqual([{ path: '/solution/markerPoses/0/worldFromMarker', message: 'Marker tag36h11 0 is its component’s anchor, so its pose is the identity: q [1, 0, 0, 0], tMm [0, 0, 0].' }]);
  });

  it('wants 4 finite corners, clockwise in the image', () => {
    // NaN can't be JSON, but an in-memory document can hold it: the schema already refuses it
    expect(paths(d => { (required(d.observations?.[0]?.corners[1]) as number[])[1] = Number.NaN; }).some(path => path.startsWith('/observations/0/corners/1'))).toBe(true);
    expect(issuesAfter(d => { const o = required(d.observations?.[0]); o.corners = [o.corners[0], o.corners[3], o.corners[2], o.corners[1]]; }))
      .toEqual([{ path: '/observations/0/corners', message: expect.stringContaining('anticlockwise') as string }]);
    expect(issuesAfter(d => { required(d.observations?.[0]).corners = [[1, 1], [1, 1], [1, 1], [1, 1]]; }))
      .toEqual([{ path: '/observations/0/corners', message: 'The corners enclose no area.' }]);
  });

  it('documents its conventions truthfully: the example’s corners are the projections of its poses', () => {
    // canfactory-calibration-v1: p_world = R(q)·p_marker + t; p_cam = R(q_c)ᵀ·(p_world − t_c); OpenCV projection and distortion;
    // marker corners c0..c3 = (−s/2, +s/2), (+s/2, +s/2), (+s/2, −s/2), (−s/2, −s/2) with s = measuredSizeMm ?? sizeMm.
    const doc = example(); const sol = solution(doc); const camera = required(doc.cameras?.[0]);
    const rotate = ([w, x, y, z]: number[], [px, py, pz]: number[], inverse = false): number[] => {
      const [qx, qy, qz] = inverse ? [-(x ?? 0), -(y ?? 0), -(z ?? 0)] : [x ?? 0, y ?? 0, z ?? 0]; const qw = w ?? 1;
      // v' = v + 2w(u × v) + 2u × (u × v)
      const cx = qy * (pz ?? 0) - qz * (py ?? 0), cy = qz * (px ?? 0) - qx * (pz ?? 0), cz = qx * (py ?? 0) - qy * (px ?? 0);
      return [(px ?? 0) + 2 * (qw * cx + qy * cz - qz * cy), (py ?? 0) + 2 * (qw * cy + qz * cx - qx * cz), (pz ?? 0) + 2 * (qw * cz + qx * cy - qy * cx)];
    };
    for (const o of doc.observations ?? []) {
      const marker = required(doc.markers.find(m => m.id === o.markerId)); const s = (marker.measuredSizeMm ?? marker.sizeMm) / 2;
      const markerPose = required(sol.markerPoses.find(p => p.markerId === o.markerId)).worldFromMarker;
      const cameraPose = required(sol.cameraPoses.find(p => p.imageId === o.imageId)).worldFromCamera;
      [[-s, s], [s, s], [s, -s], [-s, -s]].forEach(([x, y], k) => {
        const world = rotate(markerPose.q, [x ?? 0, y ?? 0, 0]).map((c, i) => c + (markerPose.tMm[i] ?? 0));
        const [X, Y, Z] = rotate(cameraPose.q, world.map((c, i) => c - (cameraPose.tMm[i] ?? 0)), true) as [number, number, number];
        expect(Z).toBeGreaterThan(0);
        const [a, b] = [X / Z, Y / Z]; const [k1, k2, p1, p2, k3] = camera.distortion as [number, number, number, number, number];
        const r2 = a * a + b * b; const radial = 1 + k1 * r2 + k2 * r2 ** 2 + k3 * r2 ** 3;
        const u = camera.fx * (a * radial + 2 * p1 * a * b + p2 * (r2 + 2 * a * a)) + camera.cx;
        const v = camera.fy * (b * radial + p1 * (r2 + 2 * b * b) + 2 * p2 * a * b) + camera.cy;
        const [du, dv] = o.corners[k] ?? [Number.NaN, Number.NaN];
        expect(Math.abs(u - du)).toBeLessThan(0.001);
        expect(Math.abs(v - dv)).toBeLessThan(0.001);
      });
    }
  });

  it('exports a standalone JSON Schema, checked in at docs/schemas/calibration-session.schema.json', () => {
    const schema = calibrationSessionJsonSchema();
    expect(schema['$schema']).toBe('http://json-schema.org/draft-07/schema#');
    expect(schema['$id']).toBe('https://github.com/NNTin/CanFactory/blob/develop/docs/schemas/calibration-session.schema.json');
    expect(schema['title']).toBe('CalibrationSession');
    expect(JSON.stringify(schema)).not.toContain('~');
    expect(read('calibration-session.schema.json')).toEqual(schema);
  });
});
