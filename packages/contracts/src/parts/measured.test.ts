import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { Value } from 'typebox/value';
import { describe, expect, it } from 'vitest';
import { syntheticBoxPart, syntheticBoxSource } from './fixtures/synthetic-box.ts';
import { findPartSource, lengthToleranceMm, measuredDimensionIssues, PART_SOURCES, parts, PartSchema, PartSourceSchema, reconstructionBundleIssues, REQUIRED_VALIDATION_CHECKS, type Part, type PartSource, type ReconstructionBundleFiles, type ReconstructionBundleRef } from './index.ts';

const root = (path: string) => new URL(`../../../../${path}`, import.meta.url);

/** A bundle's files from the repository, as the contract reads them. */
function readBundle(ref: ReconstructionBundleRef): ReconstructionBundleFiles {
  const read = (path: string) => existsSync(root(path)) ? readFileSync(root(path)) : undefined;
  const session = read(ref.session);
  return {
    session: session && JSON.parse(session.toString('utf8')) as unknown,
    report: read(ref.report)?.toString('utf8'),
    meshSha256: (mesh => mesh && createHash('sha256').update(mesh).digest('hex'))(read(ref.mesh)),
  };
}

const ref = syntheticBoxSource.calibration as ReconstructionBundleRef;
const files = readBundle(ref);
const clone = <T>(value: T): T => structuredClone(value);
const sources = (source: PartSource = syntheticBoxSource) => (id: string) => id === source.id ? source : findPartSource(id);
/** The fixture with one check of its bundle changed. */
function withCheck(id: string, change: Record<string, unknown>): ReconstructionBundleFiles {
  const session = clone(files.session) as { validation: { checks: { id: string }[] } };
  const check = session.validation.checks.find(c => c.id === id);
  if (!check) throw new Error(`no check ${id}`);
  Object.assign(check, change);
  return { ...files, session };
}
const issuesWith = (bundle: ReconstructionBundleFiles, part: Part = syntheticBoxPart) => measuredDimensionIssues(part, sources(), () => bundle);
function withDimension(key: string, change: Record<string, unknown>): Part {
  const part = clone(syntheticBoxPart);
  part.dimensions[key] = { ...part.dimensions[key], ...change } as Part['dimensions'][string];
  return part;
}

describe('measured dimensions (#193)', () => {
  it('takes the synthetic bundle of #186/#192 through the documented path into a valid part fixture', () => {
    expect(Value.Check(PartSourceSchema, syntheticBoxSource)).toBe(true);
    expect([...Value.Errors(PartSchema, syntheticBoxPart)].map(error => `${error.instancePath} ${error.message}`)).toEqual([]);
    expect(reconstructionBundleIssues(ref, files)).toEqual([]);
    expect(measuredDimensionIssues(syntheticBoxPart, sources(), readBundle)).toEqual([]);
    // The bundle is reduced: no observations, nothing but cfcal validate's details in extensions, the photos not committed.
    const session = files.session as Record<string, unknown>;
    expect(session['observations']).toBeUndefined();
    expect(Object.keys(session['extensions'] as object)).toEqual(['cfcal.validate']);
    expect(readFileSync(root(ref.session)).length).toBeLessThan(200_000);
    // stl-to-scad's verification of the fixture's SCAD against the bundle's STL passed.
    expect(readFileSync(root('packages/contracts/src/parts/fixtures/VERIFICATION.md'), 'utf8')).toMatch(/\|\s*synthetic-box\s*\|\s*PASS\s*\|/);
  });

  it('holds every measured part of the library to the contract', () => {
    for (const part of parts) expect(measuredDimensionIssues(part, findPartSource, readBundle), part.id).toEqual([]);
    for (const source of PART_SOURCES.filter(s => s.kind === 'calibration')) {
      expect(source.calibration, source.id).toBeDefined();
      if (source.calibration) expect(reconstructionBundleIssues(source.calibration, readBundle(source.calibration)), source.id).toEqual([]);
    }
  });

  it('requires the checks cfcal validate requires', () => {
    const python = readFileSync(root('tools/calibration/cfcal/validation/__init__.py'), 'utf8');
    const tuple = /^REQUIRED = \(([^)]*)\)/m.exec(python)?.[1] ?? '';
    expect([...tuple.matchAll(/'([a-z-]+)'/g)].map(match => match[1])).toEqual([...REQUIRED_VALIDATION_CHECKS]);
    expect([49, 50, 60, 200].map(lengthToleranceMm)).toEqual([0.3, 0.25, 0.3, 1]);
  });

  describe('refuses a measured dimension that does not rest on passing checks', () => {
    it('a cited check that failed', () => {
      expect(issuesWith(withCheck('bbox-x', { status: 'fail' }))).toEqual(expect.arrayContaining([expect.stringContaining('check bbox-x failed')]));
    });
    it('a cited check that was not checked', () => {
      const part = withDimension('width', { checks: ['bbox-x', 'reprojection-dense'] });
      expect(issuesWith(files, part)).toEqual([expect.stringContaining('check reprojection-dense is not_checked; a measured dimension rests only on checks that passed')]);
    });
    it('a required check not checked: an incomplete validation', () => {
      expect(issuesWith(withCheck('alignment', { status: 'not_checked' }))).toEqual(expect.arrayContaining([expect.stringContaining('required check alignment is not_checked')]));
    });
    it('a check the bundle does not have', () => {
      expect(issuesWith(files, withDimension('width', { checks: ['bbox-x', 'bbox-w'] }))).toEqual([expect.stringContaining('check bbox-w is not in')]);
    });
    it('scale checks alone, without a passed direct dimension check (#194)', () => {
      const scaleOnly = withDimension('width', { checks: ['marker-edge-length', 'marker-edge-length-max', 'holdout-marker-distance', 'alignment', 'mesh-integrity'] });
      expect(issuesWith(files, scaleOnly)).toEqual([expect.stringContaining('cites no passed direct dimension check')]);
      // A bbox check of another axis that was not checked (no --expect for it) does not count either.
      expect(issuesWith(withCheck('bbox-y', { status: 'not_checked' }), withDimension('width', { checks: ['bbox-y', 'marker-edge-length-max'] })))
        .toEqual(expect.arrayContaining([expect.stringContaining('cites no passed direct dimension check')]));
    });
    it('a required check passed at a looser tolerance', () => {
      expect(issuesWith(withCheck('holdout-marker-distance', { message: 'TOLERANCE 2 mm IS LOOSER THAN THE DEFAULT 0.3 mm.' }))).toEqual(expect.arrayContaining([expect.stringContaining('looser than the default')]));
    });
    it('a recorded verdict that is not pass', () => {
      const session = clone(files.session) as { extensions: Record<string, { verdict: string }> };
      (session.extensions['cfcal.validate'] as { verdict: string }).verdict = 'incomplete';
      expect(issuesWith({ ...files, session })).toEqual(expect.arrayContaining([expect.stringContaining('verdict is incomplete')]));
      expect(issuesWith({ ...files, report: files.report?.replace('**PASS', '**INCOMPLETE') })).toEqual(expect.arrayContaining([expect.stringContaining('does not say PASS')]));
    });
  });

  describe('refuses a measured dimension without its evidence', () => {
    it('no bundle, or one of its files missing', () => {
      expect(issuesWith({ session: undefined, report: undefined, meshSha256: undefined })).toEqual(expect.arrayContaining([expect.stringContaining('session does not exist')]));
      expect(issuesWith({ ...files, report: undefined })).toEqual(expect.arrayContaining([expect.stringContaining('report does not exist')]));
      expect(issuesWith({ ...files, meshSha256: undefined })).toEqual(expect.arrayContaining([expect.stringContaining('mesh does not exist')]));
    });
    it('an STL that is not the mesh validated', () => {
      expect(issuesWith({ ...files, meshSha256: '0'.repeat(64) })).toEqual(expect.arrayContaining([expect.stringContaining('not the validated mesh')]));
    });
    it('a full session instead of a reduced one', () => {
      const full = JSON.parse(readFileSync(root('tools/calibration/fixtures/ring-seed-1/session.json'), 'utf8')) as { observations: unknown };
      const session = { ...(clone(files.session) as object), observations: full.observations };
      expect(issuesWith({ ...files, session })).toEqual(expect.arrayContaining([expect.stringContaining('drops the per-image observations')]));
    });
    it('another session', () => {
      const source = clone(syntheticBoxSource); (source.calibration as ReconstructionBundleRef).sessionId = 'pixy-base';
      expect(measuredDimensionIssues(syntheticBoxPart, sources(source), () => files)).toEqual(expect.arrayContaining([expect.stringContaining('not pixy-base')]));
    });
    it('no uncertainty, one tighter than its check or the target, or a value off what was measured', () => {
      expect(issuesWith(files, withDimension('width', { uncertainty: undefined }))).toEqual(expect.arrayContaining([expect.stringContaining('gives its ± uncertainty')]));
      expect(issuesWith(files, withDimension('height', { uncertainty: 0.1 }))).toEqual(expect.arrayContaining([expect.stringContaining('tighter than the target')]));
      expect(issuesWith(files, withDimension('width', { value: 61, uncertainty: 0.4 }))).toEqual([expect.stringContaining('from the 60 mm check bbox-x measured')]);
      expect(issuesWith(withCheck('bbox-x', { tolerance: 0.5 }))).toEqual([expect.stringContaining("tighter than check bbox-x's tolerance (±0.5 mm)")]);
    });
    it('no checks, or a measured dimension from a source that is not a calibration session', () => {
      expect(issuesWith(files, withDimension('width', { checks: undefined }))).toEqual([expect.stringContaining('names the validation checks')]);
      expect(issuesWith(files, withDimension('width', { source: 'bic-graphic-j25' }))).toEqual([expect.stringContaining('cites a calibration source')]);
    });
    it('a calibration source behind a dimension that is not measured', () => {
      expect(issuesWith(files, withDimension('width', { basis: 'estimated', uncertainty: undefined, checks: undefined }))).toEqual([expect.stringContaining('backs only measured dimensions')]);
    });
  });
});
