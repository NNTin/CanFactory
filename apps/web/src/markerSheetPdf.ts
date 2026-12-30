import { isSheetText, MARKER_PRINT_INSTRUCTION, markerSheetDrawing, type MarkerSheetLayout } from '@canfactory/contracts';

/**
 * A minimal vector PDF writer for marker sheets (#184; owner decision 1 on #181: in-repo, no dependency). Loaded lazily, only
 * when a PDF is downloaded.
 *
 * - Exact points: 1 mm = 72 / 25.4 pt; the MediaBox is the paper (A4 595.2756 × 841.8898 pt, Letter 612 × 792 pt).
 * - Tag cells are filled rectangles, merged per tag; cut lines are dashed strokes; text is the standard Helvetica font
 *   (not embedded, printable ASCII only). No raster image anywhere.
 * - `/PrintScaling /None` asks the viewer's print dialog to default to actual size. It is a PDF 1.6 key, hence the 1.6 header.
 * - The file is plain ASCII with uncompressed streams, so the result is deterministic and easy to inspect.
 */

export const PT_PER_MM = 72 / 25.4;
const num = (value: number) => {
  const text = (Math.round(value * 1e4) / 1e4).toFixed(4).replace(/\.?0+$/, '');
  return text === '-0' ? '0' : text;
};
const pdfString = (text: string) => {
  if (!isSheetText(text)) throw new Error(`PDF text must be printable ASCII: ${JSON.stringify(text)}`);
  return `(${text.replace(/[\\()]/g, char => `\\${char}`)})`;
};

function pageContent(layout: MarkerSheetLayout, pageIndex: number): string {
  const drawing = markerSheetDrawing(layout, pageIndex);
  const h = drawing.heightMm;
  const box = (r: { x: number; y: number; width: number; height: number }) =>
    `${num(r.x * PT_PER_MM)} ${num((h - r.y - r.height) * PT_PER_MM)} ${num(r.width * PT_PER_MM)} ${num(r.height * PT_PER_MM)} re`;
  const lines = ['0 g'];
  // The rectangles never overlap, so one path filled once is the same as filling each.
  const fills = [...drawing.fills, ...drawing.marks];
  if (fills.length) lines.push(...fills.map(box), 'f');
  if (drawing.cutLines.length) {
    lines.push('q', '0.54 G', `${num(0.2 * PT_PER_MM)} w`, `[${num(2 * PT_PER_MM)} ${num(1.5 * PT_PER_MM)}] 0 d`, ...drawing.cutLines.map(box), 'S', 'Q');
  }
  for (const t of drawing.texts) {
    lines.push(`BT /F1 ${num(t.sizeMm * PT_PER_MM)} Tf 1 0 0 1 ${num(t.x * PT_PER_MM)} ${num((h - t.y) * PT_PER_MM)} Tm ${pdfString(t.text)} Tj ET`);
  }
  return `${lines.join('\n')}\n`;
}

/** The whole layout as one PDF, one page per sheet. */
export function markerSheetPdf(layout: MarkerSheetLayout): Uint8Array {
  const width = num(layout.paper.widthMm * PT_PER_MM), height = num(layout.paper.heightMm * PT_PER_MM);
  // Objects 1 catalog, 2 pages, 3 font, 4 info, then a page and its content stream for each sheet.
  const objects: string[] = [];
  const pageIds = layout.pages.map((_, i) => 5 + 2 * i);
  objects[1] = '<< /Type /Catalog /Pages 2 0 R /ViewerPreferences << /PrintScaling /None >> >>';
  objects[2] = `<< /Type /Pages /Kids [${pageIds.map(id => `${id} 0 R`).join(' ')}] /Count ${pageIds.length} >>`;
  objects[3] = '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>';
  objects[4] = `<< /Title ${pdfString(`tag36h11 markers, ${layout.paper.name}`)} /Subject ${pdfString(MARKER_PRINT_INSTRUCTION)} /Producer (CanFactory) >>`;
  layout.pages.forEach((_, i) => {
    const content = pageContent(layout, i);
    objects[5 + 2 * i] = `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${width} ${height}] /Resources << /Font << /F1 3 0 R >> >> /Contents ${6 + 2 * i} 0 R >>`;
    objects[6 + 2 * i] = `<< /Length ${content.length} >>\nstream\n${content}endstream`;
  });

  let out = '%PDF-1.6\n';
  const offsets: number[] = [];
  for (let id = 1; id < objects.length; id++) {
    offsets[id] = out.length;
    out += `${id} 0 obj\n${objects[id] ?? ''}\nendobj\n`;
  }
  const xref = out.length;
  out += `xref\n0 ${objects.length}\n0000000000 65535 f \n`;
  for (let id = 1; id < objects.length; id++) out += `${String(offsets[id] ?? 0).padStart(10, '0')} 00000 n \n`;
  out += `trailer\n<< /Size ${objects.length} /Root 1 0 R /Info 4 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  // Everything is ASCII, so string offsets are byte offsets.
  return Uint8Array.from(out, char => char.charCodeAt(0));
}
