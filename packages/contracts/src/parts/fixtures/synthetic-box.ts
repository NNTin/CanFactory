import type { Part, PartSource } from '../schema.ts';

/**
 * A test part fixture, not a library part: the synthetic box of #186's `ring-seed-1` scene, brought in through the documented
 * handoff (docs/adding-parts.md, “Measured dimensions”). `cfcal validate -o` validated its reconstruction (the stand-in for
 * #190's dense step that #192's tests use) against the box's 60 × 45 × 50 mm, verdict PASS; `cfcal bundle` wrote
 * `references/synthetic-box.*`; `synthetic-box.scad` is its stl-to-scad reconstruction. `measured.test.ts` holds it to the
 * contract, and so to what a real measured part must satisfy.
 */
export const syntheticBoxSource: PartSource = {
  id: 'canfactory-calibration-synth-ring-1', title: 'CanFactory calibration session synth-ring-1: the box proxy of cfcal synth ring, seed 1, validated (PASS)',
  publisher: 'CanFactory', url: null, kind: 'calibration', accessed: '2026-12-31',
  calibration: {
    sessionId: 'synth-ring-1',
    session: 'packages/contracts/src/parts/fixtures/references/synthetic-box.calibration.json',
    report: 'packages/contracts/src/parts/fixtures/references/synthetic-box.validation.md',
    mesh: 'packages/contracts/src/parts/fixtures/references/synthetic-box.stl',
  },
};

/** The box's size along its smallest upright box: x (the longer horizontal side) is its width, y its thickness, z its height. */
const box = (value: number, axis: 'x' | 'y' | 'z', uncertainty: number) => ({
  value, min: null, max: null, basis: 'measured' as const, source: syntheticBoxSource.id, uncertainty,
  checks: [`bbox-${axis}`, 'marker-edge-length-max', 'holdout-marker-distance', 'mesh-integrity'],
});

export const syntheticBoxPart: Part = {
  id: 'synthetic-calibration-box', family: 'everyday-object', title: 'Synthetic calibration box (test fixture)', designation: 'cfcal synth ring 1', aliases: [],
  description: 'The textured 60 × 45 × 50 mm box that cfcal synth renders for its ring scene, measured back from its validated reconstruction. A test fixture of the measured-dimension contract, never listed in the library.',
  standard: null, product: { manufacturer: 'CanFactory (synthetic)', sku: 'synth-ring-1', url: 'https://github.com/NNTin/CanFactory/tree/develop/tools/calibration/fixtures/ring-seed-1' },
  attributes: { kind: 'test fixture', manufacturer: 'CanFactory' },
  dimensions: { height: box(50, 'z', 0.25), width: box(60, 'x', 0.3), thickness: box(45, 'y', 0.3) },
  sources: [syntheticBoxSource.id],
  notes: 'Every dimension is measured: the bbox check of its axis and the scale checks passed, at the default tolerances.',
  preview: { kind: 'stl', path: 'packages/contracts/src/parts/fixtures/synthetic-box.stl' },
};
