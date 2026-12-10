import type {NextConfig} from 'next';
import createNextIntlPlugin from 'next-intl/plugin';
import {PHASE_DEVELOPMENT_SERVER} from 'next/constants';

const withNextIntl = createNextIntlPlugin('./src/i18n/request.ts');
const api = process.env.IMMASCAN_API ?? 'http://localhost:8470';

// Dev: proxy /api and /tiles to the backend (same origin, so no CORS and the session cookie just works).
// Rewrites are unsupported with `output: 'export'`, so they exist only in the dev phase.
const config = (phase: string): NextConfig =>
  withNextIntl(
    phase === PHASE_DEVELOPMENT_SERVER
      ? {
          rewrites: async () => [
            {source: '/api/:path*', destination: `${api}/api/:path*`},
            {source: '/tiles/:path*', destination: `${api}/tiles/:path*`},
          ],
        }
      : {output: 'export', trailingSlash: true, images: {unoptimized: true}},
  );
export default config;
