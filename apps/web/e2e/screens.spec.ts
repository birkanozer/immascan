import {join} from 'node:path';
import {expect, test} from '@playwright/test';
import {expectAccessible} from './axe';

const work = process.env.E2E_DIR as string;
const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance, set by flow.spec.ts)

// Runs after flow.spec.ts (same instance, password set). Every screen passes axe in the light and
// the dark colour scheme; Split and Review get a fresh scan so they show photos.
test('every screen passes axe, light and dark', async ({page}) => {
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({colorScheme: scheme});
    await page.goto('/en/login/');
    await expectAccessible(page);
  }
  await page.emulateMedia({colorScheme: 'light'});
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Log in'}).click();
  await page.getByRole('link', {name: 'Scan', exact: true}).click();
  await page.locator('input[type=file]').setInputFiles(join(work, 'in', 'page.jpg'));
  // leaving the page does not stop the import: the Jobs screen shows it finishing
  await page.getByRole('link', {name: 'Jobs', exact: true}).click();
  await expect(page.getByRole('row', {name: /Import.*Done/})).toBeVisible({timeout: 60_000});
  await page.getByRole('link', {name: 'Scan', exact: true}).click();
  await expect(page.getByRole('link', {name: 'Split', exact: true})).toHaveCount(2, {timeout: 30_000}); // newest first
  await page.getByRole('link', {name: 'Split', exact: true}).first().click();
  await expect(page.getByText('Photo 2').first()).toBeVisible({timeout: 60_000});
  const split = page.url();
  await page.getByRole('button', {name: 'Accept → Review'}).click();
  await expect(page.getByText('1 / 2')).toBeVisible({timeout: 60_000});
  await expect(page.getByText('Updating the processed photo…')).toHaveCount(0, {timeout: 60_000});

  // offline map regions: a country fills the corners
  await page.goto('/en/settings/maps/');
  await page.getByLabel('Choose a country').selectOption({label: 'Germany'});
  await expect(page.getByLabel('West (longitude)')).toHaveValue(/5\.86/);
  await expect(page.getByRole('textbox', {name: 'Name', exact: true})).toHaveValue('Germany');
  await expect(page.getByLabel('Choose a country')).toHaveValue('DE'); // the pick stays shown

  const screens = [split, '/en/scan/', '/en/review/', '/en/people/', '/en/export/', '/en/jobs/', '/en/settings/', '/en/settings/scanners/', '/en/settings/maps/', '/en/settings/places/', '/en/settings/platform/', '/en/albums/', '/en/gallery/'];
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({colorScheme: scheme});
    for (const url of screens) {
      await page.goto(url);
      await expect(page.getByRole('navigation', {name: 'Main'})).toBeVisible();
      await expect(page.getByText('Loading…')).toHaveCount(0, {timeout: 30_000});
      if (url === '/en/review/') await page.getByText('Advanced', {exact: true}).click(); // collapsed by default
      if (url === '/en/review/') await expect(page.getByLabel(/Black point/)).toBeVisible();
      await expectAccessible(page);
    }
  }

  // a phone and a tablet: no screen is wider than the window (the nav scrolls inside its own row), in both languages
  for (const width of [390, 768]) {
    await page.setViewportSize({width, height: 844});
    for (const lang of ['en', 'tr']) {
      for (const url of screens) {
        await page.goto(url.replace('/en/', `/${lang}/`));
        await expect(page.locator('header nav')).toBeVisible();
        await expect(page.locator('main[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
        await page.waitForLoadState('networkidle');
        const {scrollWidth, innerWidth} = await page.evaluate(() => ({scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth}));
        expect(scrollWidth, `${width} ${lang} ${url}`).toBeLessThanOrEqual(innerWidth);
      }
    }
  }
});
