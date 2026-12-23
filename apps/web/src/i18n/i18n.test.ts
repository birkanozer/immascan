import {describe, expect, test} from 'bun:test';
import {ApiError} from '../lib/api';
import {knownErrors, errorCode, errorKey, loggedOut, retryBusy} from '../lib/errors';
import en from '../../messages/en.json';
import tr from '../../messages/tr.json';
import {pickLocale} from './config';

const keys = (o: object, p = ''): string[] =>
  Object.entries(o).flatMap(([k, v]) => (typeof v === 'object' ? keys(v, `${p}${k}.`) : [`${p}${k}`]));

describe('messages', () => {
  test('EN and TR have identical keys', () => {
    expect(keys(tr).sort()).toEqual(keys(en).sort());
  });
  test('no empty translations', () => {
    expect(JSON.stringify(tr)).not.toContain('""');
  });
});

describe('pickLocale', () => {
  test('saved wins over browser', () => expect(pickLocale('tr', ['en-US'])).toBe('tr'));
  test('invalid saved falls to browser', () => expect(pickLocale('de', ['tr-TR', 'en'])).toBe('tr'));
  test('first supported browser language', () => expect(pickLocale(null, ['de-DE', 'tr', 'en'])).toBe('tr'));
  test('falls back to en', () => expect(pickLocale(undefined, ['de', 'fr'])).toBe('en'));
  test('empty browser list', () => expect(pickLocale(null, [])).toBe('en'));
});

describe('errorKey', () => {
  test('every known code has a message in both languages', () => {
    for (const code of knownErrors) {
      expect(keys(en)).toContain(errorKey(code));
      expect(keys(tr)).toContain(errorKey(code));
    }
  });
  test('unknown or missing code maps to generic message', () => {
    expect(errorKey('boom')).toBe('errors.unknown');
    expect(errorKey(null)).toBe('errors.unknown');
    expect(errorKey('invalid_password')).toBe('errors.invalid_password');
  });
  test('generic message exists', () => {
    expect(keys(en)).toContain('errors.unknown');
    expect(keys(tr)).toContain('errors.unknown');
  });
});

describe('errorCode / loggedOut', () => {
  test('API and network errors keep their code, anything else is unknown', () => {
    expect(errorCode(new ApiError(0, 'network'))).toBe('network');
    expect(errorCode(new ApiError(500, null))).toBe('unknown');
    expect(errorCode(new TypeError('x'))).toBe('unknown');
  });
  test('only a 401 counts as logged out', () => {
    expect(loggedOut(new ApiError(401, 'not_authenticated'))).toBe(true);
    expect(loggedOut(new ApiError(0, 'network'))).toBe(false);
    expect(loggedOut(new ApiError(500, null))).toBe(false);
  });
});

test('a query asks again only while the app is busy, and not for ever', () => {
  const busy = new ApiError(503, 'app_busy');
  expect(retryBusy(0, busy)).toBe(true);
  expect(retryBusy(30, busy)).toBe(false);
  expect(retryBusy(0, new ApiError(503, 'runner_busy'))).toBe(false);
  expect(retryBusy(0, new TypeError('offline'))).toBe(false);
});
