import type {Metadata} from 'next';

// Static files in public/ (copies of docs/brand/logo/), shared by both root layouts.
export const brandMetadata: Metadata = {
  title: 'ImmaScan',
  icons: {icon: [{url: '/favicon.ico', sizes: 'any'}, {url: '/icon.svg', type: 'image/svg+xml'}], apple: '/apple-touch-icon.png'},
  manifest: '/manifest.webmanifest',
};
