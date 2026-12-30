import { describe, expect, it } from 'vitest';
import { parseTagIds } from './markerIds.ts';

describe('parseTagIds', () => {
  it('reads lists and ranges in the order typed', () => {
    expect(parseTagIds('0-3, 10 7;586')).toEqual({ ok: true, ids: [0, 1, 2, 3, 10, 7, 586] });
    expect(parseTagIds(' 40–42 ')).toEqual({ ok: true, ids: [40, 41, 42] });
    expect(parseTagIds('0-586')).toMatchObject({ ok: true, ids: { length: 587 } });
  });
  it.each([
    ['', /at least one/], ['587', /0 to 586/], ['5-600', /outside/], ['9-3', /backwards/], ['1, 1', /twice/], ['0-5, 3', /twice/], ['a', /not an id/], ['-3', /not an id/], ['1.5', /not an id/],
  ])('refuses %j', (text, error) => {
    const result = parseTagIds(text);
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.error).toMatch(error);
  });
});
