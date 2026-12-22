import {join} from 'node:path';
import {expect, test} from '@playwright/test';

// the host's real LAN scanners (mDNS) must not show up in tests or screenshots
test.beforeEach(({page}) => page.route('**/api/scanners/discovered', (r) => r.fulfill({json: []})));

const work = process.env.E2E_DIR as string;
const out = join(process.cwd(), '..', '..', 'docs', 'screenshots');
const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance)

// Docs screenshots, not a test: E2E_SHOTS=1 E2E_FACES="a.jpg b.jpg c.jpg" bun run e2e shots
// (public-domain portraits only; see docs/screenshots/SOURCES.md). Skipped in the normal run.
test.skip(!process.env.E2E_SHOTS, 'screenshots are made on request');
test.use({viewport: {width: 1280, height: 960}});

test('screenshots', async ({page}) => {
  const shot = async (name: string) => {
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: join(out, `${name}.png`), fullPage: name === 'export'});
  };
  await page.goto('/en/');
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Set password'}).click();
  await page.getByRole('link', {name: 'Scan', exact: true}).click();
  await page.locator('input[type=file]').setInputFiles(join(work, 'in', 'page.jpg'));
  await expect(page.getByRole('link', {name: 'Split', exact: true})).toHaveCount(1, {timeout: 30_000});
  await expect(page.getByText('Loading…')).toHaveCount(0, {timeout: 30_000});
  await shot('scan');
  await page.getByRole('link', {name: 'Split', exact: true}).click();
  await expect(page.getByText('Photo 3').first()).toBeVisible({timeout: 60_000});
  await page.waitForTimeout(500);
  await shot('split');
  await page.getByRole('button', {name: 'Accept → Review'}).click();
  await expect(page.getByText('1 / 3')).toBeVisible({timeout: 60_000});
  await expect
    .poll(
      async () => {
        const res = await page.request.get('/api/photos?status=review&limit=10');
        const data = (await res.json()) as {items: {rendered: boolean}[]};
        return data.items.length === 3 && data.items.every((p) => p.rendered);
      },
      {timeout: 60_000},
    )
    .toBe(true);
  await page.getByRole('tab', {name: 'Details'}).click();
  await page.getByLabel('Date').fill('1863');
  await page.getByLabel('Date').press('Enter');
  await expect(page.getByRole('button', {name: 'Undo'})).toBeVisible();
  await page.getByRole('tab', {name: 'Faces'}).click();
  await page.waitForTimeout(8000); // face detection job
  await shot('review');
  await page.emulateMedia({colorScheme: 'dark'});
  await shot('review-dark');
  await page.emulateMedia({colorScheme: 'light'});
  await page.getByRole('tab', {name: 'Colour'}).click();
  await page.getByLabel('Restore colour').check();
  await page.getByText('Advanced', {exact: true}).click();
  await expect(page.getByLabel(/Black point/)).toBeVisible();
  await page.waitForTimeout(1500);
  await shot('review-advanced');
  await page.getByLabel('Restore colour').uncheck();
  await page.emulateMedia({colorScheme: 'light'});
  const strip = page.getByRole('region', {name: 'Photos'});
  await strip.getByRole('button', {name: 'Select', exact: true}).click();
  for (const n of [1, 2, 3]) await strip.getByRole('button', {name: `Select photo ${n}`}).click();
  await page.getByRole('button', {name: /Mark 3 selected ready/}).click();
  await expect(page.getByText('Nothing to review.')).toBeVisible();
  await page.getByRole('link', {name: 'Export', exact: true}).click();
  await page.getByLabel('Type').selectOption('Folder');
  await page.getByRole('textbox', {name: 'Name', exact: true}).fill('Family archive');
  await page.getByLabel('Folder path').fill('family');
  await page.getByRole('button', {name: 'Save target'}).click();
  await expect(page.getByRole('checkbox', {checked: true})).toHaveCount(3);
  await page.getByRole('button', {name: 'Export', exact: true}).click();
  await expect(page.getByText('3 of 3 done, 0 failed')).toBeVisible({timeout: 90_000});
  await shot('export');
});
