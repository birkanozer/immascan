import {describe, expect, test} from 'bun:test';
import {previousLook, type Rested, rest} from './looks';

describe('look pairing', () => {
  test('nothing rested yet: the original', () => {
    expect(previousLook([], 'p', 'p:A')).toBeNull();
    expect(previousLook(rest([], 'p:A', 'A'), 'p', 'p:A')).toBeNull();
  });

  test('A -> B -> A compares with the look just before', () => {
    let r: Rested<string> = rest([], 'p:A', 'A');
    expect(previousLook(r, 'p', 'p:B')).toBe('A'); // B shown, not rested yet
    r = rest(r, 'p:B', 'B');
    expect(previousLook(r, 'p', 'p:B')).toBe('A');
    expect(previousLook(r, 'p', 'p:A')).toBe('B'); // back to A
    r = rest(r, 'p:A', 'A');
    expect(r.map((x) => x.look)).toEqual(['B', 'A']);
    expect(previousLook(r, 'p', 'p:A')).toBe('B');
  });

  test('a new photo starts from the original', () => {
    const r = rest(rest([], 'p:A', 'A'), 'p:B', 'B');
    expect(previousLook(r, 'q', 'q:A')).toBeNull();
  });

  test('a drag that never rests compares with where it started', () => {
    let r: Rested<string> = rest([], 'p:50', '50');
    for (const s of ['51', '55', '60']) expect(previousLook(r, 'p', `p:${s}`)).toBe('50');
    r = rest(r, 'p:60', '60'); // the drag stops
    expect(previousLook(r, 'p', 'p:60')).toBe('50');
    expect(rest(r, 'p:60', '60')).toBe(r); // resting again changes nothing
  });
});
