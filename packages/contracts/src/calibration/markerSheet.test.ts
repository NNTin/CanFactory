import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  helveticaWidthMm, MARKER_PAPER_SIZES, MARKER_PAPERS, MARKER_PRINT_INSTRUCTION, MARKER_SHEET_GEOMETRY as G, markerFills, markerSheetDrawing,
  markerSheets, MarkerSheetError, maxMarkerSizeMm, singleMarkerDrawing, type RectMm,
} from './markerSheet.ts';
import { tagCells } from './tag36h11.ts';

const must = <T>(value: T | undefined | null): T => { if (value === undefined || value === null) throw new Error('Expected a value.'); return value; };

const overlaps = (a: RectMm, b: RectMm) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
const inside = (inner: RectMm, outer: RectMm, eps = 1e-6) => inner.x >= outer.x - eps && inner.y >= outer.y - eps
  && inner.x + inner.width <= outer.x + outer.width + eps && inner.y + inner.height <= outer.y + outer.height + eps;
const bbox = (rects: RectMm[]): RectMm => {
  const x = Math.min(...rects.map(r => r.x)), y = Math.min(...rects.map(r => r.y));
  return { x, y, width: Math.max(...rects.map(r => r.x + r.width)) - x, height: Math.max(...rects.map(r => r.y + r.height)) - y };
};
const range = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => from + i);

describe('markerSheets', () => {
  it('keeps a 100 mm tag’s black square exactly 100 mm, with an even quiet zone', () => {
    const layout = markerSheets({ ids: [42], sizeMm: 100 });
    const marker = must(must(layout.pages[0]).markers[0]);
    const [tl, tr, br, bl] = marker.corners;
    expect(tr[0] - tl[0]).toBeCloseTo(100, 6);
    expect(br[1] - tr[1]).toBeCloseTo(100, 6);
    expect(bl[1] - tl[1]).toBeCloseTo(100, 6);
    expect(marker.cellMm).toBe(12.5);
    // The fills' outline is the black square itself.
    const outline = bbox(markerFills(marker));
    expect(outline.x).toBeCloseTo(tl[0], 6); expect(outline.y).toBeCloseTo(tl[1], 6);
    expect(outline.width).toBeCloseTo(100, 6); expect(outline.height).toBeCloseTo(100, 6);
    // 2 cells (25 mm) of white on the left, top and right; the label strip adds to the bottom only.
    const cut = marker.cutRect;
    expect(tl[0] - cut.x).toBeCloseTo(25, 6);
    expect(tl[1] - cut.y).toBeCloseTo(25, 6);
    expect(cut.x + cut.width - tr[0]).toBeCloseTo(25, 6);
    expect(cut.y + cut.width - bl[1]).toBeCloseTo(25, 6);
    expect(cut.height - cut.width).toBe(G.labelMm);
  });

  it('draws the tag’s cells where tagCells puts them', () => {
    const marker = must(must(markerSheets({ ids: [7], sizeMm: 80, labels: false }).pages[0]).markers[0]);
    const cell = marker.cellMm;
    const gx = marker.blackSquare.x - cell, gy = marker.blackSquare.y - cell;
    const fills = markerFills(marker);
    const cells = tagCells(7);
    for (let row = 0; row < 10; row++) for (let col = 0; col < 10; col++) {
      const cx = gx + (col + 0.5) * cell, cy = gy + (row + 0.5) * cell;
      const black = fills.some(r => cx > r.x && cx < r.x + r.width && cy > r.y && cy < r.y + r.height);
      expect(black, `cell ${row},${col}`).toBe(must(cells[row])[col]);
    }
  });

  it.each(MARKER_PAPERS)('packs many tags on %s pages inside the margins, without overlaps', paper => {
    const layout = markerSheets({ ids: range(0, 59), sizeMm: 30, paper, quietZoneCells: 3 });
    const { widthMm, heightMm } = MARKER_PAPER_SIZES[paper];
    expect(layout.paper).toEqual({ name: paper, widthMm, heightMm });
    expect(layout.pages.length).toBeGreaterThan(1);
    expect(layout.pages.flatMap(page => page.markers.map(m => m.id))).toEqual(range(0, 59));
    const printable = { x: G.marginMm, y: G.marginMm + G.headerMm, width: widthMm - 2 * G.marginMm, height: heightMm - 2 * G.marginMm - G.headerMm - G.footerMm };
    for (const page of layout.pages) {
      const cuts = page.markers.map(m => m.cutRect);
      for (const cut of cuts) expect(inside(cut, printable)).toBe(true);
      cuts.forEach((a, i) => cuts.slice(i + 1).forEach(b => expect(overlaps(a, b)).toBe(false)));
      expect(page.ruler?.lengthMm).toBe(100);
      expect(page.inchBox).toMatchObject({ width: 25.4, height: 25.4 });
      expect(overlaps(must(page.inchBox), printable)).toBe(false);
    }
  });

  it('accepts mixed sizes in one list, each kept exact', () => {
    const layout = markerSheets({ markers: [{ id: 0, sizeMm: 100 }, { id: 1, sizeMm: 50 }, { id: 2, sizeMm: 75 }], ids: [3, 4], sizeMm: 37.5 });
    const placed = layout.pages.flatMap(page => page.markers);
    expect(placed.map(m => [m.id, m.sizeMm])).toEqual([[0, 100], [1, 50], [2, 75], [3, 37.5], [4, 37.5]]);
    for (const m of placed) expect(m.corners[1][0] - m.corners[0][0]).toBeCloseTo(m.sizeMm, 9);
  });

  it('refuses a tag that does not fit one page, and names the largest that does', () => {
    expect(() => markerSheets({ ids: [1], sizeMm: 150 })).toThrow(MarkerSheetError);
    expect(() => markerSheets({ ids: [1], sizeMm: 200, paper: 'Letter' })).toThrow(/largest tag that fits is \d+(\.\d)? mm/);
    for (const paper of MARKER_PAPERS) for (const quietZoneCells of [2, 3, 4]) {
      const max = maxMarkerSizeMm({ paper, quietZoneCells });
      expect(() => markerSheets({ ids: [1], sizeMm: max, paper, quietZoneCells })).not.toThrow();
      expect(() => markerSheets({ ids: [1], sizeMm: max + 0.2, paper, quietZoneCells })).toThrow(MarkerSheetError);
    }
    expect(maxMarkerSizeMm({ paper: 'A4' })).toBeGreaterThan(100);
  });

  it('refuses bad input', () => {
    expect(() => markerSheets({ ids: [], sizeMm: 50 })).toThrow(/at least one/);
    expect(() => markerSheets({ ids: [587], sizeMm: 50 })).toThrow(/0 to 586/);
    expect(() => markerSheets({ ids: [3, 3], sizeMm: 50 })).toThrow(/twice/);
    expect(() => markerSheets({ ids: [3], sizeMm: 2 })).toThrow(/4–1000 mm/);
    expect(() => markerSheets({ ids: [3], sizeMm: 50, quietZoneCells: 1 })).toThrow(/quiet zone/);
    expect(() => markerSheets({ ids: [3] })).toThrow(/size/);
  });

  it('serialises to JSON and back unchanged', () => {
    const layout = markerSheets({ ids: [10, 11], sizeMm: 60, paper: 'Letter' });
    expect(JSON.parse(JSON.stringify(layout))).toEqual(layout);
    expect(layout).toMatchObject({ kind: 'canfactory.marker-sheet-layout', schemaVersion: 1, conventions: 'canfactory-calibration-v1', units: 'mm' });
  });
});

describe('markerSheetDrawing', () => {
  it('draws a ruler with 101 ticks 1 mm apart, a 1 inch box and the print instruction on every page', () => {
    const layout = markerSheets({ ids: range(0, 20), sizeMm: 50 });
    for (const page of layout.pages) {
      const drawing = markerSheetDrawing(layout, page.index);
      const [x0, y0] = must(page.ruler).originMm;
      const ticks = drawing.marks.filter(r => r.width === G.tickMm && r.y === y0 && r.height > G.tickMm);
      expect(ticks).toHaveLength(101);
      ticks.forEach((tick, mm) => expect(tick.x + tick.width / 2).toBeCloseTo(x0 + mm, 9));
      const box = bbox(drawing.marks.filter(r => inside(r, must(page.inchBox))));
      expect(box.width).toBeCloseTo(25.4, 9); expect(box.height).toBeCloseTo(25.4, 9);
      expect(drawing.texts.map(t => t.text)).toContain(MARKER_PRINT_INSTRUCTION);
      expect(drawing.cutLines).toHaveLength(page.markers.length);
      for (const t of drawing.texts) {
        expect(t.x).toBeGreaterThanOrEqual(G.marginMm - 1e-6);
        expect(t.x + helveticaWidthMm(t.text, t.sizeMm)).toBeLessThanOrEqual(drawing.widthMm - G.marginMm);
      }
    }
  });

  it('labels each tag with family, id and size, inside its cut line and outside its quiet zone', () => {
    const layout = markerSheets({ ids: [5], sizeMm: 100 });
    const marker = must(must(layout.pages[0]).markers[0]);
    const label = markerSheetDrawing(layout, 0).texts.find(t => t.text === 'tag36h11  ID 5  100 mm black square');
    expect(label).toBeDefined();
    expect(must(label).y).toBeGreaterThan(marker.cutRect.y + marker.cutRect.width);
    expect(must(label).y).toBeLessThan(marker.cutRect.y + marker.cutRect.height);
    // A small tag gets a smaller or shorter label that still fits.
    const small = markerSheets({ ids: [586], sizeMm: 8 });
    const smallMarker = must(must(small.pages[0]).markers[0]);
    const text = must(markerSheetDrawing(small, 0).texts.find(t => t.text.includes('586')));
    expect(text.x).toBeGreaterThanOrEqual(smallMarker.cutRect.x);
    expect(text.x + helveticaWidthMm(text.text, text.sizeMm)).toBeLessThanOrEqual(smallMarker.cutRect.x + smallMarker.cutRect.width);
  });

  it('leaves out the ruler, labels and cut lines when asked', () => {
    const layout = markerSheets({ ids: [1, 2], sizeMm: 50, ruler: false, labels: false, cutLines: false });
    const drawing = markerSheetDrawing(layout, 0);
    expect(must(layout.pages[0]).ruler).toBeNull();
    expect(drawing.cutLines).toEqual([]);
    expect(drawing.texts.some(t => t.text.includes('ID'))).toBe(false);
    expect(drawing.texts.map(t => t.text)).toContain(MARKER_PRINT_INSTRUCTION);
  });

  it('draws a single tag at the origin of its own cut rectangle', () => {
    const { marker, drawing } = singleMarkerDrawing({ id: 0, sizeMm: 100 });
    expect(drawing.widthMm).toBe(150);
    expect(drawing.heightMm).toBe(150 + G.labelMm);
    expect(bbox(drawing.fills)).toEqual({ x: 25, y: 25, width: 100, height: 100 });
    expect(marker.corners[0]).toEqual([25, 25]);
  });
});

describe('the board layout fixture of cfcal intrinsics', () => {
  it('is exactly what markerSheets writes, so the Python tests calibrate against the real layout JSON', () => {
    // tools/calibration/tests/data/board/a4-36mm-layout.json: the rigid board of `cfcal intrinsics board`'s tests (#188).
    const fixture: unknown = JSON.parse(readFileSync(new URL('../../../../tools/calibration/tests/data/board/a4-36mm-layout.json', import.meta.url), 'utf8'));
    expect(fixture).toEqual(markerSheets({ ids: range(0, 8), sizeMm: 36, paper: 'A4' }));
  });
});
