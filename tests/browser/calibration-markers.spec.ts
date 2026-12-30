import { readFile } from 'node:fs/promises';
import { test, expect, type Download, type Page } from '@playwright/test';

/** The marker generator in section 2 of the calibration page (#184): settings, refusal, live preview and the three downloads. */

const bytes = async (download: Download) => readFile(await download.path());
const saved = async (page: Page, name: RegExp) => {
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name }).click()]);
  return download;
};

test('prints exact-size tag36h11 sheets as PDF, SVG and layout JSON', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/calibration?section=print-markers');
  const section = page.locator('section#print-markers');
  await expect(section.getByRole('complementary', { name: 'How to print' })).toContainText('Print at 100 % / Actual size, no fit-to-page. Check the ruler before use.');
  await expect(section.getByRole('img', { name: /size is the edge of the black square/ })).toBeVisible();

  const ids = section.getByLabel('Tag IDs');
  const size = section.getByLabel('Black square size (mm)');
  await ids.fill('0-5');
  await size.fill('50');
  await expect(section.getByRole('status')).toHaveText('6 tags on 2 pages of A4.');
  await expect(section.getByRole('list', { name: 'Sheet preview' }).getByRole('img')).toHaveCount(2);

  // Invalid ids and a tag too large for the page are refused, and the downloads are disabled.
  await ids.fill('0-5, 600');
  await expect(section.getByRole('alert')).toContainText('0 to 586');
  await expect(section.getByRole('button', { name: 'Download PDF' })).toBeDisabled();
  await ids.fill('7');
  await section.getByRole('button', { name: /^150 mm/ }).click();
  await expect(section.getByRole('alert')).toContainText('largest tag that fits is 126.6 mm');
  await section.getByLabel('Paper').selectOption('Letter');
  await expect(section.getByRole('alert')).toContainText('130.6 mm');
  await section.getByRole('button', { name: /^100 mm/ }).click();
  await expect(section.getByRole('status')).toHaveText('1 tag on 1 page of Letter.');

  // The PDF: an exact Letter page, from the lazily loaded writer.
  const pdf = (await bytes(await saved(page, /Download PDF/))).toString('latin1');
  expect(pdf.startsWith('%PDF-1.4')).toBe(true);
  expect(pdf).toContain('/MediaBox [0 0 612 792]');
  expect(pdf).toContain('(tag36h11  ID 7  100 mm black square) Tj');
  // One tag: a single SVG in mm.
  const svgDownload = await saved(page, /Download SVG/);
  expect(svgDownload.suggestedFilename()).toBe('tag36h11-id7-100mm.svg');
  expect((await bytes(svgDownload)).toString('utf8')).toContain('width="150mm" height="155mm" viewBox="0 0 150 155"');
  // The layout: the black square's corners 100 mm apart in the sheet frame.
  const layout = JSON.parse((await bytes(await saved(page, /Download sheet layout/))).toString('utf8')) as { kind: string; pages: { markers: { id: number; corners: [number, number][] }[] }[] };
  expect(layout.kind).toBe('canfactory.marker-sheet-layout');
  const corners = layout.pages[0]?.markers[0]?.corners ?? [];
  expect((corners[1]?.[0] ?? 0) - (corners[0]?.[0] ?? 0)).toBeCloseTo(100, 6);

  // Several tags: the SVGs come as one zip.
  await ids.fill('1-3');
  await section.getByRole('button', { name: /^50 mm/ }).click();
  const zip = await saved(page, /Download SVGs \(zip\)/);
  expect(zip.suggestedFilename()).toBe('tag36h11-3-tags-50mm-Letter-svg.zip');
  expect((await bytes(zip)).subarray(0, 2).toString('latin1')).toBe('PK');

  await section.screenshot({ path: testInfo.outputPath('marker-generator.png') });
  expect(errors).toEqual([]);
});
