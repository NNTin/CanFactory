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
