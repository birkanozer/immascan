import {ApiError} from './api';

// Codes the API (or the client) can return; each has an `errors.<code>` message.
export const knownErrors = [
  'invalid_password',
  'rate_limited',
  'password_already_set',
  'password_too_short',
  'not_authenticated',
  'network',
  'invalid_date',
  'place_not_found',
  'photo_not_found',
  'pack_not_found',
  'pack_busy',
  'metadata_failed',
  'invalid_bbox',
  'region_too_large',
  'region_not_found',
  'region_empty',
  'unsupported_archive',
  'tile_source_unreachable',
  'tile_source_invalid',
  'invalid_config',
  'unsupported_kind',
  'path_outside_root',
  'secret_required',
  'photo_not_ready',
  'target_not_found',
  'job_not_failed',
  'connect_failed',
  'auth_failed',
  'host_key_mismatch',
  'folder_not_writable',
  'upload_failed',
  'size_mismatch',
  'photo_gone',
  'target_gone',
  'secret_unreadable',
  'job_not_found',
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
  'scan_locked',
  'rect_out_of_bounds',
  'unknown_photo',
  'scan_not_found',
  'preview_not_ready',
  'job_failed',
  'scan_busy',
] as const;

/** Message key for an error code; unknown codes get the generic message, never raw server text. */
export const errorKey = (code: string | null | undefined): string =>
  `errors.${(knownErrors as readonly string[]).includes(code ?? '') ? code : 'unknown'}`;

/** Code to show for a caught value: the API's code, else `unknown`. */
export const errorCode = (err: unknown): string => (err instanceof ApiError ? (err.code ?? 'unknown') : 'unknown');

/** A logout that found the session already gone (401) is as good as one that succeeded. */
export const loggedOut = (err: unknown): boolean => err instanceof ApiError && err.status === 401;
