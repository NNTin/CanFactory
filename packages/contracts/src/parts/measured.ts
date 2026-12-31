import { validateCalibrationSession, type CalibrationSession } from '../calibration/index.ts';
import type { Part, PartSource, ReconstructionBundleRef } from './schema.ts';

/**
 * Measured dimensions (docs/adding-parts.md, “Measured dimensions”): a dimension with `basis: 'measured'` was measured from a
 * CanFactory calibration session (#181), and rests on a committed reconstruction bundle whose validation passed. This is the
 * contract, pure so that it runs anywhere: the caller reads the bundle's files.
 */

/**
 * The checks every validated reconstruction must pass, as `cfcal validate` requires them (`REQUIRED` in
 * tools/calibration/cfcal/validation/__init__.py; a test keeps the two equal). The verdict is pass only when no check failed and
 * all of these passed; a measured dimension rests on them whatever else it cites.
 */
export const REQUIRED_VALIDATION_CHECKS = ['marker-edge-length', 'marker-edge-length-max', 'holdout-marker-distance', 'reprojection', 'alignment', 'mesh-integrity', 'completeness'] as const;

/**
 * The direct dimension checks: `cfcal validate --expect` compared the mesh's size along that axis with a reference measured
 * independently (calipers, the maker's figure). A measured dimension must cite one that passed. The scale checks
 * (marker-edge-length, holdout-marker-distance, alignment) validate the frame's scale, not the mesh's surface: on #194's dense
 * end-to-end run every scale check passed while the cleaned mesh was 4–5 mm oversize, so they never back a dimension alone.
 */
export const DIRECT_DIMENSION_CHECK = /^bbox-[xyz]$/;

/** The owner's accuracy target (#181, question 9), as `length_tolerance_mm` reads it: ±0.3 mm under 50 mm, else ±0.5 %. */
export function lengthToleranceMm(lengthMm: number): number {
  return Math.abs(lengthMm) < 50 ? 0.3 : 0.005 * Math.abs(lengthMm);
}

/** A bundle's files as read from the repository: `undefined` for a file that does not exist. */
export interface ReconstructionBundleFiles {
  /** `<name>.calibration.json`, parsed. */
  session: unknown;
  /** `<name>.validation.md`. */
  report: string | undefined;
  /** The SHA-256 (lowercase hex) of `<name>.stl`. */
  meshSha256: string | undefined;
}

type Check = NonNullable<CalibrationSession['validation']>['checks'][number];
interface ValidateDetails { verdict?: string; required?: string[]; bbox?: { expect?: { axis: string; measuredMm: number }[] } }

const dirname = (path: string) => path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
const join = (directory: string, file: string) => directory ? `${directory}/${file}` : file;
const LOOSER = 'LOOSER THAN THE DEFAULT';

/** What is wrong with a bundle itself, whatever cites it: the reduced, valid, PASS session the ref describes. */
export function reconstructionBundleIssues(ref: ReconstructionBundleRef, files: ReconstructionBundleFiles): string[] {
  const issues: string[] = [];
  const where = ref.session;
  if (files.session === undefined) return [`${where}: the bundle's session does not exist.`];
  if (files.report === undefined) issues.push(`${ref.report}: the bundle's validation report does not exist.`);
  if (files.meshSha256 === undefined) issues.push(`${ref.mesh}: the bundle's mesh does not exist.`);
  for (const [path, file] of [[ref.report, '.validation.md'], [ref.mesh, '.stl']] as const)
    if (path !== `${where.replace(/\.calibration\.json$/, '')}${file}`) issues.push(`${path}: a bundle's files sit side by side with one name (<name>.stl, <name>.calibration.json, <name>.validation.md).`);
  const invalid = validateCalibrationSession(files.session);
  if (invalid.length) return [...issues, ...invalid.slice(0, 5).map(issue => `${where}${issue.path}: ${issue.message}`)];
  const session = files.session as CalibrationSession;
  if (session.kind !== 'canfactory.calibration-session') issues.push(`${where}: not a calibration session.`);
  if (session.session?.id !== ref.sessionId) issues.push(`${where}: its session.id is ${session.session?.id ?? 'missing'}, not ${ref.sessionId}.`);
  if (session.observations !== undefined) issues.push(`${where}: a bundle's session is reduced: it drops the per-image observations (cfcal bundle).`);
  for (const section of ['cameras', 'solution', 'reconstruction', 'validation'] as const)
    if (session[section] === undefined) issues.push(`${where}: a bundle keeps ${section}.`);
  const mesh = session.reconstruction?.mesh;
  if (!mesh) issues.push(`${where}: the session records no reconstruction.mesh.`);
  else {
    if (join(dirname(where), mesh.file) !== ref.mesh) issues.push(`${where}: reconstruction.mesh is ${mesh.file}, not the bundle's ${ref.mesh}.`);
    if (!mesh.sha256) issues.push(`${where}: reconstruction.mesh has no sha256, so the STL cannot be shown to be the one validated.`);
    else if (files.meshSha256 !== undefined && files.meshSha256 !== mesh.sha256) issues.push(`${ref.mesh}: its sha256 is not the validated mesh's (reconstruction.mesh.sha256).`);
  }
  // The verdict, recomputed from the checks: no fail, every required check passed. As recorded, it must agree.
  const checks = session.validation?.checks ?? [];
  const status = new Map(checks.map(check => [check.id, check.status]));
  const details = (session.extensions?.['cfcal.validate'] ?? {}) as ValidateDetails;
  const required = new Set<string>([...REQUIRED_VALIDATION_CHECKS, ...(details.required ?? [])]);
  for (const check of checks) if (check.status === 'fail') issues.push(`${where}: check ${check.id} failed; a failed validation backs no measured dimension.`);
  for (const id of required) if (status.get(id) !== 'pass') issues.push(`${where}: required check ${id} is ${status.get(id) ?? 'absent'}, not pass; an incomplete validation is not validated.`);
  for (const check of checks) if (required.has(check.id) && check.message?.includes(LOOSER)) issues.push(`${where}: required check ${check.id} passed at a tolerance looser than the default.`);
  if (details.verdict !== 'pass') issues.push(`${where}: extensions["cfcal.validate"].verdict is ${details.verdict ?? 'missing'}, not pass.`);
  if (files.report !== undefined && !/^\*\*PASS\b/m.test(files.report)) issues.push(`${ref.report}: the report does not say PASS.`);
  return issues;
}

/**
 * What is wrong with a part's measured dimensions and its calibration sources: each `measured` dimension cites a `calibration`
 * source whose bundle passes (`reconstructionBundleIssues`), an `uncertainty` no tighter than the owner's target nor than a
 * bbox check it cites, and `checks` that all passed (never failed, never not_checked), among them at least one direct dimension
 * check (`bbox-x`, `-y`, `-z`: the mesh against an independent reference); its value agrees with what a cited bbox check measured.
 * A calibration source backs measured dimensions only.
 */
export function measuredDimensionIssues(part: Part, findSource: (id: string) => PartSource | undefined, readBundle: (ref: ReconstructionBundleRef) => ReconstructionBundleFiles): string[] {
  const issues: string[] = [];
  const bundles = new Map<string, { session: CalibrationSession | undefined; issues: string[] }>();
  const bundle = (ref: ReconstructionBundleRef) => {
    let entry = bundles.get(ref.session);
    if (!entry) {
      const files = readBundle(ref);
      const found = reconstructionBundleIssues(ref, files);
      entry = { session: found.length ? undefined : files.session as CalibrationSession, issues: found };
      bundles.set(ref.session, entry);
      issues.push(...found.map(issue => `${part.id}: ${issue}`));
    }
    return entry;
  };
  for (const [key, dimension] of Object.entries(part.dimensions)) {
    const at = `${part.id}.${key}`;
    const source = findSource(dimension.source);
    if (dimension.basis !== 'measured') {
      if (source?.kind === 'calibration') issues.push(`${at}: a calibration source backs only measured dimensions, not ${dimension.basis}.`);
      if (dimension.uncertainty !== undefined || dimension.checks !== undefined) issues.push(`${at}: uncertainty and checks belong to measured dimensions only.`);
      continue;
    }
    if (source?.kind !== 'calibration' || !source.calibration) { issues.push(`${at}: a measured dimension cites a calibration source with its bundle, not ${dimension.source}.`); continue; }
    if (dimension.uncertainty === undefined) issues.push(`${at}: a measured dimension gives its ± uncertainty.`);
    if (!dimension.checks?.length) { issues.push(`${at}: a measured dimension names the validation checks it rests on.`); continue; }
    const { session } = bundle(source.calibration);
    if (!session) { issues.push(`${at}: its bundle ${source.calibration.session} is not a validated reconstruction (above).`); continue; }
    const checks = new Map<string, Check>((session.validation?.checks ?? []).map(check => [check.id, check]));
    const details = (session.extensions?.['cfcal.validate'] ?? {}) as ValidateDetails;
    const uncertainty = dimension.uncertainty ?? 0;
    const target = lengthToleranceMm(dimension.value);
    if (dimension.uncertainty !== undefined && uncertainty < target - 1e-9) issues.push(`${at}: ±${uncertainty} mm is tighter than the target the reconstruction was validated to (±${Number(target.toFixed(4))} mm).`);
    if (!dimension.checks.some(id => DIRECT_DIMENSION_CHECK.test(id) && checks.get(id)?.status === 'pass'))
      issues.push(`${at}: it cites no passed direct dimension check (bbox-x, bbox-y or bbox-z: the mesh against a reference measured independently, cfcal validate --expect). The scale checks validate the frame, not the mesh's surface, and never back a dimension read from a mesh alone.`);
    for (const id of dimension.checks) {
      const check = checks.get(id);
      if (!check) { issues.push(`${at}: check ${id} is not in ${source.calibration.session}.`); continue; }
      if (check.status !== 'pass') { issues.push(`${at}: check ${id} is ${check.status}; a measured dimension rests only on checks that passed.`); continue; }
      if (check.message?.includes(LOOSER)) issues.push(`${at}: check ${id} passed at a tolerance looser than the default.`);
      // A bbox check measured this length itself: the value agrees with it, and the uncertainty is no tighter than its tolerance.
      // The scale checks' tolerances are of the marker lengths they measure, not of this one: the target above bounds those.
      const axis = /^bbox-([xyz])$/.exec(id)?.[1];
      if (!axis) continue;
      if (check.tolerance !== undefined && uncertainty < check.tolerance - 1e-9) issues.push(`${at}: ±${uncertainty} mm is tighter than check ${id}'s tolerance (±${check.tolerance} mm).`);
      const measured = details.bbox?.expect?.find(entry => entry.axis === axis)?.measuredMm;
      if (typeof measured === 'number' && Math.abs(dimension.value - measured) > uncertainty + 1e-9) issues.push(`${at}: ${dimension.value} mm is more than ±${uncertainty} mm from the ${measured} mm check ${id} measured.`);
    }
  }
  return issues;
}
