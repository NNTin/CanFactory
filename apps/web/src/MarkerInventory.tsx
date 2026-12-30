import { useEffect, useId, useMemo, useRef, useState, useSyncExternalStore, type ReactElement } from 'react';
import { AlertTriangle, ArrowDown, ArrowUp, Download, Plus, Printer, Trash2, Upload } from 'lucide-react';
import { CALIBRATION_LIMITS, markerKey, type CalibrationIssue, type CalibrationMarker } from '@canfactory/contracts';
import {
  applyImport, INVENTORY_FILE_MAX_BYTES, sameConflicts, INVENTORY_STORAGE_KEY, inventoryFileName, inventoryFileText, inventoryStore, measuredDeviationPercent, planImport,
  readInventoryFile, sameSize, sortMarkers, type AddResult, type ImportPlan, type InventorySort, type InventoryState, type MarkerPatch,
} from './calibrationInventory.ts';
import { formatTagIds, parseTagIds } from './markerIds.ts';

/**
 * The marker inventory (#185), section 3 of the calibration page: the physical markers the user owns, kept in this browser, edited
 * in a table and exported as the `canfactory.marker-inventory` JSON an agent receives with the photos. The rules and storage are
 * `calibrationInventory.ts`; the generator (section 2) adds a printed sheet, and "Print selected" sends ids back to it.
 */

/** A measured black square further than this from the nominal one suggests the printer scaled the page. */
const DEVIATION_WARNING_PERCENT = 1;

export function useInventory(): InventoryState {
  const store = inventoryStore();
  useEffect(() => {
    const changed = (event: StorageEvent) => { if (event.key === INVENTORY_STORAGE_KEY || event.key === null) store.reload(); };
    window.addEventListener('storage', changed);
    return () => { window.removeEventListener('storage', changed); };
  }, [store]);
  return useSyncExternalStore(store.subscribe, store.get);
}

function save(text: string, name: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url; link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

const mm = (value: number) => String(Number(value.toFixed(3)));
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** What an addition did, in a sentence, and the refusals with their reasons. */
export function AddOutcome({ result }: { result: AddResult }): ReactElement {
  const parts = [
    result.added.length ? `Added ${plural(result.added.length, 'marker')} (${formatTagIds(result.added.map(m => m.id))})` : '',
    result.reprinted.length ? `${plural(result.reprinted.length, 'reprint')} of ${formatTagIds(result.reprinted.map(m => m.id))} at the same size: their measured size is cleared, measure the new prints` : '',
  ].filter(Boolean);
  return <div className="inventory-outcome">
    {parts.length > 0 && <p role="status">{parts.join('; ')}.</p>}
    {result.refused.length > 0 && <div className="marker-error" role="alert"><AlertTriangle size={16} aria-hidden="true" />
      <div><strong>{plural(result.refused.length, 'marker was', 'markers were')} not added:</strong>
        <ul>{result.refused.map(r => <li key={`${r.id}-${r.sizeMm}`}>{r.message}</li>)}</ul></div>
    </div>}
  </div>;
}

function IssueList({ title, issues }: { title: string; issues: readonly CalibrationIssue[] }): ReactElement {
  return <div className="marker-error" role="alert"><AlertTriangle size={16} aria-hidden="true" />
    <div><strong>{title}</strong>
      <ul className="inventory-issues">{issues.map((issue, i) => <li key={i}><code>{issue.path || '(document)'}</code> {issue.message}</li>)}</ul></div>
  </div>;
}

/** A text or number cell that saves on blur or Enter. Keyed by its saved value, so it shows a change made elsewhere. */
function EditCell({ label, value, kind, maxLength, placeholder, onSave }: {
  label: string; value: string; kind: 'number' | 'text'; maxLength?: number; placeholder?: string; onSave: (text: string) => string | null;
}): ReactElement {
  const [draft, setDraft] = useState(value);
  const [error, setError] = useState<string | null>(null);
  const errorId = useId();
  const commit = () => { if (draft !== value) setError(onSave(draft)); };
  return <span className="inventory-cell">
    <input aria-label={label} value={draft} placeholder={placeholder} maxLength={maxLength} spellCheck={kind === 'text'} autoComplete="off"
      {...(kind === 'number' ? { type: 'number', inputMode: 'decimal' as const, min: CALIBRATION_LIMITS.minSizeMm, max: CALIBRATION_LIMITS.maxSizeMm, step: 'any' } : {})}
      aria-invalid={error !== null} aria-describedby={error ? errorId : undefined}
      onChange={event => { setDraft(event.target.value); setError(null); }}
      onBlur={commit} onKeyDown={event => { if (event.key === 'Enter') commit(); if (event.key === 'Escape') { setDraft(value); setError(null); } }} />
    {error && <small id={errorId} className="inventory-cell-error">{error}</small>}
  </span>;
}

function SortHeader({ label, by, sort, onSort }: { label: string; by: InventorySort; sort: { by: InventorySort; descending: boolean }; onSort: (by: InventorySort) => void }): ReactElement {
  const active = sort.by === by;
  return <th scope="col" aria-sort={active ? (sort.descending ? 'descending' : 'ascending') : 'none'}>
    <button type="button" className="inventory-sort" onClick={() => onSort(by)}>
      {label}{active && (sort.descending ? <ArrowDown size={11} aria-hidden="true" /> : <ArrowUp size={11} aria-hidden="true" />)}
    </button>
  </th>;
}

/** An import with conflicts, waiting for the user to choose per ID. */
interface PendingImport { file: string; incoming: CalibrationMarker[]; plan: ImportPlan; replace: Set<string>; changed: boolean }

export function MarkerInventory({ onPrint }: { onPrint: (ids: number[], sizeMm: number) => void }): ReactElement {
  const id = useId();
  const store = inventoryStore();
  const { markers, problem, saveError } = useInventory();
  const [sort, setSort] = useState<{ by: InventorySort; descending: boolean }>({ by: 'id', descending: false });
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [idsText, setIdsText] = useState('');
  const [sizeText, setSizeText] = useState('');
  const [addError, setAddError] = useState<string | null>(null);
  const [added, setAdded] = useState<AddResult | null>(null);
  const [importIssues, setImportIssues] = useState<{ file: string; issues: CalibrationIssue[] } | null>(null);
  const [imported, setImported] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingImport | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const rows = useMemo(() => sortMarkers(markers, sort.by, sort.descending), [markers, sort]);
  const keys = useMemo(() => new Set(markers.map(markerKey)), [markers]);
  const chosen = markers.filter(marker => selected.has(markerKey(marker)) && keys.has(markerKey(marker)));
  /** The selection by size: the generator prints one size at a time. */
  const bySize = useMemo(() => {
    const groups: { sizeMm: number; ids: number[] }[] = [];
    for (const marker of sortMarkers(chosen, 'id')) {
      const group = groups.find(g => sameSize(g.sizeMm, marker.sizeMm));
      if (group) group.ids.push(marker.id); else groups.push({ sizeMm: marker.sizeMm, ids: [marker.id] });
    }
    return groups.sort((a, b) => a.sizeMm - b.sizeMm);
  }, [chosen]);

  const toggle = (key: string) => setSelected(current => { const next = new Set(current); if (next.has(key)) next.delete(key); else next.add(key); return next; });
  const allSelected = markers.length > 0 && chosen.length === markers.length;
  const onSort = (by: InventorySort) => setSort(current => ({ by, descending: current.by === by ? !current.descending : false }));
  const clearMessages = () => { setAdded(null); setAddError(null); setImportIssues(null); setImported(null); };

  const addTyped = () => {
    clearMessages();
    const parsed = parseTagIds(idsText);
    if (!parsed.ok) { setAddError(parsed.error); return; }
    const sizeMm = Number(sizeText);
    if (sizeText.trim() === '' || !Number.isFinite(sizeMm)) { setAddError('Enter the black square’s size in millimetres.'); return; }
    const result = store.add(parsed.ids.map(markerId => ({ family: 'tag36h11' as const, id: markerId, sizeMm })));
    setAdded(result);
    if (result.refused.length === 0) setIdsText('');
  };

  const update = (key: string, patch: MarkerPatch) => store.update(key, patch);
  const updateMeasured = (key: string) => (text: string) => {
    if (text.trim() === '') return update(key, { measuredSizeMm: null });
    const value = Number(text);
    return Number.isFinite(value) ? update(key, { measuredSizeMm: value }) : 'Enter the measured size in millimetres.';
  };
  const remove = (removed: ReadonlySet<string>) => {
    store.remove(removed);
    setSelected(current => new Set([...current].filter(key => !removed.has(key))));
  };

  const exportInventory = () => save(inventoryFileText(markers), inventoryFileName());
  /**
   * Applies an import, planned again against the inventory as it is now: it may have changed while the conflict table was open
   * (Add markers, the generator, a delete, another tab). If that changed the conflicts, the table opens again with the new plan,
   * keeping the choices for the ids still in it.
   */
  const finishImport = (file: string, incoming: CalibrationMarker[], shown: ImportPlan | null, choices: ReadonlySet<string>) => {
    const plan = planImport(store.get().markers, incoming);
    const replace = new Set(plan.conflicts.map(c => c.key).filter(key => choices.has(key)));
    if (plan.conflicts.length > 0 && (shown === null || !sameConflicts(shown, plan))) {
      setPending({ file, incoming, plan, replace, changed: shown !== null });
      return;
    }
    try { store.set(applyImport(store.get().markers, plan, replace)); }
    catch (error) {
      setImportIssues({ file, issues: [{ path: '', message: `The import could not be applied: ${error instanceof Error ? error.message : String(error)}` }] });
      setPending(null);
      return;
    }
    const replaced = replace.size;
    const skipped = plan.conflicts.length - replaced;
    setImported(`Imported ${file}: ${plural(incoming.length, 'marker')}; ${plan.added.length} added, ${replaced} replaced, ${skipped} skipped, ${plan.unchanged} already the same.`);
    setPending(null);
  };
  const importFile = async (file: File) => {
    clearMessages(); setPending(null);
    // Bounded before reading the file, and `readInventoryFile` bounds the text again.
    if (file.size > INVENTORY_FILE_MAX_BYTES) { setImportIssues({ file: file.name, issues: [{ path: '', message: `This file is larger than ${INVENTORY_FILE_MAX_BYTES / 1_000_000} MB.` }] }); return; }
    const read = readInventoryFile(await file.text());
    if ('issues' in read) { setImportIssues({ file: file.name, issues: read.issues }); return; }
    finishImport(file.name, read.markers, null, new Set());
  };
  const choose = (key: string, replace: boolean) => setPending(current => {
    if (!current) return current;
    const next = new Set(current.replace);
    if (replace) next.add(key); else next.delete(key);
    return { ...current, replace: next };
  });

  const markerText = (m: CalibrationMarker) =>
    [`${mm(m.sizeMm)} mm`, m.measuredSizeMm !== undefined && `measured ${mm(m.measuredSizeMm)} mm`, m.inventoryId && `serial ${m.inventoryId}`, m.notes && `“${m.notes}”`].filter(Boolean).join(', ');

  return <div className="marker-inventory">
    <p className="calibration-lede">The markers you own: one row per physical marker, with the black square’s size it was printed at. Export it as JSON and give that file to the agent with your photos. Every ID appears only once: two markers with the same ID would be indistinguishable in the photos. Different IDs may have different sizes.</p>

    {(problem?.kind === 'unavailable' || saveError) && <p className="marker-error" role="alert"><AlertTriangle size={16} aria-hidden="true" />
      <span>{saveError ?? (problem?.kind === 'unavailable' ? problem.message : '')} The inventory works, but only until you leave the page: export it to keep it.</span></p>}
    {problem?.kind === 'invalid' && <div className="inventory-invalid">
      <IssueList title="The inventory saved in this browser could not be read, so the list starts empty. It is kept until you change the list." issues={problem.issues} />
      <button type="button" className="marker-download" onClick={() => save(problem.text, 'marker-inventory-unreadable.json')}><Download size={16} aria-hidden="true" /> Download the saved data</button>
    </div>}

    <div className="inventory-toolbar">
      <form className="inventory-add" aria-label="Add markers" onSubmit={event => { event.preventDefault(); addTyped(); }}>
        <label className="marker-field" htmlFor={`${id}-ids`}><span>IDs</span>
          <input id={`${id}-ids`} value={idsText} onChange={event => setIdsText(event.target.value)} placeholder="e.g. 0-9, 12" spellCheck={false} autoComplete="off" /></label>
        <label className="marker-field" htmlFor={`${id}-size`}><span>Black square (mm)</span>
          <input id={`${id}-size`} type="number" inputMode="decimal" min={CALIBRATION_LIMITS.minSizeMm} max={CALIBRATION_LIMITS.maxSizeMm} step="any" value={sizeText} onChange={event => setSizeText(event.target.value)} /></label>
        <button type="submit" className="marker-download"><Plus size={16} aria-hidden="true" /> Add markers</button>
      </form>
      <div className="inventory-files">
        <button type="button" className="marker-download" onClick={() => fileInput.current?.click()}><Upload size={16} aria-hidden="true" /> Import JSON</button>
        <input ref={fileInput} type="file" accept="application/json,.json" hidden aria-label="Inventory file to import"
          onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void importFile(file); }} />
        <button type="button" className="marker-download primary" onClick={exportInventory} disabled={markers.length === 0}><Download size={16} aria-hidden="true" /> Export JSON</button>
      </div>
    </div>
    <p className="calibration-note">To add a sheet you printed, press <strong>Add to inventory</strong> under the downloads in <em>Print markers</em>. Here, add markers you printed elsewhere.</p>

    {addError && <p className="marker-error" role="alert"><AlertTriangle size={16} aria-hidden="true" /> {addError}</p>}
    {added && <AddOutcome result={added} />}
    {importIssues && <IssueList title={`${importIssues.file} is not a valid marker inventory, so nothing was imported:`} issues={importIssues.issues} />}
    {imported && <p role="status">{imported}</p>}

    {pending && <section className="inventory-conflicts" aria-label="Import conflicts">
      {pending.changed && <p role="status">Your inventory changed while this import was open, so its conflicts changed too: check the choices again.</p>}
      <p><strong>{pending.file}</strong> has {plural(pending.plan.conflicts.length, 'ID')} that your inventory already has with different data. For each, keep your marker (skip) or replace it with the file’s. {pending.plan.added.length > 0 && `${plural(pending.plan.added.length, 'new marker')} will be added either way.`}</p>
      <div className="calibration-table-wrap">
        <table className="calibration-table">
          <thead><tr><th scope="col">ID</th><th scope="col">In your inventory</th><th scope="col">In the file</th><th scope="col">Choice</th></tr></thead>
          <tbody>{pending.plan.conflicts.map(conflict => <tr key={conflict.key}>
            <td>{conflict.local.family} {conflict.local.id}</td><td>{markerText(conflict.local)}</td><td>{markerText(conflict.incoming)}</td>
            <td><div className="inventory-choice" role="radiogroup" aria-label={`ID ${conflict.local.id}`}>
              <label><input type="radio" name={`${id}-conflict-${conflict.key}`} checked={!pending.replace.has(conflict.key)} onChange={() => choose(conflict.key, false)} /> Skip</label>
              <label><input type="radio" name={`${id}-conflict-${conflict.key}`} checked={pending.replace.has(conflict.key)} onChange={() => choose(conflict.key, true)} /> Replace</label>
            </div></td>
          </tr>)}</tbody>
        </table>
      </div>
      <div className="inventory-actions">
        <button type="button" className="marker-download" onClick={() => setPending({ ...pending, replace: new Set(pending.plan.conflicts.map(c => c.key)) })}>Replace all</button>
        <button type="button" className="marker-download" onClick={() => setPending({ ...pending, replace: new Set() })}>Skip all</button>
        <button type="button" className="marker-download primary" onClick={() => finishImport(pending.file, pending.incoming, pending.plan, pending.replace)}>Apply import</button>
        <button type="button" className="marker-download" onClick={() => setPending(null)}>Cancel</button>
      </div>
    </section>}

    {markers.length === 0
      ? <p className="calibration-placeholder">No markers yet. Print a sheet in <em>Print markers</em> and press <strong>Add to inventory</strong>, add IDs above, or import an inventory file.</p>
      : <>
        <div className="inventory-actions" role="group" aria-label="Selected markers">
          <span className="calibration-note">{chosen.length} of {plural(markers.length, 'marker')} selected</span>
          {bySize.length <= 1
            ? <button type="button" className="marker-download" disabled={chosen.length === 0} onClick={() => { const [group] = bySize; if (group) onPrint(group.ids, group.sizeMm); }}><Printer size={16} aria-hidden="true" /> Print selected</button>
            : bySize.map(group => <button key={group.sizeMm} type="button" className="marker-download" onClick={() => onPrint(group.ids, group.sizeMm)}><Printer size={16} aria-hidden="true" /> Print {group.ids.length} at {mm(group.sizeMm)} mm</button>)}
          <button type="button" className="marker-download" disabled={chosen.length === 0} onClick={() => remove(new Set(chosen.map(markerKey)))}><Trash2 size={16} aria-hidden="true" /> Delete selected</button>
        </div>
        {bySize.length > 1 && <p className="calibration-note">The selection has {bySize.length} sizes; the generator prints one size at a time.</p>}
        <div className="calibration-table-wrap" tabIndex={0} role="region" aria-label="Marker inventory table">
          <table className="calibration-table inventory-table">
            <thead><tr>
              <th scope="col"><input type="checkbox" aria-label="Select all markers" checked={allSelected} onChange={() => setSelected(allSelected ? new Set() : new Set(markers.map(markerKey)))} /></th>
              <th scope="col">Family</th>
              <SortHeader label="ID" by="id" sort={sort} onSort={onSort} />
              <SortHeader label="Size (mm)" by="size" sort={sort} onSort={onSort} />
              <th scope="col">Measured (mm)</th>
              <SortHeader label="Serial" by="serial" sort={sort} onSort={onSort} />
              <th scope="col">Notes</th>
              <th scope="col"><span className="sr-only">Delete</span></th>
            </tr></thead>
            <tbody>{rows.map(marker => {
              const key = markerKey(marker);
              const deviation = measuredDeviationPercent(marker);
              return <tr key={key}>
                <td><input type="checkbox" aria-label={`Select ID ${marker.id}`} checked={selected.has(key)} onChange={() => toggle(key)} /></td>
                <td>{marker.family}</td>
                <th scope="row">{marker.id}</th>
                <td>{mm(marker.sizeMm)}</td>
                <td>
                  <EditCell key={String(marker.measuredSizeMm)} label={`Measured size of ID ${marker.id} (mm)`} kind="number" placeholder="not measured"
                    value={marker.measuredSizeMm === undefined ? '' : String(marker.measuredSizeMm)} onSave={updateMeasured(key)} />
                  {deviation !== undefined && Math.abs(deviation) > DEVIATION_WARNING_PERCENT && <small className="inventory-cell-warning">{deviation > 0 ? '+' : ''}{deviation.toFixed(1)} % from nominal: check the printer’s scaling.</small>}
                </td>
                <td><EditCell key={marker.inventoryId ?? ''} label={`Serial of ID ${marker.id}`} kind="text" maxLength={CALIBRATION_LIMITS.label} placeholder="e.g. CF-A-010"
                  value={marker.inventoryId ?? ''} onSave={text => update(key, { inventoryId: text })} /></td>
                <td><EditCell key={marker.notes ?? ''} label={`Notes on ID ${marker.id}`} kind="text" maxLength={CALIBRATION_LIMITS.text}
                  value={marker.notes ?? ''} onSave={text => update(key, { notes: text })} /></td>
                <td><button type="button" className="inventory-delete" aria-label={`Delete ID ${marker.id}`} onClick={() => remove(new Set([key]))}><Trash2 size={14} aria-hidden="true" /></button></td>
              </tr>;
            })}</tbody>
          </table>
        </div>
        <p className="calibration-note"><strong>Measured size:</strong> after printing, measure the black square’s edge with calipers, from outer corner to outer corner (not the white margin), on two sides, and enter the average. The solver then uses it instead of the nominal size. Family, ID and size are the marker itself: to change them, delete the row and add the marker again.</p>
      </>}
  </div>;
}
