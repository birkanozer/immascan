import {describe, expect, test} from 'bun:test';
import {canDownloadAgain, showLicence} from './models';

const runner = {healthy: true, state: 'licence_required', accepted: false, licence_text: 'Text.', licence_sha256: 'a'.repeat(64)};

describe('licence on screen before any acceptance', () => {
  test('waiting for the licence: the text, never Download again', () => {
    expect(showLicence(runner)).toBe(true);
    expect(canDownloadAgain(runner)).toBe(false);
  });
  test('an error with this text accepted: Download again, no licence block', () => {
    const m = {...runner, state: 'error', accepted: true};
    expect(showLicence(m)).toBe(false);
    expect(canDownloadAgain(m)).toBe(true);
  });
  test('an error with no acceptance on record (or none said): the licence, not Download again', () => {
    for (const accepted of [false, null]) {
      const m = {...runner, state: 'error', accepted};
      expect(showLicence(m)).toBe(true);
      expect(canDownloadAgain(m)).toBe(false);
    }
  });
  test('no text or no hash, or not reachable: no Accept button', () => {
    expect(showLicence({...runner, licence_sha256: null})).toBe(false);
    expect(showLicence({...runner, licence_text: null})).toBe(false);
    expect(showLicence({...runner, healthy: false})).toBe(false);
  });
});
