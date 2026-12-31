import type { Dimension, PartSource } from '@canfactory/contracts';

const BASIS_TEXT: Record<Dimension['basis'], string> = { standard: 'Standard', manufacturer: 'Manufacturer', estimated: 'Estimated', measured: 'Measured' };
const mm = (value: number) => `${Number(value.toFixed(3))}`;

/**
 * A dimension's basis as the parts page shows it, with its tooltip: the source, and for a value measured from a calibration
 * session (docs/adding-parts.md, “Measured dimensions”) its ± uncertainty and the validation checks it passed.
 */
export function basisLabel(value: Dimension, source: PartSource | undefined): { text: string; title: string } {
  const title = source ? `${source.title} (${source.publisher})` : value.source;
  if (value.basis !== 'measured') return { text: BASIS_TEXT[value.basis], title };
  const uncertainty = value.uncertainty === undefined ? '' : ` ±${mm(value.uncertainty)}`;
  return {
    text: `Measured${uncertainty}`,
    title: `${title}. Measured from a calibration session${uncertainty ? `, ${uncertainty.trim()} mm` : ''}; validation checks passed: ${(value.checks ?? []).join(', ')}.`,
  };
}
