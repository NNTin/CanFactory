import { test, expect, type Page } from '@playwright/test';

/** The calibration page (#/calibration, epic #181): navigation, its sections and the guide, and the stacked mobile layout. */
const SECTIONS = ['What this is', 'Print markers', 'Marker inventory', 'Prepare, place, photograph', 'For AI agents'];

const inViewport = (page: Page, id: string) => page.evaluate(id => {
  const box = document.getElementById(id)?.getBoundingClientRect();
  return !!box && box.top >= -2 && box.top < window.innerHeight;
}, id);

test('opens from the header, links its sections, and follows back and forward', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Useful things. Made to fit.' })).toBeVisible();
  const header = page.getByRole('banner');
  await header.getByRole('button', { name: 'Calibration' }).click();
  await expect(page).toHaveURL(/#\/calibration$/);
  await expect(page.getByRole('heading', { level: 1, name: 'Calibration' })).toBeVisible();
  await expect(header.getByRole('button', { name: 'Calibration' })).toHaveAttribute('aria-current', 'page');
  await expect(header.getByRole('button', { name: /Model library/ })).not.toHaveAttribute('aria-current', 'page');
  await expect(page.locator('.breadcrumb')).toHaveText(/Model library\s*\/\s*Calibration/);

  // Five sections, each a level-2 heading, in the order of the in-page nav.
  await expect(page.getByRole('heading', { level: 2 })).toHaveText(SECTIONS);
  const nav = page.getByRole('navigation', { name: 'On this page' });
  await expect(nav.getByRole('link')).toHaveText(SECTIONS);
  for (const id of ['what-this-is', 'print-markers', 'marker-inventory', 'prepare-place-photograph', 'for-ai-agents']) await expect(page.locator(`section#${id}`)).toHaveCount(1);

  // What this is: four concept cards, and the callout that CanFactory does not process photos.
  await expect(page.locator('.calibration-concept')).toHaveCount(4);
  for (const name of ['Camera intrinsics', 'Camera pose', 'Marker-based metric reconstruction', 'Photogrammetry and bundle adjustment']) await expect(page.getByRole('heading', { level: 4, name })).toBeVisible();
  const callout = page.getByRole('complementary', { name: 'What CanFactory does and does not do' });
  await expect(callout).toContainText('CanFactory does not process your photos.');
  await expect(callout).toContainText('Markers give metric scale, not a position in the world.');

  // The guide: placement and photography diagrams, good and bad examples, three checklists that tick (and are not stored).
  await expect(page.getByText('Marker positions are solved from the photos, never measured.')).toBeVisible();
  await expect(page.getByRole('list', { name: 'Good and bad photos of a tag' }).getByRole('listitem')).toHaveCount(6);
  for (const name of ['Blur', 'Tiny tag', 'Grazing angle', 'Occlusion', 'Glare']) await expect(page.getByText(`Avoid: ${name}`)).toBeVisible();
  for (const name of ['Preparation', 'Placement', 'Photography']) await expect(page.getByRole('group', { name: `${name} checklist` })).toBeVisible();
  const firstItem = page.getByRole('group', { name: 'Preparation checklist' }).getByRole('checkbox').first();
  await firstItem.check();
  await expect(firstItem).toBeChecked();

  // For AI agents: the documents on develop.
  const agents = page.locator('section#for-ai-agents');
  await expect(agents.getByRole('link', { name: /Calibration format and conventions/ })).toHaveAttribute('href', 'https://github.com/NNTin/CanFactory/blob/develop/docs/calibration.md');
  await expect(agents.getByRole('link', { name: /JSON Schema/ })).toHaveAttribute('href', 'https://github.com/NNTin/CanFactory/blob/develop/docs/schemas/calibration-session.schema.json');
  await expect(agents.getByRole('link', { name: /Agent workflow/ })).toHaveAttribute('href', /docs\/calibration-workflow\.md$/);
  await expect(agents.getByRole('link', { name: /Agent skills/ })).toHaveAttribute('href', 'https://github.com/NNTin/CanFactory/blob/develop/.claude/skills/photo-reconstruction/SKILL.md');
  await expect(agents.getByRole('link', { name: /Calibration tools/ })).toHaveAttribute('href', 'https://github.com/NNTin/CanFactory/blob/develop/tools/calibration/README.md');
  await expect(agents.getByRole('table')).toContainText('Available, tested on synthetic photos');
  await expect(agents.getByRole('table')).toContainText('Not yet measured');
  await expect(agents).not.toContainText('not found');

  // Every diagram is an image with a title.
  const svgs = await page.locator('.calibration-page svg[role="img"]').evaluateAll(nodes => nodes.map(node => node.querySelector(':scope > title')?.textContent.trim() ?? ''));
  expect(svgs.length).toBeGreaterThanOrEqual(13);
  expect(svgs.filter(title => !title)).toEqual([]);
  // ...and SVG ids are unique on the page.
  const ids = await page.locator('.calibration-page [id]').evaluateAll(nodes => nodes.map(node => node.id));
  expect(ids.length).toBe(new Set(ids).size);
  await page.screenshot({ path: testInfo.outputPath('calibration.png'), fullPage: true });

  // A section link scrolls there, moves focus to its heading, and leaves a deep link in the address (without a history entry).
  await nav.getByRole('link', { name: 'For AI agents' }).click();
  await expect(page).toHaveURL(/#\/calibration\?section=for-ai-agents$/);
  await expect(page.getByRole('heading', { level: 2, name: 'For AI agents' })).toBeFocused();
  await expect.poll(() => inViewport(page, 'for-ai-agents')).toBe(true);

  // Back to the library and forward again.
  await page.goBack();
  await expect(page.getByRole('heading', { name: 'Useful things. Made to fit.' })).toBeVisible();
  await page.goForward();
  await expect(page.getByRole('heading', { level: 1, name: 'Calibration' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('deep-links to a section, and works from the keyboard', async ({ page }) => {
  await page.goto('/#/calibration?section=prepare-place-photograph');
  await expect(page.getByRole('heading', { level: 1, name: 'Calibration' })).toBeAttached();
  await expect.poll(() => inViewport(page, 'prepare-place-photograph')).toBe(true);
  await expect(page.getByRole('heading', { level: 2, name: 'Prepare, place, photograph' })).toBeFocused();

  await page.goto('/#/calibration');
  await expect(page.getByRole('heading', { level: 1, name: 'Calibration' })).toBeVisible();
  const link = page.getByRole('navigation', { name: 'On this page' }).getByRole('link', { name: 'Marker inventory' });
  await link.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { level: 2, name: 'Marker inventory' })).toBeFocused();
  // The next Tab continues from there, to the inventory's first field.
  await page.keyboard.press('Tab');
  expect(await page.evaluate(() => document.activeElement?.closest('section')?.id)).toBe('marker-inventory');
  await expect(page.locator(':focus')).toHaveAccessibleName('IDs');

  // A section link followed while the page is open scrolls there too: typed into the address bar...
  await page.evaluate(() => { window.location.hash = '#/calibration?section=for-ai-agents'; });
  await expect(page.getByRole('heading', { level: 2, name: 'For AI agents' })).toBeFocused();
  await expect.poll(() => inViewport(page, 'for-ai-agents')).toBe(true);
  // ...and back to the section the nav link left in the address.
  await page.goBack();
  await expect(page).toHaveURL(/#\/calibration\?section=marker-inventory$/);
  await expect(page.getByRole('heading', { level: 2, name: 'Marker inventory' })).toBeFocused();
  await expect.poll(() => inViewport(page, 'marker-inventory')).toBe(true);
});

test('stacks the section nav above the content on a phone, without sideways scrolling', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/#/calibration');
  await expect(page.getByRole('heading', { level: 1, name: 'Calibration' })).toBeVisible();
  const nav = page.getByRole('navigation', { name: 'On this page' });
  await expect(nav).toBeVisible();
  expect(await nav.evaluate(node => getComputedStyle(node).position)).toBe('static');
  const navBox = await nav.boundingBox(), sectionBox = await page.locator('section#what-this-is').boundingBox();
  expect(navBox && sectionBox && navBox.y + navBox.height <= sectionBox.y).toBe(true);
  expect(navBox && sectionBox && Math.abs(navBox.x - sectionBox.x) < 2).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole('banner').getByRole('button', { name: 'Calibration' }).scrollIntoViewIfNeeded();
  await expect(page.getByRole('banner').getByRole('button', { name: 'Calibration' })).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath('calibration-mobile.png'), fullPage: true });

  // On desktop the nav stays in view while the sections scroll.
  await page.setViewportSize({ width: 1440, height: 1100 });
  expect(await nav.evaluate(node => getComputedStyle(node).position)).toBe('sticky');
});

test('keeps the app usable when the page’s chunk fails to load', async ({ page }) => {
  // A tab on an older build after a redeploy, or offline: the lazy chunk's request fails (dev: /src/CalibrationPage.tsx, build: /assets/CalibrationPage-*.js).
  await page.route(url => /\/CalibrationPage[^/]*\.(tsx|js)$/.test(url.pathname), route => route.abort());
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Useful things. Made to fit.' })).toBeVisible();
  await page.getByRole('banner').getByRole('button', { name: 'Calibration' }).click();
  await expect(page.getByRole('alert')).toContainText('Could not load the calibration page.');
  await expect(page.getByRole('button', { name: 'Reload' })).toBeVisible();
  // Only the page failed: the header still works.
  await page.getByRole('banner').getByRole('button', { name: /Parts library/ }).click();
  await expect(page).toHaveURL(/#\/parts$/);
  // Once the chunk loads again, a reload (the alert's button) brings the page back.
  await page.unrouteAll();
  await page.goto('/#/calibration');
  await page.getByRole('button', { name: 'Reload' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Calibration' })).toBeVisible();
});
