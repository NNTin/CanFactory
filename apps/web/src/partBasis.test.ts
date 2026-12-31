import { describe, expect, it } from 'vitest';
import { findPart, findPartSource } from '@canfactory/contracts';
import { syntheticBoxPart, syntheticBoxSource } from '../../../packages/contracts/src/parts/fixtures/synthetic-box.ts';
import { basisLabel } from './partBasis.ts';

describe('the parts page’s basis column', () => {
  it('shows a measured value with its uncertainty, and the session and checks in its tooltip', () => {
    const width = syntheticBoxPart.dimensions['width'];
    if (!width) throw new Error('no width');
    const label = basisLabel(width, syntheticBoxSource);
    expect(label.text).toBe('Measured ±0.3');
    expect(label.title).toContain('calibration session synth-ring-1');
    expect(label.title).toContain('±0.3 mm; validation checks passed: bbox-x, marker-edge-length-max, holdout-marker-distance, mesh-integrity.');
  });

  it('keeps the other bases as they were', () => {
    const lighter = findPart('bic-j25-mini-lighter');
    const height = lighter?.dimensions['height']; const body = lighter?.dimensions['bodyHeight'];
    if (!height || !body) throw new Error('no lighter');
    const manufacturer = basisLabel(height, findPartSource(height.source));
    expect(manufacturer.text).toBe('Manufacturer');
    expect(manufacturer.title).toContain('BIC');
    expect(basisLabel(body, findPartSource(body.source)).text).toBe('Estimated');
  });
});
