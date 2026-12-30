import { MARKER_PRINT_INSTRUCTION, markerSheets, type MarkerSheetLayout } from '@canfactory/contracts';
import { describe, expect, it } from 'vitest';
import { markerSheetPdf, PT_PER_MM } from './markerSheetPdf.ts';
import { markerSheetSvg, singleMarkerSvg } from './markerSheetSvg.ts';

const must = <T>(value: T | undefined | null): T => { if (value === undefined || value === null) throw new Error('Expected a value.'); return value; };

interface Box { x: number; y: number; width: number; height: number }

/** Reads a PDF the way a viewer finds its pages: trailer → startxref → xref table → objects, each checked at its offset. */
function parsePdf(bytes: Uint8Array) {
  const text = Array.from(bytes, b => String.fromCharCode(b)).join('');
  expect(text.startsWith('%PDF-1.4\n')).toBe(true);
  expect(text.trimEnd().endsWith('%%EOF')).toBe(true);
  const startxref = Number(/startxref\n(\d+)\n%%EOF\s*$/.exec(text)?.[1]);
  expect(text.slice(startxref, startxref + 4)).toBe('xref');
  const [, first, count] = /^xref\n(\d+) (\d+)\n/.exec(text.slice(startxref)) ?? [];
  expect(Number(first)).toBe(0);
  const entries = text.slice(startxref).split('\n').slice(2, 2 + Number(count));
  const objects = new Map<number, string>();
  entries.forEach((entry, id) => {
    expect(entry.length).toBe(19); // 20 bytes with the newline
    if (id === 0) return;
    const offset = Number(entry.slice(0, 10));
    expect(text.slice(offset).startsWith(`${id} 0 obj\n`)).toBe(true);
    objects.set(id, text.slice(offset, text.indexOf('\nendobj', offset)));
  });
  const trailer = text.slice(text.indexOf('trailer', startxref));
  const root = Number(/\/Root (\d+) 0 R/.exec(trailer)?.[1]);
  const pagesId = Number(/\/Pages (\d+) 0 R/.exec(objects.get(root) ?? '')?.[1]);
  const kids = [...(/\/Kids \[([^\]]*)\]/.exec(objects.get(pagesId) ?? '')?.[1] ?? '').matchAll(/(\d+) 0 R/g)].map(m => Number(m[1]));
  const pages = kids.map(id => {
    const page = objects.get(id) ?? '';
    const mediaBox = (/\/MediaBox \[([^\]]+)\]/.exec(page)?.[1] ?? '').trim().split(/\s+/).map(Number);
    const contentObject = objects.get(Number(/\/Contents (\d+) 0 R/.exec(page)?.[1])) ?? '';
    const length = Number(/\/Length (\d+)/.exec(contentObject)?.[1]);
    const start = contentObject.indexOf('stream\n') + 'stream\n'.length;
    const stream = contentObject.slice(start, start + length);
    expect(contentObject.slice(start + length)).toBe('endstream');
    // Fills: the rectangles between "0 g" and the first "f"; strokes come later, inside q … Q.
    const fillPart = stream.slice(0, stream.indexOf('\nf\n'));
    const fills = [...fillPart.matchAll(/^(-?[\d.]+) (-?[\d.]+) ([\d.]+) ([\d.]+) re$/gm)].map(m => ({ x: Number(m[1]), y: Number(m[2]), width: Number(m[3]), height: Number(m[4]) }));
    const texts = [...stream.matchAll(/\((.*)\) Tj/g)].map(m => (m[1] ?? '').replace(/\\(.)/g, '$1'));
    return { mediaBox, stream, fills, texts };
  });
  return { text, pages };
}

/** The fills inside a box, as their bounding box: for a tag's black square, the square itself. */
function extent(fills: Box[], within: Box, least = 5): Box {
  const inner = fills.filter(r => r.x >= within.x - 1e-3 && r.y >= within.y - 1e-3 && r.x + r.width <= within.x + within.width + 1e-3 && r.y + r.height <= within.y + within.height + 1e-3);
  expect(inner.length).toBeGreaterThanOrEqual(least);
  const x = Math.min(...inner.map(r => r.x)), y = Math.min(...inner.map(r => r.y));
  return { x, y, width: Math.max(...inner.map(r => r.x + r.width)) - x, height: Math.max(...inner.map(r => r.y + r.height)) - y };
}

const mm = (pt: number) => pt / PT_PER_MM;

describe('markerSheetPdf', () => {
  it.each([['A4', 595.2756, 841.8898], ['Letter', 612, 792]] as const)('writes %s pages in exact points', (paper, width, height) => {
    const layout = markerSheets({ ids: Array.from({ length: 30 }, (_, i) => i), sizeMm: 50, paper });
    const { pages, text } = parsePdf(markerSheetPdf(layout));
    expect(pages).toHaveLength(layout.pages.length);
    for (const page of pages) {
      expect(page.mediaBox[0]).toBe(0); expect(page.mediaBox[1]).toBe(0);
      expect(page.mediaBox[2]).toBeCloseTo(width, 3); expect(page.mediaBox[3]).toBeCloseTo(height, 3);
      expect(page.texts).toContain(MARKER_PRINT_INSTRUCTION);
    }
    expect(text).toContain('/PrintScaling /None');
    expect(text).toContain('/BaseFont /Helvetica');
    expect(text).not.toMatch(/\/Image|\/XObject|BI\b/);
  });

  it('draws a 100 mm tag as a black square 100 mm ± 0.01 across, where the layout puts it', () => {
    const layout = markerSheets({ ids: [42], sizeMm: 100 });
    const marker = must(must(layout.pages[0]).markers[0]);
    const { pages } = parsePdf(markerSheetPdf(layout));
    const h = layout.paper.heightMm;
    const cut = marker.cutRect;
    const square = extent(must(pages[0]).fills, { x: cut.x * PT_PER_MM, y: (h - cut.y - cut.height) * PT_PER_MM, width: cut.width * PT_PER_MM, height: cut.height * PT_PER_MM });
    expect(Math.abs(mm(square.width) - 100)).toBeLessThan(0.01);
    expect(Math.abs(mm(square.height) - 100)).toBeLessThan(0.01);
    expect(Math.abs(mm(square.x) - marker.corners[0][0])).toBeLessThan(0.01);
    expect(Math.abs(h - mm(square.y + square.height) - marker.corners[0][1])).toBeLessThan(0.01);
    expect(must(pages[0]).texts).toContain('tag36h11  ID 42  100 mm black square');
  });

  it('draws the ruler 100 mm long and the inch box 25.4 mm square', () => {
    const layout = markerSheets({ ids: [1], sizeMm: 50 });
    const page = must(layout.pages[0]);
    const fills = must(parsePdf(markerSheetPdf(layout)).pages[0]).fills;
    const h = layout.paper.heightMm;
    const [x0, y0] = must(page.ruler).originMm;
    const ticks = fills.filter(r => Math.abs(mm(r.width) - 0.2) < 1e-3 && Math.abs(h - mm(r.y + r.height) - y0) < 1e-3);
    expect(ticks).toHaveLength(101);
    expect(mm(must(ticks[100]).x - must(ticks[0]).x)).toBeCloseTo(100, 3);
    expect(mm(must(ticks[0]).x + must(ticks[0]).width / 2)).toBeCloseTo(x0, 3);
    const box = must(page.inchBox);
    const frame = extent(fills, { x: box.x * PT_PER_MM, y: (h - box.y - box.height) * PT_PER_MM, width: box.width * PT_PER_MM, height: box.height * PT_PER_MM }, 4);
    expect(frame.width).toBeCloseTo(72, 3);
    expect(frame.height).toBeCloseTo(72, 3);
  });

  it('is deterministic', () => {
    const layout: MarkerSheetLayout = markerSheets({ ids: [3, 4], sizeMm: 75, paper: 'Letter' });
    expect(markerSheetPdf(layout)).toEqual(markerSheetPdf(layout));
  });
});

describe('markerSheetSvg', () => {
  const rects = (svg: string) => [...(/<g class="fills"[^>]*>(.*?)<\/g>/s.exec(svg)?.[1] ?? '').matchAll(/<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"\/>/g)]
    .map(m => ({ x: Number(m[1]), y: Number(m[2]), width: Number(m[3]), height: Number(m[4]) }));

  it('uses a mm viewBox the size of the paper, and keeps a 100 mm black square 100 mm ± 0.01', () => {
    const layout = markerSheets({ ids: [42], sizeMm: 100 });
    const svg = markerSheetSvg(layout, 0);
    expect(svg).toContain('width="210mm" height="297mm" viewBox="0 0 210 297"');
    const marker = must(must(layout.pages[0]).markers[0]);
    const square = extent(rects(svg), marker.cutRect);
    expect(Math.abs(square.width - 100)).toBeLessThan(0.01);
    expect(Math.abs(square.height - 100)).toBeLessThan(0.01);
    expect(square.x).toBeCloseTo(marker.corners[0][0], 6);
    expect(svg).toContain(MARKER_PRINT_INSTRUCTION.replace(/&/g, '&amp;'));
    expect(svg).not.toContain('<image');
  });

  it('writes a single tag on its own cut rectangle in mm', () => {
    const svg = singleMarkerSvg({ id: 586, sizeMm: 50 });
    expect(svg).toContain(`width="75mm" height="80mm" viewBox="0 0 75 80"`);
    expect(extent(rects(svg), { x: 0, y: 0, width: 75, height: 80 })).toEqual({ x: 12.5, y: 12.5, width: 50, height: 50 });
    expect(svg).toContain('tag36h11  ID 586  50 mm black square');
  });
});
