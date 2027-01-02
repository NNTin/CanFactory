import { describe, expect, it } from 'vitest';
import { formatTagIds, parseTagIds, printRequestFromHash } from './markerIds.ts';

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

describe('formatTagIds', () => {
  it('writes runs as ranges, in order, and reads back', () => {
    expect(formatTagIds([0, 1, 2, 5, 7, 8])).toBe('0-2, 5, 7-8');
    expect(formatTagIds([12, 3])).toBe('12, 3');
    expect(formatTagIds([])).toBe('');
    const ids = [9, 10, 11, 40, 2, 3];
    expect(parseTagIds(formatTagIds(ids))).toEqual({ ok: true, ids });
  });
});

describe('printRequestFromHash', () => {
  it('reads the ids and size of a cfcal markers reprint link', () => {
    expect(printRequestFromHash('#/calibration?section=print-markers&ids=1-3%2C+6&size=50')).toEqual({ ids: [1, 2, 3, 6], sizeMm: 50 });
    expect(printRequestFromHash('#/calibration?ids=1&size=100')).toEqual({ ids: [1], sizeMm: 100 });
  });
  it.each([
    ['#/calibration'], ['#/calibration?section=print-markers'], ['#/calibration?ids=1'], ['#/calibration?size=50'],
    ['#/calibration?ids=1,1&size=50'], ['#/calibration?ids=1&size=abc'], ['#/calibration?ids=1&size=0'], ['#/calibration?ids=x&size=50'],
  ])('ignores %j', hash => {
    expect(printRequestFromHash(hash)).toBeNull();
  });
});
