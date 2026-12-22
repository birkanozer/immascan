import {execFileSync} from 'node:child_process';
import {expect, type Page, test} from '@playwright/test';
import {expectAccessible} from './axe';

// the host's real LAN scanners (mDNS) must not show up in tests or screenshots
test.beforeEach(({page}) => page.route('**/api/scanners/discovered', (r) => r.fulfill({json: []})));

const work = process.env.E2E_DIR as string;
const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance, set by flow.spec.ts)

// Adding an eSCL scanner through the API needs a device on a LAN address that answers (loopback is
// refused), which an offline run has none of. So the scanners are seeded as rows, the way the
// migration leaves them; the merge, path removal and scanner removal below go through the real UI and API.
// The addresses are loopback on purpose: nothing may reach out (the options call reads stored capabilities).
const URLS = {a: 'http://127.0.0.1:9/e2e-a/eSCL', b: 'http://127.0.0.1:9/e2e-b/eSCL', c: 'http://127.0.0.1:9/e2e-c/eSCL'};
const NAMES = {a: 'Hall scanner', b: 'Study scanner', c: 'Spare scanner'};

function seed() {
  const py = `
import json, sqlite3, sys
from immascan_api.db import new_id
# what adding an eSCL scanner stores (escl.capabilities)
CAPS = json.dumps({"make_model": "Acme E2E Series", "width": 2550, "height": 3507, "resolutions": [300, 600],
    "color_modes": ["RGB24", "Grayscale8"], "formats": ["image/jpeg"], "compression": None, "intents": []})
con = sqlite3.connect(sys.argv[1], timeout=30)
for name, url in zip(sys.argv[2::2], sys.argv[3::2]):
    sid = new_id()
    con.execute("INSERT INTO scanners (id, name, presets, created_at) VALUES (?, ?, '{}', '2026-12-15T00:00:00+00:00')", (sid, name))
    con.execute(
        "INSERT INTO scanner_paths (id, scanner_id, kind, url, tls_verify, capabilities, created_at) VALUES (?, ?, 'escl_manual', ?, 1, ?, '2026-12-15T00:00:00+00:00')",
        (new_id(), sid, url, CAPS),
    )
con.commit()
`;
  const pairs = Object.entries(NAMES).flatMap(([k, name]) => [name, URLS[k as keyof typeof URLS]]);
  execFileSync('uv', ['run', 'python', '-c', py, `${work}/data/immascan.db`, ...pairs]);
}

const card = (page: Page, name: string) => page.getByRole('group', {name, exact: true});

async function noRawDevice(page: Page) {
  const text = await page.locator('main').innerText();
  expect(text).not.toMatch(/127\.0\.0\.1|https?:\/\/|\/eSCL|epsonscan2:/);
}

// Runs after flow.spec.ts (same instance, password set) and leaves no scanner behind.
test('two scanners merge into one card, a path and the last path come off', async ({page}) => {
  seed();
  await page.goto('/en/login/');
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Log in'}).click();
  await expect(page.getByRole('navigation', {name: 'Main'})).toBeVisible();
  await page.goto('/en/settings/scanners/');
  for (const name of Object.values(NAMES)) await expect(card(page, name)).toBeVisible();
  await noRawDevice(page);

  // merge Hall into Study, keeping Study's name and defaults
  await card(page, NAMES.a).getByRole('button', {name: 'These are the same scanner'}).click();
  const dialog = page.getByRole('dialog', {name: 'Merge two scanners into one'});
  await dialog.getByLabel('The other scanner').selectOption({label: `${NAMES.b} · Acme E2E Series`});
  await dialog.getByLabel(NAMES.b, {exact: true}).check();
  await dialog.getByRole('button', {name: 'Merge'}).click();
  await expect(dialog).toBeHidden();
  await expect(card(page, NAMES.a)).toHaveCount(0);
  await expect(card(page, NAMES.b)).toBeVisible();
  const merged = card(page, NAMES.b);
  await expect(merged.getByRole('list', {name: /Ways to reach/}).getByRole('listitem')).toHaveCount(2);
  await expect(merged.getByText('preferred', {exact: true})).toHaveCount(1);
  await expect(merged.getByText('backup', {exact: true})).toHaveCount(1);
  await noRawDevice(page);

  // axe with the merged card and the merge dialog open: phone and desktop, light and dark, both languages
  for (const [width, height] of [[390, 844], [1440, 900]]) {
    await page.setViewportSize({width, height});
    for (const lang of ['en', 'tr']) {
      const same = lang === 'en' ? 'These are the same scanner' : 'Bunlar aynı tarayıcı';
      for (const scheme of ['light', 'dark'] as const) {
        await page.emulateMedia({colorScheme: scheme});
        await page.goto(`/${lang}/settings/scanners/`);
        await expect(page.locator('main[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
        await expect(card(page, NAMES.b)).toBeVisible();
        await expectAccessible(page);
        await card(page, NAMES.b).getByRole('button', {name: same}).click();
        await expect(page.getByRole('dialog')).toBeVisible();
        await expectAccessible(page);
        await page.keyboard.press('Escape');
        await expect(page.getByRole('dialog')).toBeHidden();
      }
    }
  }
  await page.emulateMedia({colorScheme: 'light'});
  await page.setViewportSize({width: 1280, height: 720});
  await page.goto('/en/settings/scanners/');

  // remove the backup way: the card stays with one way
  await card(page, NAMES.b).getByRole('listitem').filter({hasText: 'backup'}).getByRole('button', {name: /^Remove /}).click();
  await expect(card(page, NAMES.b).getByRole('listitem')).toHaveCount(1);
  await expect(card(page, NAMES.b).getByText('preferred', {exact: true})).toBeVisible();

  // removing the last way asks first, then removes the scanner
  const spare = card(page, NAMES.c);
  await spare.getByRole('listitem').getByRole('button', {name: /^Remove /}).click();
  const ask = page.getByRole('dialog').filter({hasText: 'Remove the scanner'});
  await expect(ask).toContainText(NAMES.c);
  await ask.getByRole('button', {name: 'Cancel'}).click();
  await expect(spare).toBeVisible();
  await spare.getByRole('listitem').getByRole('button', {name: /^Remove /}).click();
  await ask.getByRole('button', {name: 'Confirm'}).click();
  await expect(spare).toHaveCount(0);
  await expect(card(page, NAMES.b)).toBeVisible();
  await noRawDevice(page);

  // clean up so the screen checks that follow start from an empty list
  await card(page, NAMES.b).getByRole('listitem').getByRole('button', {name: /^Remove /}).click();
  await ask.getByRole('button', {name: 'Confirm'}).click();
  await expect(page.getByText('No scanner added yet.')).toBeVisible();
});
