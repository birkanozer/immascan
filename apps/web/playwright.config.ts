import {existsSync, mkdirSync, mkdtempSync, readdirSync, statSync, symlinkSync} from 'node:fs';
import {homedir, tmpdir} from 'node:os';
import {join} from 'node:path';
import {defineConfig} from '@playwright/test';

// Outside the gate: `bun run build && bun run e2e` (needs uv, the Python deps and Chrome; see apps/web/CLAUDE.md).
// One throw-away data dir per run, shared with the workers through the environment.
const work = (process.env.E2E_DIR ??= mkdtempSync(join(tmpdir(), 'immascan-e2e-')));
mkdirSync(join(work, 'export'), {recursive: true}); // the mounted /export: the app no longer creates its root
const port = Number(process.env.E2E_PORT ?? 8479); // another one for a run next to another worktree's
// the exiftool copy scripts/dev_exiftool.sh extracts, for hosts without one (the API and the read-back use it)
const exiftool = join(homedir(), '.cache', 'immascan', 'exiftool');
if (existsSync(join(exiftool, 'exiftool'))) Object.assign(process.env, {PATH: `${exiftool}:${process.env.PATH}`, PERL5LIB: exiftool});
// the newest ffmpeg scripts/dev_ffmpeg.sh built (the pytest conftest checks that it is the pinned one)
const ffmpeg = join(homedir(), '.cache', 'immascan', 'ffmpeg');
if (existsSync(ffmpeg))
  process.env.IMMASCAN_FFMPEG_DIR ??= readdirSync(ffmpeg).map((d) => join(ffmpeg, d)).sort((a, b) => statSync(b).mtimeMs - statSync(a).mtimeMs)[0];
// the models scripts/dev_models.sh fetched, minus orientation-v2's head (as the pytest conftest): with v2
// the app queues its start-up benchmark (~30 s on the only worker) and the first import waits behind it
const models = join(homedir(), '.cache', 'immascan', 'models');
const weights = join(work, 'weights');
if (!existsSync(weights)) {
  mkdirSync(weights);
  if (existsSync(models)) for (const f of readdirSync(models)) if (f !== 'orientation-v2.npz') symlinkSync(join(models, f), join(weights, f));
}

export default defineConfig({
  testDir: 'e2e',
  timeout: 300_000,
  expect: {timeout: 10_000},
  workers: 1,
  reporter: 'list',
  // flow.spec.ts sets up the password the others log in with (shots.spec.ts makes its own start)
  projects: [
    {name: 'flow', testMatch: 'flow.spec.ts'},
    {name: 'screens', testIgnore: 'flow.spec.ts', dependencies: process.env.E2E_SHOTS ? [] : ['flow']},
  ],
  use: {actionTimeout: 15_000, baseURL: `http://127.0.0.1:${port}`, channel: 'chrome', locale: 'en-US'},
  webServer: {
    command: `uv run python e2e/make_page.py ${work}/in ${process.env.E2E_FACES ?? ''} && uv run python e2e/make_discs.py ${work}/in && uv run uvicorn immascan_api.main:app --port ${port}`,
    cwd: '.',
    url: `http://127.0.0.1:${port}/api/health`,
    timeout: 60_000,
    env: {
      IMMASCAN_DATA: `${work}/data`,
      IMMASCAN_WEB_DIR: join(process.cwd(), 'out'),
      IMMASCAN_EXPORT_ROOT: `${work}/export`,
      IMMASCAN_WEIGHTS_DIR: weights,
      IMMASCAN_RIPPER_BIN: join(process.cwd(), 'e2e', 'fake_indexer.py'),
    },
  },
});
