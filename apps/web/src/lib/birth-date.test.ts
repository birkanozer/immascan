import {describe, expect, test} from 'bun:test';
import {birthBody, birthForm, formatBirth, monthNames} from './birth-date';

const none = {birth_year: null, birth_month: null, birth_day: null};

describe('birth date', () => {
  test('the form takes the precision of the stored date', () => {
    expect(birthForm(none).precision).toBe('year');
    expect(birthForm({...none, birth_year: 1990}).precision).toBe('year');
    expect(birthForm({birth_year: 1990, birth_month: 6, birth_day: null}).precision).toBe('month');
    expect(birthForm({birth_year: 1990, birth_month: 6, birth_day: 15})).toEqual({precision: 'day', year: '1990', month: '6', day: '15'});
  });

  test('a lower precision clears the finer parts', () => {
    const f = {precision: 'day' as const, year: '1990', month: '6', day: '15'};
    expect(birthBody(f)).toEqual({birth_year: 1990, birth_month: 6, birth_day: 15});
    expect(birthBody({...f, precision: 'month'})).toEqual({birth_year: 1990, birth_month: 6, birth_day: null});
    expect(birthBody({...f, precision: 'year'})).toEqual({birth_year: 1990, birth_month: null, birth_day: null});
    expect(birthBody({...f, year: ''})).toEqual(none);
    expect(birthBody({...f, month: ''})).toEqual({birth_year: 1990, birth_month: null, birth_day: null});
  });

  test('shows the date at its precision in the locale', () => {
    expect(formatBirth(none, 'en')).toBe('');
    expect(formatBirth({...none, birth_year: 1990}, 'en')).toBe('1990');
    expect(formatBirth({birth_year: 1990, birth_month: 6, birth_day: null}, 'en')).toBe('June 1990');
    expect(formatBirth({birth_year: 1990, birth_month: 6, birth_day: 15}, 'en')).toBe('June 15, 1990');
    expect(formatBirth({birth_year: 1990, birth_month: 6, birth_day: 15}, 'tr')).toBe('15 Haziran 1990');
    expect(monthNames('tr')[0]).toBe('Ocak');
    expect(monthNames('en')).toHaveLength(12);
  });
});
