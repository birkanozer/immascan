import {describe, expect, test} from 'bun:test';
import type {PhotoDate} from './dates';
import {printedOffer} from './printed';

const NONE: PhotoDate = {kind: 'none', from: null, to: null, text: null};
const JUNE: PhotoDate = {kind: 'month', from: '1974-06-01', to: '1974-06-30', text: '1974-06'};

describe('printedOffer', () => {
  test('offers the date and the lines that may be places', () => {
    const p = {lines: ['JUN 74', 'ANTALYA', '24', 'ANTALYA'], date: JUNE, date_line: 'JUN 74'};
    expect(printedOffer(p, NONE)).toEqual({date: JUNE, dateLine: 'JUN 74', places: ['ANTALYA']});
  });
  test('hides the date once the photo has it', () => {
    const p = {lines: ['JUN 74'], date: JUNE, date_line: 'JUN 74'};
    expect(printedOffer(p, {...JUNE, text: 'June 1974'})).toBeNull();
    expect(printedOffer({...p, lines: ['JUN 74', 'İZMİR']}, JUNE)).toEqual({date: null, dateLine: null, places: ['İZMİR']});
  });
  test('nothing to offer', () => {
    expect(printedOffer(null, NONE)).toBeNull();
    expect(printedOffer({lines: ['12A'], date: null, date_line: null}, NONE)).toBeNull();
  });
});
