import {execFileSync} from 'node:child_process';
import {readdirSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {expect, test} from '@playwright/test';

// the host's real LAN scanners (mDNS) must not show up in tests or screenshots
test.beforeEach(({page}) => page.route('**/api/scanners/discovered', (r) => r.fulfill({json: []})));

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
  await expect(page.getByRole('heading', {name: 'Review'})).toBeVisible({timeout: 60_000}); // the cut is a job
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
  // the list answers late: the next click falls into the reload and must still count
  await page.route(/\/api\/photos\?/, async (r) => {
    await new Promise((done) => setTimeout(done, 1500));
    await r.continue();
  });
  await page.getByRole('button', {name: /Back to review/}).click();
  await expect(page.getByText('No photo is marked ready.')).toBeVisible();
  await page.getByRole('group', {name: 'Show'}).getByRole('button', {name: 'To review', exact: true}).click();
  await expect(page.getByText('1 / 2')).toBeVisible();
  await page.unroute(/\/api\/photos\?/);

  await strip.getByRole('button', {name: 'Select', exact: true}).click();
  await strip.getByRole('button', {name: 'Select photo 1'}).click();
  await strip.getByRole('button', {name: 'Select photo 2'}).click();
  await page.getByRole('button', {name: /Mark 2 selected ready/}).click();
  await expect(page.getByText('Nothing to review.')).toBeVisible();

  // no target yet: download both in the browser, as one ZIP; they stay ready
  await page.getByRole('link', {name: 'Export', exact: true}).click();
  await expect(page.getByRole('combobox', {name: 'Target'})).toHaveValue('this-computer');
  await page.getByRole('button', {name: 'Prepare download'}).click();
  const link = page.getByRole('link', {name: /^Download/});
  await expect(link).toBeVisible({timeout: 90_000});
  const [zip] = await Promise.all([page.waitForEvent('download'), link.click()]);
  expect(zip.suggestedFilename()).toMatch(/^immascan-\d{8}-\d{4}\.zip$/);
  await zip.saveAs(join(work, 'download.zip'));
  const listed = execFileSync('python3', ['-c', 'import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None; print("\\n".join(z.namelist()))', join(work, 'download.zip')]);
  expect(listed.toString().trim().split('\n').filter((f) => f.endsWith('.jpg'))).toHaveLength(2);
  expect((await (await page.request.get('/api/photos?status=ready')).json()).items).toHaveLength(2);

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

// m27: the main flow again in Turkish, with a failed export first: a "Folder" target whose path is a
// file. The export shows the error, marks nothing done and writes nothing; the good target then
// takes both photos. Leaves Review empty (screens.spec imports its own page next).
test('Turkish pass: import, split, review, failed export, export', async ({page}) => {
  await page.goto('/tr/login/');
  await page.getByLabel('Parola').fill(PASSWORD);
  await page.getByRole('button', {name: 'Giriş yap'}).click();

  await page.getByRole('link', {name: 'Tara', exact: true}).click();
  await page.locator('input[type=file]').setInputFiles(join(work, 'in', 'page.jpg'));
  await expect(page.getByRole('link', {name: 'Böl', exact: true})).toHaveCount(2, {timeout: 60_000}); // newest first, once imported
  await page.getByRole('link', {name: 'Böl', exact: true}).first().click();
  await expect(page.getByText('Fotoğraf 2').first()).toBeVisible({timeout: 60_000});
  await expect(page.getByRole('button', {name: 'Onayla → İncele'})).toBeEnabled();
  await page.getByRole('button', {name: 'Onayla → İncele'}).click();

  await expect(page.getByRole('heading', {name: 'İncele'})).toBeVisible({timeout: 60_000});
  await expect(page.getByText('1 / 2')).toBeVisible({timeout: 60_000});
  const strip = page.getByRole('region', {name: 'Fotoğraflar'});
  await strip.getByRole('button', {name: 'Seç', exact: true}).click();
  await strip.getByRole('button', {name: '1. fotoğrafı seç'}).click();
  await strip.getByRole('button', {name: '2. fotoğrafı seç'}).click();
  await page.getByRole('button', {name: /Seçili 2 fotoğrafı hazır işaretle/}).click();
  await expect(page.getByText('İncelenecek fotoğraf yok.')).toBeVisible();

  // a target that fails: its folder path is a regular file
  writeFileSync(join(work, 'export', 'blocked'), 'not a folder');
  const sent = () => readdirSync(join(work, 'export', 'out'), {recursive: true}).map(String).filter((f) => f.endsWith('.jpg'));
  const before = sent().length;
  await page.getByRole('link', {name: 'Dışa aktar', exact: true}).click();
  await page.getByLabel('Tür').selectOption('Klasör');
  await page.getByRole('textbox', {name: 'Ad', exact: true}).fill('Engelli');
  await page.getByLabel('Klasör yolu').fill('blocked');
  await page.getByRole('button', {name: 'Hedefi kaydet'}).click();
  await expect(page.getByText('Engelli', {exact: true}).first()).toBeVisible();
  await page.getByRole('combobox', {name: /^Hedef( |$)/}).selectOption({label: 'Engelli'});
  await expect(page.getByRole('checkbox', {checked: true})).toHaveCount(2);
  await page.getByRole('button', {name: 'Dışa aktar', exact: true}).click();
  await expect(page.getByText('0 / 2 tamamlandı, 2 başarısız')).toBeVisible({timeout: 90_000});
  await expect(page.getByText('(Hedef klasöre yazılamıyor.)')).toHaveCount(2);
  const ready = await page.request.get('/api/photos?status=ready');
  expect((await ready.json()).items).toHaveLength(2); // nothing marked exported
  expect(sent()).toHaveLength(before);

  // the job is listed as failed with its code (Jobs filters)
  await page.getByRole('link', {name: 'İşler', exact: true}).click();
  await page.getByLabel('Durum').selectOption('failed');
  await page.getByLabel('İş', {exact: true}).selectOption('export');
  await expect(page.getByRole('cell', {name: /Bazı fotoğraflar dışa aktarılmadı/})).toHaveCount(1);

  // the good target takes both
  await page.getByRole('link', {name: 'Dışa aktar', exact: true}).click();
  await page.getByRole('combobox', {name: /^Hedef( |$)/}).selectOption({label: 'Disk'});
  await expect(page.getByRole('checkbox', {checked: true})).toHaveCount(2);
  await page.getByRole('button', {name: 'Dışa aktar', exact: true}).click();
  await expect(page.getByText('2 / 2 tamamlandı, 0 başarısız')).toBeVisible({timeout: 90_000});
  expect(sent()).toHaveLength(before + 2);
});
