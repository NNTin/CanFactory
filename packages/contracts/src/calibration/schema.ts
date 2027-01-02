import { Type, type Static } from 'typebox';

/**
 * A calibration session (docs/calibration.md): the one document that every calibration step exchanges. The browser writes the
 * marker inventory; the agent tools (`tools/calibration`) add cameras, images, detections, the marker-metric solution, the
 * reconstruction and its validation, and each records itself in `provenance`. It is data, never code, and
 * `validateCalibrationSession` checks it the same way everywhere.
 *
 * Conventions `canfactory-calibration-v1` (docs/calibration.md, "Coordinate conventions"): millimetres, radians and pixels;
 * right-handed frames; the image origin at the centre of the top-left pixel (u right, v down); OpenCV camera frame (x right,
 * y down, z forward); the marker frame at the centre of the black square (x printed right, y printed up, z out of the face);
 * corners c0..c3 = TL, TR, BR, BL; `aFromB` maps points from frame B into frame A; quaternions `[w, x, y, z]`, unit, w ≥ 0.
 */

/**
 * The size limits of a session, so that validating it stays bounded. Besides the schema's item counts and string lengths:
 * `bytes`, the most a session may be as JSON, and `issues`, the most issues `validateCalibrationSession` returns.
 */
export const CALIBRATION_LIMITS = {
  /** tag36h11 has 587 ids (0–586) and is the only family in v1, so an inventory holds each at most once. */
  markers: 587, markerId: 586,
  /** The black square's edge (mm). */
  minSizeMm: 4, maxSizeMm: 1000,
  cameras: 16, images: 1000, observations: 20_000,
  components: 64, issues: 500, checks: 200, provenance: 100, pipeline: 32, args: 64, extensions: 32,
  /** Pixels per image side. */
  imageSide: 20_000,
  /** The largest magnitude of a pixel coordinate, a focal length and a distortion coefficient. */
  pixel: 100_000, focalPx: 1_000_000, distortion: 1000,
  /** The largest magnitude of a translation or a mesh coordinate (mm): 10 m. */
  lengthMm: 10_000,
  /** String lengths: ids, short labels, file names and free text. */
  id: 64, label: 128, file: 256, text: 2000,
  bytes: 10_000_000,
  /** The most issues `validateCalibrationSession` returns. */
  validationIssues: 100,
  /** How far a quaternion's norm may be from 1. */
  quaternionTolerance: 1e-6,
} as const;

const L = CALIBRATION_LIMITS;

/** The document kinds: a full session, or an inventory export that holds only markers. */
export const CALIBRATION_KINDS = ['canfactory.calibration-session', 'canfactory.marker-inventory'] as const;
export type CalibrationKind = typeof CALIBRATION_KINDS[number];

/** The marker families of v1: only tag36h11. */
export const CALIBRATION_MARKER_FAMILIES = ['tag36h11'] as const;
export type CalibrationMarkerFamily = typeof CALIBRATION_MARKER_FAMILIES[number];

/**
 * The camera models and the length of their `distortion`. v1 has one (owner decision on #181, question 6: the phone's main lens,
 * no fisheye): `opencv`, the pinhole projection with OpenCV's radial-tangential distortion [k1, k2, p1, p2, k3]
 * (`cv::calibrateCamera`'s five). A camera without distortion writes five zeros. Adding a model later is a non-breaking change:
 * a new entry here and in `CAMERA_MODELS`.
 */
export const CAMERA_DISTORTION_LENGTHS = { opencv: 5 } as const;
export type CameraModel = keyof typeof CAMERA_DISTORTION_LENGTHS;
export const CAMERA_MODELS = ['opencv'] as const satisfies readonly CameraModel[];
const MAX_DISTORTION = Math.max(...Object.values(CAMERA_DISTORTION_LENGTHS));

/** Where a camera's intrinsics came from. */
export const CAMERA_SOURCES = ['profile', 'board', 'self', 'exif-estimate'] as const;
/** The status of a validation check: `not_checked` is never a pass. */
export const CALIBRATION_CHECK_STATUSES = ['pass', 'fail', 'not_checked'] as const;
/**
 * What an observation can be flagged for. `occluded` (the tag does not fit its code: set `used: false` by detect) and
 * `cross-check-disagrees` (a second detector's corners differ) came with #215, so an observation says why it is unused.
 */
export const CALIBRATION_OBSERVATION_FLAGS = [
  'blurry', 'small', 'oblique', 'edge-of-image', 'low-margin', 'hamming', 'outlier', 'occluded', 'cross-check-disagrees',
] as const;
export const CALIBRATION_CHECK_UNITS = ['mm', '%', 'px', 'rad', 'count', 'ratio'] as const;

const literals = <const T extends readonly string[]>(values: T, description: string) => Type.Enum<[...T]>([...values], { description });

const Id = (description: string) => Type.String({ pattern: `^[A-Za-z0-9][A-Za-z0-9_.+-]{0,${L.id - 1}}$`, description });
const Slug = (description: string) => Type.String({ pattern: `^[a-z0-9]+([._-][a-z0-9]+)*$`, maxLength: L.id, description });
const Label = (description: string) => Type.String({ minLength: 1, maxLength: L.label, description });
const Text = (description: string) => Type.String({ maxLength: L.text, description });
const FilePath = (description: string) => Type.String({
  minLength: 1, maxLength: L.file, pattern: '^(?![/\\\\])(?![A-Za-z]:)(?!.*(^|[/\\\\])\\.\\.([/\\\\]|$)).+$', description,
});
const Sha256 = Type.String({ pattern: '^[0-9a-f]{64}$', description: 'SHA-256 of the file’s bytes, lowercase hex.' });
const DateTime = Type.String({
  pattern: '^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{1,9})?(Z|[+-]\\d{2}:\\d{2})$', maxLength: 40,
  description: 'An RFC 3339 date-time, e.g. 2026-12-30T14:05:00Z.',
});
const Num = (minimum: number, maximum: number, description: string) => Type.Number({ minimum, maximum, description });
const Positive = (maximum: number, description: string) => Type.Number({ exclusiveMinimum: 0, maximum, description });
const NonNegative = (maximum: number, description: string) => Type.Number({ minimum: 0, maximum, description });
const Pixel = (description: string) => Num(-L.pixel, L.pixel, description);
const LengthMm = (description: string) => Num(-L.lengthMm, L.lengthMm, description);
const Vec3Mm = (description: string) => Type.Tuple([LengthMm('x (mm).'), LengthMm('y (mm).'), LengthMm('z (mm).')], { description });
const Sigma3 = (maximum: number, description: string) => Type.Tuple([NonNegative(maximum, 'x.'), NonNegative(maximum, 'y.'), NonNegative(maximum, 'z.')], { description });

export const CalibrationMarkerFamilySchema = literals(CALIBRATION_MARKER_FAMILIES, 'The tag family. v1 has only tag36h11.');
const MarkerId = Type.Integer({ minimum: 0, maximum: L.markerId, description: 'The tag id within its family (tag36h11: 0–586).' });
const SizeMm = (description: string) => Num(L.minSizeMm, L.maxSizeMm, description);

/** A unit quaternion [w, x, y, z] with w ≥ 0 (checked by `validateCalibrationSession`, to 1e-6). */
export const CalibrationQuaternionSchema = Type.Tuple([Num(0, 1, 'w, ≥ 0.'), Num(-1, 1, 'x.'), Num(-1, 1, 'y.'), Num(-1, 1, 'z.')], {
  description: 'A unit rotation quaternion [w, x, y, z], canonical (w ≥ 0).',
});

/** A rigid transform `aFromB`: p_A = R(q)·p_B + tMm. */
export const CalibrationPoseSchema = Type.Object({
  q: CalibrationQuaternionSchema,
  tMm: Vec3Mm('The translation t (mm): frame B’s origin in frame A.'),
}, { additionalProperties: false, description: 'A rigid transform aFromB: p_A = R(q)·p_B + t (mm).' });
export type CalibrationPose = Static<typeof CalibrationPoseSchema>;

/** A pose's 1σ uncertainty: the rotation as a small rotation vector about frame A's axes (rad), the translation along them (mm). */
export const CalibrationPoseSigmaSchema = Type.Object({
  rotationRad: Sigma3(Math.PI, 'σ of the rotation vector δ in R = exp([δ]×)·R̂, about frame A’s axes (rad).'),
  translationMm: Sigma3(L.lengthMm, 'σ of t along frame A’s axes (mm).'),
}, { additionalProperties: false, description: 'The pose’s 1σ uncertainty, from the solver’s covariance.' });

export const CalibrationMarkerRefSchema = Type.Object({ family: CalibrationMarkerFamilySchema, markerId: MarkerId }, { additionalProperties: false, description: 'A marker of `markers`, by (family, id).' });
export type CalibrationMarkerRef = Static<typeof CalibrationMarkerRefSchema>;

export const CalibrationUnitsSchema = Type.Object({
  length: Type.Literal('mm'), angle: Type.Literal('rad'), image: Type.Literal('px'),
}, { additionalProperties: false, description: 'The units: always mm, rad and px in v1. Stated so that a reader never has to assume them.' });

export const CalibrationSessionInfoSchema = Type.Object({
  id: Id('The session’s id, e.g. "pixy-base-2026-12-30".'),
  title: Type.Optional(Label('A display title.')),
  createdAt: Type.Optional(DateTime),
  subject: Type.Optional(Label('What is being measured, e.g. "EMEET PIXY folding base".')),
  notes: Type.Optional(Text('Free text.')),
}, { additionalProperties: false, description: 'What the session is about. Display and traceability only.' });

export const CalibrationMarkerSchema = Type.Object({
  family: CalibrationMarkerFamilySchema,
  id: MarkerId,
  sizeMm: SizeMm('The nominal edge of the black square (mm): AprilTag’s distance between the detection corners, not the white margin’s outer edge.'),
  measuredSizeMm: Type.Optional(SizeMm('The black square’s edge as measured on the print (mm). Solvers use it instead of `sizeMm` when present.')),
  inventoryId: Type.Optional(Label('The user’s serial or label for the physical marker, e.g. "CF-A-010".')),
  notes: Type.Optional(Text('Free text, e.g. what the marker is stuck to.')),
}, { additionalProperties: false, description: 'A physical marker. (family, id) is unique in `markers`.' });
export type CalibrationMarker = Static<typeof CalibrationMarkerSchema>;

export const CameraIntrinsicsSigmaSchema = Type.Object({
  fx: Type.Optional(NonNegative(L.focalPx, 'σ of fx (px).')), fy: Type.Optional(NonNegative(L.focalPx, 'σ of fy (px).')),
  cx: Type.Optional(NonNegative(L.pixel, 'σ of cx (px).')), cy: Type.Optional(NonNegative(L.pixel, 'σ of cy (px).')),
  distortion: Type.Optional(Type.Array(NonNegative(L.distortion, 'σ of a coefficient.'), { maxItems: MAX_DISTORTION, description: 'σ of each `distortion` coefficient, the same length.' })),
}, { additionalProperties: false, description: 'The intrinsics’ 1σ uncertainty.' });

export const CalibrationCameraSchema = Type.Object({
  id: Id('The camera’s id, e.g. "phone-main".'),
  model: literals(CAMERA_MODELS, 'The projection model. v1 has only opencv: pinhole projection with radial-tangential distortion [k1, k2, p1, p2, k3].'),
  width: Type.Integer({ minimum: 1, maximum: L.imageSide, description: 'Image width the intrinsics are for (px).' }),
  height: Type.Integer({ minimum: 1, maximum: L.imageSide, description: 'Image height the intrinsics are for (px).' }),
  fx: Positive(L.focalPx, 'Focal length along u (px).'),
  fy: Positive(L.focalPx, 'Focal length along v (px).'),
  cx: Pixel('Principal point u (px, image convention: origin at the centre of the top-left pixel).'),
  cy: Pixel('Principal point v (px).'),
  distortion: Type.Array(Num(-L.distortion, L.distortion, 'A coefficient.'), { maxItems: MAX_DISTORTION, description: 'Distortion coefficients in OpenCV’s order, the length the model takes: opencv [k1, k2, p1, p2, k3].' }),
  source: literals(CAMERA_SOURCES, 'Where the intrinsics came from: a stored profile, a board calibration, self-calibration in the solve, or an estimate from EXIF.'),
  rmsPx: Type.Optional(NonNegative(L.pixel, 'RMS reprojection error of the calibration that produced them (px).')),
  stddev: Type.Optional(CameraIntrinsicsSigmaSchema),
  device: Type.Optional(Label('The device and lens, display only, e.g. "Pixel 8, main 1×".')),
}, { additionalProperties: false, description: 'One set of intrinsics: one device, lens, zoom, focus and resolution.' });
export type CalibrationCamera = Static<typeof CalibrationCameraSchema>;

export const CalibrationImageSchema = Type.Object({
  id: Id('The image’s id, e.g. "IMG_0012".'),
  file: FilePath('The file, relative to the session document’s directory.'),
  sha256: Type.Optional(Sha256),
  cameraId: Id('The camera (intrinsics) it was taken with.'),
  width: Type.Integer({ minimum: 1, maximum: L.imageSide, description: 'Width (px), as stored (after EXIF rotation is applied). Equals its camera’s.' }),
  height: Type.Integer({ minimum: 1, maximum: L.imageSide, description: 'Height (px). Equals its camera’s.' }),
  capturedAt: Type.Optional(DateTime),
  quality: Type.Optional(Type.Object({
    sharpness: Type.Optional(NonNegative(1e9, 'Variance of the Laplacian (higher is sharper).')),
    meanLuma: Type.Optional(NonNegative(255, 'Mean 8-bit luma.')),
  }, { additionalProperties: false, description: 'Image quality measures from the detect step.' })),
  used: Type.Optional(Type.Boolean({ description: 'False when the image is excluded from the solve. Default true.' })),
}, { additionalProperties: false, description: 'A photo of the session.' });
export type CalibrationImage = Static<typeof CalibrationImageSchema>;

const PointPx = Type.Tuple([Pixel('u (px).'), Pixel('v (px).')], { description: 'An image point [u, v] (px): origin at the centre of the top-left pixel, u right, v down.' });

export const CalibrationObservationSchema = Type.Object({
  imageId: Id('The image.'),
  family: CalibrationMarkerFamilySchema,
  markerId: MarkerId,
  corners: Type.Tuple([PointPx, PointPx, PointPx, PointPx], { description: 'The detected corners c0..c3 = the black square’s TL, TR, BR, BL as printed: clockwise in the image.' }),
  cornerSigmaPx: Type.Optional(NonNegative(100, 'The corners’ 1σ (px), for weighting.')),
  decisionMargin: Type.Optional(NonNegative(1000, 'AprilTag’s decision margin (higher is more certain).')),
  hamming: Type.Optional(Type.Integer({ minimum: 0, maximum: 5, description: 'Bits the detector corrected.' })),
  edgePx: Type.Optional(NonNegative(L.pixel, 'The mean edge length of the detected square (px).')),
  flags: Type.Optional(Type.Array(literals(CALIBRATION_OBSERVATION_FLAGS, 'A flag.'), { maxItems: CALIBRATION_OBSERVATION_FLAGS.length, uniqueItems: true, description: 'Why the observation is doubtful, or (`occluded`) why it is not used.' })),
  used: Type.Boolean({ description: 'Whether the solve uses it.' }),
}, { additionalProperties: false, description: 'One detection of one marker in one image. (imageId, family, markerId) is unique.' });
export type CalibrationObservation = Static<typeof CalibrationObservationSchema>;

export const CalibrationIssueSchema = Type.Object({
  code: Slug('A stable code, e.g. "disconnected-component" or "marker-scale".'),
  severity: literals(['info', 'warning', 'error'] as const, 'How serious it is.'),
  message: Type.String({ minLength: 1, maxLength: L.text, description: 'What is wrong, for a person.' }),
  imageId: Type.Optional(Id('The image it is about.')),
  marker: Type.Optional(CalibrationMarkerRefSchema),
}, { additionalProperties: false, description: 'A problem a tool found.' });

export const CalibrationComponentSchema = Type.Object({
  id: Type.Integer({ minimum: 0, maximum: L.components - 1, description: 'The component’s id, 0-based.' }),
  anchor: CalibrationMarkerRefSchema,
  imageIds: Type.Array(Id('An image.'), { maxItems: L.images, description: 'The images in the component.' }),
  markers: Type.Array(CalibrationMarkerRefSchema, { maxItems: L.markers, description: 'The markers in the component.' }),
}, { additionalProperties: false, description: 'A connected group of the image–marker graph, solved in its own world frame: the frame of its `anchor` marker. Components are never merged.' });

export const CalibrationCameraPoseSchema = Type.Object({
  imageId: Id('The image.'),
  componentId: Type.Integer({ minimum: 0, maximum: L.components - 1 }),
  worldFromCamera: CalibrationPoseSchema,
  sigma: Type.Optional(CalibrationPoseSigmaSchema),
}, { additionalProperties: false, description: 'Where the camera was for one image, in its component’s world frame.' });

export const CalibrationMarkerPoseSchema = Type.Object({
  family: CalibrationMarkerFamilySchema,
  markerId: MarkerId,
  componentId: Type.Integer({ minimum: 0, maximum: L.components - 1 }),
  worldFromMarker: CalibrationPoseSchema,
  sigma: Type.Optional(CalibrationPoseSigmaSchema),
  scaleFactor: Type.Optional(Num(0.1, 10, 'Free-scale diagnostic: the size the views suggest over the size used. Far from 1: mis-printed or mis-registered.')),
}, { additionalProperties: false, description: 'Where a marker is, in its component’s world frame. The anchor is the identity.' });

export const CalibrationSolutionSchema = Type.Object({
  solver: Type.Object({
    tool: Label('The tool, e.g. "cfcal solve".'),
    version: Label('Its version.'),
    loss: Type.Optional(literals(['linear', 'huber', 'soft_l1', 'cauchy'] as const, 'The robust loss.')),
    lossScalePx: Type.Optional(Positive(100, 'The robust loss’s scale (px).')),
    refinedIntrinsics: Type.Optional(Type.Boolean({ description: 'Whether the intrinsics were refined in the solve.' })),
    squarePixels: Type.Optional(Type.Boolean({ description: 'With refined intrinsics: whether the self-calibration tied fx = fy (square pixels).' })),
    iterations: Type.Optional(Type.Integer({ minimum: 0, maximum: 1_000_000 })),
    converged: Type.Optional(Type.Boolean()),
  }, { additionalProperties: false, description: 'How the solution was found.' }),
  gauge: Type.Object({
    kind: Type.Literal('anchor-marker', { description: 'Each component’s world frame is its anchor marker’s frame.' }),
    ground: literals(['none', 'anchor-on-support', 'fitted-support-plane'] as const, '`anchor-on-support`: the user declared the anchors flat on the support surface, so world +z is up. `fitted-support-plane`: the support plane was fitted to the reconstructed geometry (`support`), and up is its normal; world +z means nothing by itself. `none`: world +z means nothing.'),
    support: Type.Optional(Type.Object({
      method: Type.Literal('ransac-dense-mesh', { description: 'A RANSAC plane on the reconstructed mesh under the object, refitted by trimmed least squares (cfcal mesh-clean).' }),
      componentId: Type.Integer({ minimum: 0, maximum: L.components - 1, description: 'The component whose world frame it is in.' }),
      worldFromSupport: CalibrationPoseSchema,
      rmsMm: NonNegative(L.lengthMm, 'RMS of the surface points used about the plane (mm): how planar the support is.'),
      inlierFraction: Num(0, 1, 'The share of the surface near the object that lies on the plane.'),
      radiusMm: Positive(L.lengthMm, 'The fit used the surface within this of where the cameras look (mm).'),
      tiltFromWorldZDeg: Num(0, 180, 'The angle between the plane’s normal and world +z (degrees).'),
      spreadMm: Type.Optional(NonNegative(L.lengthMm, 'The largest change of the plane’s height under the object when refitted on each quarter round it (mm); absent when too few quarters had surface.')),
      spreadDeg: Type.Optional(Num(0, 180, 'The largest tilt of a quarter’s plane from the plane (degrees).')),
      planar: Type.Boolean({ description: 'Whether the support is planar within the fit’s threshold (cfcal.support.PLANAR_RMS_MM).' }),
      solveGround: literals(['none', 'anchor-on-support'] as const, 'What the solve declared, kept so that an explicit plane can replace the fit.'),
    }, { additionalProperties: false, description: 'The fitted support plane (ground `fitted-support-plane`): the support frame, z up from the plane, z = 0 on it.' })),
  }, { additionalProperties: false, description: 'How the six free gauge degrees of freedom were fixed. Scale is metric from the marker sizes; the origin is arbitrary.' }),
  components: Type.Array(CalibrationComponentSchema, { minItems: 1, maxItems: L.components }),
  cameraPoses: Type.Array(CalibrationCameraPoseSchema, { maxItems: L.images }),
  markerPoses: Type.Array(CalibrationMarkerPoseSchema, { maxItems: L.markers }),
  residuals: Type.Object({
    rmsPx: NonNegative(L.pixel, 'RMS corner reprojection error over the used observations (px).'),
    p95Px: Type.Optional(NonNegative(L.pixel, '95th percentile (px).')),
    maxPx: Type.Optional(NonNegative(L.pixel, 'Largest (px).')),
    count: Type.Optional(Type.Integer({ minimum: 0, maximum: L.observations * 4, description: 'Corner residuals counted.' })),
  }, { additionalProperties: false }),
  issues: Type.Array(CalibrationIssueSchema, { maxItems: L.issues }),
}, { additionalProperties: false, description: 'The marker-metric solution: camera and marker poses from the detections and the known marker sizes.' });
export type CalibrationSolution = Static<typeof CalibrationSolutionSchema>;

const Sim3Schema = Type.Object({
  q: CalibrationQuaternionSchema,
  tMm: Vec3Mm('The translation (mm).'),
  scale: Positive(1e9, 'The scale from model units to mm.'),
}, { additionalProperties: false, description: 'A similarity worldFromModel: p_world = scale·R(q)·p_model + t (mm).' });

export const CalibrationReconstructionSchema = Type.Object({
  componentId: Type.Integer({ minimum: 0, maximum: L.components - 1, description: 'The component whose world frame the result is in.' }),
  pipeline: Type.Array(Type.Object({
    tool: Label('The tool or engine command, e.g. "colmap mapper".'),
    version: Type.Optional(Label('Its version or image digest.')),
    args: Type.Optional(Type.Array(Type.String({ maxLength: L.file }), { maxItems: L.args })),
  }, { additionalProperties: false }), { maxItems: L.pipeline, description: 'The dense steps, in order.' }),
  alignment: Type.Optional(Type.Object({
    method: literals(['sim3-camera-centres', 'fixed-marker-triangulation', 'joint-ba'] as const, 'How the model was put in the metric world frame (#181: A, B or C).'),
    worldFromModel: Type.Optional(Sim3Schema),
    rmsMm: NonNegative(L.lengthMm, 'RMS of the aligned camera centres or marker corners (mm).'),
    count: Type.Optional(Type.Integer({ minimum: 0, maximum: L.observations * 4, description: 'Points the alignment used.' })),
  }, { additionalProperties: false })),
  mesh: Type.Optional(Type.Object({
    file: FilePath('The STL, relative to the session document’s directory.'),
    sha256: Type.Optional(Sha256),
    frame: Type.Literal('world', { description: 'The mesh is in the component’s world frame.' }),
    units: Type.Literal('mm'),
    triangles: Type.Optional(Type.Integer({ minimum: 0, maximum: 100_000_000 })),
    bboxMm: Type.Optional(Type.Object({ min: Vec3Mm('The lowest corner (mm).'), max: Vec3Mm('The highest corner (mm).') }, { additionalProperties: false })),
  }, { additionalProperties: false })),
}, { additionalProperties: false, description: 'The dense reconstruction and the mesh, in a component’s metric world frame.' });

export const CalibrationCheckSchema = Type.Object({
  id: Slug('The check, e.g. "marker-edge-length" or "bbox-x".'),
  status: literals(CALIBRATION_CHECK_STATUSES, 'pass, fail or not_checked. A check that could not run is not_checked, never pass.'),
  value: Type.Optional(Num(-1e9, 1e9, 'The measured value.')),
  tolerance: Type.Optional(NonNegative(1e9, 'The tolerance the value is judged against.')),
  unit: Type.Optional(literals(CALIBRATION_CHECK_UNITS, 'The unit of value and tolerance.')),
  message: Type.Optional(Text('What was checked and against what.')),
}, { additionalProperties: false });

export const CalibrationValidationSchema = Type.Object({
  checks: Type.Array(CalibrationCheckSchema, { maxItems: L.checks, description: 'The checks; ids are unique.' }),
}, { additionalProperties: false, description: 'Metric validation of the solution and the reconstruction.' });

export const CalibrationProvenanceSchema = Type.Object({
  tool: Label('The tool, e.g. "canfactory-web" or "cfcal".'),
  version: Label('Its version.'),
  step: Slug('What it did: "inventory", "detect", "intrinsics", "solve", "dense", "validate", "export", …'),
  at: Type.Optional(DateTime),
  args: Type.Optional(Type.Array(Type.String({ maxLength: L.file }), { maxItems: L.args })),
  notes: Type.Optional(Text('Free text.')),
}, { additionalProperties: false, description: 'One step that wrote to the document, in order.' });

export const CalibrationSessionSchema = Type.Object({
  schemaVersion: Type.Literal(1),
  kind: literals(CALIBRATION_KINDS, 'A full session, or a marker inventory (only markers: no cameras, images, observations, solution, reconstruction or validation).'),
  conventions: Type.Literal('canfactory-calibration-v1', { description: 'The coordinate conventions, docs/calibration.md.' }),
  units: CalibrationUnitsSchema,
  session: Type.Optional(CalibrationSessionInfoSchema),
  markers: Type.Array(CalibrationMarkerSchema, { maxItems: L.markers, description: 'The physical markers. (family, id) is unique.' }),
  cameras: Type.Optional(Type.Array(CalibrationCameraSchema, { maxItems: L.cameras })),
  images: Type.Optional(Type.Array(CalibrationImageSchema, { maxItems: L.images })),
  observations: Type.Optional(Type.Array(CalibrationObservationSchema, { maxItems: L.observations })),
  solution: Type.Optional(CalibrationSolutionSchema),
  reconstruction: Type.Optional(CalibrationReconstructionSchema),
  validation: Type.Optional(CalibrationValidationSchema),
  provenance: Type.Optional(Type.Array(CalibrationProvenanceSchema, { maxItems: L.provenance })),
  extensions: Type.Optional(Type.Record(Type.String({ pattern: '^[a-z0-9]+([._-][a-z0-9]+)*$' }), Type.Unknown(), {
    additionalProperties: false, maxProperties: L.extensions, description: 'Free-form data for tools, under namespaced keys (e.g. "cfcal.debug"). The only place unknown properties are allowed.',
  })),
}, {
  additionalProperties: false, title: 'CalibrationSession',
  description: `A CanFactory calibration session or marker inventory (docs/calibration.md), conventions canfactory-calibration-v1. Beyond this schema, validateCalibrationSession bounds a document to ${L.bytes / 1_000_000} MB as JSON and checks its references: unique (family, id) markers and ids; observations, images, poses and components that reference what exists; distortion lengths that match the camera model; unit, canonical (w ≥ 0) quaternions; finite, clockwise corners; and that an inventory holds only markers.`,
});
export type CalibrationSession = Static<typeof CalibrationSessionSchema>;

/** The URL the exported JSON Schema is identified by: the generated file in the repository. */
export const CALIBRATION_SESSION_SCHEMA_ID = 'https://github.com/NNTin/CanFactory/blob/develop/docs/schemas/calibration-session.schema.json';

/** `CalibrationSessionSchema` as a standalone JSON Schema document (draft-07), for the Python tools and other consumers. */
export function calibrationSessionJsonSchema(): Record<string, unknown> {
  const schema = JSON.parse(JSON.stringify(CalibrationSessionSchema)) as Record<string, unknown>;
  return { $schema: 'http://json-schema.org/draft-07/schema#', $id: CALIBRATION_SESSION_SCHEMA_ID, ...schema };
}
