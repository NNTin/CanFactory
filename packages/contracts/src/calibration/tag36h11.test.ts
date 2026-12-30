import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { inflateSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { TAG36H11_CODES, TAG36H11_COUNT, tagBlackRects, tagCells, TagIdError } from './tag36h11.ts';

const must = <T>(value: T | undefined | null): T => { if (value === undefined || value === null) throw new Error('Expected a value.'); return value; };

const FIXTURES = join(import.meta.dirname, 'fixtures', 'tag36h11');

/** Black (`true`) or white for each pixel of an 8-bit RGBA or greyscale PNG without interlacing: enough for the official renders. */
function decodePng(file: string): boolean[][] {
  const buf = readFileSync(file);
  expect(buf.subarray(0, 8)).toEqual(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]));
  let offset = 8, width = 0, height = 0, channels = 0;
  const idat: Buffer[] = [];
  while (offset < buf.length) {
    const length = buf.readUInt32BE(offset);
    const type = buf.toString('latin1', offset + 4, offset + 8);
    const data = buf.subarray(offset + 8, offset + 8 + length);
    if (type === 'IHDR') {
      width = data.readUInt32BE(0); height = data.readUInt32BE(4);
      expect([data[8], data[12]]).toEqual([8, 0]);
      channels = ({ 0: 1, 2: 3, 4: 2, 6: 4 } as Record<number, number>)[data[9] ?? -1] ?? 0;
    }
    if (type === 'IDAT') idat.push(data);
    offset += 12 + length;
  }
  const raw = inflateSync(Buffer.concat(idat));
  const stride = width * channels;
  const rows: Uint8Array[] = [];
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    const line = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
    const prev = rows[y - 1] ?? new Uint8Array(stride);
    const out = new Uint8Array(stride);
    for (let i = 0; i < stride; i++) {
      const a = i >= channels ? out[i - channels] ?? 0 : 0, b = prev[i] ?? 0, c = i >= channels ? prev[i - channels] ?? 0 : 0;
      const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      const predictor = [0, a, b, (a + b) >> 1, pa <= pb && pa <= pc ? a : pb <= pc ? b : c][filter ?? 0] ?? 0;
      out[i] = ((line[i] ?? 0) + predictor) & 0xff;
    }
    rows.push(out);
  }
  return rows.map(row => Array.from({ length: width }, (_, x) => (row[x * channels] ?? 255) < 128));
}

describe('tag36h11 codebook', () => {
  it('holds 587 distinct 36-bit codes', () => {
    expect(TAG36H11_CODES).toHaveLength(TAG36H11_COUNT);
    expect(new Set(TAG36H11_CODES).size).toBe(TAG36H11_COUNT);
    for (const code of TAG36H11_CODES) expect(Number.isInteger(code) && code >= 0 && code < 2 ** 36).toBe(true);
    expect(TAG36H11_CODES[0]).toBe(0xd7e00984b);
    expect(TAG36H11_CODES[586]).toBe(0xe8b772fe0);
  });

  const fixtures = readdirSync(FIXTURES).filter(file => file.endsWith('.png'));
  it('has golden images for at least ids 0, 1, 42 and 586', () => {
    expect(fixtures).toEqual(expect.arrayContaining(['tag36_11_00000.png', 'tag36_11_00001.png', 'tag36_11_00042.png', 'tag36_11_00586.png']));
  });
  it.each(fixtures)('matches the official apriltag-imgs render %s', file => {
    const id = Number(/(\d+)\.png$/.exec(file)?.[1]);
    expect(tagCells(id)).toEqual(decodePng(join(FIXTURES, file)));
  });

  it('frames every tag with a white then a black border', () => {
    for (let id = 0; id < TAG36H11_COUNT; id++) {
      const cells = tagCells(id);
      for (let i = 0; i < 10; i++) {
        expect([cells[0]?.[i], cells[9]?.[i], cells[i]?.[0], cells[i]?.[9]]).toEqual([false, false, false, false]);
        if (i >= 1 && i <= 8) expect([cells[1]?.[i], cells[8]?.[i], cells[i]?.[1], cells[i]?.[8]]).toEqual([true, true, true, true]);
      }
    }
  });

  it('merges the black cells into non-overlapping rectangles that cover them exactly', () => {
    for (const id of [0, 1, 42, 300, 586]) {
      const covered = Array.from({ length: 10 }, () => Array<number>(10).fill(0));
      const rects = tagBlackRects(id);
      for (const r of rects) for (let y = r.y; y < r.y + r.height; y++) for (let x = r.x; x < r.x + r.width; x++) { const row = must(covered[y]); row[x] = (row[x] ?? 0) + 1; }
      expect(covered.map(row => row.map(n => n === 1))).toEqual(tagCells(id));
      expect(covered.flat().every(n => n <= 1)).toBe(true);
      expect(rects.length).toBeLessThan(40);
    }
  });

  it('refuses ids outside 0–586', () => {
    for (const id of [-1, 587, 1.5, Number.NaN]) expect(() => tagCells(id)).toThrow(TagIdError);
  });
});
