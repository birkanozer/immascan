import {describe, expect, test} from 'bun:test';
import {canvasPoint, moveCursor, toMask, toOverlay} from './mask';

describe('dust mask pixels', () => {
  test('grey mask round-trips through the overlay', () => {
    const grey = new Uint8ClampedArray([255, 255, 255, 255, 0, 0, 0, 255, 200, 200, 200, 255]);
    const overlay = toOverlay(grey.slice());
    expect([...overlay]).toEqual([255, 0, 0, 255, 255, 0, 0, 0, 255, 0, 0, 255]);
    expect([...toMask(overlay)]).toEqual([255, 255, 255, 255, 0, 0, 0, 255, 255, 255, 255, 255]);
  });

  test('a half-erased brush edge is dropped', () => {
    expect([...toMask(new Uint8ClampedArray([255, 0, 0, 100]))]).toEqual([0, 0, 0, 255]);
  });

  test('pointer to canvas pixels', () => {
    const box = {left: 10, top: 20, width: 500, height: 250} as DOMRect;
    expect(canvasPoint(260, 145, box, 2000, 1000)).toEqual([1000, 500]);
  });
});

describe('keyboard brush cursor', () => {
  test('arrows move it and it stays on the canvas', () => {
    expect(moveCursor([10, 10], 'ArrowRight', 5, 100, 50)).toEqual([15, 10]);
    expect(moveCursor([10, 10], 'ArrowUp', 30, 100, 50)).toEqual([10, 0]);
    expect(moveCursor([98, 49], 'ArrowDown', 5, 100, 50)).toEqual([98, 49]);
    expect(moveCursor([10, 10], ' ', 5, 100, 50)).toBeNull();
  });
});
