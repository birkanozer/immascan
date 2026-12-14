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

  // review: wait for the cut, check Colour tab, edit Date/Place (autosave + Undo) on Details tab,
  // browse via filmstrip, then mark ready (Ctrl+Enter and multi-select batch)
  await expect(page.getByRole('heading', {name: 'Review'})).toBeVisible();
  await expect(page.getByText('1 / 2')).toBeVisible({timeout: 60_000});
  await expect(page.getByRole('tab', {name: 'Colour'})).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByLabel('Restore colour')).not.toBeChecked(); // originals are kept by default

  await page.getByRole('tab', {name: 'Details'}).click();
  await expect(page.getByRole('combobox', {name: 'Place'})).toBeVisible();

  const dateInput = page.getByLabel('Date');
  const undoBtn = page.getByRole('button', {name: 'Undo'});
  await dateInput.fill('12.06.1975');
  await dateInput.blur();
  await expect(undoBtn).toBeVisible();
  await undoBtn.click();
  await expect(dateInput).toHaveValue('');
  await dateInput.fill('12.06.1975');
  await dateInput.press('Enter');
  await expect(undoBtn).toBeVisible();
  await expect(dateInput).toHaveValue(/1975/);

  // place picker coordinate entry autosaves and can be undone
  await page.getByLabel('Latitude').fill('41.01');
  await page.getByLabel('Longitude').fill('28.97');
  await page.getByLabel('Longitude').press('Enter');
  await expect(page.getByRole('group', {name: 'Selected place'})).toBeVisible();
  await undoBtn.click();
  await expect(page.getByRole('group', {name: 'Selected place'})).toHaveCount(0);

  // filmstrip switches photos and keeps the saved date
  const strip = page.getByRole('region', {name: 'Photos'});
  await strip.getByRole('button', {name: 'Photo 2'}).click();
  await expect(page.getByText('2 / 2')).toBeVisible();
  await strip.getByRole('button', {name: 'Photo 1'}).click();
  await expect(page.getByText('1 / 2')).toBeVisible();
  await expect(dateInput).toHaveValue(/1975/);

  // Ctrl+Enter marks photo 1 ready; bring it back and batch-ready both via the filmstrip
  await page.keyboard.press('Control+Enter');
  await expect(page.getByText('1 / 1')).toBeVisible();
  await page.getByRole('group', {name: 'Show'}).getByRole('button', {name: 'Ready', exact: true}).click();
  await expect(page.getByText('1 / 1')).toBeVisible();
  await page.getByRole('button', {name: /Back to review/}).click();
  await expect(page.getByText('No photo is marked ready.')).toBeVisible();
  await page.getByRole('group', {name: 'Show'}).getByRole('button', {name: 'To review', exact: true}).click();
  await expect(page.getByText('1 / 2')).toBeVisible();

  await strip.getByRole('button', {name: 'Select', exact: true}).click();
  await strip.getByRole('button', {name: 'Select photo 1'}).click();
  await strip.getByRole('button', {name: 'Select photo 2'}).click();
  await page.getByRole('button', {name: /Mark 2 selected ready/}).click();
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
