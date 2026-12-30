import { CALIBRATION_LIMITS } from './schema.ts';
import { assertTagId, TAG36H11_BLACK_CELLS, TAG36H11_FAMILY, tagBlackRects, TagIdError } from './tag36h11.ts';

/**
 * Printable sheets of tag36h11 markers (docs/calibration.md, "Printing markers"). Pure geometry in millimetres, shared by the
 * page's SVG and PDF renderers, and downloadable as the sheet layout JSON so a printed sheet can serve as a rigid board.
 *
 * - A tag is never scaled: its black square is exactly `sizeMm`, its cell `sizeMm / 8`.
 * - A tag that doesn't fit one page is refused with a `MarkerSheetError`; it is never tiled across pages (owner decision 4 on #181).
 * - The sheet frame has its origin at the paper's top-left corner, x to the right and y down, in mm.
 */

/** Paper sizes (ISO 216 A4 and ANSI Letter), portrait. */
export const MARKER_PAPER_SIZES = {
  A4: { widthMm: 210, heightMm: 297 },
  Letter: { widthMm: 215.9, heightMm: 279.4 },
} as const;
export type MarkerPaper = keyof typeof MARKER_PAPER_SIZES;
export const MARKER_PAPERS = Object.keys(MARKER_PAPER_SIZES) as MarkerPaper[];

/** The fixed parts of a sheet (mm). The margin keeps everything clear of a printer's unprintable edge. */
export const MARKER_SHEET_GEOMETRY = {
  marginMm: 10,
  /** Space between two tags' cut lines. */
  gapMm: 4,
  headerMm: 7,
  /** The footer with the ruler, the 1 inch box, the print instruction and the credit; without the ruler only the last two. */
  footerMm: 35, footerWithoutRulerMm: 8,
  /** The label strip under a tag's quiet zone, inside its cut line. */
  labelMm: 5, labelFontMm: 2.6, labelMinFontMm: 1.4,
  rulerMm: 100, inchMm: 25.4,
  /** Width of a ruler tick and of the ruler's base line, and of the 1 inch box's frame. */
  tickMm: 0.2, frameMm: 0.3,
  cutLineMm: 0.2,
} as const;
const G = MARKER_SHEET_GEOMETRY;

/** The smallest quiet zone: the white margin around the black square, in cells, counting the tag's own 1-cell white border. */
export const MIN_QUIET_ZONE_CELLS = 2;
export const MAX_QUIET_ZONE_CELLS = 8;

export const MARKER_PRINT_INSTRUCTION = 'Print at 100 % / Actual size, no fit-to-page. Check the ruler before use.';
export const TAG36H11_CREDIT = 'tag36h11 codes: AprilTag, (c) 2013-2016 The Regents of The University of Michigan, BSD 2-Clause License.';

export interface MarkerSheetOptions {
  /** The markers to print, each with its own size, in print order. */
  markers?: readonly { id: number; sizeMm: number }[];
  /** Or ids that share one `sizeMm`. Both lists may be given; `markers` come first. */
  ids?: readonly number[];
  sizeMm?: number;
  paper?: MarkerPaper;
  /** White cells between the black square and the cut line on every side (≥ 2, default 2). */
  quietZoneCells?: number;
  labels?: boolean;
  ruler?: boolean;
  cutLines?: boolean;
}

export type PointMm = [number, number];
export interface RectMm { x: number; y: number; width: number; height: number }

export interface PlacedMarker {
  family: typeof TAG36H11_FAMILY;
  id: number;
  /** The black square's edge (mm), as in the calibration session's `sizeMm`. */
  sizeMm: number;
  cellMm: number;
  quietZoneCells: number;
  /** The black square: its top-left corner and edge, in the sheet frame. */
  blackSquare: { x: number; y: number; sizeMm: number };
  centerMm: PointMm;
  /** c0..c3 = the black square's TL, TR, BR, BL as printed, in the sheet frame (docs/calibration.md, "Canonical corners"). */
  corners: [PointMm, PointMm, PointMm, PointMm];
  /** The cut line: the quiet zone plus the label strip. */
  cutRect: RectMm;
  label: string | null;
}

export interface MarkerSheetPage {
  index: number;
  markers: PlacedMarker[];
  /** The ruler's 0 mm tick, on the ruler's base line; ticks run to +x for `lengthMm`. */
  ruler: { originMm: PointMm; lengthMm: number } | null;
  /** The 1 inch check box: its outer edge, 25.4 mm square. */
  inchBox: RectMm | null;
}

export interface MarkerSheetLayout {
  kind: 'canfactory.marker-sheet-layout';
  schemaVersion: 1;
  conventions: 'canfactory-calibration-v1';
  units: 'mm';
  frame: string;
  paper: { name: MarkerPaper; widthMm: number; heightMm: number };
  quietZoneCells: number;
  labels: boolean;
  cutLines: boolean;
  instruction: string;
  pages: MarkerSheetPage[];
}

export class MarkerSheetError extends Error {}

const round = (value: number) => Math.round(value * 1e6) / 1e6;

/** The area tags may use on a page. */
function tagArea(paper: MarkerPaper, ruler: boolean): RectMm {
  const { widthMm, heightMm } = MARKER_PAPER_SIZES[paper];
  const top = G.marginMm + G.headerMm;
  const bottom = heightMm - G.marginMm - (ruler ? G.footerMm : G.footerWithoutRulerMm);
  return { x: G.marginMm, y: top, width: widthMm - 2 * G.marginMm, height: bottom - top };
}

/** How much wider than the black square a tag's quiet zone is. */
const quietFactor = (quietZoneCells: number) => (TAG36H11_BLACK_CELLS + 2 * quietZoneCells) / TAG36H11_BLACK_CELLS;

/** The largest black square (mm, rounded down to 0.1 mm) that fits one page with these options. */
export function maxMarkerSizeMm(options: Pick<MarkerSheetOptions, 'paper' | 'quietZoneCells' | 'labels' | 'ruler'> = {}): number {
  const area = tagArea(options.paper ?? 'A4', options.ruler ?? true);
  const quiet = quietFactor(options.quietZoneCells ?? MIN_QUIET_ZONE_CELLS);
  const label = (options.labels ?? true) ? G.labelMm : 0;
  return Math.floor(Math.min(area.width, area.height - label) / quiet * 10) / 10;
}

/**
 * Helvetica's advance widths (1/1000 em) for printable ASCII, from Adobe's standard Helvetica AFM, so text can be centred
 * and fitted identically in the SVG and in the PDF, which uses the standard Helvetica font.
 */
const HELVETICA_WIDTHS = [
  278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, // space to /
  556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, // 0 to ?
  1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, // @ to O
  667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, // P to _
  333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, // ` to o
  556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, // p to ~
];

/** Only printable ASCII: the PDF writes text in Helvetica's single-byte encoding without embedding a font. */
export function isSheetText(text: string): boolean {
  return /^[\x20-\x7e]*$/.test(text);
}

/** The width (mm) of `text` in Helvetica at `sizeMm`. */
export function helveticaWidthMm(text: string, sizeMm: number): number {
  if (!isSheetText(text)) throw new MarkerSheetError(`Sheet text must be printable ASCII: ${JSON.stringify(text)}`);
  let units = 0;
  for (const char of text) units += HELVETICA_WIDTHS[char.charCodeAt(0) - 32] ?? 556;
  return units / 1000 * sizeMm;
}

export const markerLabel = (id: number, sizeMm: number) => `${TAG36H11_FAMILY}  ID ${id}  ${round(sizeMm)} mm black square`;
const shortLabel = (id: number, sizeMm: number) => `ID ${id}, ${round(sizeMm)} mm`;

function collect(options: MarkerSheetOptions): { id: number; sizeMm: number }[] {
  const markers = [...(options.markers ?? [])];
  if (options.ids?.length) {
    if (options.sizeMm === undefined) throw new MarkerSheetError('Give a size for the ids.');
    markers.push(...options.ids.map(id => ({ id, sizeMm: options.sizeMm ?? 0 })));
  }
  if (markers.length === 0) throw new MarkerSheetError('Choose at least one tag id.');
  if (markers.length > CALIBRATION_LIMITS.markers) throw new MarkerSheetError(`At most ${CALIBRATION_LIMITS.markers} tags at a time.`);
  const seen = new Set<number>();
  for (const { id, sizeMm } of markers) {
    try { assertTagId(id); } catch (error) { if (error instanceof TagIdError) throw new MarkerSheetError(error.message); throw error; }
    if (seen.has(id)) throw new MarkerSheetError(`ID ${id} is listed twice: use every id only once, so no two printed tags can be confused.`);
    seen.add(id);
    if (!Number.isFinite(sizeMm) || sizeMm < CALIBRATION_LIMITS.minSizeMm || sizeMm > CALIBRATION_LIMITS.maxSizeMm) {
      throw new MarkerSheetError(`A tag's black square is ${CALIBRATION_LIMITS.minSizeMm}–${CALIBRATION_LIMITS.maxSizeMm} mm, not ${sizeMm} mm.`);
    }
  }
  return markers;
}

/** A tag whose cut line's top-left corner is at (x, y). */
function placeMarker(id: number, sizeMm: number, quietZoneCells: number, labels: boolean, x: number, y: number): PlacedMarker {
  const cellMm = sizeMm / TAG36H11_BLACK_CELLS;
  const quietMm = sizeMm * quietFactor(quietZoneCells);
  const bx = round(x + quietZoneCells * cellMm), by = round(y + quietZoneCells * cellMm);
  const s = round(sizeMm);
  return {
    family: TAG36H11_FAMILY, id, sizeMm: s, cellMm: round(cellMm), quietZoneCells,
    blackSquare: { x: bx, y: by, sizeMm: s },
    centerMm: [round(bx + s / 2), round(by + s / 2)],
    corners: [[bx, by], [round(bx + s), by], [round(bx + s), round(by + s)], [bx, round(by + s)]],
    cutRect: { x: round(x), y: round(y), width: round(quietMm), height: round(quietMm + (labels ? G.labelMm : 0)) },
    label: labels ? markerLabel(id, sizeMm) : null,
  };
}

/**
 * Lays tags out on as many pages as they need, in the order given, filling rows left to right and top to bottom. Throws a
 * `MarkerSheetError` for an invalid or duplicate id, a size outside the calibration limits, or a tag too large for one page.
 */
export function markerSheets(options: MarkerSheetOptions): MarkerSheetLayout {
  const paper = options.paper ?? 'A4';
  if (!(paper in MARKER_PAPER_SIZES)) throw new MarkerSheetError(`Paper is ${MARKER_PAPERS.join(' or ')}, not ${paper}.`);
  const quietZoneCells = options.quietZoneCells ?? MIN_QUIET_ZONE_CELLS;
  if (!Number.isInteger(quietZoneCells) || quietZoneCells < MIN_QUIET_ZONE_CELLS || quietZoneCells > MAX_QUIET_ZONE_CELLS) {
    throw new MarkerSheetError(`The quiet zone is ${MIN_QUIET_ZONE_CELLS}–${MAX_QUIET_ZONE_CELLS} whole cells, not ${quietZoneCells}.`);
  }
  const labels = options.labels ?? true, ruler = options.ruler ?? true, cutLines = options.cutLines ?? true;
  const area = tagArea(paper, ruler);
  const labelMm = labels ? G.labelMm : 0;
  const paperSize = MARKER_PAPER_SIZES[paper];

  const pages: MarkerSheetPage[] = [];
  const newPage = (): MarkerSheetPage => {
    const page: MarkerSheetPage = { index: pages.length, markers: [], ruler: null, inchBox: null };
    if (ruler) {
      const top = paperSize.heightMm - G.marginMm - G.footerMm;
      page.ruler = { originMm: [G.marginMm + 3, round(top + 4.5)], lengthMm: G.rulerMm };
      page.inchBox = { x: G.marginMm + 3 + G.rulerMm + 14, y: round(top + 1), width: G.inchMm, height: G.inchMm };
    }
    pages.push(page);
    return page;
  };

  let page = newPage();
  let x = area.x, y = area.y, rowHeight = 0;
  for (const { id, sizeMm } of collect(options)) {
    const quietMm = sizeMm * quietFactor(quietZoneCells);
    const width = quietMm, height = quietMm + labelMm;
    if (width > area.width + 1e-9 || height > area.height + 1e-9) {
      throw new MarkerSheetError(`ID ${id} at ${round(sizeMm)} mm needs ${round(width)} × ${round(height)} mm with a ${quietZoneCells}-cell quiet zone, `
        + `more than the ${round(area.width)} × ${round(area.height)} mm a ${paper} page has for tags. The largest tag that fits is `
        + `${maxMarkerSizeMm({ paper, quietZoneCells, labels, ruler })} mm. Tags are never scaled or split across pages.`);
    }
    if (x > area.x && x + width > area.x + area.width + 1e-9) { x = area.x; y += rowHeight + G.gapMm; rowHeight = 0; }
    if (y > area.y && y + height > area.y + area.height + 1e-9) { page = newPage(); x = area.x; y = area.y; rowHeight = 0; }
    page.markers.push(placeMarker(id, sizeMm, quietZoneCells, labels, x, y));
    x += width + G.gapMm;
    rowHeight = Math.max(rowHeight, height);
  }

  return {
    kind: 'canfactory.marker-sheet-layout', schemaVersion: 1, conventions: 'canfactory-calibration-v1', units: 'mm',
    frame: 'Sheet frame: origin at the paper’s top-left corner, x to the right, y down, in mm, at 100 % print scale.',
    paper: { name: paper, ...paperSize }, quietZoneCells, labels, cutLines, instruction: MARKER_PRINT_INSTRUCTION, pages,
  };
}

/**
 * What a renderer draws, in the sheet frame (mm): filled black rectangles (the tags' cells, and the thin marks of the ruler and
 * the 1 inch box), dashed grey cut lines and Helvetica text.
 */
export interface SheetDrawing {
  widthMm: number;
  heightMm: number;
  /** The tags' black cells, merged per tag. */
  fills: RectMm[];
  /** The ruler's base line and ticks and the 1 inch box's frame: thin black rectangles, kept apart so a screen can antialias them. */
  marks: RectMm[];
  cutLines: RectMm[];
  /** `x` is the text's left end, `y` its baseline. */
  texts: { x: number; y: number; sizeMm: number; text: string }[];
}

/** The fills of one tag: its black cells merged into rectangles, the grid placed so its black border starts at the black square. */
export function markerFills(marker: Pick<PlacedMarker, 'id' | 'blackSquare' | 'cellMm'>): RectMm[] {
  const cell = marker.blackSquare.sizeMm / TAG36H11_BLACK_CELLS;
  // The black border is the grid's cell 1.
  const gx = marker.blackSquare.x - cell, gy = marker.blackSquare.y - cell;
  return tagBlackRects(marker.id).map(r => ({ x: round(gx + r.x * cell), y: round(gy + r.y * cell), width: round(r.width * cell), height: round(r.height * cell) }));
}

function markerTexts(marker: PlacedMarker): SheetDrawing['texts'] {
  if (!marker.label) return [];
  const room = marker.cutRect.width - 2;
  const fitted = (value: string) => Math.min(G.labelFontMm, room / helveticaWidthMm(value, 1));
  let text = marker.label;
  let size = fitted(text);
  if (size < G.labelMinFontMm) { text = shortLabel(marker.id, marker.sizeMm); size = fitted(text); }
  const width = helveticaWidthMm(text, size);
  const quietBottom = marker.cutRect.y + marker.cutRect.width;
  return [{ x: round(marker.cutRect.x + (marker.cutRect.width - width) / 2), y: round(quietBottom + G.labelMm / 2 + size * 0.35), sizeMm: round(size), text }];
}

/** The drawing of page `pageIndex`: tags, labels, cut lines, header, ruler, 1 inch box, print instruction and credit. */
export function markerSheetDrawing(layout: MarkerSheetLayout, pageIndex: number): SheetDrawing {
  const page = layout.pages[pageIndex];
  if (!page) throw new MarkerSheetError(`The layout has no page ${pageIndex + 1}.`);
  const { widthMm, heightMm } = layout.paper;
  const drawing: SheetDrawing = { widthMm, heightMm, fills: [], marks: [], cutLines: [], texts: [] };
  const text = (x: number, y: number, sizeMm: number, value: string) => drawing.texts.push({ x: round(x), y: round(y), sizeMm, text: value });
  const centred = (cx: number, y: number, sizeMm: number, value: string) => text(cx - helveticaWidthMm(value, sizeMm) / 2, y, sizeMm, value);

  text(G.marginMm, G.marginMm + 3.5, 3, `CanFactory calibration markers: ${TAG36H11_FAMILY}, page ${pageIndex + 1} of ${layout.pages.length}, ${layout.paper.name}`);
  for (const marker of page.markers) {
    drawing.fills.push(...markerFills(marker));
    drawing.texts.push(...markerTexts(marker));
    if (layout.cutLines) drawing.cutLines.push(marker.cutRect);
  }

  if (page.ruler) {
    const [x0, y0] = page.ruler.originMm;
    const t = G.tickMm;
    text(x0 - 1, y0 - 1.6, 2.6, `${page.ruler.lengthMm} mm ruler, 1 mm ticks`);
    drawing.marks.push({ x: round(x0 - t / 2), y: y0, width: round(page.ruler.lengthMm + t), height: t });
    for (let mm = 0; mm <= page.ruler.lengthMm; mm++) {
      const length = mm % 10 === 0 ? 4.5 : mm % 5 === 0 ? 3.2 : 2;
      drawing.marks.push({ x: round(x0 + mm - t / 2), y: y0, width: t, height: length });
      if (mm % 10 === 0) centred(x0 + mm, y0 + 7.6, 2.5, String(mm));
    }
  }
  if (page.inchBox) {
    const { x, y, width: w, height: h } = page.inchBox;
    const f = G.frameMm;
    drawing.marks.push({ x, y, width: w, height: f }, { x, y: round(y + h - f), width: w, height: f }, { x, y, width: f, height: h }, { x: round(x + w - f), y, width: f, height: h });
    centred(x + w / 2, y + h / 2 - 0.6, 3, '1 inch');
    centred(x + w / 2, y + h / 2 + 3.4, 2, 'outer edge 25.4 mm');
  }
  const bottom = heightMm - G.marginMm;
  text(G.marginMm, bottom - 4.4, 3.4, layout.instruction);
  text(G.marginMm, bottom - 0.8, 2, TAG36H11_CREDIT);
  return drawing;
}

/**
 * One tag on its own, for the single-tag SVG: the drawing is its cut rectangle (quiet zone and label strip), with the cut line
 * when `cutLines` is set. Throws a `MarkerSheetError` for an invalid id, size or quiet zone, like `markerSheets`.
 */
export function singleMarkerDrawing(options: { id: number; sizeMm: number; quietZoneCells?: number; labels?: boolean; cutLines?: boolean }): { marker: PlacedMarker; drawing: SheetDrawing } {
  const layout = markerSheets({ markers: [{ id: options.id, sizeMm: options.sizeMm }], quietZoneCells: options.quietZoneCells ?? MIN_QUIET_ZONE_CELLS, labels: options.labels ?? true, ruler: false, cutLines: false });
  const placed = layout.pages[0]?.markers[0];
  if (!placed) throw new MarkerSheetError('No tag to draw.');
  const marker = placeMarker(placed.id, placed.sizeMm, placed.quietZoneCells, placed.label !== null, 0, 0);
  const drawing: SheetDrawing = { widthMm: marker.cutRect.width, heightMm: marker.cutRect.height, fills: markerFills(marker), marks: [], cutLines: options.cutLines ? [marker.cutRect] : [], texts: markerTexts(marker) };
  return { marker, drawing };
}
