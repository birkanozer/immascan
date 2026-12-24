import {createHash} from 'node:crypto';
import {type APIRequestContext, expect, type Page, test} from '@playwright/test';
import {expectAccessible} from './axe';

const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance, set by flow.spec.ts)

const SECTORS = 4000;
const BAD = [2100, 3]; // lba, count: the start of IMG_0008.JPG (fake_indexer.py)
const INFO = {
  media: 'cd',
  sector_bytes: 2048,
  sectors: SECTORS,
  label: 'HOLIDAY_2008',
  sessions: [{first_lba: 0}],
  tracks: [{n: 1, lba: 0, sectors: SECTORS, kind: 'data'}],
  volume_sha256: 'a'.repeat(64),
  encrypted: false,
};

// far from any zone the page may be built in: times must be the reader's
const ZONE = 'Pacific/Auckland';
test.use({timezoneId: ZONE});

type Want = {drive: string; disc_id: string; mode: 'read' | 'retry'; run: string};

/** A stand-in for the disc reader program: it polls like the real one and does what the test says. */
class FakeReader {
  private timer: ReturnType<typeof setInterval> | undefined;
  want: Want[] = [];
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
  async insert() {
    this.drive.disc_id = (await (await this.post('/discs', {drive: this.drive.id, info: INFO})).json()).disc_id;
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
      const body = Buffer.alloc(Math.min(1000, lba + count - at) * 2048, 1 + (at % 250));
      const res = await this.http.put(`/api/agent/discs/${this.drive.disc_id}/sectors/${at}`, {
        headers: {...this.headers(), 'Content-Type': 'application/octet-stream', 'X-Sha256': createHash('sha256').update(body).digest('hex')},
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
    await expect(pairing.getByRole('link', {name: 'Download it from GitHub'})).toHaveAttribute('href', /\/immascan\/releases$/);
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
    await reader.insert();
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
    await reader.insert();
    await expect(page.getByText('Seen before')).toBeVisible({timeout: 30_000});
    await page.getByRole('button', {name: 'Continue reading'}).click();
    await reader.begin(3);

    // the disc turns up in another drive: the page says so and takes the reading there
    await reader.end();
    reader.eject();
    reader.drive.id = 'sr1';
    await reader.insert();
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
    await expect(page.getByText('131 whole')).toBeVisible();
    await expect(page.getByText('1 partly recovered')).toBeVisible();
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

    await expect(page.getByText('132 whole')).toBeVisible({timeout: 30_000}); // the list is made again, all by itself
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
