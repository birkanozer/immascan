import {join} from 'node:path';
import {expect, type Page, test} from '@playwright/test';
import {expectAccessible} from './axe';

// the host's real LAN scanners (mDNS) must not show up in tests or screenshots
test.beforeEach(({page}) => page.route('**/api/scanners/discovered', (r) => r.fulfill({json: []})));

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
    advanced: 'Advanced',
  },
  tr: {
    colour: 'Renk',
    details: 'Ayrıntılar',
    faces: 'Yüzler',
    filmstrip: 'Fotoğraflar',
    select: 'Seç',
    done: 'Bitti',
    pick: (n: number) => `${n}. fotoğrafı seç`,
    advanced: 'Gelişmiş',
  },
} as const;

const COMPARE_LABELS = {
  en: {
    colour: 'Colour',
    viewer: 'Photo',
    bar: 'Compare controls',
    sourceLabel: 'Left side to compare',
    sourceOriginal: 'Original',
    sourcePinned: 'Pinned A',
    sourceBefore: 'Before last change',
    pin: 'Pin as A',
    pinUpdate: 'Update A',
    alternate: 'Alternate',
    now: 'Now',
    slotA: 'A',
    slotBefore: 'Before',
    off: 'Off',
    on: 'On',
    diffTitle: 'Differing settings',
    settingStrength: 'Strength',
    previewLoading: 'Updating preview…',
    colourOn: 'Restore colour',
    preset: 'Preset',
    presetFaded: 'Faded colour',
    presetSepia: 'Sepia',
    keepTone: "Keep the print's tone",
    clahe: 'Local contrast',
    side: (slot: string, name: string) => `${slot} · ${name}`,
    pair: (from: string, to: string) => `${from} → ${to}`,
    diffChip: (side: string, count: number) =>
      `${side}: +${count} ${count === 1 ? 'more differing setting' : 'more differing settings'}`,
  },
  tr: {
    colour: 'Renk',
    viewer: 'Fotoğraf',
    bar: 'Karşılaştırma kontrolleri',
    sourceLabel: 'Karşılaştırılacak sol taraf',
    sourceOriginal: 'Orijinal',
    sourcePinned: 'Sabitlenen A',
    sourceBefore: 'Son değişiklikten önce',
    pin: 'A olarak sabitle',
    pinUpdate: "A'yı güncelle",
    alternate: 'Sırayla göster',
    now: 'Şimdi',
    slotA: 'A',
    slotBefore: 'Önce',
    off: 'Kapalı',
    on: 'Açık',
    diffTitle: 'Farklı ayarlar',
    settingStrength: 'Güç',
    previewLoading: 'Önizleme güncelleniyor…',
    colourOn: 'Rengi onar',
    preset: 'Hazır ayar',
    presetFaded: 'Solmuş renk',
    presetSepia: 'Sepya',
    keepTone: 'Baskının tonunu koru',
    clahe: 'Yerel kontrast',
    side: (slot: string, name: string) => `${slot} · ${name}`,
    pair: (from: string, to: string) => `${from} → ${to}`,
    diffChip: (side: string, count: number) => `${side}: +${count} farklı ayar daha`,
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
  test.slow(); // about 85 page loads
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
  // newest first: the first Import row is this import (flow.spec's older imports are done already)
  await expect(page.getByRole('row', {name: /^Import /}).first()).toContainText('Done', {timeout: 60_000});
  await page.getByRole('link', {name: 'Scan', exact: true}).click();
  await expect(page.getByRole('link', {name: 'Split', exact: true})).toHaveCount(3, {timeout: 30_000}); // newest first; flow.spec made two
  await page.getByRole('link', {name: 'Split', exact: true}).first().click();
  await expect(page.getByText('Photo 2').first()).toBeVisible({timeout: 60_000});
  const split = page.url();
  await page.getByRole('button', {name: 'Accept → Review'}).click();
  await expect(page.getByText('1 / 2')).toBeVisible({timeout: 60_000});
  await waitReviewRendered(page, 2);

  // offline map regions: a country fills the corners
  await page.goto('/en/settings/places/#maps');
  await page.getByLabel('Choose a country').selectOption({label: 'Germany'});
  await expect(page.getByLabel('West (longitude)')).toHaveValue(/5\.86/);
  await expect(page.getByRole('textbox', {name: 'Name', exact: true})).toHaveValue('Germany');
  await expect(page.getByLabel('Choose a country')).toHaveValue('DE'); // the pick stays shown

  const screens = [split, '/en/scan/', '/en/discs/', '/en/review/', '/en/people/', '/en/export/', '/en/jobs/', '/en/settings/', '/en/settings/scanners/', '/en/settings/places/', '/en/settings/drivers/', '/en/settings/disc-readers/', '/en/albums/', '/en/gallery/'];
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

        // m24: with Advanced open and the panel scrolled to its end, the photo and its compare bar
        // stay in view (phone: pinned above the Ready bar; desktop: the panel scrolls on its own)
        await page.getByText(L.advanced, {exact: true}).click();
        // the sliders come after /colour/auto answers: measure only once they are there
        await expect(page.locator('.editor-tabpanel:not([hidden]) details[open] input[type=range]')).toHaveCount(10);
        await expect
          .poll(() =>
            page.evaluate(() => {
              window.scrollTo(0, document.documentElement.scrollHeight);
              const panel = document.querySelector('.editor-tabpanel:not([hidden])');
              if (panel) panel.scrollTop = panel.scrollHeight;
              const rect = (sel: string) => document.querySelector(sel)!.getBoundingClientRect();
              const bar = document.querySelector('.editor-actions')!.getBoundingClientRect();
              const limit = getComputedStyle(document.querySelector('.editor-actions')!).position === 'fixed' ? bar.top : innerHeight;
              const controls = document.querySelectorAll('.editor-tabpanel:not([hidden]) :is(input, button)');
              const last = controls[controls.length - 1].getBoundingClientRect();
              const inView = (r: DOMRect) => r.top >= 0 && r.bottom <= limit + 0.5;
              return {photo: inView(rect('.compare')) && rect('.compare').height > 150, compareBar: inView(rect('.compare-bar')), panelEnd: last.bottom <= limit + 0.5};
            }),
          )
          .toEqual({photo: true, compareBar: true, panelEnd: true});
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

// m32: on phones the settings under the pinned photo get the larger share. With A pinned (so both
// side labels carry a +N chip) and the panel scrolled, the room between the tool row and the Ready
// bar is at least `floor` of the height (m31 left 32 / 29 / 31 / 27 %; 430x740 is a Pro Max with
// the browser's bars), the photo stays pinned in view, and the side labels sit on the photo.
test('review on phones leaves the settings most of the room under the pinned photo', async ({page}) => {
  await login(page);
  const list = (await (await page.request.get('/api/photos?status=review&limit=10')).json()) as {items: {id: string}[]};
  const reset = await page.request.patch(`/api/photos/${list.items[0].id}`, {
    headers: {'X-ImmaScan': '1'},
    data: {colour: {enabled: true, strength: 100, clahe: false, preset: 'faded', keep_tone: null, advanced: {}}},
  });
  expect(reset.ok()).toBe(true);
  for (const [width, height, floor, lang] of [
    [430, 932, 0.45, 'tr'],
    [430, 740, 0.42, 'en'],
    [390, 844, 0.44, 'en'],
    [375, 667, 0.42, 'tr'],
  ] as const) {
    const L = COMPARE_LABELS[lang];
    const tag = `${width}x${height} ${lang}`;
    await page.setViewportSize({width, height});
    await page.emulateMedia({colorScheme: width === 430 ? 'dark' : 'light'});
    await page.goto(`/${lang}/review/`);
    await page.getByRole('tab', {name: L.colour}).click();
    const compareBar = page.getByRole('group', {name: L.bar});
    const pin = compareBar.getByRole('button', {name: L.pin, exact: true});
    await expect(pin).toBeVisible();
    await page.waitForTimeout(550); // LOOK_REST_MS
    await pin.click();
    await page.getByRole('checkbox', {name: L.keepTone}).click();
    await expect(page.locator('.compare-side.is-right .compare-diff-chip')).toBeVisible();
    await expect(page.locator('.compare-side.is-left .compare-diff-chip')).toHaveCount(0); // A's label never changes
    await page.getByText(REVIEW_LABELS[lang].advanced, {exact: true}).click();
    await expect(page.locator('.editor-tabpanel:not([hidden]) details[open] input[type=range]')).toHaveCount(10);
    const m = await page.evaluate(() => {
      window.scrollTo(0, document.documentElement.scrollHeight);
      const rect = (sel: string) => document.querySelector(sel)!.getBoundingClientRect();
      const [tabs, bar, photo, frame, label, chip] = ['.editor-tablist', '.editor-actions', '.compare', '.compare-frame', '.compare-side.is-left', '.compare-diff-chip'].map(rect);
      return {
        room: (bar.top - tabs.bottom) / innerHeight,
        photoInView: photo.top >= 0 && photo.bottom <= tabs.top + 0.5 && photo.height > 150,
        labelOnPhoto: label.top >= frame.top && label.bottom <= frame.bottom + 0.5,
        // the chip fills the fixed-height pill; its ::after keeps a 44px touch target around it
        chip: [chip.top + chip.height / 2 - 21, chip.top + chip.height / 2 + 21].every(
          (y) => document.elementFromPoint(chip.left + chip.width / 2, y) === document.querySelector('.compare-diff-chip'),
        ),
        pillsEven: Math.abs(label.height - rect('.compare-side.is-right').height) < 0.5,
      };
    });
    expect(m.room, `${tag} settings room`).toBeGreaterThanOrEqual(floor);
    expect(m.photoInView, `${tag} photo pinned in view`).toBe(true);
    expect(m.labelOnPhoto, `${tag} side label on the photo`).toBe(true);
    expect(m.chip, `${tag} +N touch target`).toBe(true);
    expect(m.pillsEven, `${tag} the +N count does not grow its pill`).toBe(true);
    if (width === 375 || height === 740) {
      // warnings on the photo are short pills in one corner: under 15 % of the photo; a tap opens the
      // whole text with its action, Escape closes it and gives the focus back
      const cover = await page.evaluate(() => {
        const photo = document.querySelector('.compare')!.getBoundingClientRect();
        const pills = [...document.querySelectorAll('.editor-overlay-chips .chip')].map((e) => e.getBoundingClientRect());
        return {n: pills.length, share: pills.reduce((a, r) => a + r.width * r.height, 0) / (photo.width * photo.height)};
      });
      expect(cover.n, `${tag} warning pills`).toBeGreaterThan(0);
      expect(cover.share, `${tag} warning pills cover`).toBeLessThan(0.15);
      const toggle = page.locator('.overlay-badge-toggle').first();
      expect((await toggle.evaluate((e) => getComputedStyle(e, '::after').height)).replace('px', ''), `${tag} pill touch target`).toMatch(/^(4[4-9]|[5-9]\d)/);
      await toggle.click();
      await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      await expect(page.locator('.overlay-badge.open .overlay-badge-body')).toBeVisible();
      await expectAccessible(page);
      await page.keyboard.press('Escape');
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await expect(toggle).toBeFocused();
    }
    await expectAccessible(page);
  }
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

test('gallery shows thousands of photos in parts', async ({page}) => {
  await login(page);
  const items = Array.from({length: 5000}, (_, n) => ({id: `p${n}`, status: 'ready', album_id: null, rotation: 0, updated_at: 'x'}));
  await page.route('**/api/photos?status=ready&status=exported**', (r) => r.fulfill({json: {items, next_cursor: null}}));
  await page.route('**/api/photos/*/image**', (r) => r.fulfill({status: 404}));
  await page.goto('/en/gallery/');
  const photos = page.getByRole('button', {name: /^Open photo \d+ large$/});
  await expect(photos).toHaveCount(200);
  await page.getByRole('button', {name: 'Load more'}).click();
  await expect(photos).toHaveCount(400);
});

// Review Focus 4: old /settings/platform bookmark lands on /settings/drivers in the same locale,
// and the merged page passes axe at 390 and 1440 px.
test('settings/platform redirects to settings/drivers in EN and TR and passes axe at 390 and 1440px', async ({page}) => {
  await login(page);
  const cases = [
    {
      lang: 'en',
      title: 'Drivers & platform',
      nav: 'Settings',
      tabs: ['General', 'Scanners', 'Drivers & platform', 'Disc readers', 'Places & maps'],
    },
    {
      lang: 'tr',
      title: 'Sürücüler ve platform',
      nav: 'Ayarlar',
      tabs: ['Genel', 'Tarayıcılar', 'Sürücüler ve platform', 'Disk okuyucular', 'Yerler ve haritalar'],
    },
  ] as const;

  for (const {lang, title, nav, tabs} of cases) {
    await page.goto(`/${lang}/settings/platform/`);
    await expect(page).toHaveURL(new RegExp(`/${lang}/settings/drivers/?$`));
    await expect(page.getByRole('heading', {level: 1, name: title})).toBeVisible();
    await expect(page.locator('[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
    const subnav = page.getByRole('navigation', {name: nav});
    await expect(subnav.getByRole('link')).toHaveText([...tabs]);
    await expect(subnav.getByRole('link', {name: title})).toHaveAttribute('aria-current', 'page');
  }

  for (const viewport of [
    {width: 390, height: 844},
    {width: 1440, height: 900},
  ]) {
    await page.setViewportSize(viewport);
    for (const scheme of ['light', 'dark'] as const) {
      await page.emulateMedia({colorScheme: scheme});
      for (const {lang, title} of cases) {
        await page.goto(`/${lang}/settings/drivers/`);
        await expect(page.getByRole('heading', {level: 1, name: title})).toBeVisible();
        await expect(page.locator('[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
        await expect(page.locator('dl')).toBeVisible();
        await expect(page.locator('.dropzone')).toBeVisible();
        await expectAccessible(page);
      }
    }
  }
});

// Review Focus 4: old /settings/maps bookmark lands on /settings/places#maps in the same locale
// with the maps section in view, and the merged page passes axe at 390 and 1440 px.
test('settings/maps redirects to settings/places#maps in EN and TR and passes axe at 390 and 1440px', async ({
  page,
  browser,
  baseURL,
}) => {
  await login(page);
  const cases = [
    {lang: 'en', title: 'Places & maps', nav: 'Settings', mapsHeading: 'Offline regions'},
    {lang: 'tr', title: 'Yerler ve haritalar', nav: 'Ayarlar', mapsHeading: 'Çevrimdışı bölgeler'},
  ] as const;

  for (const {lang, title, nav, mapsHeading} of cases) {
    await page.goto(`/${lang}/settings/maps/`);
    await expect(page).toHaveURL(new RegExp(`/${lang}/settings/places/?#maps$`));
    await expect(page.getByRole('heading', {level: 1, name: title})).toBeVisible();
    await expect(page.locator('[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
    await page.waitForLoadState('networkidle');
    const heading = page.getByRole('heading', {level: 2, name: mapsHeading});
    await expect(page.locator('#maps')).toBeInViewport();
    await expect(heading).toBeInViewport();
    await expect
      .poll(async () => {
        const top = await heading.evaluate((el) => el.getBoundingClientRect().top);
        return top >= 0 && top <= 100;
      })
      .toBe(true);
    const subnav = page.getByRole('navigation', {name: nav});
    await expect(subnav.getByRole('link', {name: title})).toHaveAttribute('aria-current', 'page');
  }

  // Fallback "Moved to" links work even with JavaScript disabled
  const noJs = await browser.newContext({baseURL, javaScriptEnabled: false});
  try {
    const p = await noJs.newPage();
    await p.goto('/en/settings/platform/');
    await expect(p.getByRole('link', {name: 'Drivers & platform'})).toHaveAttribute(
      'href',
      /^\/en\/settings\/drivers\/?$/,
    );
    await p.goto('/en/settings/maps/');
    await expect(p.getByRole('link', {name: 'Places & maps'})).toHaveAttribute(
      'href',
      /^\/en\/settings\/places\/?#maps$/,
    );
  } finally {
    await noJs.close();
  }

  // Opening #online ("Switch online tiles off") lands on the Online section without mounting MapView
  await page.goto('/en/settings/places/#online');
  await expect(page.getByRole('heading', {level: 1, name: 'Places & maps'})).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('#online')).toBeInViewport();
  await expect(page.locator('#maps [role="application"]')).toHaveCount(0);

  for (const viewport of [
    {width: 390, height: 844},
    {width: 1440, height: 900},
  ]) {
    await page.setViewportSize(viewport);
    for (const scheme of ['light', 'dark'] as const) {
      await page.emulateMedia({colorScheme: scheme});
      for (const {lang, title, mapsHeading} of cases) {
        await page.goto(`/${lang}/settings/places/`);
        await expect(page.getByRole('heading', {level: 1, name: title})).toBeVisible();
        await expect(page.getByRole('heading', {level: 2, name: mapsHeading})).toBeVisible();
        await expect(page.locator('[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
        await expectAccessible(page);
      }
    }
  }
});

// Review Focus 5: all four settings pages pass axe at 390 and 1440 px, light and dark, EN and TR;
// no horizontal overflow at 390 px (including an open tooltip with long Turkish help); help is an (i)
// tooltip only (m27): no hint lines, each tooltip describes its field, opens on focus, hover and tap,
// Escape closes it, and axe runs with one open.
test('all four settings pages pass axe, fit 390px without overflow, and wire help tooltips', async ({page}) => {
  test.setTimeout(600_000); // 32 page visits with axe: over 5 minutes on a busy host
  await login(page);

  const locales = [
    {
      lang: 'en',
      pages: [
        {path: 'settings/', heading: 'Settings', hasHints: true},
        {path: 'settings/scanners/', heading: 'Scanners', hasHints: false},
        {path: 'settings/drivers/', heading: 'Drivers & platform', hasHints: true},
        {path: 'settings/places/', heading: 'Places & maps', hasHints: true},
      ],
      zoomLabel: 'Detail level (zoom)',
      zoomHint: 'Each extra level roughly doubles the size. Around 12 shows streets.',
    },
    {
      lang: 'tr',
      pages: [
        {path: 'settings/', heading: 'Ayarlar', hasHints: true},
        {path: 'settings/scanners/', heading: 'Tarayıcılar', hasHints: false},
        {path: 'settings/drivers/', heading: 'Sürücüler ve platform', hasHints: true},
        {path: 'settings/places/', heading: 'Yerler ve haritalar', hasHints: true},
      ],
      zoomLabel: 'Ayrıntı düzeyi (yakınlaştırma)',
      zoomHint: 'Her ek düzey boyutu yaklaşık iki katına çıkarır. 12 civarı sokakları gösterir.',
    },
  ] as const;

  for (const {lang, zoomLabel, zoomHint} of locales) {
    await page.goto(`/${lang}/settings/places/`);
    await expect(page.locator('[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
    await expect(page.getByLabel(zoomLabel, {exact: true})).toHaveAccessibleDescription(zoomHint);
  }

  for (const viewport of [
    {width: 390, height: 844},
    {width: 1440, height: 900},
  ]) {
    await page.setViewportSize(viewport);
    for (const scheme of ['light', 'dark'] as const) {
      await page.emulateMedia({colorScheme: scheme});
      for (const {lang, pages} of locales) {
        for (const {path, heading, hasHints} of pages) {
          const tag = `${viewport.width}x${viewport.height} ${scheme} ${lang} /${lang}/${path}`;
          await page.goto(`/${lang}/${path}`);
          await expect(page.getByRole('heading', {level: 1, name: heading})).toBeVisible();
          await expect(page.locator('[aria-busy="true"]')).toHaveCount(0, {timeout: 30_000});
          await page.waitForLoadState('networkidle');
          await expect(page.locator('.hint'), `${tag} hint lines`).toHaveCount(0);
          const tips = page.locator('[role="tooltip"]');
          if (hasHints) await expect(page.locator('.help-btn').first()).toBeVisible();
          // each tooltip describes a field (or section) besides its own (i) button
          const unlinked = await page.evaluate(() => {
            const described = new Set(
              Array.from(document.querySelectorAll('[aria-describedby]:not(.help-btn)')).flatMap((el) =>
                (el.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean),
              ),
            );
            return Array.from(document.querySelectorAll('[role="tooltip"][id]'))
              .filter((el) => !described.has(el.id))
              .map((el) => el.textContent?.slice(0, 40));
          });
          expect(unlinked, `${tag} tooltips describing no field`).toEqual([]);
          if (hasHints) {
            const btn = page.locator('.help-btn').filter({visible: true}).last(); // the last: nearest the page end, worst case for overflow
            await btn.focus();
            await expect(tips.filter({visible: true}), `${tag} tooltip on focus`).toHaveCount(1);
            await page.keyboard.press('Escape');
            await expect(tips.filter({visible: true}), `${tag} Escape closes`).toHaveCount(0);
            await btn.blur();
            await btn.hover();
            await expect(tips.filter({visible: true}), `${tag} tooltip on hover`).toHaveCount(1);
            await page.mouse.move(0, 0);
            await expect(tips.filter({visible: true}), `${tag} tooltip closes on leave`).toHaveCount(0);
            await btn.click(); // a tap: stays open until a tap elsewhere
            await expect(tips.filter({visible: true}), `${tag} tooltip on tap`).toHaveCount(1);
          }
          if (viewport.width === 390) {
            const {scrollWidth, clientWidth, overflowing} = await page.evaluate(() => {
              const cw = document.documentElement.clientWidth;
              const bad = Array.from(document.querySelectorAll('[role="tooltip"]:not([hidden])'))
                .filter((el) => el.getBoundingClientRect().right > cw + 1 || el.getBoundingClientRect().left < -1)
                .map((el) => el.textContent?.slice(0, 40) ?? '');
              return {scrollWidth: document.documentElement.scrollWidth, clientWidth: cw, overflowing: bad};
            });
            expect(scrollWidth, `${tag} horizontal overflow`).toBeLessThanOrEqual(clientWidth);
            expect(overflowing, `${tag} overflowing tooltip`).toEqual([]);
          }
          await expectAccessible(page); // with the tooltip open
        }
      }
    }
  }
});

// m23 compare bar: left sources, Pin A + +N diff popover (Escape focus return), Alternate swap
// (including reducedMotion: 'reduce'), local-contrast preview JPEG, axe and 390 px overflow.
// m27: the theme switch (Settings > General) overrides the OS scheme, before paint after a reload,
// for our CSS, the PrimeReact theme and the logo; "Same as this device" follows the OS live again.
test('theme switch forces dark or light over the OS scheme and survives a reload', async ({page}) => {
  await login(page);
  const look = () =>
    page.evaluate(() => ({
      bg: getComputedStyle(document.body).backgroundColor,
      prime: getComputedStyle(document.documentElement).getPropertyValue('--text-color').trim(),
      logo: Array.from(document.querySelectorAll<HTMLImageElement>('header img'))
        .filter((i) => i.offsetParent !== null)
        .map((i) => i.src.split('/').pop()),
    }));
  const DARK = {bg: 'rgb(27, 27, 51)', prime: '#ffffffde', logo: ['lockup-on-dark.svg']};
  const LIGHT = {bg: 'rgb(250, 248, 255)', prime: '#4b5563', logo: ['lockup-on-light.svg']};
  await page.emulateMedia({colorScheme: 'light'});
  await page.goto('/en/settings/');
  const theme = page.getByLabel('Colour theme');
  await theme.selectOption('dark');
  await expect.poll(look).toEqual(DARK);
  await page.reload();
  await expect(theme).toHaveValue('dark');
  await expect.poll(look).toEqual(DARK);
  await expectAccessible(page);
  await page.getByRole('button', {name: 'Delete all face data'}).click(); // a PrimeReact dialog in the forced theme
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('button', {name: 'Cancel'})).toHaveCSS('color', 'rgb(236, 230, 255)'); // brand text, not lara-dark's
  await dialog.getByRole('button', {name: 'Cancel'}).click();
  await expect(dialog).toBeHidden();
  await page.emulateMedia({colorScheme: 'dark'});
  await theme.selectOption('light');
  await expect.poll(look).toEqual(LIGHT);
  await expect(page.getByRole('button', {name: 'Delete all face data'})).toHaveCSS('color', 'rgb(185, 28, 28)');
  await expectAccessible(page);
  await theme.selectOption('system');
  await expect.poll(look).toEqual(DARK);
  await page.emulateMedia({colorScheme: 'light'});
  await expect.poll(look).toEqual(LIGHT);
});

test('review compare bar covers sources, diff popover, alternate, local contrast, axe and 390px overflow', async ({
  page,
}) => {
  await login(page);

  const list = (await (await page.request.get('/api/photos?status=review&limit=10')).json()) as {
    items: {id: string}[];
  };
  expect(list.items.length).toBeGreaterThanOrEqual(1);
  const photoId = list.items[0].id;

  const assertNoHorizontalOverflow = async (label: string) => {
    const {scrollWidth, clientWidth} = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    expect(scrollWidth, `${label} horizontal overflow`).toBeLessThanOrEqual(clientWidth);
  };

  try {
    for (const viewport of [
      {width: 390, height: 844},
      {width: 1440, height: 900},
    ]) {
      await page.setViewportSize(viewport);
      for (const scheme of ['light', 'dark'] as const) {
        for (const lang of ['en', 'tr'] as const) {
          const L = COMPARE_LABELS[lang];
          const tag = `${viewport.width}x${viewport.height} ${scheme} ${lang}`;
          await page.emulateMedia({colorScheme: scheme, reducedMotion: 'no-preference'});

          // Reset the photo to Faded (no local contrast) so every iteration starts identically.
          const resetRes = await page.request.patch(`/api/photos/${photoId}`, {
            headers: {'X-ImmaScan': '1'},
            data: {
              colour: {
                enabled: true,
                strength: 100,
                clahe: false,
                preset: 'faded',
                keep_tone: null,
                advanced: {},
              },
            },
          });
          expect(resetRes.ok(), `${tag} reset photo`).toBe(true);

          await page.goto(`/${lang}/review/`);
          await expect(page.getByRole('tablist')).toBeVisible();
          await page.getByRole('tab', {name: L.colour}).click();
          await expect(page.getByRole('tab', {name: L.colour})).toHaveAttribute('aria-selected', 'true');

          const viewer = page.getByRole('group', {name: L.viewer});
          const compareBar = page.getByRole('group', {name: L.bar});
          const sources = page.getByRole('group', {name: L.sourceLabel});
          const originalBtn = sources.getByRole('button', {name: L.sourceOriginal, exact: true});
          const pinnedBtn = sources.getByRole('button', {name: L.sourcePinned, exact: true});
          const beforeBtn = sources.getByRole('button', {name: L.sourceBefore, exact: true});
          const presets = page.getByRole('group', {name: L.preset});
          const fadedBtn = presets.getByRole('button', {name: L.presetFaded, exact: true});
          const sepiaBtn = presets.getByRole('button', {name: L.presetSepia, exact: true});

          await expect(compareBar).toBeVisible();
          await expect(page.getByRole('checkbox', {name: L.colourOn})).toBeChecked();
          await expect(fadedBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(originalBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(page.getByTitle(L.sourceOriginal, {exact: true})).toHaveText(L.sourceOriginal);
          await expect(viewer.getByRole('img', {name: L.sourceOriginal})).toBeVisible();

          // Wait past LOOK_REST_MS (400 ms) so "Before last change" records the initial look.
          await page.waitForTimeout(550);

          // Pin A, switch preset to Sepia (also flips default tone keeping), check +N chip & popover.
          const pinnedLeftLabel = L.side(L.slotA, L.presetFaded);
          const beforeLeftLabel = L.side(L.slotBefore, L.presetFaded);
          const rightLabel = L.side(L.now, L.presetSepia);

          await compareBar.getByRole('button', {name: L.pin, exact: true}).click();
          await expect(pinnedBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(page.getByTitle(pinnedLeftLabel, {exact: true})).toHaveText(pinnedLeftLabel);
          const labelRow = () => page.locator('.compare-labels').evaluate((e) => e.getBoundingClientRect().height);
          const rowHeight = await labelRow();

          // a held preset shows on the photo ("Now" label) and is not applied when released
          const nowFaded = L.side(L.now, L.presetFaded);
          // on a phone's width the page still settles after hover() scrolled it; a button that moves off
          // the pointer ends the press, so press again
          await expect(async () => {
            await sepiaBtn.hover();
            await page.mouse.down();
            try {
              await expect(page.getByTitle(rightLabel, {exact: true})).toHaveText(rightLabel, {timeout: 2000});
            } catch (e) {
              await page.mouse.move(0, 0); // off the button first: this release is no tap
              await page.mouse.up();
              throw e;
            }
          }).toPass({timeout: 30_000});
          await page.mouse.up();
          await expect(page.getByTitle(nowFaded, {exact: true})).toHaveText(nowFaded);
          await expect(fadedBtn).toHaveAttribute('aria-pressed', 'true');
          await page.waitForTimeout(550); // a peek never rests: "Before last change" stays unset
          await expect(beforeBtn).toBeDisabled();

          await sepiaBtn.click();
          await expect(sepiaBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(page.getByTitle(rightLabel, {exact: true})).toHaveText(rightLabel);
          await expect(beforeBtn).toBeEnabled();

          const diffChip = page.getByRole('button', {name: L.diffChip(L.now, 1), exact: true});
          await expect(diffChip).toBeVisible();
          await expect(diffChip).toHaveText('+1');
          expect(await labelRow(), 'the +N chip does not grow the label row').toBe(rowHeight);
          await diffChip.click();
          await expect(diffChip).toHaveAttribute('aria-expanded', 'true');

          const popover = page.getByRole('region', {name: L.diffTitle});
          await expect(popover).toBeVisible();
          await expect(popover.getByRole('term')).toHaveText([L.preset, L.keepTone]);
          await expect(popover.getByRole('definition')).toHaveText([
            L.pair(L.presetFaded, L.presetSepia),
            L.pair(L.off, L.on),
          ]);
          await expect(popover).not.toContainText(L.clahe);
          await expect(popover).not.toContainText(L.settingStrength);
          if (viewport.width === 390) await assertNoHorizontalOverflow(`${tag} popover`);

          await page.keyboard.press('Escape');
          await expect(popover).toHaveCount(0);
          await expect(diffChip).toHaveAttribute('aria-expanded', 'false');
          await expect(diffChip).toBeFocused();

          // Pick each left source (Before last change / Original / Pinned A) and verify the left label changes.
          await beforeBtn.click();
          await expect(beforeBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(page.getByTitle(beforeLeftLabel, {exact: true})).toHaveText(beforeLeftLabel);
          await expect(viewer.getByRole('img', {name: beforeLeftLabel})).toBeVisible();

          await originalBtn.click();
          await expect(originalBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(page.getByTitle(L.sourceOriginal, {exact: true})).toHaveText(L.sourceOriginal);
          await expect(viewer.getByRole('img', {name: L.sourceOriginal})).toBeVisible();

          await pinnedBtn.click();
          await expect(pinnedBtn).toHaveAttribute('aria-pressed', 'true');
          await expect(page.getByTitle(pinnedLeftLabel, {exact: true})).toHaveText(pinnedLeftLabel);
          await expect(viewer.getByRole('img', {name: pinnedLeftLabel})).toBeVisible();

          // Alternate swaps the left/right layers within 3.5 s; reducedMotion removes the transition.
          const readRightLayer = () =>
            viewer.getByRole('img', {name: rightLabel}).evaluate((el) => {
              const layer = el.parentElement;
              if (!layer) return null;
              const cs = getComputedStyle(layer);
              return {
                inlineOpacity: layer.style.opacity,
                opacity: cs.opacity,
                transitionProperty: cs.transitionProperty,
                transitionDuration: cs.transitionDuration,
              };
            });

          const alternateBtn = compareBar.getByRole('button', {name: L.alternate, exact: true});
          await alternateBtn.click();
          await expect(alternateBtn).toHaveAttribute('aria-pressed', 'true');
          await expect.poll(async () => (await readRightLayer())?.inlineOpacity).toBe('0');
          await expect.poll(async () => (await readRightLayer())?.transitionDuration).toBe('0.4s');
          await expect
            .poll(async () => (await readRightLayer())?.inlineOpacity, {timeout: 3500})
            .toBe('1');
          await alternateBtn.click();
          await expect(alternateBtn).toHaveAttribute('aria-pressed', 'false');

          await page.emulateMedia({colorScheme: scheme, reducedMotion: 'reduce'});
          await alternateBtn.click();
          await expect(alternateBtn).toHaveAttribute('aria-pressed', 'true');
          await expect.poll(readRightLayer).toEqual({
            inlineOpacity: '0',
            opacity: '0',
            transitionProperty: 'none',
            transitionDuration: '0s',
          });
          await expect
            .poll(readRightLayer, {timeout: 3500})
            .toEqual({
              inlineOpacity: '1',
              opacity: '1',
              transitionProperty: 'none',
              transitionDuration: '0s',
            });
          await alternateBtn.click();
          await expect(alternateBtn).toHaveAttribute('aria-pressed', 'false');
          await page.emulateMedia({colorScheme: scheme, reducedMotion: 'no-preference'});

          // Local contrast pinned as A (leftNeedsPreview) triggers POST /colour/preview returning image/jpeg.
          const clahe = page.getByRole('checkbox', {name: L.clahe});
          await expect(clahe).not.toBeChecked();
          const previewResponse = page.waitForResponse(
            (res) =>
              res.request().method() === 'POST' &&
              /\/api\/photos\/[^/]+\/colour\/preview$/.test(new URL(res.url()).pathname),
          );
          const claheOnPatch = page.waitForResponse(
            (res) =>
              res.request().method() === 'PATCH' &&
              new URL(res.url()).pathname === `/api/photos/${photoId}`,
          );
          await clahe.check();
          expect((await claheOnPatch).ok(), `${tag} clahe on`).toBe(true);
          await expect(clahe).toBeChecked();
          await compareBar.getByRole('button', {name: L.pinUpdate, exact: true}).click();
          const pinnedClaheLabel = L.side(L.slotA, L.presetSepia);
          await expect(page.getByTitle(pinnedClaheLabel, {exact: true})).toHaveText(pinnedClaheLabel);
          const claheOffPatch = page.waitForResponse(
            (res) =>
              res.request().method() === 'PATCH' &&
              new URL(res.url()).pathname === `/api/photos/${photoId}`,
          );
          await clahe.uncheck();
          expect((await claheOffPatch).ok(), `${tag} clahe off`).toBe(true);
          await expect(clahe).not.toBeChecked();
          await pinnedBtn.click();
          await expect(pinnedBtn).toHaveAttribute('aria-pressed', 'true');
          const res = await previewResponse;
          expect(res.status(), `${tag} preview status`).toBe(200);
          expect(res.headers()['content-type'] ?? '', `${tag} preview content-type`).toMatch(/^image\/jpeg\b/i);
          await expect(page.getByText(L.previewLoading)).toHaveCount(0);

          // Accessibility check on the compare view and no horizontal overflow at 390 px.
          if (viewport.width === 390) await assertNoHorizontalOverflow(`${tag} compare`);
          await expectAccessible(page);
        }
      }
    }
  } finally {
    await page.emulateMedia({reducedMotion: 'no-preference'});
  }
});
