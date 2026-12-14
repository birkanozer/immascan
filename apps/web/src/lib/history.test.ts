import {describe, expect, test} from 'bun:test';
import {createHistory} from './history';

describe('createHistory', () => {
  test('starts empty and returns undefined on undo', () => {
    const h = createHistory<string>(20);
    expect(h.canUndo()).toBe(false);
    expect(h.undo()).toBeUndefined();
  });

  test('returns pushed items newest first', () => {
    const h = createHistory<number>(10);
    h.push(1);
    h.push(2);
    h.push(3);
    expect(h.canUndo()).toBe(true);
    expect(h.undo()).toBe(3);
    expect(h.undo()).toBe(2);
    expect(h.undo()).toBe(1);
    expect(h.canUndo()).toBe(false);
    expect(h.undo()).toBeUndefined();
  });

  test('drops the oldest entry when exceeding limit', () => {
    const h = createHistory<string>(2);
    h.push('a');
    h.push('b');
    h.push('c');
    expect(h.undo()).toBe('c');
    expect(h.undo()).toBe('b');
    expect(h.canUndo()).toBe(false);
    expect(h.undo()).toBeUndefined();
  });

  test('clear empties the stack', () => {
    const h = createHistory<number>(5);
    h.push(1);
    h.push(2);
    h.clear();
    expect(h.canUndo()).toBe(false);
    expect(h.undo()).toBeUndefined();
  });

  test('zero limit keeps no entries', () => {
    const h = createHistory<number>(0);
    h.push(1);
    expect(h.canUndo()).toBe(false);
    expect(h.undo()).toBeUndefined();
  });
});
