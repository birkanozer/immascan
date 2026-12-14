import {join} from 'node:path';
import {expect, type Page, test} from '@playwright/test';
import {expectAccessible} from './axe';

const work = process.env.E2E_DIR as string;
const PASSWORD = 'e2e-password-1'; // leak-scan: allow (throw-away instance, set by flow.spec.ts)

const REVIEW_LABELS = {
  en: {
    colour: 'Colour',
    details: 'Details',
    faces: 'Faces',
    filmstrip: 'Photos',
    select: 'Select',
    done: 'Done',
    pick: (n: number) => `Select photo ${n}`,
  },
  tr: {
    colour: 'Renk',
    details: 'Ayrıntılar',
    faces: 'Yüzler',
    filmstrip: 'Fotoğraflar',
    select: 'Seç',
    done: 'Bitti',
    pick: (n: number) => `${n}. fotoğrafı seç`,
  },
} as const;

async function login(page: Page) {
  await page.goto('/en/login/');
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', {name: 'Log in'}).click();
  await expect(page.getByRole('navigation', {name: 'Main'})).toBeVisible();
}

async function waitReviewRendered(page: Page, expectedCount: number) {
  await expect
    .poll(
      async () => {
        const res = await page.request.get('/api/photos?status=review&limit=10');
        const data = (await res.json()) as {items: {rendered: boolean}[]};
        return data.items.length === expectedCount && data.items.every((p) => p.rendered);
      },
      {timeout: 60_000},
    )
    .toBe(true);
  await expect(page.locator('.editor-spinner')).toHaveCount(0);
}

async function touchDrag(page: Page, x1: number, y1: number, x2: number, y2: number, steps = 8) {
  const cdp = await page.context().newCDPSession(page);
  try {
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchStart',
      touchPoints: [{x: x1, y: y1, id: 1}],
    });
    for (let s = 1; s <= steps; s++) {
      const t = s / steps;
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchMove',
        touchPoints: [{x: x1 + (x2 - x1) * t, y: y1 + (y2 - y1) * t, id: 1}],
      });
    }
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchEnd',
      touchPoints: [],
    });
  } finally {
    await cdp.detach();
  }
}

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
  await waitReviewRendered(page, 2);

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
      if (url === '/en/review/') {
        await page.getByRole('tab', {name: 'Colour'}).click();
        await page.getByText('Advanced', {exact: true}).click(); // collapsed by default
        await expect(page.getByLabel(/Black point/)).toBeVisible();
      }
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
        const {scrollWidth, clientWidth} = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          clientWidth: document.documentElement.clientWidth,
        }));
        expect(scrollWidth, `${width} ${lang} ${url}`).toBeLessThanOrEqual(clientWidth);
      }
    }
  }
});

test('review editor passes axe and layout checks at 390x844 and 1440x900, light and dark, EN and TR', async ({page}) => {
  await login(page);

  const checkOverflow = async (label: string, noVerticalScroll: boolean) => {
    const m = await page.evaluate(() => {
      const actions = document.querySelector('.editor-actions')?.getBoundingClientRect();
      const strip = document.querySelector('.editor-strip')?.getBoundingClientRect();
      return {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        scrollHeight: document.documentElement.scrollHeight,
        clientHeight: document.documentElement.clientHeight,
        bodyScrollHeight: document.body.scrollHeight,
        bodyClientHeight: document.body.clientHeight,
        actionsBottom: actions ? Math.round(actions.bottom) : 0,
        stripBottom: strip ? Math.round(strip.bottom) : 0,
      };
    });
    expect(m.scrollWidth, `${label} horizontal overflow`).toBeLessThanOrEqual(m.clientWidth);
    if (noVerticalScroll) {
      expect(m.scrollHeight, `${label} document vertical scroll`).toBeLessThanOrEqual(m.clientHeight);
      expect(m.bodyScrollHeight, `${label} body vertical overflow`).toBeLessThanOrEqual(m.bodyClientHeight);
      expect(m.actionsBottom, `${label} Ready bar clipped`).toBeLessThanOrEqual(m.clientHeight);
      expect(m.stripBottom, `${label} filmstrip clipped`).toBeLessThanOrEqual(m.clientHeight);
    }
  };

  for (const viewport of [
    {width: 390, height: 844},
    {width: 1440, height: 900},
  ]) {
    await page.setViewportSize(viewport);
    const desktop = viewport.width === 1440;
    for (const scheme of ['light', 'dark'] as const) {
      await page.emulateMedia({colorScheme: scheme});
      for (const lang of ['en', 'tr'] as const) {
        const L = REVIEW_LABELS[lang];
        const tag = `${viewport.width}x${viewport.height} ${scheme} ${lang}`;
        await page.goto(`/${lang}/review/`);
        await expect(page.getByRole('tablist')).toBeVisible();
        await expect(page.locator('.compare img').first()).toBeVisible();

        // Colour tab
        await page.getByRole('tab', {name: L.colour}).click();
        await expect(page.getByRole('tab', {name: L.colour})).toHaveAttribute('aria-selected', 'true');
        await checkOverflow(`${tag} colour`, desktop);
        await expectAccessible(page);

        // Details tab with map shown
        await page.getByRole('tab', {name: L.details}).click();
        await expect(page.getByRole('tab', {name: L.details})).toHaveAttribute('aria-selected', 'true');
        await expect(page.locator('.place-map .maplibregl-canvas')).toBeVisible({timeout: 15_000});
        await checkOverflow(`${tag} details`, desktop);
        await expectAccessible(page);

        // Faces tab
        await page.getByRole('tab', {name: L.faces}).click();
        await expect(page.getByRole('tab', {name: L.faces})).toHaveAttribute('aria-selected', 'true');
        await checkOverflow(`${tag} faces`, desktop);
        await expectAccessible(page);

        // Multi-select
        const strip = page.getByRole('region', {name: L.filmstrip});
        await strip.getByRole('button', {name: L.select, exact: true}).click();
        await strip.getByRole('button', {name: L.pick(1)}).click();
        await strip.getByRole('button', {name: L.pick(2)}).click();
        await expect(page.getByRole('tab', {name: L.colour})).toHaveAttribute('aria-disabled', 'true');
        await expect(page.locator('.place-map .maplibregl-canvas')).toBeVisible({timeout: 15_000});
        await checkOverflow(`${tag} multi`, false);
        await expectAccessible(page);
      }
    }
  }
});

// Review Focus 5: touch drag away from the compare handle leaves the divider where it was;
// a drag starting on the handle moves it.
test('review compare handle at 390px responds only to drags on the handle', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await login(page);
  await page.goto('/en/review/');
  await expect(page.getByRole('tablist')).toBeVisible();
  await page.getByRole('tab', {name: 'Colour'}).click();

  const compare = page.locator('.compare');
  const slider = page.getByRole('slider', {name: 'Compare original and processed'});
  await expect(compare).toBeVisible();
  await expect(slider).toBeVisible();
  await expect(slider).toHaveAttribute('aria-valuenow', '50');

  const box = await compare.boundingBox();
  const handle = await slider.boundingBox();
  expect(box).not.toBeNull();
  expect(handle).not.toBeNull();

  // Drag starting away from the handle (upper-right area, well outside the 30 px handle hit zone)
  const awayX = box!.x + box!.width * 0.85;
  const awayY = box!.y + box!.height * 0.2;
  await touchDrag(page, awayX, awayY, awayX - 70, awayY);
  await expect(slider).toHaveAttribute('aria-valuenow', '50');

  // Drag on the divider line away from the handle itself also leaves the divider still
  const hx = handle!.x + handle!.width / 2;
  const hy = handle!.y + handle!.height / 2;
  await touchDrag(page, hx, box!.y + box!.height - 10, hx + 60, box!.y + box!.height - 10);
  await expect(slider).toHaveAttribute('aria-valuenow', '50');

  // Drag starting on the handle itself moves the divider
  await touchDrag(page, hx, hy, hx + 60, hy);
  await expect
    .poll(async () => Number(await slider.getAttribute('aria-valuenow')))
    .toBeGreaterThan(55);
});

test('details date autosave preserves A→B→A order under delayed PATCH on navigation', async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await login(page);
  await page.goto('/en/review/');
  await expect(page.getByRole('tablist')).toBeVisible();
  await page.getByRole('tab', {name: 'Details'}).click();
  await expect(page.getByText('1 / 2')).toBeVisible();

  const list = (await (await page.request.get('/api/photos?status=review&limit=10')).json()) as {
    items: {id: string}[];
  };
  expect(list.items.length).toBeGreaterThanOrEqual(2);
  const firstId = list.items[0].id;

  await page.route('**/api/photos/*', async (route) => {
    if (route.request().method() === 'PATCH') {
      await new Promise((r) => setTimeout(r, 800));
    }
    await route.continue();
  });

  const dateInput = page.getByLabel('Date');
  await dateInput.fill('1975');
  await dateInput.blur();
  await dateInput.fill('1976');
  await dateInput.blur();
  await dateInput.fill('1975');
  await dateInput.blur();
  await page.getByRole('button', {name: 'Next'}).click();

  await expect(page.getByText('2 / 2')).toBeVisible({timeout: 15_000});
  const photoRes = await page.request.get(`/api/photos/${firstId}`);
  expect(photoRes.ok()).toBe(true);
  const photo1 = (await photoRes.json()) as {date: {text: string | null}};
  expect(photo1.date.text).toBe('1975');
});

test('details date typed on photo 1 and Ctrl+Enter at once saves to photo 1 only', async ({page}) => {
  await login(page);
  await page.goto('/en/review/');
  await expect(page.getByRole('tablist')).toBeVisible();
  await page.getByRole('tab', {name: 'Details'}).click();
  await expect(page.getByText('1 / 2')).toBeVisible();

  const list = (await (await page.request.get('/api/photos?status=review&limit=10')).json()) as {
    items: {id: string}[];
  };
  expect(list.items.length).toBeGreaterThanOrEqual(2);
  const [firstId, secondId] = [list.items[0].id, list.items[1].id];

  await page.route('**/api/photos/*', async (route) => {
    if (route.request().method() === 'PATCH') {
      await new Promise((r) => setTimeout(r, 800));
    }
    await route.continue();
  });

  const dateInput = page.getByLabel('Date');
  await dateInput.fill('1982');
  await page.keyboard.press('Control+Enter');

  await expect(page.getByText('1 / 1')).toBeVisible({timeout: 15_000});
  await expect(dateInput).toHaveValue('');

  const p1 = (await (await page.request.get(`/api/photos/${firstId}`)).json()) as {
    status: string;
    date: {text: string | null};
  };
  const p2 = (await (await page.request.get(`/api/photos/${secondId}`)).json()) as {
    status: string;
    date: {text: string | null};
  };
  expect(p1.status).toBe('ready');
  expect(p1.date.text).toBe('1982');
  expect(p2.date.text).toBeNull();
});
