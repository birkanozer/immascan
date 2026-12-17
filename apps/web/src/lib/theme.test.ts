import {afterEach, expect, test} from 'bun:test';
import {applyTheme} from './theme';

const g = globalThis as unknown as {window?: object; document?: object};
afterEach(() => {
  delete g.window;
  delete g.document;
});

test('applyTheme forces colour-scheme rules on or off and gives them back for system', () => {
  const dark = {media: {mediaText: '(prefers-color-scheme: dark)'}, cssRules: []};
  const light = {media: {mediaText: 'not (prefers-color-scheme:dark)'}, cssRules: []};
  const wide = {media: {mediaText: '(min-width: 40rem)'}, cssRules: [{media: {mediaText: '(prefers-color-scheme: light)'}}]};
  g.window = {};
  g.document = {styleSheets: [{cssRules: [dark, light, wide]}, {get cssRules(): never { throw new Error('cross-origin'); }}]};
  applyTheme('dark');
  expect([dark.media.mediaText, light.media.mediaText, wide.media.mediaText, wide.cssRules[0].media.mediaText]).toEqual(['all', 'not all', '(min-width: 40rem)', 'not all']);
  applyTheme('light');
  expect([dark.media.mediaText, light.media.mediaText, wide.cssRules[0].media.mediaText]).toEqual(['not all', 'all', 'all']);
  applyTheme('system');
  expect([dark.media.mediaText, light.media.mediaText, wide.cssRules[0].media.mediaText]).toEqual([
    '(prefers-color-scheme: dark)',
    'not (prefers-color-scheme:dark)',
    '(prefers-color-scheme: light)',
  ]);
});
