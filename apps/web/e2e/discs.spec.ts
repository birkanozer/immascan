import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {readdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {type APIRequestContext, expect, type Page, test} from '@playwright/test';
import {expectAccessible} from './axe';

const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance, set by flow.spec.ts)

const work = process.env.E2E_DIR as string;
const sha256 = (data: Buffer) => createHash('sha256').update(data).digest('hex');

/** One of the discs make_discs.py wrote: its image, and the files in it as [path, size, first sector]. */
function madeDisc(label: string) {
  const image = readFileSync(join(work, 'in', `${label}.img`));
  const files = JSON.parse(image.subarray(0, image.indexOf(10)).toString()) as [string, number, number][];
  const sectors = image.length / 2048;
  const info = {
    media: 'cd',
    sector_bytes: 2048,
    sectors,
    label,
    sessions: [{first_lba: 0}],
    tracks: [{n: 1, lba: 0, sectors, kind: 'data'}],
    volume_sha256: sha256(image),
    encrypted: false,
  };
  return {image, files, sectors, info};
}

// far from any zone the page may be built in: times must be the reader's
const ZONE = 'Pacific/Auckland';
test.use({timezoneId: ZONE});
test.describe.configure({timeout: 900_000}); // every look at a page is eight, each with axe: minutes on a busy machine

type Want = {drive: string; disc_id: string; mode: 'read' | 'retry'; run: string};

/** A stand-in for the disc reader program: it polls like the real one and does what the test says. */
class FakeReader {
  private timer: ReturnType<typeof setInterval> | undefined;
  want: Want[] = [];
  disc = {} as ReturnType<typeof madeDisc>;
  drive = {id: 'sr0', model: 'ACME DVD-RW', state: 'empty', disc_id: null as string | null, pass: null as number | null, lba: null as number | null, bytes_per_s: null as number | null, error: null as string | null};

  private constructor(
    private readonly http: APIRequestContext,
    private readonly key: string,
  ) {}

  static async pair(http: APIRequestContext, code: string): Promise<FakeReader> {
    const res = await http.post('/api/agent/pair', {data: {code, host: 'attic-pc', version: '0.0.0', protocol: 1}});
    expect(res.status(), await res.text()).toBe(200);
    const reader = new FakeReader(http, (await res.json()).key);
    await reader.poll();
    reader.timer = setInterval(() => void reader.poll().catch(() => {}), 500);
    return reader;
  }
  stop() {
    clearInterval(this.timer);
  }
  private headers = () => ({Authorization: `Bearer ${this.key}`, 'X-ImmaScan': '1'});
  async post(path: string, data: unknown) {
    const res = await this.http.post(`/api/agent${path}`, {headers: this.headers(), data: data as object});
    expect(res.ok(), `${path} ${res.status()}`).toBe(true);
    return res;
  }
  async poll() {
    const res = await this.http.post('/api/agent/poll', {headers: this.headers(), data: {protocol: 1, version: '0.0.0', drives: [this.drive]}});
    if (res.ok()) this.want = (await res.json()).want;
  }
  async insert(label: string) {
    this.disc = madeDisc(label);
    this.drive.disc_id = (await (await this.post('/discs', {drive: this.drive.id, info: this.disc.info})).json()).disc_id;
    this.drive.state = 'ready';
  }
  eject() {
    Object.assign(this.drive, {state: 'empty', disc_id: null});
  }
  /** Waits for the server to want a read, and reports the drive as reading. */
  async begin(pass: number): Promise<Want> {
    await expect.poll(() => this.want.length).toBe(1);
    Object.assign(this.drive, {state: 'reading', pass, lba: 0, bytes_per_s: 1_800_000});
    return this.want[0];
  }
  async send(lba: number, count: number) {
    for (let at = lba; at < lba + count; at += 1000) {
      const body = this.disc.image.subarray(at * 2048, Math.min(at + 1000, lba + count) * 2048);
      const res = await this.http.put(`/api/agent/discs/${this.drive.disc_id}/sectors/${at}`, {
        headers: {...this.headers(), 'Content-Type': 'application/octet-stream', 'X-Sha256': sha256(body)},
        data: body,
      });
      expect(res.status(), await res.text()).toBe(204);
    }
  }
  async end(run?: string) {
    Object.assign(this.drive, {state: 'ready', pass: null, lba: null, bytes_per_s: null});
    if (run) await this.post(`/discs/${this.drive.disc_id}/finish`, {run, outcome: 'done'});
  }
}

/** Phone and desktop, both schemes, both languages: axe is clean and nothing is wider than the window. */
async function checkLooks(page: Page, path: string, open?: () => Promise<void>) {
  for (const [width, height] of [[390, 844], [1280, 900]]) {
    await page.setViewportSize({width, height});
    for (const lang of ['en', 'tr'])
      for (const scheme of ['light', 'dark'] as const) {
        await page.emulateMedia({colorScheme: scheme});
        await page.goto(`/${lang}${path}`);
        await expect(page.locator('main h1')).toBeVisible();
        await expect(page.locator('main p[aria-busy="true"]')).toHaveCount(0);
        await open?.();
        await expectAccessible(page);
        const [wide, client] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
        expect(wide, `${width} ${lang} ${path}`).toBeLessThanOrEqual(client);
      }
  }
  await page.emulateMedia({colorScheme: 'light'});
  await page.setViewportSize({width: 1280, height: 720});
}

// Runs after flow.spec.ts (same instance, password set) and leaves no computer and no disc behind.
test('pair a computer, read a disc, stop, continue, retry, files, delete', async ({page, playwright, baseURL}) => {
  const http = await playwright.request.newContext({baseURL, extraHTTPHeaders: {'X-ImmaScan': '1'}});
  let reader: FakeReader | undefined;
  const {files: made, sectors: SECTORS} = madeDisc('HOLIDAY_2008');
  const BAD = [made.find(([path]) => path.endsWith('IMG_0008.JPG'))?.[2] ?? 0, 3]; // lba, count: the start of that photo
  try {
    await page.goto('/en/login/');
    await page.getByLabel('Password').fill(PASSWORD);
    await page.getByRole('button', {name: 'Log in'}).click();
    await page.getByRole('navigation', {name: 'Main'}).getByRole('link', {name: 'Disc', exact: true}).click();

    // nothing connected: the page offers to add a computer; the dialog gives address and code, and the command for Linux
    await expect(page.getByRole('heading', {name: 'No computer connected'})).toBeVisible();
    await expect(page.getByText('No disc has been read yet.')).toBeVisible();
    await checkLooks(page, '/discs/', async () => {
      await page.getByRole('button', {name: /^(Add a computer|Bilgisayar ekle)$/}).click();
      await expect(page.locator('dialog[open] .command')).toHaveValue(/^immascan-ripper pair /);
    });
    await page.goto('/en/discs/');
    const [made] = await Promise.all([page.waitForResponse('**/api/agents/code'), page.getByRole('button', {name: 'Add a computer'}).click()]);
    const until = new Intl.DateTimeFormat('en', {timeStyle: 'short', timeZone: ZONE}).format(new Date((await made.json()).expires_at));
    const pairing = page.getByRole('dialog', {name: 'Add a computer'});
    const address = pairing.getByLabel('Address of ImmaScan');
    const code = pairing.getByLabel('Pairing code');
    const command = pairing.getByLabel('Pairing command');
    // opened by a loopback address, which would lead the other computer to itself
    await expect(address).toHaveValue(`http://SERVER-ADDRESS:${new URL(baseURL ?? '').port}`);
    await expect(code).toHaveValue(/^[0-9A-Z]{8}$/);
    await expect(command).toHaveValue(`immascan-ripper pair ${await address.inputValue()} ${await code.inputValue()}`);
    await expect(pairing.getByRole('link', {name: 'Download it from GitHub'})).toHaveAttribute('href', /\/immascan\/releases\/latest$/);
    await expect(pairing.getByText('Replace SERVER-ADDRESS')).toBeVisible();
    await expect(pairing.getByText(until)).toBeVisible();
    for (const field of [address, code, command]) {
      await field.focus(); // selects it all, ready to copy
      expect(await field.evaluate((e: HTMLInputElement) => e.value.slice(e.selectionStart ?? 0, e.selectionEnd ?? 0))).toBe(await field.inputValue());
    }
    reader = await FakeReader.pair(http, await code.inputValue());
    // the dialog says so, drops the used code, and stays: its last step is still to do
    await expect(pairing.getByText('attic-pc is connected.')).toBeVisible({timeout: 30_000});
    await expect(command).toHaveCount(0);
    await expect(code).toHaveCount(0);
    await expect(page.locator('h3', {hasText: 'attic-pc – ACME DVD-RW'})).toBeAttached({timeout: 30_000});
    await expect(pairing.getByText('immascan-ripper run')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(pairing).toBeHidden();
    await expect(page.getByRole('heading', {name: 'attic-pc – ACME DVD-RW'})).toBeVisible();
    await expect(page.getByText('No disc', {exact: true})).toBeVisible();

    // paused in the program's own menu: the drive says where to go on
    Object.assign(reader.drive, {state: 'error', error: 'paused'});
    await expect(page.getByText('Paused on that computer.')).toBeVisible({timeout: 30_000});
    Object.assign(reader.drive, {state: 'empty', error: null});
    await expect(page.getByText('No disc', {exact: true})).toBeVisible({timeout: 30_000});

    // a disc never read shows in its drive, not in the history; reading it opens its page
    await reader.insert('HOLIDAY_2008');
    await page.getByRole('button', {name: 'Read disc'}).click();
    await expect(page.getByRole('heading', {level: 1, name: 'HOLIDAY_2008'})).toBeVisible();
    const first = await reader.begin(1);
    expect(first.mode).toBe('read');
    await reader.send(0, 2000);
    await expect(page.getByRole('heading', {name: 'Reading', exact: true})).toBeVisible();
    await expect(page.getByText('Pass 1 of 3')).toBeVisible();
    await expect(page.getByRole('img', {name: 'Sector map: 50% read, no damaged areas'})).toBeVisible();
    await checkLooks(page, `/discs/?id=${first.disc_id}`);

    // leaving by the link and by the browser's Back does not stop it
    await page.goto('/en/discs/');
    const row = page.getByRole('listitem').filter({hasText: 'HOLIDAY_2008'});
    await row.getByRole('link', {name: 'HOLIDAY_2008'}).click();
    await page.getByRole('link', {name: '← All discs'}).click();
    await expect(row.getByText('Reading, 50%')).toBeVisible();
    await row.getByRole('link', {name: 'HOLIDAY_2008'}).click();
    await expect(page.getByRole('heading', {level: 1, name: 'HOLIDAY_2008'})).toBeVisible();
    await page.goBack();
    await expect(row.getByText('Reading, 50%')).toBeVisible();
    await expect(page.getByRole('link', {name: 'View progress'})).toBeVisible();
    expect(reader.want).toHaveLength(1);
    await checkLooks(page, '/discs/');

    // stop, then the history without the disc in a drive
    await page.goto(`/en/discs/?id=${first.disc_id}`);
    await page.getByRole('button', {name: 'Stop'}).click();
    await expect(page.getByRole('heading', {name: 'Reading stopped'})).toBeVisible();
    await expect.poll(() => reader?.want.length).toBe(0);
    await reader.end();
    reader.eject();
    await expect(page.getByText('To continue, insert this disc in a connected drive.')).toBeVisible({timeout: 30_000});
    await page.getByRole('link', {name: '← All discs'}).click();
    await expect(row.getByText('Stopped')).toBeVisible();

    // continue, and finish with a damaged spot
    await reader.insert('HOLIDAY_2008');
    await expect(page.getByText('Seen before')).toBeVisible({timeout: 30_000});
    await page.getByRole('button', {name: 'Continue reading'}).click();
    await reader.begin(3);

    // the disc turns up in another drive: the page says so and takes the reading there
    await reader.end();
    reader.eject();
    reader.drive.id = 'sr1';
    await reader.insert('HOLIDAY_2008');
    await expect(page.getByRole('heading', {name: 'Waiting for the disc'})).toBeVisible({timeout: 30_000});
    await expect(page.getByText('The disc is now in another drive: attic-pc – ACME DVD-RW.')).toBeVisible({timeout: 30_000});
    await expectAccessible(page);
    await page.getByRole('button', {name: 'Continue in this drive'}).click();
    await expect.poll(() => reader?.want.map((w) => w.drive)).toEqual(['sr1']);
    const second = await reader.begin(3);
    await reader.send(2000, BAD[0] - 2000);
    await reader.send(BAD[0] + BAD[1], SECTORS - BAD[0] - BAD[1]);
    await reader.post(`/discs/${second.disc_id}/marks`, {ranges: [[...BAD, 'bad']]});
    await reader.end(second.run);
    await expect(page.getByRole('heading', {name: 'Reading finished'})).toBeVisible({timeout: 30_000});
    await expect(page.getByText('99.9% readable')).toBeVisible();
    await expect(page.getByRole('img', {name: 'Sector map: 99.9% read, 1 damaged area'})).toBeVisible();

    // the files: counts, kinds, condition, load more
    await expect(page.getByText('Preparing the file list…')).toHaveCount(0, {timeout: 30_000});
    const files = page.locator('section', {has: page.getByRole('heading', {name: 'Files', exact: true})}); // "Photos and videos" has such chips too
    await expect(files.getByText('131 whole')).toBeVisible();
    await expect(files.getByText('1 partly recovered')).toBeVisible();
    const notice = page.getByText('Some files on this disc may be missing from the list');
    await expect(notice).toContainText('may bring them back');
    const table = page.getByRole('region', {name: 'Files'}).filter({has: page.getByRole('table')});
    await expect(table.getByRole('row', {name: /IMG_0008\.JPG/})).toContainText('partly recovered');
    await expect(table.getByRole('row')).toHaveCount(101);
    await page.getByRole('button', {name: 'Load more'}).click();
    await expect(table.getByRole('row')).toHaveCount(133);
    await page.getByLabel('Show').selectOption({label: 'Video'});
    await expect(table.getByRole('row')).toHaveCount(2);
    await expect(table.getByRole('link', {name: 'Movies/Clip 1.AVI'})).toBeVisible();
    const [zip] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', {name: 'Download the videos (zip)'}).click()]);
    expect(zip.suggestedFilename()).toMatch(/\.zip$/);
    await checkLooks(page, `/discs/?id=${second.disc_id}`);

    // try the damaged spot again: the disc is whole
    await page.goto(`/en/discs/?id=${second.disc_id}`);
    await page.getByRole('button', {name: 'Try the damaged parts again'}).click();
    const third = await reader.begin(2);
    expect(third.mode).toBe('retry');
    await reader.send(BAD[0], BAD[1]);
    await reader.end(third.run);
    await expect(page.getByText('Complete', {exact: true})).toBeVisible({timeout: 30_000});
    await expect(page.getByText('100% readable')).toBeVisible();

    await expect(files.getByText('132 whole')).toBeVisible({timeout: 30_000}); // the list is made again, all by itself
    await expect(notice).toHaveCount(0);

    // delete asks first
    await page.getByRole('button', {name: 'Delete disc'}).click();
    const ask = page.getByRole('dialog', {name: 'Are you sure?'}).filter({hasText: 'HOLIDAY_2008'});
    await ask.getByRole('button', {name: 'Cancel'}).click();
    await expect(ask).toBeHidden();
    reader.eject();
    await page.getByRole('button', {name: 'Delete disc'}).click();
    await ask.getByRole('button', {name: 'Confirm'}).click();
    await expect(page.getByText('No disc has been read yet.')).toBeVisible();

    // Settings > Disc readers: rename, then remove with a question
    await checkLooks(page, '/settings/disc-readers/');
    await page.goto('/en/settings/disc-readers/');
    await expect(page.getByRole('link', {name: 'Download the program'})).toHaveAttribute('href', /\/immascan\/releases\/latest$/);
    const card = (name: string) => page.getByRole('group', {name, exact: true});
    await expect(card('attic-pc').getByText('Online')).toBeVisible();
    await card('attic-pc').getByLabel('Name').fill('Attic computer');
    await card('attic-pc').getByRole('button', {name: 'Save'}).click();
    await card('Attic computer').getByRole('button', {name: 'Remove computer'}).click();
    await page.getByRole('button', {name: 'Confirm'}).click();
    await expect(page.getByText('No computer paired yet.')).toBeVisible();

    // a code nobody used goes away after ten minutes
    await page.clock.install();
    await page.getByRole('button', {name: 'Add a computer'}).click();
    await expect(command).toHaveValue(/ [0-9A-Z]{8}$/);
    await page.clock.fastForward(10 * 60_000);
    await expect(page.getByText('The code has expired. Get a new one.')).toBeVisible();
    await expect(command).toHaveCount(0);
    await page.getByRole('button', {name: 'New code'}).click();
    await expect(command).toHaveValue(/ [0-9A-Z]{8}$/);
  } finally {
    reader?.stop();
    await http.dispose();
  }
});

const TEXT = {
  en: {
    password: 'Password', login: 'Log in', disc: 'Disc', read: 'Read disc', back: '← All discs',
    fresh: '6 photos will be imported.', accept: 'Accept all (EXIF date and place)', added: '6 photos imported.',
    known: '6 photos are already in ImmaScan and will be skipped.', film: '1 video will be imported.', one: 'Review one by one', filmAdded: '1 video imported.',
    faces: 'Faces', face: /^Face 1, unnamed/, named: /^Face 1: Ada Test ✓/, newPerson: 'New person', create: 'Create and assign', ready: /^Ready ✓/,
    openVideo: 'Open video 1 large, 8 seconds', videos: 'Videos are sent as MP4 or MOV',
    review: 'Review', nothingToReview: 'Nothing to review.', gallery: 'Gallery', open: /^Open photo \d+ large$/,
    export: 'Export', sent: '7 of 7 done, 0 failed', failed: '0 of 7 done, 7 failed', retry: 'Retry failed', target: /^Target( |$)/,
    exported: /^Every photo( and video)? of this disc has been exported or deleted by you\./,
  },
  tr: {
    password: 'Parola', login: 'Giriş yap', disc: 'Disk', read: 'Diski oku', back: '← Tüm diskler',
    fresh: '6 fotoğraf içe aktarılacak.', accept: 'Hepsini kabul et (EXIF tarihi ve yeri)', added: '6 fotoğraf içe aktarıldı.',
    known: "6 fotoğraf zaten ImmaScan'de, atlanacak.", film: '1 video içe aktarılacak.', one: 'Tek tek incele', filmAdded: '1 video içe aktarıldı.',
    faces: 'Yüzler', face: /^Yüz 1, adsız/, named: /^Yüz 1: Ada Test ✓/, newPerson: 'Yeni kişi', create: 'Oluştur ve ata', ready: /^Hazır ✓/,
    openVideo: '1. videoyu büyük aç, 8 saniye', videos: 'Videolar MP4, MOV',
    review: 'İncele', nothingToReview: 'İncelenecek fotoğraf yok.', gallery: 'Galeri', open: /^\d+\. fotoğrafı büyük aç$/,
    export: 'Dışa aktar', sent: '7 / 7 tamamlandı, 0 başarısız', failed: '0 / 7 tamamlandı, 7 başarısız', retry: 'Başarısızları yeniden dene', target: /^Hedef( |$)/,
    exported: /^Bu diskteki tüm (fotoğrafları|fotoğraf ve videoları) dışa aktardınız veya sildiniz\./,
  },
} as const;

/** The compressed picture of a JPEG: what the tags of the export must not touch. */
const pictureOf = (jpeg: Buffer) => sha256(jpeg.subarray(jpeg.indexOf(Buffer.from([0xff, 0xda]))));

// The photos of a disc become Ready photos in one step and go out with the pictures that were on it; another disc
// with the same photos brings only its film, a DVD title: it is looked through, the person in it gets a name, and the
// name is in the MP4 that goes out. Uses the target flow.spec.ts left, whose folder is a file at first, so
// the photos fail and "Retry failed" sends them. Leaves nothing in Review.
for (const [lang, label, copy] of [['en', 'SUMMER_2009', 'SUMMER_COPY'], ['tr', 'YAZ_2009', 'YAZ_KOPYA']] as const)
  test(`accept the photos of a disc, read a copy of the disc with a film, name who is in it, export all (${lang})`, async ({page, playwright, baseURL}) => {
    const t = TEXT[lang];
    const headers = {'X-ImmaScan': '1'};
    const http = await playwright.request.newContext({baseURL, extraHTTPHeaders: headers});
    let reader: FakeReader | undefined;
    const out = join(work, 'export', 'blocked');
    try {
      await page.goto(`/${lang}/login/`);
      await page.getByLabel(t.password).fill(PASSWORD);
      await page.getByRole('button', {name: t.login}).click();
      const nav = page.getByRole('navigation').first();
      await expect(nav.getByRole('link', {name: t.disc, exact: true})).toBeVisible();
      reader = await FakeReader.pair(http, (await (await page.request.post('/api/agents/code', {headers})).json()).code);

      /** From the drive to a disc that is read and checked; its page is open. */
      const read = async (name: string) => {
        await reader?.insert(name);
        await nav.getByRole('link', {name: t.disc, exact: true}).click();
        await page.getByRole('button', {name: t.read}).click();
        await expect(page.getByRole('heading', {level: 1, name})).toBeVisible();
        const want = await reader?.begin(1);
        await reader?.send(0, reader.disc.sectors);
        await reader?.end(want?.run);
        return want?.disc_id ?? '';
      };

      const disc = await read(label);
      await expect(page.getByText(t.fresh)).toBeVisible({timeout: 60_000});
      if (lang === 'en') await checkLooks(page, `/discs/?id=${disc}`);
      await page.goto(`/${lang}/discs/?id=${disc}`);
      await page.getByRole('button', {name: t.accept}).click();
      await expect(page.getByText(t.added)).toBeVisible({timeout: 90_000});
      if (lang === 'en') await checkLooks(page, `/discs/?id=${disc}`);
      await page.goto(`/${lang}/discs/?id=${disc}`);

      // all are Ready: none in Review, the Gallery has them under the disc's name
      await nav.getByRole('link', {name: t.review, exact: true}).click();
      await expect(page.getByText(t.nothingToReview)).toBeVisible();
      await nav.getByRole('link', {name: t.gallery, exact: true}).click();
      await page.getByRole('main').getByRole('combobox').first().selectOption({label});
      await expect(page.getByRole('button', {name: t.open})).toHaveCount(6);
      await expectAccessible(page);

      // another disc with the same photos, and a film
      const {image, files} = reader.disc;
      reader.eject();
      const second = await read(copy);
      await expect(page.getByText(t.known)).toBeVisible({timeout: 60_000});
      await expect(page.getByText(t.film)).toBeVisible();
      await page.getByRole('button', {name: t.one}).click();
      await expect(page.getByText(t.filmAdded)).toBeVisible({timeout: 90_000});
      if (lang === 'en') await checkLooks(page, `/discs/?id=${second}`);
      reader.eject();

      // it alone waits in Review; who is in it shows up when it has been looked through
      const person = page.locator('.video-faces button').first();
      if (lang === 'tr') {
        await page.setViewportSize({width: 390, height: 844});
        await page.emulateMedia({colorScheme: 'dark'});
      }
      await page.goto(`/${lang}/review/`);
      await page.getByRole('tab', {name: t.faces}).click();
      await person.click({timeout: 90_000});
      await expect(page.getByRole('tab')).toHaveCount(2);
      await expect(person).toHaveText(t.face);
      await expectAccessible(page);
      await page.getByLabel(t.newPerson).fill('Ada Test');
      await page.getByRole('button', {name: t.create}).click();
      await expect(person).toHaveText(t.named);
      await page.getByRole('button', {name: t.ready}).click();
      await expect(page.getByText(t.nothingToReview)).toBeVisible();
      await page.goto(`/${lang}/gallery/`);
      await page.getByRole('main').getByRole('combobox').first().selectOption({label: copy});
      await page.getByRole('button', {name: t.openVideo}).click();
      await expect(page.getByRole('dialog').locator('a[download]')).toBeVisible(); // no browser plays a DVD's film
      await expectAccessible(page);
      await page.emulateMedia({colorScheme: 'light'});
      await page.setViewportSize({width: 1280, height: 720});

      rmSync(out, {recursive: true, force: true});
      writeFileSync(out, 'not a folder');
      // the job this tab sent last is gone by now: the page works without it
      await page.evaluate(() => sessionStorage.setItem('export-job', '019b0000-0000-7000-8000-000000000000'));
      await page.goto(`/${lang}/export/`);
      await page.getByRole('combobox', {name: t.target}).selectOption({label: 'Engelli'});
      await expect(page.getByRole('checkbox', {checked: true})).toHaveCount(7);
      await expect(page.getByText(t.videos)).toBeVisible();
      await expectAccessible(page);
      await expect(page.getByRole('main').getByRole('alert')).toHaveCount(0);
      await page.getByRole('button', {name: t.export, exact: true}).click();
      await expect(page.getByText(t.failed)).toBeVisible({timeout: 90_000});
      await expectAccessible(page);
      rmSync(out);
      await page.getByRole('button', {name: t.retry}).click();
      await expect(page.getByText(t.sent)).toBeVisible({timeout: 90_000});
      await expect(page.getByRole('button', {name: t.retry})).toHaveCount(0);
      const sent = readdirSync(out).filter((f) => f.endsWith('.jpg'));
      const [film, ...others] = readdirSync(out).filter((f) => !sent.includes(f));
      expect(film).toMatch(/\.mp4$/);
      expect(others).toEqual([]);
      expect(execFileSync('exiftool', ['-s3', '-VideoFrameRate', '-XMP-iptcExt:PersonInImage', join(out, film)]).toString()).toBe('25\nAda Test\n');
      expect(sent.map((f) => pictureOf(readFileSync(join(out, f)))).sort()).toEqual(
        files.map(([, size, first]) => pictureOf(image.subarray(first * 2048, first * 2048 + size))).sort(),
      );
      const dates = execFileSync('exiftool', ['-s3', '-DateTimeOriginal', ...sent.map((f) => join(out, f))]).toString();
      expect(dates.match(/2009:07:\d\d/g)).toHaveLength(6);
      for (const id of [disc, second]) {
        await page.goto(`/${lang}/discs/?id=${id}`);
        await expect(page.getByText(t.exported)).toBeVisible({timeout: 30_000});
      }
    } finally {
      reader?.stop();
      for (const [list, items] of [['/api/discs', 'discs'], ['/api/agents', 'agents'], ['/api/people', 'people']] as const) {
        const body = await (await page.request.get(list)).json();
        for (const {id} of (Array.isArray(body) ? body : (body[items] ?? body.items)) as {id: string}[]) await page.request.delete(`${list}/${id}`, {headers});
      }
      await http.dispose();
    }
  });
