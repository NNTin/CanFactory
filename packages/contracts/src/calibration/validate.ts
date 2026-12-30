import { Value } from 'typebox/value';
import {
  CALIBRATION_LIMITS, CAMERA_DISTORTION_LENGTHS, CalibrationSessionSchema,
  type CalibrationSession, type CalibrationMarkerRef, type CalibrationPose,
} from './schema.ts';

/** A problem with a session: the JSON Pointer of the field (`/observations/3/corners`, `` for the whole document) and what is wrong. */
export interface CalibrationIssue { path: string; message: string }

/** A marker's key in maps: `tag36h11:10`. */
export const markerKey = (marker: { family: string; markerId: number } | { family: string; id: number }): string =>
  `${marker.family}:${'markerId' in marker ? marker.markerId : marker.id}`;
const show = (ref: CalibrationMarkerRef) => `${ref.family} ${ref.markerId}`;

/** The sections an inventory (`kind: canfactory.marker-inventory`) may not have: it holds only markers. */
const SESSION_ONLY = ['cameras', 'images', 'observations', 'solution', 'reconstruction', 'validation'] as const;

/**
 * Every problem with a calibration session or marker inventory, as field-level issues (empty when it is valid): its size as JSON
 * (`CALIBRATION_LIMITS.bytes`) and the schema first (a document that fails either is not checked further), then its references and
 * the numbers the schema can't judge. Pure, so the browser, the assistant and any tool report the same issues. At most
 * `CALIBRATION_LIMITS.validationIssues` issues are returned. See docs/calibration.md, "Validation".
 */
export function validateCalibrationSession(value: unknown): CalibrationIssue[] {
  let bytes: number;
  try { bytes = (JSON.stringify(value) as string | undefined)?.length ?? 0; } catch { return [{ path: '', message: 'The document is not JSON.' }]; }
  if (bytes > CALIBRATION_LIMITS.bytes)
    return [{ path: '', message: `The document is ${Math.ceil(bytes / 1_000_000)} MB as JSON; a session is at most ${CALIBRATION_LIMITS.bytes / 1_000_000} MB.` }];
  if (!Value.Check(CalibrationSessionSchema, value)) {
    const seen = new Set<string>();
    const issues: CalibrationIssue[] = [];
    for (const error of Value.Errors(CalibrationSessionSchema, value)) {
      const issue = { path: error.instancePath, message: error.message };
      const id = `${issue.path}\n${issue.message}`;
      if (seen.has(id)) continue;
      seen.add(id); issues.push(issue);
      if (issues.length >= CALIBRATION_LIMITS.validationIssues) break;
    }
    return issues.length ? issues : [{ path: '', message: 'The document does not match the CalibrationSession schema.' }];
  }
  const issues: CalibrationIssue[] = [];
  try { sessionIssues(value, issues); }
  catch (error) { if (error !== ENOUGH) throw error; }
  return issues;
}

/** Thrown by `sessionIssues` once it has the most issues, so that a hostile document costs no more to check. */
const ENOUGH = new Error('Enough issues.');

/** How far a quaternion is from unit length. That it is canonical (w ≥ 0) is the schema's: `CalibrationQuaternionSchema` bounds w to [0, 1]. */
function quaternionIssue(q: readonly number[]): string | undefined {
  const norm = Math.hypot(...q);
  return Math.abs(norm - 1) > CALIBRATION_LIMITS.quaternionTolerance ? `The quaternion’s norm is ${norm}; it must be 1 (±${CALIBRATION_LIMITS.quaternionTolerance}).` : undefined;
}

/** Whether a pose is the identity, to the quaternion tolerance and 1e-6 mm. */
const isIdentity = ({ q, tMm }: CalibrationPose) =>
  Math.abs(q[0] - 1) <= CALIBRATION_LIMITS.quaternionTolerance && q.slice(1).every(c => Math.abs(c) <= CALIBRATION_LIMITS.quaternionTolerance)
  && tMm.every(c => Math.abs(c) <= 1e-6);

/** The checks beyond the schema, for a document that matches it, into `issues`. It stops (throwing `ENOUGH`) at the limit. */
function sessionIssues(doc: CalibrationSession, issues: CalibrationIssue[]): void {
  const issue = (path: string, message: string) => {
    issues.push({ path, message });
    if (issues.length >= CALIBRATION_LIMITS.validationIssues) throw ENOUGH;
  };
  /** The index of each key, reporting the repeats. */
  const unique = <T>(items: readonly T[], keyOf: (item: T) => string, path: (index: number) => string, what: (item: T) => string) => {
    const first = new Map<string, number>();
    items.forEach((item, index) => {
      const key = keyOf(item); const earlier = first.get(key);
      if (earlier === undefined) first.set(key, index); else issue(path(index), `${what(item)} is listed twice (also at index ${earlier}).`);
    });
    return first;
  };

  // --- an inventory holds only markers ---
  if (doc.kind === 'canfactory.marker-inventory')
    for (const section of SESSION_ONLY) if (doc[section] !== undefined) issue(`/${section}`, `A marker inventory holds only markers: remove ${section}, or make the document a canfactory.calibration-session.`);

  // --- markers: (family, id) unique ---
  const markers = unique(doc.markers, markerKey, index => `/markers/${index}/id`, marker => `Marker ${marker.family} ${marker.id}`);

  // --- cameras: unique ids, the distortion the model takes ---
  const cameras = doc.cameras ?? [];
  const cameraIndex = unique(cameras, camera => camera.id, index => `/cameras/${index}/id`, camera => `Camera ${camera.id}`);
  cameras.forEach((camera, index) => {
    const length = CAMERA_DISTORTION_LENGTHS[camera.model];
    if (camera.distortion.length !== length)
      issue(`/cameras/${index}/distortion`, `The ${camera.model} model has ${length} distortion coefficients, not ${camera.distortion.length}.`);
    const sigma = camera.stddev?.distortion;
    if (sigma && sigma.length !== length)
      issue(`/cameras/${index}/stddev/distortion`, `The ${camera.model} model has ${length} distortion coefficients, so ${length} σ, not ${sigma.length}.`);
  });

  // --- images: unique ids, a known camera of the same size ---
  const images = doc.images ?? [];
  const imageIndex = unique(images, image => image.id, index => `/images/${index}/id`, image => `Image ${image.id}`);
  images.forEach((image, index) => {
    const cameraAt = cameraIndex.get(image.cameraId);
    const camera = cameraAt === undefined ? undefined : cameras[cameraAt];
    if (!camera) { issue(`/images/${index}/cameraId`, `Image ${image.id} references camera ${image.cameraId}, which is not in cameras.`); return; }
    if (camera.width !== image.width || camera.height !== image.height)
      issue(`/images/${index}`, `Image ${image.id} is ${image.width} × ${image.height} px, but camera ${camera.id} is ${camera.width} × ${camera.height} px: intrinsics hold for one size and orientation.`);
  });

  // --- observations: a known image and marker, once per image; 4 finite corners, clockwise in the image ---
  const observations = doc.observations ?? [];
  unique(observations, o => `${o.imageId}\n${markerKey(o)}`, index => `/observations/${index}`, o => `The observation of ${show(o)} in image ${o.imageId}`);
  observations.forEach((o, index) => {
    const path = `/observations/${index}`;
    if (!imageIndex.has(o.imageId)) issue(`${path}/imageId`, `The observation references image ${o.imageId}, which is not in images.`);
    if (!markers.has(markerKey(o))) issue(`${path}/markerId`, `The observation references marker ${show(o)}, which is not in markers.`);
    const corners = o.corners as unknown as unknown[];
    if (corners.length !== 4 || !corners.every(point => Array.isArray(point) && point.length === 2 && point.every(c => typeof c === 'number' && Number.isFinite(c)))) {
      issue(`${path}/corners`, 'corners must be exactly 4 finite points [u, v].'); return;
    }
    // Shoelace with v down: positive for c0..c3 clockwise on screen, as a marker seen from its printed side always is.
    const area = o.corners.reduce((sum, [u, v], k) => { const [u2, v2] = o.corners[(k + 1) % 4] ?? [u, v]; return sum + u * v2 - u2 * v; }, 0) / 2;
    if (area <= 0) issue(`${path}/corners`, area === 0
      ? 'The corners enclose no area.'
      : 'The corners run anticlockwise in the image: c0..c3 are the black square’s TL, TR, BR, BL as printed, clockwise in the image (OpenCV ArUco order).');
  });

  // --- the solution: components, then poses that reference them ---
  const solution = doc.solution;
  if (solution) {
    const componentIndex = unique(solution.components, c => String(c.id), index => `/solution/components/${index}/id`, c => `Component ${c.id}`);
    const imageComponent = new Map<string, number>();
    const markerComponent = new Map<string, number>();
    solution.components.forEach((component, c) => {
      const path = `/solution/components/${c}`;
      component.imageIds.forEach((id, i) => {
        if (!imageIndex.has(id)) issue(`${path}/imageIds/${i}`, `Component ${component.id} lists image ${id}, which is not in images.`);
        const other = imageComponent.get(id);
        if (other !== undefined) issue(`${path}/imageIds/${i}`, `Image ${id} is also in component ${other}: components don’t share images.`);
        else imageComponent.set(id, component.id);
      });
      component.markers.forEach((ref, m) => {
        if (!markers.has(markerKey(ref))) issue(`${path}/markers/${m}`, `Component ${component.id} lists marker ${show(ref)}, which is not in markers.`);
        const other = markerComponent.get(markerKey(ref));
        if (other !== undefined) issue(`${path}/markers/${m}`, `Marker ${show(ref)} is also in component ${other}: components don’t share markers.`);
        else markerComponent.set(markerKey(ref), component.id);
      });
      if (!component.markers.some(ref => markerKey(ref) === markerKey(component.anchor)))
        issue(`${path}/anchor`, `Component ${component.id}’s anchor ${show(component.anchor)} is not one of its markers.`);
    });
    const anchors = new Set(solution.components.map(c => markerKey(c.anchor)));

    unique(solution.cameraPoses, pose => pose.imageId, index => `/solution/cameraPoses/${index}`, pose => `The pose of image ${pose.imageId}`);
    solution.cameraPoses.forEach((pose, index) => {
      const path = `/solution/cameraPoses/${index}`;
      if (!imageIndex.has(pose.imageId)) issue(`${path}/imageId`, `The pose references image ${pose.imageId}, which is not in images.`);
      if (!componentIndex.has(String(pose.componentId))) issue(`${path}/componentId`, `The pose references component ${pose.componentId}, which is not in solution.components.`);
      else if (imageComponent.get(pose.imageId) !== pose.componentId) issue(`${path}/componentId`, `Image ${pose.imageId} is not in component ${pose.componentId}.`);
      const q = quaternionIssue(pose.worldFromCamera.q);
      if (q) issue(`${path}/worldFromCamera/q`, q);
    });

    unique(solution.markerPoses, markerKey, index => `/solution/markerPoses/${index}`, pose => `The pose of marker ${show(pose)}`);
    solution.markerPoses.forEach((pose, index) => {
      const path = `/solution/markerPoses/${index}`;
      if (!markers.has(markerKey(pose))) issue(`${path}/markerId`, `The pose references marker ${show(pose)}, which is not in markers.`);
      if (!componentIndex.has(String(pose.componentId))) issue(`${path}/componentId`, `The pose references component ${pose.componentId}, which is not in solution.components.`);
      else if (markerComponent.get(markerKey(pose)) !== pose.componentId) issue(`${path}/componentId`, `Marker ${show(pose)} is not in component ${pose.componentId}.`);
      const q = quaternionIssue(pose.worldFromMarker.q);
      if (q) issue(`${path}/worldFromMarker/q`, q);
      else if (anchors.has(markerKey(pose)) && !isIdentity(pose.worldFromMarker))
        issue(`${path}/worldFromMarker`, `Marker ${show(pose)} is its component’s anchor, so its pose is the identity: q [1, 0, 0, 0], tMm [0, 0, 0].`);
    });
  }

  // --- the reconstruction: in an existing component, with a unit alignment rotation ---
  const reconstruction = doc.reconstruction;
  if (reconstruction) {
    if (!solution?.components.some(c => c.id === reconstruction.componentId))
      issue('/reconstruction/componentId', `The reconstruction references component ${reconstruction.componentId}, which is not in solution.components.`);
    const sim3 = reconstruction.alignment?.worldFromModel;
    const q = sim3 && quaternionIssue(sim3.q);
    if (q) issue('/reconstruction/alignment/worldFromModel/q', q);
  }

  // --- validation: check ids unique (the status is the schema's: pass, fail or not_checked) ---
  unique(doc.validation?.checks ?? [], check => check.id, index => `/validation/checks/${index}/id`, check => `Check ${check.id}`);
}
