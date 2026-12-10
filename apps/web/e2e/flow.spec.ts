import {execFileSync} from 'node:child_process';
import {readdirSync} from 'node:fs';
import {join} from 'node:path';
import {expect, test} from '@playwright/test';

const work = process.env.E2E_DIR as string;
const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance)

// The whole flow on a synthetic two-print page: setup, import, split, review (date, ready),
// export to a folder, then read the tags back with the real exiftool.
test('import, split, review, ready, export, exiftool read-back', async ({page}) => {
  await page.goto('/en/');
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Set password'}).click();

  await page.getByRole('link', {name: 'Scan', exact: true}).click();
  await page.locator('input[type=file]').setInputFiles(join(work, 'in', 'page.jpg'));
  await page.getByRole('link', {name: 'Split', exact: true}).first().click();
  await expect(page.getByText('Photo 2').first()).toBeVisible({timeout: 60_000}); // detection is a job
  await expect(page.getByRole('button', {name: 'Accept → Review'})).toBeEnabled();
  await page.getByRole('button', {name: 'Accept → Review'}).click();

  // review: wait for the cut, give the first photo a date, mark both ready (batch)
  await expect(page.getByRole('heading', {name: 'Review'})).toBeVisible();
  await expect(page.getByText('1 / 2')).toBeVisible({timeout: 60_000});
  await expect(page.getByLabel('Restore colour')).not.toBeChecked(); // originals are kept by default
  await page.getByLabel('Date').fill('12.06.1975');
  await page.getByRole('button', {name: 'Save', exact: true}).click();
  await expect(page.getByLabel('Date')).toHaveValue(/1975/);
  await page.keyboard.press('Control+Enter'); // Ready ✓ on photo 1
  await expect(page.getByText('1 / 1')).toBeVisible();
  await page.getByText('Edit several photos at once').click();
  await page.getByRole('checkbox', {name: 'Select photo 1'}).check();
  await page.getByRole('button', {name: /Mark 1 selected ready/}).click();
  await expect(page.getByText('Nothing to review.')).toBeVisible();

  // export to a folder target
  await page.getByRole('link', {name: 'Export', exact: true}).click();
  await page.getByLabel('Type').selectOption('Folder');
  await page.getByRole('textbox', {name: 'Name', exact: true}).fill('Disk');
  await page.getByLabel('Folder path').fill('out');
  await page.getByRole('button', {name: 'Save target'}).click();
  await expect(page.getByText('Disk', {exact: true}).first()).toBeVisible();
  await expect(page.getByRole('checkbox', {checked: true})).toHaveCount(2);
  await page.getByRole('button', {name: 'Export', exact: true}).click();
  await expect(page.getByText('2 of 2 done, 0 failed')).toBeVisible({timeout: 90_000});

  const files = readdirSync(join(work, 'export', 'out'), {recursive: true}).map(String).filter((f) => f.endsWith('.jpg'));
  expect(files).toHaveLength(2);
  const dates = files.map((f) =>
    execFileSync('exiftool', ['-s3', '-DateTimeOriginal', join(work, 'export', 'out', f)]).toString().trim(),
  );
  expect(dates.filter((d) => d.startsWith('1975:06:12'))).toHaveLength(1); // the dated photo carries it, the other has none
});
