import {describe, expect, test} from 'bun:test';
import {placeEnterAction} from './place-search';

describe('placeEnterAction (M3)', () => {
  test('flushes the new query instead of picking stale debounced results when typed changed', () => {
    // User typed "Ber" (results: Berlin, Bern, Bergen), then typed "n" and pressed Enter within 250 ms
    expect(
      placeEnterAction({
        typed: 'Bern',
        query: 'Ber',
        activeIndex: -1,
        resultCount: 3,
        resultsReady: true,
        nominatim: false,
        onlineFor: null,
      }),
    ).toEqual({kind: 'flush', query: 'Bern'});
  });

  test('flushes to short query instead of picking stale results after backspacing below 2 chars', () => {
    expect(
      placeEnterAction({
        typed: 'B',
        query: 'Ber',
        activeIndex: -1,
        resultCount: 3,
        resultsReady: true,
        nominatim: true,
        onlineFor: null,
      }),
    ).toEqual({kind: 'flush', query: 'B'});
  });

  test('waits for results when debounced query matches typed but fetch is still in flight', () => {
    expect(
      placeEnterAction({
        typed: 'Bern',
        query: 'Bern',
        activeIndex: -1,
        resultCount: 0,
        resultsReady: false,
        nominatim: true,
        onlineFor: null,
      }),
    ).toEqual({kind: 'flush', query: 'Bern'});
  });

  test('picks active option or top hit when results for the current query are ready', () => {
    expect(
      placeEnterAction({
        typed: 'Bern ',
        query: 'Bern',
        activeIndex: -1,
        resultCount: 2,
        resultsReady: true,
        nominatim: false,
        onlineFor: null,
      }),
    ).toEqual({kind: 'pick', index: 0});

    expect(
      placeEnterAction({
        typed: 'Bern',
        query: 'Bern',
        activeIndex: 1,
        resultCount: 2,
        resultsReady: true,
        nominatim: false,
        onlineFor: null,
      }),
    ).toEqual({kind: 'pick', index: 1});
  });

  test('picks a highlighted favourite when input is short and query is in sync', () => {
    expect(
      placeEnterAction({
        typed: '',
        query: '',
        activeIndex: 0,
        resultCount: 2,
        resultsReady: false,
        nominatim: false,
        onlineFor: null,
      }),
    ).toEqual({kind: 'pick', index: 0});

    expect(
      placeEnterAction({
        typed: '',
        query: '',
        activeIndex: -1,
        resultCount: 2,
        resultsReady: false,
        nominatim: false,
        onlineFor: null,
      }),
    ).toEqual({kind: 'noop'});
  });

  test('triggers online search only when local results for current query are ready and empty', () => {
    expect(
      placeEnterAction({
        typed: 'Bern',
        query: 'Bern',
        activeIndex: -1,
        resultCount: 0,
        resultsReady: true,
        nominatim: true,
        onlineFor: null,
      }),
    ).toEqual({kind: 'searchOnline'});

    // Already searched online for this query -> noop
    expect(
      placeEnterAction({
        typed: 'Bern',
        query: 'Bern',
        activeIndex: -1,
        resultCount: 0,
        resultsReady: true,
        nominatim: true,
        onlineFor: 'Bern',
      }),
    ).toEqual({kind: 'noop'});
  });
});
