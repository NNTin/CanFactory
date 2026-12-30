import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { validateCalibrationSession, type CalibrationMarker } from '@canfactory/contracts';
import {
  addMarkers, applyImport, createInventoryStore, INVENTORY_FILE_MAX_BYTES, INVENTORY_STORAGE_KEY, inventoryDocument, inventoryFileName,
  inventoryFileText, measuredDeviationPercent, planImport, resolveImport, sameConflicts, readInventoryFile, readSavedInventory, sortMarkers, updateMarker, type StorageAccess,
} from './calibrationInventory.ts';

const tag = (id: number, sizeMm: number, extra: Partial<CalibrationMarker> = {}): CalibrationMarker => ({ family: 'tag36h11', id, sizeMm, ...extra });
const add = (id: number, sizeMm: number) => ({ family: 'tag36h11' as const, id, sizeMm });

/** An in-memory storage that counts its writes, and fails them while `full`. */
function memory(initial: Record<string, string> = {}) {
  const items = new Map(Object.entries(initial));
  const state = { writes: 0, full: false };
  const storage: StorageAccess = () => ({
    getItem: key => items.get(key) ?? null,
    setItem(key, value) {
      if (state.full) throw Object.assign(new Error('full'), { name: 'QuotaExceededError' });
      state.writes++; items.set(key, value);
    },
  });
  return { storage, items, state };
}
const unavailable: StorageAccess = () => { throw Object.assign(new Error('The operation is insecure.'), { name: 'SecurityError' }); };

describe('the duplicate guard', () => {
  it('adds new ids, and allows different sizes across ids', () => {
    const result = addMarkers([tag(0, 100)], [add(1, 50), add(2, 75)]);
    expect(result.markers).toEqual([tag(0, 100), tag(1, 50), tag(2, 75)]);
    expect(result.added.map(m => m.id)).toEqual([1, 2]);
    expect(result.refused).toEqual([]);
  });

  it('treats an existing id at the same size as a reprint: one entry, serial and notes kept, measured size cleared', () => {
    const local = [tag(10, 50, { measuredSizeMm: 49.7, inventoryId: 'CF-A-010', notes: 'On the base.' }), tag(11, 50)];
    const result = addMarkers(local, [add(10, 50), add(12, 50)]);
    expect(result.markers).toEqual([tag(10, 50, { inventoryId: 'CF-A-010', notes: 'On the base.' }), tag(11, 50), tag(12, 50)]);
    expect(result.reprinted).toEqual([tag(10, 50, { inventoryId: 'CF-A-010', notes: 'On the base.' })]);
    expect(result.added).toEqual([tag(12, 50)]);
    // Within a micrometre is the same size.
    expect(addMarkers(local, [add(11, 50.0004)]).reprinted).toHaveLength(1);
  });

  it('refuses an existing id at a different size, saying to reprint at the same size or choose a new id', () => {
    const local = [tag(10, 50)];
    const result = addMarkers(local, [add(10, 100), add(11, 100)]);
    expect(result.markers).toEqual([tag(10, 50), tag(11, 100)]);
    expect(result.refused).toHaveLength(1);
    expect(result.refused[0]).toMatchObject({ id: 10, sizeMm: 100 });
    expect(result.refused[0]?.message).toMatch(/already in your inventory at 50 mm/);
    expect(result.refused[0]?.message).toMatch(/reprint ID 10 at 50 mm, or choose a new ID for the 100 mm marker/);
    // The local list is never changed in place.
    expect(local).toEqual([tag(10, 50)]);
  });

  it('applies the rule within one addition too, and refuses what is not a marker', () => {
    const result = addMarkers([], [add(3, 50), add(3, 50), add(3, 60), add(587, 50), add(-1, 50), add(1.5, 50), add(4, 2), add(5, 1001), add(6, Number.NaN)]);
    expect(result.markers).toEqual([tag(3, 50)]);
    expect(result.reprinted).toHaveLength(1);
    expect(result.refused.map(r => r.id)).toEqual([3, 587, -1, 1.5, 4, 5, 6]);
    const family = addMarkers([], [{ family: 'tag25h9' as 'tag36h11', id: 1, sizeMm: 50 }]);
    expect(family.refused[0]?.message).toMatch(/only tag36h11/);
  });

  it('keeps every (family, id) once whatever is added, so the document stays valid', () => {
    let markers: CalibrationMarker[] = [];
    for (const [id, size] of [[1, 50], [2, 50], [1, 75], [1, 50], [3, 100], [2, 50]] as const) markers = addMarkers(markers, [add(id, size)]).markers;
    expect(markers.map(m => m.id)).toEqual([1, 2, 3]);
    expect(validateCalibrationSession(inventoryDocument(markers))).toEqual([]);
  });
});

describe('editing an entry', () => {
  const local = [tag(1, 50), tag(2, 75, { inventoryId: 'B', notes: 'x' })];
  it('sets and clears the measured size, serial and notes', () => {
    const edited = updateMarker(local, 'tag36h11:1', { measuredSizeMm: 49.8, inventoryId: '  CF-1 ', notes: 'Anchor.' });
    expect(edited).toEqual({ markers: [tag(1, 50, { measuredSizeMm: 49.8, inventoryId: 'CF-1', notes: 'Anchor.' }), local[1]] });
    expect(updateMarker(local, 'tag36h11:2', { inventoryId: '', notes: null })).toEqual({ markers: [local[0], tag(2, 75)] });
  });
  it('refuses values outside the schema and unknown markers', () => {
    expect(updateMarker(local, 'tag36h11:1', { measuredSizeMm: 3 })).toMatchObject({ error: /4–1000 mm/ });
    expect(updateMarker(local, 'tag36h11:1', { measuredSizeMm: Number.NaN })).toMatchObject({ error: /4–1000 mm/ });
    expect(updateMarker(local, 'tag36h11:1', { inventoryId: 'x'.repeat(129) })).toMatchObject({ error: /128 characters/ });
    expect(updateMarker(local, 'tag36h11:1', { notes: 'x'.repeat(2001) })).toMatchObject({ error: /2000 characters/ });
    expect(updateMarker(local, 'tag36h11:9', { notes: 'x' })).toMatchObject({ error: /no longer/ });
  });
  it('reports how far a measured print is from nominal', () => {
    expect(measuredDeviationPercent(tag(1, 50))).toBeUndefined();
    expect(measuredDeviationPercent(tag(1, 50, { measuredSizeMm: 48.5 }))).toBeCloseTo(-3, 9);
  });
  it('sorts by id, size and serial', () => {
    const markers = [tag(5, 100, { inventoryId: 'CF-10' }), tag(1, 50), tag(3, 100, { inventoryId: 'CF-9' }), tag(2, 50, { inventoryId: 'CF-2' })];
    expect(sortMarkers(markers, 'id').map(m => m.id)).toEqual([1, 2, 3, 5]);
    expect(sortMarkers(markers, 'id', true).map(m => m.id)).toEqual([5, 3, 2, 1]);
    expect(sortMarkers(markers, 'size').map(m => m.id)).toEqual([1, 2, 3, 5]);
    expect(sortMarkers(markers, 'serial').map(m => m.id)).toEqual([2, 3, 5, 1]);
  });
});

describe('export and import', () => {
  const markers = [tag(2, 75, { notes: 'Raised.' }), tag(0, 100, { measuredSizeMm: 99.8, inventoryId: 'CF-A-000' }), tag(1, 50)];

  it('exports a canfactory.marker-inventory that the shared validator accepts, by id, with this page in provenance', () => {
    const at = new Date('2026-12-30T10:00:00Z');
    const doc = inventoryDocument(markers, at);
    expect(validateCalibrationSession(doc)).toEqual([]);
    expect(doc).toMatchObject({ schemaVersion: 1, kind: 'canfactory.marker-inventory', conventions: 'canfactory-calibration-v1', units: { length: 'mm', angle: 'rad', image: 'px' } });
    expect(doc.markers.map(m => m.id)).toEqual([0, 1, 2]);
    expect(doc.provenance).toEqual([{ tool: 'canfactory-web', version: '1.0.0', step: 'inventory', at: '2026-12-30T10:00:00.000Z' }]);
    expect(Object.keys(doc)).not.toContain('cameras');
    expect(inventoryFileName(at)).toBe('marker-inventory-2026-12-30.json');
    expect(validateCalibrationSession(inventoryDocument([]))).toEqual([]);
  });

  it('round-trips: what Export writes, Import reads back', () => {
    const text = inventoryFileText(markers);
    expect(text.endsWith('}\n')).toBe(true);
    const read = readInventoryFile(text);
    expect(read).toEqual({ markers: sortMarkers(markers, 'id') });
    expect(inventoryFileText('markers' in read ? read.markers : [], new Date(0))).toBe(inventoryFileText(markers, new Date(0)));
  });

  it('reads the documented example, compact files and the markers of a full session', () => {
    const example = readFileSync(new URL('../../../docs/schemas/examples/marker-inventory.json', import.meta.url), 'utf8');
    expect(readInventoryFile(example)).toMatchObject({ markers: [{ id: 0, measuredSizeMm: 99.8 }, { id: 1 }, { id: 2 }] });
    expect(readInventoryFile(JSON.stringify(inventoryDocument(markers)))).toMatchObject({ markers: { length: 3 } });
    expect(readInventoryFile(JSON.stringify({ ...inventoryDocument(markers), kind: 'canfactory.calibration-session' }))).toMatchObject({ markers: { length: 3 } });
  });

  it('shows field-level issues for invalid files', () => {
    const doc = inventoryDocument(markers);
    const issues = (value: unknown) => { const read = readInventoryFile(typeof value === 'string' ? value : JSON.stringify(value)); return 'issues' in read ? read.issues : []; };
    expect(issues('{ not json')).toEqual([{ path: '', message: 'This file is not JSON.' }]);
    expect(issues(' '.repeat(INVENTORY_FILE_MAX_BYTES + 1))[0]?.message).toMatch(/larger than 20 MB/);
    expect(issues({ ...doc, markers: [tag(0, 2)] })).toContainEqual(expect.objectContaining({ path: '/markers/0/sizeMm' }));
    const only = (list: { path: string; message: string }[]) => { expect(list).toHaveLength(1); return list[0]; };
    expect(only(issues({ ...doc, markers: [tag(7, 50), tag(7, 100)] }))?.path).toBe('/markers/1/id');
    expect(only(issues({ ...doc, markers: [tag(7, 50), tag(7, 100)] }))?.message).toMatch(/listed twice/);
    expect(only(issues({ ...doc, cameras: [] }))).toMatchObject({ path: '/cameras', message: /holds only markers/ });
    expect(issues({ ...doc, schemaVersion: 2 })).toContainEqual(expect.objectContaining({ path: '/schemaVersion' }));
    expect(issues({ ...doc, markers: [{ ...tag(1, 50), colour: 'red' }] }).length).toBeGreaterThan(0);
  });

  it('plans an import: new markers added, identical ones unchanged, the rest a per-ID choice to replace or skip', () => {
    const local = [tag(0, 100, { inventoryId: 'CF-A-000' }), tag(1, 50), tag(2, 75)];
    const incoming = [tag(0, 100, { inventoryId: 'CF-A-000' }), tag(1, 100), tag(2, 75, { measuredSizeMm: 74.9 }), tag(3, 50)];
    const plan = planImport(local, incoming);
    expect(plan.added).toEqual([tag(3, 50)]);
    expect(plan.unchanged).toBe(1);
    expect(plan.conflicts.map(c => c.key)).toEqual(['tag36h11:1', 'tag36h11:2']);
    expect(applyImport(local, plan, new Set())).toEqual([...local, tag(3, 50)]);
    const replaced = applyImport(local, plan, new Set(['tag36h11:1']));
    expect(replaced).toEqual([local[0], tag(1, 100), local[2], tag(3, 50)]);
    // Whatever is chosen, every (family, id) stays once.
    expect(validateCalibrationSession(inventoryDocument(applyImport(local, plan, new Set(plan.conflicts.map(c => c.key)))))).toEqual([]);
  });
});

describe('an import applied after the inventory changed', () => {
  const local = [tag(1, 50)];
  const incoming = [tag(1, 100), tag(7, 50)];
  const plan = planImport(local, incoming);

  it('does not add a planned new marker the list now has', () => {
    const now = [tag(1, 50), tag(7, 50, { notes: 'typed meanwhile' })];
    const result = applyImport(now, plan, new Set());
    expect(result).toEqual(now);
    expect(validateCalibrationSession(inventoryDocument(result))).toEqual([]);
  });

  it('adds a chosen replacement whose local entry was deleted, rather than dropping it', () => {
    expect(sortMarkers(applyImport([], plan, new Set(['tag36h11:1'])), 'id')).toEqual([tag(1, 100), tag(7, 50)]);
  });

  it('tells when a fresh plan asks different questions', () => {
    expect(sameConflicts(plan, planImport([tag(1, 50)], incoming))).toBe(true);
    expect(sameConflicts(plan, planImport([tag(1, 50, { notes: 'edited' })], incoming))).toBe(false);
    expect(sameConflicts(plan, planImport([tag(1, 50), tag(7, 75)], incoming))).toBe(false);
    expect(sameConflicts(plan, planImport([], incoming))).toBe(false);
  });
});

describe('an import whose inventory changed while its conflict table was open', () => {
  const file = [tag(0, 100, { inventoryId: 'FILE' }), tag(7, 50)];

  it('asks first, then applies the choices when nothing changed', () => {
    const local = [tag(0, 100), tag(1, 50)];
    const first = resolveImport(local, file, null, new Set());
    expect(first).toMatchObject({ kind: 'review', changed: false, plan: { conflicts: [{ key: 'tag36h11:0' }] } });
    if (first.kind !== 'review') return;
    expect(resolveImport(local, file, first.plan, new Set(['tag36h11:0']))).toEqual({
      kind: 'apply', markers: [tag(0, 100, { inventoryId: 'FILE' }), tag(1, 50), tag(7, 50)], added: 1, replaced: 1, skipped: 0, unchanged: 0,
    });
    // Without conflicts there is nothing to ask.
    expect(resolveImport([], file, null, new Set())).toMatchObject({ kind: 'apply', added: 2 });
  });

  it('does not add the file’s new ID twice when it was added meanwhile', () => {
    const shown = planImport([tag(0, 100)], file);
    const step = resolveImport([tag(0, 100), tag(7, 50)], file, shown, new Set());
    expect(step).toEqual({ kind: 'apply', markers: [tag(0, 100), tag(7, 50)], added: 0, replaced: 0, skipped: 1, unchanged: 1 });
    if (step.kind === 'apply') expect(validateCalibrationSession(inventoryDocument(step.markers))).toEqual([]);
  });

  it('adds a replacement whose local row was deleted meanwhile, instead of dropping it', () => {
    const shown = planImport([tag(0, 100), tag(1, 50)], file);
    expect(resolveImport([tag(1, 50)], file, shown, new Set(['tag36h11:0']))).toMatchObject({
      kind: 'apply', markers: [tag(1, 50), tag(0, 100, { inventoryId: 'FILE' }), tag(7, 50)], added: 2, replaced: 0,
    });
  });

  it('asks again, keeping the choices still asked, when the conflicts changed', () => {
    const shown = planImport([tag(0, 100)], file);
    const step = resolveImport([tag(0, 100), tag(7, 75)], file, shown, new Set(['tag36h11:0']));
    expect(step).toMatchObject({ kind: 'review', changed: true });
    if (step.kind !== 'review') return;
    expect(step.plan.conflicts.map(c => c.key)).toEqual(['tag36h11:0', 'tag36h11:7']);
    expect([...step.replace]).toEqual(['tag36h11:0']);
  });

  it('plans against what another tab saved, once the store has reloaded it', () => {
    const { storage } = memory();
    const tab = createInventoryStore(storage);
    tab.add([add(0, 100)]);
    const first = resolveImport(tab.get().markers, file, null, new Set(['tag36h11:0']));
    if (first.kind !== 'review') throw new Error('expected a conflict');
    // The other tab adds ID 7 at another size and deletes ID 0; this tab hears of it through its storage event.
    const other = createInventoryStore(storage);
    other.add([add(7, 75)]);
    other.remove(new Set(['tag36h11:0']));
    tab.reload();
    const step = resolveImport(tab.get().markers, file, first.plan, new Set(['tag36h11:0']));
    expect(step).toMatchObject({ kind: 'review', changed: true, plan: { conflicts: [{ key: 'tag36h11:7' }], added: [{ id: 0 }] } });
  });
});

describe('the inventory in storage', () => {
  it('saves every change as a valid inventory document, and opens it again', () => {
    const { storage, items, state } = memory();
    const store = createInventoryStore(storage);
    expect(store.get()).toEqual({ markers: [], problem: null, saveError: null });
    expect(state.writes).toBe(0);
    store.add([add(0, 100), add(1, 50)]);
    expect(store.update('tag36h11:0', { measuredSizeMm: 99.6 })).toBeNull();
    expect(store.update('tag36h11:0', { measuredSizeMm: 1 })).toMatch(/4–1000/);
    store.remove(new Set(['tag36h11:1']));
    expect(state.writes).toBe(3);
    const saved = JSON.parse(items.get(INVENTORY_STORAGE_KEY) ?? 'null') as unknown;
    expect(validateCalibrationSession(saved)).toEqual([]);
    expect(createInventoryStore(storage).get().markers).toEqual([tag(0, 100, { measuredSizeMm: 99.6 })]);
    // A refused addition writes nothing.
    store.add([add(0, 50)]);
    expect(state.writes).toBe(3);
  });

  it('notifies on change and reloads what another tab saved', () => {
    const { storage } = memory();
    const store = createInventoryStore(storage);
    let calls = 0;
    const unsubscribe = store.subscribe(() => { calls++; });
    store.add([add(4, 50)]);
    createInventoryStore(storage).add([add(5, 50)]);
    store.reload();
    expect(store.get().markers.map(m => m.id)).toEqual([4, 5]);
    expect(calls).toBe(2);
    unsubscribe();
  });

  it('does not break when storage is unavailable or full: the inventory lasts for the visit', () => {
    expect(readSavedInventory(unavailable)).toMatchObject({ markers: [], problem: { kind: 'unavailable' } });
    const store = createInventoryStore(unavailable);
    expect(store.get().problem?.kind).toBe('unavailable');
    expect(store.add([add(1, 50)]).added).toHaveLength(1);
    expect(store.get().markers).toEqual([tag(1, 50)]);
    expect(store.get().saveError).toMatch(/does not let the page store/);

    const { storage, state } = memory();
    state.full = true;
    const full = createInventoryStore(storage);
    full.add([add(2, 50)]);
    expect(full.get().markers).toEqual([tag(2, 50)]);
    expect(full.get().saveError).toMatch(/full/);
    state.full = false;
    full.add([add(3, 50)]);
    expect(full.get().saveError).toBeNull();
  });

  it('reads saved data through the validator: invalid data is reported and kept until the first change', () => {
    const bad = JSON.stringify({ ...inventoryDocument([]), markers: [tag(1, 50), tag(1, 75)] });
    const { storage, items } = memory({ [INVENTORY_STORAGE_KEY]: bad });
    const store = createInventoryStore(storage);
    expect(store.get().markers).toEqual([]);
    expect(store.get().problem).toMatchObject({ kind: 'invalid', text: bad, issues: [{ path: '/markers/1/id' }] });
    expect(items.get(INVENTORY_STORAGE_KEY)).toBe(bad);
    store.add([add(9, 50)]);
    expect(store.get().problem).toBeNull();
    expect(readSavedInventory(storage).markers).toEqual([tag(9, 50)]);
    expect(readSavedInventory(memory({ [INVENTORY_STORAGE_KEY]: 'not json' }).storage).problem).toMatchObject({ kind: 'invalid', issues: [{ message: 'This file is not JSON.' }] });
  });
});
