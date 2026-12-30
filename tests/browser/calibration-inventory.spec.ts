import { readFile } from 'node:fs/promises';
import { test, expect } from '@playwright/test';

/**
 * The marker inventory in section 3 of the calibration page (#185): a printed sheet added from the generator, the duplicate guard,
 * editing, persistence across a reload, export, re-import with a per-ID conflict choice, an invalid file, and "Print selected".
 */

interface Inventory { kind: string; markers: { id: number; sizeMm: number; measuredSizeMm?: number; inventoryId?: string }[] }

test('print → add to inventory → reload persists → export → re-import', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/calibration?section=print-markers');
  const generator = page.locator('section#print-markers');
  const inventory = page.locator('section#marker-inventory');
  const rows = inventory.getByRole('region', { name: 'Marker inventory table' }).locator('tbody tr');
  await expect(inventory.getByText('No markers yet.')).toBeVisible();

  // Print a sheet and add it.
  await generator.getByLabel('Tag IDs').fill('0-3');
  await generator.getByRole('button', { name: /^50 mm/ }).click();
  await expect(generator.getByText(/^4 tags on \d+ pages? of A4\.$/)).toBeVisible();
  await generator.getByRole('button', { name: 'Add to inventory' }).click();
  await expect(generator.locator('.marker-added').getByRole('status')).toHaveText('Added 4 markers (0-3).');
  await expect(rows).toHaveCount(4);

  // The same ID at another size is refused; at the same size it is a reprint, not a second entry.
  await generator.getByLabel('Tag IDs').fill('3');
  await generator.getByRole('button', { name: /^100 mm/ }).click();
  await generator.getByRole('button', { name: 'Add to inventory' }).click();
  await expect(generator.locator('.marker-added').getByRole('alert')).toContainText('reprint ID 3 at 50 mm, or choose a new ID for the 100 mm marker');
  await generator.getByRole('button', { name: /^50 mm/ }).click();
  await generator.getByRole('button', { name: 'Add to inventory' }).click();
  await expect(generator.locator('.marker-added').getByRole('status')).toContainText('1 reprint of 3 at the same size');
  await expect(rows).toHaveCount(4);

  // Edit: measured size and serial.
  await inventory.getByLabel('Measured size of ID 0 (mm)').fill('49.8');
  await inventory.getByLabel('Serial of ID 0').click();
  await inventory.getByLabel('Serial of ID 0').fill('CF-A-000');
  await inventory.getByLabel('Notes on ID 0').click();
  await inventory.getByLabel('Measured size of ID 1 (mm)').fill('48');
  await inventory.getByLabel('Serial of ID 1').click();
  await expect(inventory.getByText('-4.0 % from nominal')).toBeVisible();

  // Reload: the inventory persists.
  await page.reload();
  await expect(rows).toHaveCount(4);
  await expect(inventory.getByLabel('Measured size of ID 0 (mm)')).toHaveValue('49.8');
  await expect(inventory.getByLabel('Serial of ID 0')).toHaveValue('CF-A-000');

  // Export: a canfactory.marker-inventory.
  const [download] = await Promise.all([page.waitForEvent('download'), inventory.getByRole('button', { name: 'Export JSON' }).click()]);
  expect(download.suggestedFilename()).toMatch(/^marker-inventory-\d{4}-\d{2}-\d{2}\.json$/);
  const exportedPath = await download.path();
  const exported = JSON.parse(await readFile(exportedPath, 'utf8')) as Inventory;
  expect(exported.kind).toBe('canfactory.marker-inventory');
  expect(exported.markers.map(m => m.id)).toEqual([0, 1, 2, 3]);
  expect(exported.markers[0]).toMatchObject({ sizeMm: 50, measuredSizeMm: 49.8, inventoryId: 'CF-A-000' });

  // Change the local inventory, then re-import: the deleted ID comes back, the changed one is the user's choice.
  await inventory.getByRole('button', { name: 'Delete ID 1' }).click();
  await inventory.getByLabel('Serial of ID 0').fill('CHANGED');
  await inventory.getByLabel('Notes on ID 0').click();
  await expect(rows).toHaveCount(3);
  await inventory.locator('input[type="file"]').setInputFiles(exportedPath);
  const conflicts = inventory.getByRole('region', { name: 'Import conflicts' });
  await expect(conflicts).toContainText('1 ID that your inventory already has');
  await expect(conflicts.locator('tbody tr')).toHaveCount(1);
  await conflicts.getByRole('radiogroup', { name: 'ID 0' }).getByLabel('Replace').check();
  // While the table is open, the file's new ID 1 is added by hand: the import is planned again, not applied twice.
  await inventory.getByLabel('IDs').fill('1');
  await inventory.getByLabel('Black square (mm)').fill('50');
  await inventory.getByRole('button', { name: 'Add markers' }).click();
  await expect(rows).toHaveCount(4);
  await conflicts.getByRole('button', { name: 'Apply import' }).click();
  // The hand-added ID 1 lacks the file's measured size, so it is a new conflict: the table opens again, keeping the ID 0 choice.
  await expect(conflicts).toContainText('Your inventory changed while this import was open');
  await expect(conflicts.locator('tbody tr')).toHaveCount(2);
  await expect(conflicts.getByRole('radiogroup', { name: 'ID 0' }).getByLabel('Replace')).toBeChecked();
  await conflicts.getByRole('button', { name: 'Apply import' }).click();
  await expect(inventory.getByText(/^Imported .*: 4 markers; 0 added, 1 replaced, 1 skipped, 2 already the same\.$/)).toBeVisible();
  await expect(rows).toHaveCount(4);
  await expect(inventory.getByLabel('Serial of ID 0')).toHaveValue('CF-A-000');

  // An invalid file is refused with field-level issues, and changes nothing.
  const invalid = { ...exported, markers: [exported.markers[0], { ...exported.markers[0], sizeMm: 100 }] };
  await inventory.locator('input[type="file"]').setInputFiles({ name: 'bad.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(invalid)) });
  await expect(inventory.getByRole('alert')).toContainText('bad.json is not a valid marker inventory');
  await expect(inventory.getByRole('alert')).toContainText('/markers/1/id');
  await expect(rows).toHaveCount(4);

  // Print selected: back to the generator with those IDs and their size.
  await inventory.getByLabel('Select ID 2').check();
  await inventory.getByLabel('Select ID 3').check();
  await inventory.getByRole('button', { name: 'Print selected' }).click();
  await expect(generator.getByLabel('Tag IDs')).toHaveValue('2-3');
  await expect(generator.getByLabel('Black square size (mm)')).toHaveValue('50');
  await expect(page).toHaveURL(/section=print-markers/);

  await inventory.screenshot({ path: testInfo.outputPath('marker-inventory.png') });
  expect(errors).toEqual([]);
});

test('an import re-plans when another tab changes the inventory while its conflict table is open', async ({ page, context }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/calibration?section=marker-inventory');
  const inventory = page.locator('section#marker-inventory');
  const rows = inventory.getByRole('region', { name: 'Marker inventory table' }).locator('tbody tr');
  const addByHand = async (section: typeof inventory, ids: string, size: string) => {
    await section.getByLabel('IDs').fill(ids);
    await section.getByLabel('Black square (mm)').fill(size);
    await section.getByRole('button', { name: 'Add markers' }).click();
  };
  await addByHand(inventory, '0-1', '50');
  await expect(rows).toHaveCount(2);

  // The file: ID 0 with a serial (a conflict) and a new ID 7.
  const file = {
    schemaVersion: 1, kind: 'canfactory.marker-inventory', conventions: 'canfactory-calibration-v1', units: { length: 'mm', angle: 'rad', image: 'px' },
    markers: [{ family: 'tag36h11', id: 0, sizeMm: 50, inventoryId: 'FROM-FILE' }, { family: 'tag36h11', id: 7, sizeMm: 50 }],
  };
  await inventory.locator('input[type="file"]').setInputFiles({ name: 'other.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(file)) });
  const conflicts = inventory.getByRole('region', { name: 'Import conflicts' });
  await conflicts.getByRole('radiogroup', { name: 'ID 0' }).getByLabel('Replace').check();

  // Another tab adds ID 7 (same as the file) and deletes ID 0; this tab follows through its storage event.
  const other = await context.newPage();
  await other.goto('/#/calibration?section=marker-inventory');
  const otherInventory = other.locator('section#marker-inventory');
  await expect(otherInventory.locator('tbody tr')).toHaveCount(2);
  await addByHand(otherInventory, '7', '50');
  await otherInventory.getByRole('button', { name: 'Delete ID 0' }).click();
  await expect(otherInventory.locator('tbody tr')).toHaveCount(2);
  await other.close();
  await expect(rows).toHaveCount(2);
  await expect(inventory.getByRole('button', { name: 'Delete ID 7' })).toBeVisible();

  // Applying now: ID 7 is not added twice, and the chosen ID 0 comes back from the file rather than being dropped.
  await conflicts.getByRole('button', { name: 'Apply import' }).click();
  await expect(inventory.getByText('Imported other.json: 2 markers; 1 added, 0 replaced, 0 skipped, 1 already the same.')).toBeVisible();
  await expect(conflicts).toHaveCount(0);
  await expect(rows).toHaveCount(3);
  await expect(inventory.getByLabel('Serial of ID 0')).toHaveValue('FROM-FILE');
  await page.reload();
  await expect(rows).toHaveCount(3);
  expect(errors).toEqual([]);
});

test('the page works when the browser does not allow storage', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('The operation is insecure.', 'SecurityError'); } });
  });
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/calibration?section=marker-inventory');
  const inventory = page.locator('section#marker-inventory');
  await expect(inventory.getByRole('alert')).toContainText('only until you leave the page');
  await inventory.getByLabel('IDs').fill('5');
  await inventory.getByLabel('Black square (mm)').fill('75');
  await inventory.getByRole('button', { name: 'Add markers' }).click();
  await expect(inventory.locator('tbody tr')).toHaveCount(1);
  expect(errors).toEqual([]);
});
