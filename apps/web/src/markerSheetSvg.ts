import { markerSheetDrawing, singleMarkerDrawing, type MarkerSheetLayout, type SheetDrawing } from '@canfactory/contracts';

/**
 * SVG renderings of marker sheets and single tags (#184), in millimetres: the viewBox is the paper (or the tag's cut rectangle)
 * in mm and the width and height carry the `mm` unit, so a viewer or printer at 100 % prints the black square at its exact size.
 * The geometry is `markerSheetDrawing`'s, the same the PDF draws. Arial shares Helvetica's metrics, so labels fit either way.
 */

const num = (value: number) => String(Math.round(value * 1e4) / 1e4);
const escape = (text: string) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

export function drawingSvg(drawing: SheetDrawing, title: string): string {
  const rect = (r: { x: number; y: number; width: number; height: number }) => `<rect x="${num(r.x)}" y="${num(r.y)}" width="${num(r.width)}" height="${num(r.height)}"/>`;
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${num(drawing.widthMm)}mm" height="${num(drawing.heightMm)}mm" viewBox="0 0 ${num(drawing.widthMm)} ${num(drawing.heightMm)}">`,
    `<title>${escape(title)}</title>`,
    `<rect width="${num(drawing.widthMm)}" height="${num(drawing.heightMm)}" fill="#fff"/>`,
    // Crisp edges keep the merged cells free of hairline seams; the thin ruler marks stay antialiased so a small preview keeps them.
    `<g class="fills" fill="#000" shape-rendering="crispEdges">${drawing.fills.map(rect).join('')}</g>`,
    drawing.marks.length ? `<g class="marks" fill="#000">${drawing.marks.map(rect).join('')}</g>` : '',
    drawing.cutLines.length ? `<g class="cut-lines" fill="none" stroke="#8a8a8a" stroke-width="0.2" stroke-dasharray="2 1.5">${drawing.cutLines.map(rect).join('')}</g>` : '',
    `<g class="texts" fill="#000" font-family="Helvetica, Arial, sans-serif">${drawing.texts.map(t => `<text x="${num(t.x)}" y="${num(t.y)}" font-size="${num(t.sizeMm)}">${escape(t.text)}</text>`).join('')}</g>`,
    '</svg>',
  ].filter(Boolean).join('\n');
}

export function markerSheetSvg(layout: MarkerSheetLayout, pageIndex: number): string {
  return drawingSvg(markerSheetDrawing(layout, pageIndex), `tag36h11 markers, page ${pageIndex + 1} of ${layout.pages.length}, ${layout.paper.name}`);
}

export function singleMarkerSvg(options: { id: number; sizeMm: number; quietZoneCells?: number; labels?: boolean; cutLines?: boolean }): string {
  const { marker, drawing } = singleMarkerDrawing(options);
  return drawingSvg(drawing, `tag36h11 ID ${marker.id}, ${marker.sizeMm} mm black square`);
}
