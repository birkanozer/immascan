# apps/web

Next.js 16 static export (`output: 'export'`, `trailingSlash: true`) on Bun, React 19, next-intl (EN/TR, `localePrefix: always`), PrimeReact 10.9.9 (pinned: MIT), TanStack Query. Read `AGENTS.md` first: this Next.js differs from older versions, check `node_modules/next/dist/docs/`.

## Commands (in `apps/web`)

- `bun install`, `bun run dev` (proxies `/api` to `IMMASCAN_API`, default `http://localhost:8470`), `bun run build` (writes `out/`, served by the API in the image).
- Gate parts: `bun run lint`, `bun run typecheck`, `bun test`.

## Conventions

- Static export only: no server components that need a runtime, no route handlers, no middleware, no rewrites outside dev. The `[locale]` layout provides `generateStaticParams`; keep new pages under it.
- Strings: English source in `messages/en.json`, Turkish in `messages/tr.json`; a test requires identical keys and no empty values. API errors arrive as codes and map through `src/lib/errors.ts`.
- Navigation uses `@/i18n/navigation` (locale-aware links); URLs end with a slash.
- The session is probed with `GET /api/session`; state-changing requests send `X-ImmaScan: 1`.
- Colour-scheme CSS stays in plain `@media (prefers-color-scheme: …)` blocks: the theme switch (`lib/theme.ts`) turns those on or off. Settings help is the `Help` component in a `.label-row`, not a hint line.
- Logic worth testing goes in plain `.ts` files next to a `*.test.ts` (`bun test`); no component test setup in m0.

## End-to-end tests (outside the gate)

- `bun run build && bun run e2e` (Playwright with system Chrome, `uv`, the Python deps and `exiftool`; `scripts/dev_exiftool.sh` provides it). `playwright.config.ts` starts the API on a throw-away data dir and serves `out/`; specs need the full run (`e2e/flow.spec.ts` sets up the password, so running a single spec alone fails at login). `e2e/flow.spec.ts` is the whole flow, then again in Turkish with a failed export first (it leaves Review empty for the specs after it), `e2e/scanners.spec.ts` seeds scanner rows (an eSCL add needs a LAN device) and drives merge, path removal and axe on Settings > Scanners; `e2e/screens.spec.ts` runs axe on every screen in both colour schemes plus the settings help tooltips (focus, hover, tap, Escape, open under axe), the theme switch over the OS scheme, Review's tabs, multi-select, layout/overflow, the pinned photo and compare bar with the panel scrolled to its end, compare-handle drag and compare bar (sources, Pin A, `+N` popover, Alternate incl. reduced motion, local-contrast preview, preset hold-to-preview) at 390 px and 1440 px (EN/TR), and the phone room check (settings share under the pinned photo, labels on the photo) at 430x932, 430x740, 390x844 and 375x667.
- Docs screenshots: `E2E_SHOTS=1 E2E_FACES="a.jpg b.jpg c.jpg" bun run e2e shots` (public-domain portraits only, listed in `docs/screenshots/SOURCES.md`).
