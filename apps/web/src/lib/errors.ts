import {ApiError} from './api';

// Codes the API (or the client) can return; each has an `errors.<code>` message.
export const knownErrors = [
  'invalid_password',
  'rate_limited',
  'password_already_set',
  'password_too_short',
  'not_authenticated',
  'network',
  'scanner_unreachable',
  'scanner_busy',
  'scanner_unsupported',
  'scanner_tls_untrusted',
  'invalid_scanner_url',
  'scanner_exists',
  'scanner_not_found',
  'invalid_scan_options',
  'scan_failed',
  'scan_too_large',
  'unsupported_image',
  'unsupported_file_type',
  'image_too_large',
  'file_too_large',
  'invalid_upload',
  'no_files',
] as const;

/** Message key for an error code; unknown codes get the generic message, never raw server text. */
export const errorKey = (code: string | null | undefined): string =>
  `errors.${(knownErrors as readonly string[]).includes(code ?? '') ? code : 'unknown'}`;

/** Code to show for a caught value: the API's code, else `unknown`. */
export const errorCode = (err: unknown): string => (err instanceof ApiError ? (err.code ?? 'unknown') : 'unknown');

/** A logout that found the session already gone (401) is as good as one that succeeded. */
export const loggedOut = (err: unknown): boolean => err instanceof ApiError && err.status === 401;
