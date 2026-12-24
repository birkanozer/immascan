import {describe, expect, test} from 'bun:test';
import {
  buildConfig,
  canRetry,
  clearText,
  defaultKind,
  fields,
  inFlight,
  initialValues,
  kinds,
  onlyHeld,
  secretLabel,
  summary,
  targetBody,
  valuesFromConfig,
} from './export';
import en from '../../messages/en.json';

describe('buildConfig', () => {
  test('numbers and bools are typed, empty optional fields are left out', () => {
    const v = {...initialValues('ftp'), host: ' nas ', username: '', port: '2121', tls: true};
    expect(buildConfig('ftp', v)).toEqual({host: 'nas', port: 2121, tls: true, tls_verify: true});
  });
  test('a missing required field gives null', () => {
    expect(buildConfig('sftp', {...initialValues('sftp'), host: 'h'})).toBeNull();
    expect(buildConfig('folder', initialValues('folder'))).toEqual({});
  });
  test('every kind has fields and a label for each of them', () => {
    for (const k of kinds) {
      for (const f of fields[k]) expect(Object.keys((en as any).export.fields)).toContain(f.name);
      expect(Object.keys(en.export.kinds)).toContain(k);
    }
    expect(secretLabel('folder')).toBeNull();
    expect(secretLabel('immich')).toBe('apiKey');
  });
});

describe('kinds', () => {
  test('SFTP is the default, SMB has no port field', () => {
    expect(defaultKind).toBe('sftp');
    expect(fields.smb.map((f) => f.name)).not.toContain('port');
  });
  test('only FTP without TLS is flagged as clear text', () => {
    expect(clearText('ftp', initialValues('ftp'))).toBe(true);
    expect(clearText('ftp', {...initialValues('ftp'), tls: true})).toBe(false);
    expect(clearText('sftp', initialValues('sftp'))).toBe(false);
  });
});

describe('progress', () => {
  const send = {queued: 0, running: 1, done: 1, failed: 1, held: 0, errors: []};
  test('polling continues while something is queued or running', () => {
    expect(inFlight(send)).toBe(true);
    expect(inFlight({...send, queued: 2, running: 0})).toBe(true);
    expect(inFlight({...send, running: 0})).toBe(false);
    expect(inFlight(undefined)).toBe(false);
  });
  test('a failed send goes again, also when no photo failed; a cancelled one does not', () => {
    expect(canRetry({status: 'failed', error: 'export_failed'})).toBe(true);
    expect(canRetry({status: 'failed', error: 'worker_crashed'})).toBe(true);
    expect(canRetry({status: 'failed', error: 'cancelled'})).toBe(false);
    expect(canRetry({status: 'running', error: null})).toBe(false);
    expect(canRetry(undefined)).toBe(false);
  });
  test('only the user can send a video that keeps something they removed: "Retry failed" is not offered for it', () => {
    const over = {...send, running: 0};
    expect(onlyHeld(over)).toBe(false);
    expect(onlyHeld({...over, held: 1})).toBe(true);
    expect(onlyHeld({...over, failed: 2, held: 1})).toBe(false);
    expect(onlyHeld({...over, failed: 1, held: 1, queued: 3})).toBe(false); // the worker died: the others go on
    expect(onlyHeld({...over, failed: 0})).toBe(false);
  });
  test('counts', () => expect(summary({...send, queued: 4})).toEqual({done: 1, failed: 1, total: 7}));
});

describe('editing a target', () => {
  test('values come from the saved config, the pinned host key is never sent back', () => {
    const config = {host: 'nas', port: 2222, username: 'me', path: '', host_key: 'SHA256:abc'};
    const v = valuesFromConfig('sftp', config);
    expect(v).toEqual({host: 'nas', port: '2222', username: 'me', path: ''});
    expect(buildConfig('sftp', v)).toEqual({host: 'nas', port: 2222, username: 'me'});
  });
  test('missing fields take their defaults, booleans stay booleans', () => {
    expect(valuesFromConfig('ftp', {host: 'a', tls: true, tls_verify: null})).toEqual({
      host: 'a',
      port: '21',
      username: '',
      path: '',
      tls: true,
      tls_verify: true,
    });
  });
  test('blank secrets are left out so the stored ones stay', () => {
    expect(targetBody(' NAS ', {}, '', '  ')).toEqual({name: 'NAS', config: {}});
    expect(targetBody('n', {}, 'pw', 'KEY')).toEqual({name: 'n', config: {}, secret: 'pw', private_key: 'KEY'});
  });
});
