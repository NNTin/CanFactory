import { TAG36H11_COUNT } from '@canfactory/contracts';

export type ParsedIds = { ok: true; ids: number[] } | { ok: false; error: string };

/**
 * Tag ids typed as a list and ranges, e.g. "0-9, 12, 40–45" (commas or spaces between items; a hyphen or en dash in a range).
 * Every id is a whole number from 0 to 586 and appears only once; the order typed is the print order.
 */
export function parseTagIds(text: string): ParsedIds {
  const items = text.split(/[\s,;]+/).filter(Boolean);
  if (items.length === 0) return { ok: false, error: 'Enter at least one tag id, e.g. 0-9 or 3, 7, 12.' };
  const ids: number[] = [];
  const seen = new Set<number>();
  const max = TAG36H11_COUNT - 1;
  for (const item of items) {
    const match = /^(\d+)(?:[-–](\d+))?$/.exec(item);
    if (!match) return { ok: false, error: `“${item}” is not an id or a range like 10-19.` };
    const from = Number(match[1]), to = Number(match[2] ?? match[1]);
    if (from > max || to > max) return { ok: false, error: `tag36h11 ids run from 0 to ${max}; “${item}” is outside.` };
    if (to < from) return { ok: false, error: `The range “${item}” runs backwards: write ${to}-${from}.` };
    for (let id = from; id <= to; id++) {
      if (seen.has(id)) return { ok: false, error: `ID ${id} is listed twice: every id is printed only once.` };
      seen.add(id);
      ids.push(id);
    }
  }
  return { ok: true, ids };
}

/** Tag ids as `parseTagIds` reads them, in the order given, with runs of consecutive ids as ranges: [0, 1, 2, 5, 7, 8] → "0-2, 5, 7-8". */
export function formatTagIds(ids: readonly number[]): string {
  const parts: string[] = [];
  for (let i = 0; i < ids.length;) {
    let j = i;
    while (j + 1 < ids.length && ids[j + 1] === (ids[j] as number) + 1) j++;
    parts.push(j > i ? `${ids[i]}-${ids[j]}` : String(ids[i]));
    i = j + 1;
  }
  return parts.join(', ');
}

/**
 * Ids and a size to print from a calibration link, `#/calibration?section=print-markers&ids=1-3,6&size=50` (#235): `cfcal markers`
 * lists the markers to reprint per size with such a link, and the page fills in its generator from it. Null unless both are
 * there and the ids parse; the generator itself refuses a size it cannot print, with its own message.
 */
export function printRequestFromHash(hash: string): { ids: number[]; sizeMm: number } | null {
  const query = new URLSearchParams(hash.split('?')[1] ?? '');
  const idsText = query.get('ids'), sizeText = query.get('size');
  if (!idsText || !sizeText) return null;
  const parsed = parseTagIds(idsText);
  const sizeMm = Number(sizeText);
  if (!parsed.ok || !Number.isFinite(sizeMm) || sizeMm <= 0) return null;
  return { ids: parsed.ids, sizeMm };
}
