import { useId, useMemo, useState, type ReactElement } from 'react';
import { AlertTriangle, Download, FileJson, FileText, Image as ImageIcon, ListPlus, LoaderCircle, Ruler } from 'lucide-react';
import {
  MARKER_PAPERS, MARKER_PRINT_INSTRUCTION, MarkerSheetError, markerSheets, maxMarkerSizeMm, MAX_QUIET_ZONE_CELLS, MIN_QUIET_ZONE_CELLS,
  tagCells, TAG36H11_CREDIT, type MarkerPaper, type MarkerSheetLayout,
} from '@canfactory/contracts';
import { inventoryStore, type AddResult } from './calibrationInventory.ts';
import { formatTagIds, parseTagIds } from './markerIds.ts';
import { AddOutcome } from './MarkerInventory.tsx';
import { markerSheetSvg, singleMarkerSvg } from './markerSheetSvg.ts';

/**
 * The marker generator (#184), section 2 of the calibration page: exact-size tag36h11 sheets as a vector PDF, single-tag SVGs and
 * the sheet layout JSON. The layout and drawing are the pure `markerSheets`/`markerSheetDrawing` in contracts; the PDF writer is
 * imported only when a PDF is downloaded, so it stays out of the page's chunk.
 *
 * "Add to inventory" adds the sheet's ids at its size to the marker inventory (#185, section 3), under its duplicate rule; the
 * inventory's "Print selected" comes back here as a `request` that fills in the ids and size.
 */

/** Ids and a size to print, from the inventory's "Print selected". A new object each time, so that the same selection can be sent again. */
export interface MarkerPrintRequest { ids: readonly number[]; sizeMm: number }

const SIZE_CHIPS = [50, 75, 100, 150, 200];
/** Pages drawn in the live preview; the downloads always hold all of them. */
const PREVIEW_PAGES = 4;

function save(data: string | Uint8Array, type: string, name: string) {
  // A copy, so the Blob gets a plain ArrayBuffer whatever buffer the bytes came in.
  const url = URL.createObjectURL(new Blob([typeof data === 'string' ? data : new Uint8Array(data)], { type }));
  const link = document.createElement('a');
  link.href = url; link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

const svgUrl = (svg: string) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
const sizeName = (sizeMm: number) => String(sizeMm).replace('.', '_');

/** Which edge the size measures: the black square, not the white margin around it. Drawn from the real tag 0. */
export function MarkerSizeDiagram({ quietZoneCells }: { quietZoneCells: number }): ReactElement {
  // Ids unique on the page, kept to characters that are safe inside url(#…).
  const uid = `marker-size-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`;
  const titleId = `${uid}-title`, arrowId = `${uid}-arrow`;
  const cells = tagCells(0);
  const cell = 12, q = quietZoneCells;
  const left = 20, top = 34;
  const grid = (q - 1) * cell; // the tag's own white border is cell 0 of its grid
  const black = { x: left + q * cell, y: top + q * cell, size: 8 * cell };
  const outer = (8 + 2 * q) * cell;
  const width = left + outer + 150, height = top + outer + 44;
  return <svg className="calibration-diagram marker-size-diagram" viewBox={`0 0 ${width} ${height}`} role="img" aria-labelledby={titleId}>
    <title id={titleId}>The size is the edge of the black square, between its outer corners, not the white margin around it.</title>
    <defs><marker id={arrowId} viewBox="0 0 8 8" refX="4" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L8 4 L0 8 Z" fill="#4d6b38" /></marker></defs>
    <rect x={left} y={top} width={outer} height={outer} fill="#fffefa" stroke="#9a9b92" strokeDasharray="5 4" />
    {cells.map((row, y) => row.map((on, x) => on && <rect key={`${x},${y}`} x={left + grid + x * cell} y={top + grid + y * cell} width={cell + 0.3} height={cell + 0.3} fill="#2f3a30" />))}
    <line x1={black.x} y1={top - 14} x2={black.x + black.size} y2={top - 14} stroke="#4d6b38" strokeWidth={2} markerStart={`url(#${arrowId})`} markerEnd={`url(#${arrowId})`} />
    <line x1={black.x} y1={top - 20} x2={black.x} y2={black.y} stroke="#4d6b38" strokeDasharray="2 2" />
    <line x1={black.x + black.size} y1={top - 20} x2={black.x + black.size} y2={black.y} stroke="#4d6b38" strokeDasharray="2 2" />
    <text x={black.x + black.size / 2} y={top - 20} textAnchor="middle" fontSize={11} fontWeight={650} fill="#4d6b38">size = black square edge</text>
    <line x1={left} y1={top + outer + 16} x2={left + outer} y2={top + outer + 16} stroke="#bd5839" strokeWidth={1.5} strokeDasharray="4 3" />
    <text x={left + outer / 2} y={top + outer + 32} textAnchor="middle" fontSize={10.5} fill="#bd5839">not the white margin ({q} cells each side)</text>
    <g fontSize={10.5} fill="#4d5249">
      <text x={left + outer + 16} y={black.y + 10}>8 cells across:</text>
      <text x={left + outer + 16} y={black.y + 26}>1 black border</text>
      <text x={left + outer + 16} y={black.y + 42}>6 × 6 data</text>
      <text x={left + outer + 16} y={black.y + 58}>1 black border</text>
      <text x={left + outer + 16} y={black.y + 84}>cell = size ÷ 8</text>
    </g>
  </svg>;
}

export function MarkerGenerator({ request = null, onShowInventory }: { request?: MarkerPrintRequest | null; onShowInventory?: () => void }): ReactElement {
  const id = useId();
  const [idsText, setIdsText] = useState(() => request ? formatTagIds(request.ids) : '0-5');
  const [sizeText, setSizeText] = useState(() => request ? String(request.sizeMm) : '50');
  const [added, setAdded] = useState<AddResult | null>(null);
  // A new request replaces the ids and size (React's "adjusting state when a prop changes").
  const [shown, setShown] = useState(request);
  if (request !== shown) {
    setShown(request);
    if (request) { setIdsText(formatTagIds(request.ids)); setSizeText(String(request.sizeMm)); setAdded(null); }
  }
  const [paper, setPaper] = useState<MarkerPaper>('A4');
  const [quietZoneCells, setQuietZoneCells] = useState(MIN_QUIET_ZONE_CELLS);
  const [labels, setLabels] = useState(true);
  const [ruler, setRuler] = useState(true);
  const [cutLines, setCutLines] = useState(true);
  const [busy, setBusy] = useState<'pdf' | 'svg' | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const parsed = useMemo(() => parseTagIds(idsText), [idsText]);
  const sizeMm = Number(sizeText);
  const maxSize = maxMarkerSizeMm({ paper, quietZoneCells, labels, ruler });
  const result = useMemo((): { layout: MarkerSheetLayout } | { error: string } => {
    if (!parsed.ok) return { error: parsed.error };
    if (sizeText.trim() === '' || !Number.isFinite(sizeMm)) return { error: 'Enter the black square’s size in millimetres.' };
    try { return { layout: markerSheets({ ids: parsed.ids, sizeMm, paper, quietZoneCells, labels, ruler, cutLines }) }; }
    catch (error) { if (error instanceof MarkerSheetError) return { error: error.message }; throw error; }
  }, [parsed, sizeText, sizeMm, paper, quietZoneCells, labels, ruler, cutLines]);
  const layout = 'layout' in result ? result.layout : null;
  const previews = useMemo(() => layout ? layout.pages.slice(0, PREVIEW_PAGES).map(page => svgUrl(markerSheetSvg(layout, page.index))) : [], [layout]);
  const count = layout ? layout.pages.reduce((sum, page) => sum + page.markers.length, 0) : 0;
  const first = layout?.pages[0]?.markers[0];
  const baseName = `tag36h11-${count === 1 && first ? `id${first.id}` : `${count}-tags`}-${sizeName(sizeMm)}mm-${paper}`;

  const downloadPdf = async () => {
    if (!layout) return;
    setBusy('pdf'); setDownloadError(null);
    try {
      const { markerSheetPdf } = await import('./markerSheetPdf.ts');
      save(markerSheetPdf(layout), 'application/pdf', `${baseName}.pdf`);
    } catch { setDownloadError('Could not create the PDF. Reload the page and try again.'); }
    finally { setBusy(null); }
  };
  const downloadSvg = async () => {
    if (!layout) return;
    setBusy('svg'); setDownloadError(null);
    try {
      const markers = layout.pages.flatMap(page => page.markers);
      const files = markers.map(m => ({ name: `tag36h11-id${m.id}-${sizeName(m.sizeMm)}mm.svg`, svg: singleMarkerSvg({ id: m.id, sizeMm: m.sizeMm, quietZoneCells, labels, cutLines }) }));
      const [only] = files;
      if (files.length === 1 && only) save(only.svg, 'image/svg+xml', only.name);
      else {
        const { strToU8, zipSync } = await import('fflate');
        save(zipSync(Object.fromEntries(files.map(file => [file.name, strToU8(file.svg)]))), 'application/zip', `${baseName}-svg.zip`);
      }
    } catch { setDownloadError('Could not create the SVG files. Reload the page and try again.'); }
    finally { setBusy(null); }
  };
  const addToInventory = () => {
    if (!layout) return;
    setAdded(inventoryStore().add(layout.pages.flatMap(page => page.markers).map(m => ({ family: 'tag36h11' as const, id: m.id, sizeMm: m.sizeMm }))));
  };
  const downloadLayout = () => { if (layout) save(`${JSON.stringify(layout, null, 2)}\n`, 'application/json', `${baseName}-layout.json`); };

  return <div className="marker-generator">
    <p className="calibration-lede">Print real tag36h11 markers at an exact size. Every tag keeps its black square at the size you enter: nothing is scaled to fit, and a tag too large for one page is refused rather than split.</p>
    <aside className="marker-print-box" aria-label="How to print">
      <Ruler size={22} aria-hidden="true" />
      <div>
        <strong>{MARKER_PRINT_INSTRUCTION}</strong>
        <p>In the print dialog choose <em>Actual size</em> or <em>100 %</em>, never <em>Fit to page</em> or <em>Shrink oversized pages</em>. Then measure the 100 mm ruler and the 1 inch box on the sheet; if they are off, so is every tag. Note the measured black square as <code>measuredSizeMm</code> if it differs.</p>
      </div>
    </aside>
    <div className="marker-generator-grid">
      <form className="marker-form" onSubmit={event => event.preventDefault()} aria-label="Marker sheet settings">
        <label className="marker-field" htmlFor={`${id}-ids`}>
          <span>Tag IDs</span>
          <input id={`${id}-ids`} value={idsText} onChange={event => setIdsText(event.target.value)} aria-describedby={`${id}-ids-help`} aria-invalid={!parsed.ok} spellCheck={false} autoComplete="off" />
          <small id={`${id}-ids-help`}>A list or ranges from 0 to 586, e.g. <code>0-9, 12, 40-45</code>. Each ID once.</small>
        </label>
        <div className="marker-field">
          <label htmlFor={`${id}-size`}>Black square size (mm)</label>
          <input id={`${id}-size`} type="number" inputMode="decimal" min={4} max={1000} step="any" value={sizeText} onChange={event => setSizeText(event.target.value)} aria-describedby={`${id}-size-help`} />
          <div className="marker-chips" role="group" aria-label="Common sizes">
            {SIZE_CHIPS.map(chip => <button key={chip} type="button" className="marker-chip" aria-pressed={sizeMm === chip} onClick={() => setSizeText(String(chip))} title={chip > maxSize ? `Too large for ${paper} with these settings` : undefined}>{chip} mm{chip > maxSize ? ' ✕' : ''}</button>)}
          </div>
          <small id={`${id}-size-help`}>The edge of the black square, not the white margin. Largest on {paper} with these settings: {maxSize} mm.</small>
        </div>
        <div className="marker-field-row">
          <label className="marker-field" htmlFor={`${id}-paper`}>
            <span>Paper</span>
            <select id={`${id}-paper`} value={paper} onChange={event => setPaper(event.target.value as MarkerPaper)}>
              {MARKER_PAPERS.map(name => <option key={name} value={name}>{name === 'A4' ? 'A4 (210 × 297 mm)' : 'Letter (8.5 × 11 in)'}</option>)}
            </select>
          </label>
          <label className="marker-field" htmlFor={`${id}-quiet`}>
            <span>Quiet zone (cells)</span>
            <input id={`${id}-quiet`} type="number" min={MIN_QUIET_ZONE_CELLS} max={MAX_QUIET_ZONE_CELLS} step={1} value={quietZoneCells}
              onChange={event => { const value = Math.round(Number(event.target.value)); if (Number.isFinite(value)) setQuietZoneCells(Math.min(MAX_QUIET_ZONE_CELLS, Math.max(MIN_QUIET_ZONE_CELLS, value))); }} />
          </label>
        </div>
        <fieldset className="marker-options">
          <legend>On the sheet</legend>
          <label><input type="checkbox" checked={labels} onChange={event => setLabels(event.target.checked)} /> Labels (family, ID, size)</label>
          <label><input type="checkbox" checked={ruler} onChange={event => setRuler(event.target.checked)} /> 100 mm ruler and 1 inch box</label>
          <label><input type="checkbox" checked={cutLines} onChange={event => setCutLines(event.target.checked)} /> Cut lines</label>
        </fieldset>
        <figure className="calibration-figure marker-size-figure">
          <MarkerSizeDiagram quietZoneCells={quietZoneCells} />
          <figcaption>The size you enter is the black square’s edge: AprilTag’s distance between the detection corners. The white quiet zone around it is extra.</figcaption>
        </figure>
      </form>

      <div className="marker-output">
        {'error' in result
          ? <p className="marker-error" role="alert"><AlertTriangle size={16} aria-hidden="true" /> {result.error}</p>
          : <p className="marker-summary" role="status">{count} {count === 1 ? 'tag' : 'tags'} on {layout?.pages.length} {layout?.pages.length === 1 ? 'page' : 'pages'} of {paper}.</p>}
        <div className="marker-downloads">
          <button type="button" className="marker-download primary" onClick={() => void downloadPdf()} disabled={!layout || busy !== null}>
            {busy === 'pdf' ? <LoaderCircle className="spin" size={16} aria-hidden="true" /> : <FileText size={16} aria-hidden="true" />} Download PDF
          </button>
          <button type="button" className="marker-download" onClick={() => void downloadSvg()} disabled={!layout || busy !== null}>
            {busy === 'svg' ? <LoaderCircle className="spin" size={16} aria-hidden="true" /> : <ImageIcon size={16} aria-hidden="true" />} Download SVG{count > 1 ? 's (zip)' : ''}
          </button>
          <button type="button" className="marker-download" onClick={downloadLayout} disabled={!layout}>
            <FileJson size={16} aria-hidden="true" /> Download sheet layout (JSON)
          </button>
          <button type="button" className="marker-download" onClick={addToInventory} disabled={!layout}>
            <ListPlus size={16} aria-hidden="true" /> Add to inventory
          </button>
        </div>
        {added && <div className="marker-added">
          <AddOutcome result={added} />
          {onShowInventory && (added.added.length > 0 || added.reprinted.length > 0) && <button type="button" className="link-button" onClick={onShowInventory}>Show the inventory</button>}
        </div>}
        {downloadError && <p className="marker-error" role="alert"><AlertTriangle size={16} aria-hidden="true" /> {downloadError}</p>}
        <p className="calibration-note"><Download size={12} aria-hidden="true" /> The PDF holds every page; the SVGs are one file per tag; the layout gives every tag’s corners on the sheet in mm, so a flat, printed sheet can also serve as a rigid calibration board.</p>
        {layout && <ol className="marker-preview" aria-label="Sheet preview">
          {previews.map((url, index) => <li key={index}><img src={url} alt={`Page ${index + 1} of ${layout.pages.length}: ${layout.pages[index]?.markers.map(m => `ID ${m.id}`).join(', ')}`} /></li>)}
        </ol>}
        {layout && layout.pages.length > PREVIEW_PAGES && <p className="calibration-note">And {layout.pages.length - PREVIEW_PAGES} more {layout.pages.length - PREVIEW_PAGES === 1 ? 'page' : 'pages'} in the PDF.</p>}
        <p className="calibration-note marker-credit">{TAG36H11_CREDIT} See <a href="https://github.com/NNTin/CanFactory/blob/develop/packages/contracts/src/calibration/ATTRIBUTION.md" target="_blank" rel="noreferrer">the attribution</a>.</p>
      </div>
    </div>
  </div>;
}
