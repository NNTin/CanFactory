import {
  CALIBRATION_LIMITS, CALIBRATION_MARKER_FAMILIES, markerKey, validateCalibrationSession,
  type CalibrationIssue, type CalibrationMarker, type CalibrationMarkerFamily, type CalibrationSession,
} from '@canfactory/contracts';

/**
 * The marker inventory (#185): the physical markers a user owns, the list an agent receives with the photos. It is kept in this
 * browser's localStorage as a `canfactory.marker-inventory` document (docs/calibration.md), the same document Export writes, and
 * every read, from storage or from a file, goes through `validateCalibrationSession`.
 *
 * One physical marker per (family, id): adding an id that is already there at the same size is a reprint, which updates that
 * entry; at a different size it is refused, since two markers with one id would make every photo of either ambiguous. Different
 * ids may have different sizes. Storage is passed in (`() => localStorage` in the page) so that a browser without it, or one whose
 * storage is full, is a state the page shows, not an error it throws: the inventory then lives for the visit only.
 */
export const INVENTORY_STORAGE_KEY = 'canfactory.calibration.inventory.v1';

/**
 * The most characters of an inventory file the page reads: only a bound on `JSON.parse`, above any valid document. The real bound
 * is `validateCalibrationSession`'s on the parsed document (`CALIBRATION_LIMITS.bytes`, as compact JSON), so that a pretty-printed
 * export imports as well as a compact one.
 */
export const INVENTORY_FILE_MAX_BYTES = 2 * CALIBRATION_LIMITS.bytes;

/** How the page records itself in the document's `provenance`. */
export const INVENTORY_PROVENANCE = { tool: 'canfactory-web', version: '1.0.0', step: 'inventory' } as const;

export type StorageAccess = () => Pick<Storage, 'getItem' | 'setItem'>;
export const browserStorage: StorageAccess = () => window.localStorage;

/** Two sizes within a micrometre are the same print size. */
const SAME_SIZE_MM = 1e-3;
export const sameSize = (a: number, b: number) => Math.abs(a - b) < SAME_SIZE_MM;
const mm = (value: number) => `${Number(value.toFixed(3))} mm`;

/** A marker to add: its family, id and the black square's nominal size, e.g. one tag of a sheet the generator printed. */
export interface MarkerAddition { family: CalibrationMarkerFamily; id: number; sizeMm: number }
/** An addition that was refused, and why. */
export interface MarkerRefusal extends MarkerAddition { message: string }
export interface AddResult {
  markers: CalibrationMarker[];
  /** New entries. */
  added: CalibrationMarker[];
  /** Ids that were there at the same size: the entry now stands for the new print. */
  reprinted: CalibrationMarker[];
  refused: MarkerRefusal[];
}

/** The order the document lists markers in: by family, then id. */
const byKey = (a: CalibrationMarker, b: CalibrationMarker) => a.family.localeCompare(b.family) || a.id - b.id;

/**
 * The inventory with these markers added, under the duplicate rule: a new (family, id) is added; one already there at the same size
 * is a reprint, which keeps its serial and notes but drops its measured size (the new print has not been measured); at a different
 * size it is refused with what to do instead. Additions are taken in order, so one listed twice is a reprint of itself.
 */
export function addMarkers(markers: readonly CalibrationMarker[], additions: readonly MarkerAddition[]): AddResult {
  const next = [...markers];
  const index = new Map(next.map((marker, i) => [markerKey(marker), i]));
  const result: AddResult = { markers: next, added: [], reprinted: [], refused: [] };
  for (const addition of additions) {
    const { family, id, sizeMm } = addition;
    const refuse = (message: string) => result.refused.push({ family, id, sizeMm, message });
    if (!CALIBRATION_MARKER_FAMILIES.includes(family)) { refuse(`${family as string} is not a supported family: v1 has only tag36h11.`); continue; }
    if (!Number.isInteger(id) || id < 0 || id > CALIBRATION_LIMITS.markerId) { refuse(`${family} ids run from 0 to ${CALIBRATION_LIMITS.markerId}; ${id} is outside.`); continue; }
    if (!Number.isFinite(sizeMm) || sizeMm < CALIBRATION_LIMITS.minSizeMm || sizeMm > CALIBRATION_LIMITS.maxSizeMm) {
      refuse(`A black square is ${CALIBRATION_LIMITS.minSizeMm}–${CALIBRATION_LIMITS.maxSizeMm} mm; ${sizeMm} mm is outside.`); continue;
    }
    const at = index.get(markerKey(addition));
    const existing = at === undefined ? undefined : next[at];
    if (at === undefined || !existing) {
      const marker: CalibrationMarker = { family, id, sizeMm };
      index.set(markerKey(marker), next.length); next.push(marker); result.added.push(marker);
    } else if (sameSize(existing.sizeMm, sizeMm)) {
      const marker: CalibrationMarker = { ...existing };
      delete marker.measuredSizeMm;
      next[at] = marker; result.reprinted.push(marker);
    } else {
      refuse(`ID ${id} is already in your inventory at ${mm(existing.sizeMm)}. One ID is one physical marker, so a ${mm(sizeMm)} tag with the same ID would make every photo of either ambiguous: reprint ID ${id} at ${mm(existing.sizeMm)}, or choose a new ID for the ${mm(sizeMm)} marker.`);
    }
  }
  return result;
}

/** What can be edited on an entry: `null` (or an empty text) removes the field. Family, id and size are the marker itself. */
export interface MarkerPatch { measuredSizeMm?: number | null; inventoryId?: string | null; notes?: string | null }

/** The inventory with one entry edited, or why the edit is refused. */
export function updateMarker(markers: readonly CalibrationMarker[], key: string, patch: MarkerPatch): { markers: CalibrationMarker[] } | { error: string } {
  const at = markers.findIndex(marker => markerKey(marker) === key);
  const current = markers[at];
  if (!current) return { error: 'That marker is no longer in the inventory.' };
  const next: CalibrationMarker = { ...current };
  if (patch.measuredSizeMm !== undefined) {
    const value = patch.measuredSizeMm;
    if (value === null) delete next.measuredSizeMm;
    else if (!Number.isFinite(value) || value < CALIBRATION_LIMITS.minSizeMm || value > CALIBRATION_LIMITS.maxSizeMm)
      return { error: `A measured black square is ${CALIBRATION_LIMITS.minSizeMm}–${CALIBRATION_LIMITS.maxSizeMm} mm.` };
    else next.measuredSizeMm = value;
  }
  if (patch.inventoryId !== undefined) {
    const value = patch.inventoryId?.trim() ?? '';
    if (value.length > CALIBRATION_LIMITS.label) return { error: `A serial is at most ${CALIBRATION_LIMITS.label} characters.` };
    if (value) next.inventoryId = value; else delete next.inventoryId;
  }
  if (patch.notes !== undefined) {
    const value = patch.notes?.trim() ?? '';
    if (value.length > CALIBRATION_LIMITS.text) return { error: `Notes are at most ${CALIBRATION_LIMITS.text} characters.` };
    if (value) next.notes = value; else delete next.notes;
  }
  const result = [...markers];
  result[at] = next;
  return { markers: result };
}

export const removeMarkers = (markers: readonly CalibrationMarker[], keys: ReadonlySet<string>): CalibrationMarker[] =>
  markers.filter(marker => !keys.has(markerKey(marker)));

/** How far the measured black square is from the nominal one, in percent (positive: printed larger); undefined if not measured. */
export const measuredDeviationPercent = (marker: CalibrationMarker): number | undefined =>
  marker.measuredSizeMm === undefined ? undefined : (marker.measuredSizeMm / marker.sizeMm - 1) * 100;

export type InventorySort = 'id' | 'size' | 'serial';
/** The markers in a table order: by id, by size (then id) or by serial (unnumbered last, then id); `descending` reverses it. */
export function sortMarkers(markers: readonly CalibrationMarker[], by: InventorySort, descending = false): CalibrationMarker[] {
  const compare = {
    id: byKey,
    size: (a: CalibrationMarker, b: CalibrationMarker) => a.sizeMm - b.sizeMm || byKey(a, b),
    serial: (a: CalibrationMarker, b: CalibrationMarker) =>
      (a.inventoryId === undefined ? 1 : 0) - (b.inventoryId === undefined ? 1 : 0)
      || (a.inventoryId ?? '').localeCompare(b.inventoryId ?? '', undefined, { numeric: true }) || byKey(a, b),
  }[by];
  const sorted = [...markers].sort(compare);
  return descending ? sorted.reverse() : sorted;
}

/** The fields of a marker in the schema's order, so that two equal entries compare and print alike. */
const canonical = (marker: CalibrationMarker): CalibrationMarker => ({
  family: marker.family, id: marker.id, sizeMm: marker.sizeMm,
  ...(marker.measuredSizeMm !== undefined && { measuredSizeMm: marker.measuredSizeMm }),
  ...(marker.inventoryId !== undefined && { inventoryId: marker.inventoryId }),
  ...(marker.notes !== undefined && { notes: marker.notes }),
});
const sameMarker = (a: CalibrationMarker, b: CalibrationMarker) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));

/** The inventory as a `canfactory.marker-inventory` document: its markers by family and id, and this page in `provenance`. */
export function inventoryDocument(markers: readonly CalibrationMarker[], at: Date = new Date()): CalibrationSession {
  return {
    schemaVersion: 1, kind: 'canfactory.marker-inventory', conventions: 'canfactory-calibration-v1',
    units: { length: 'mm', angle: 'rad', image: 'px' },
    markers: [...markers].sort(byKey).map(canonical),
    provenance: [{ ...INVENTORY_PROVENANCE, at: at.toISOString() }],
  };
}

/** The document as Export writes it: indented, readable JSON, which `readInventoryFile` reads back. */
export const inventoryFileText = (markers: readonly CalibrationMarker[], at?: Date): string => `${JSON.stringify(inventoryDocument(markers, at), null, 2)}\n`;
export const inventoryFileName = (at: Date = new Date()) => `marker-inventory-${at.toISOString().slice(0, 10)}.json`;

/**
 * The markers of an inventory file's text, or the field-level issues `validateCalibrationSession` finds. A full
 * `canfactory.calibration-session` is read too: its markers are the inventory it was made with.
 */
export function readInventoryFile(text: string): { markers: CalibrationMarker[] } | { issues: CalibrationIssue[] } {
  if (text.length > INVENTORY_FILE_MAX_BYTES) return { issues: [{ path: '', message: `This file is larger than ${INVENTORY_FILE_MAX_BYTES / 1_000_000} MB.` }] };
  let parsed: unknown;
  try { parsed = JSON.parse(text); } catch { return { issues: [{ path: '', message: 'This file is not JSON.' }] }; }
  const issues = validateCalibrationSession(parsed);
  return issues.length ? { issues } : { markers: (parsed as CalibrationSession).markers.map(canonical) };
}

/** An imported marker whose (family, id) is in the inventory with different data: the user replaces the local entry or skips it. */
export interface ImportConflict { key: string; local: CalibrationMarker; incoming: CalibrationMarker }
export interface ImportPlan {
  /** Markers the inventory does not have: always added. */
  added: CalibrationMarker[];
  /** Markers the inventory already has, exactly. */
  unchanged: number;
  conflicts: ImportConflict[];
}

export function planImport(local: readonly CalibrationMarker[], incoming: readonly CalibrationMarker[]): ImportPlan {
  const have = new Map(local.map(marker => [markerKey(marker), marker]));
  const plan: ImportPlan = { added: [], unchanged: 0, conflicts: [] };
  for (const marker of incoming) {
    const key = markerKey(marker);
    const existing = have.get(key);
    if (!existing) plan.added.push(marker);
    else if (sameMarker(existing, marker)) plan.unchanged++;
    else plan.conflicts.push({ key, local: existing, incoming: marker });
  }
  return plan;
}

/**
 * The inventory after an import: the new markers added, and each conflict's incoming entry in place of the local one if its key is
 * in `replace`. Safe on a list that changed since the plan was made: an `added` marker the list now has is not added again, and a
 * replacement whose local entry is gone is added. Each (family, id) stays once.
 */
export function applyImport(local: readonly CalibrationMarker[], plan: ImportPlan, replace: ReadonlySet<string>): CalibrationMarker[] {
  const replacing = new Map(plan.conflicts.filter(c => replace.has(c.key)).map(c => [c.key, c.incoming]));
  const result = local.map(marker => replacing.get(markerKey(marker)) ?? marker);
  const have = new Set(result.map(markerKey));
  for (const marker of [...plan.added, ...replacing.values()]) {
    const key = markerKey(marker);
    if (!have.has(key)) { have.add(key); result.push(marker); }
  }
  return result;
}

/** Whether two plans ask the same questions: the same conflicting ids, with the same local and incoming entries. */
export function sameConflicts(a: ImportPlan, b: ImportPlan): boolean {
  const text = (plan: ImportPlan) => JSON.stringify(plan.conflicts.map(c => [c.key, canonical(c.local), canonical(c.incoming)]));
  return text(a) === text(b);
}

/** What an import does now: ask (again) about its conflicts, or the inventory it results in and what it did. */
export type ImportStep =
  | { kind: 'review'; plan: ImportPlan; replace: Set<string>; changed: boolean }
  | { kind: 'apply'; markers: CalibrationMarker[]; added: number; replaced: number; skipped: number; unchanged: number };

/**
 * The next step of an import, planned against `current`, the inventory as it is now: it may have changed since the conflict table
 * was shown (`shown`, null on the first step), by Add markers, the generator, a delete or another tab. When the conflicts are not
 * the ones the user answered, they are asked again, keeping the choices (`choices`, keys to replace) for ids still in conflict.
 */
export function resolveImport(current: readonly CalibrationMarker[], incoming: readonly CalibrationMarker[], shown: ImportPlan | null, choices: ReadonlySet<string>): ImportStep {
  const plan = planImport(current, incoming);
  const replace = new Set(plan.conflicts.map(c => c.key).filter(key => choices.has(key)));
  if (plan.conflicts.length > 0 && (shown === null || !sameConflicts(shown, plan))) return { kind: 'review', plan, replace, changed: shown !== null };
  return {
    kind: 'apply', markers: applyImport(current, plan, replace),
    added: plan.added.length, replaced: replace.size, skipped: plan.conflicts.length - replace.size, unchanged: plan.unchanged,
  };
}

/** Why the saved inventory did not open: storage that cannot be read, or data that is not a valid inventory (kept until an edit). */
export type InventoryProblem = { kind: 'unavailable'; message: string } | { kind: 'invalid'; issues: CalibrationIssue[]; text: string };

/** The saved inventory (empty when none is saved or it can't be read), and why it can't be read. It never throws. */
export function readSavedInventory(storage: StorageAccess = browserStorage): { markers: CalibrationMarker[]; problem: InventoryProblem | null } {
  let text: string | null;
  try { text = storage().getItem(INVENTORY_STORAGE_KEY); } catch (error) { return { markers: [], problem: { kind: 'unavailable', message: storageMessage(error) } }; }
  if (text === null) return { markers: [], problem: null };
  const read = readInventoryFile(text);
  return 'markers' in read ? { markers: read.markers, problem: null } : { markers: [], problem: { kind: 'invalid', issues: read.issues, text } };
}

export function storageMessage(error: unknown): string {
  const name = error instanceof Error ? error.name : '';
  if (name === 'QuotaExceededError' || name === 'NS_ERROR_DOM_QUOTA_REACHED') return 'This browser’s storage for the site is full.';
  return 'This browser does not let the page store data (private mode, or site data blocked).';
}

export interface InventoryState {
  markers: readonly CalibrationMarker[];
  /** Why the saved inventory did not open. */
  problem: InventoryProblem | null;
  /** Why the last change could not be saved: the inventory then lasts for this visit only. */
  saveError: string | null;
}

export interface InventoryStore {
  get: () => InventoryState;
  subscribe: (listener: () => void) => () => void;
  /** Reads storage again (another tab changed it). */
  reload: () => void;
  add: (additions: readonly MarkerAddition[]) => AddResult;
  update: (key: string, patch: MarkerPatch) => string | null;
  remove: (keys: ReadonlySet<string>) => void;
  /** Replaces the whole inventory, e.g. with an applied import. */
  set: (markers: readonly CalibrationMarker[]) => void;
}

/**
 * The inventory in memory, saved after every change. Saved data that is invalid is shown, not overwritten, until the first change.
 * A change is validated as the document it saves before it is kept, so the inventory is always a valid `canfactory.marker-inventory`.
 */
export function createInventoryStore(storage: StorageAccess = browserStorage): InventoryStore {
  const listeners = new Set<() => void>();
  const saved = readSavedInventory(storage);
  let state: InventoryState = { markers: saved.markers, problem: saved.problem, saveError: null };
  const emit = (next: InventoryState) => { state = next; for (const listener of listeners) listener(); };
  const commit = (markers: CalibrationMarker[]) => {
    const text = inventoryFileText(markers);
    const issues = validateCalibrationSession(JSON.parse(text));
    if (issues.length) throw new Error(`The inventory would not be valid: ${issues.map(i => `${i.path} ${i.message}`).join('; ')}`);
    let saveError: string | null = null;
    try { storage().setItem(INVENTORY_STORAGE_KEY, text); } catch (error) { saveError = storageMessage(error); }
    const problem = saveError === null ? null : state.problem?.kind === 'unavailable' ? state.problem : null;
    emit({ markers, problem, saveError });
  };
  return {
    get: () => state,
    subscribe(listener) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    reload() { const next = readSavedInventory(storage); emit({ markers: next.markers, problem: next.problem, saveError: null }); },
    add(additions) {
      const result = addMarkers(state.markers, additions);
      if (result.added.length || result.reprinted.length) commit(result.markers);
      return result;
    },
    update(key, patch) {
      const result = updateMarker(state.markers, key, patch);
      if ('error' in result) return result.error;
      commit(result.markers);
      return null;
    },
    remove(keys) { commit(removeMarkers(state.markers, keys)); },
    set(markers) { commit([...markers]); },
  };
}

let store: InventoryStore | null = null;
/** The inventory of this tab, opened from storage on first use. */
export function inventoryStore(): InventoryStore {
  store ??= createInventoryStore();
  return store;
}
