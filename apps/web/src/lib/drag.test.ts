import {describe, expect, test} from 'bun:test';
import {dividerAfterDrag, hitsHandle} from './drag';

describe('dividerAfterDrag', () => {
  test('moves relative to the starting divider position', () => {
    expect(dividerAfterDrag(0.4, 100, 150, 500)).toBeCloseTo(0.5);
    expect(dividerAfterDrag(0.5, 260, 210, 500)).toBeCloseTo(0.4);
  });

  test('clamps to [0, 1]', () => {
    expect(dividerAfterDrag(0.4, 100, -500, 500)).toBe(0);
    expect(dividerAfterDrag(0.4, 100, 900, 500)).toBe(1);
  });

  test('does not jump when drag has not moved yet', () => {
    expect(dividerAfterDrag(0.3, 250, 250, 500)).toBe(0.3);
  });

  test('handles non-positive width safely', () => {
    expect(dividerAfterDrag(0.4, 10, 50, 0)).toBe(0.4);
    expect(dividerAfterDrag(1.5, 10, 50, -10)).toBe(1);
    expect(dividerAfterDrag(-0.2, 10, 50, 0)).toBe(0);
  });
});

describe('hitsHandle', () => {
  test('matches touches within slopPx of the divider handle', () => {
    expect(hitsHandle(0.5, 260, 500, 24)).toBe(true);
    expect(hitsHandle(0.5, 250, 500, 24)).toBe(true);
    expect(hitsHandle(0.5, 226, 500, 24)).toBe(true);
    expect(hitsHandle(0.5, 274, 500, 24)).toBe(true);
  });

  test('ignores touches starting away from the handle', () => {
    expect(hitsHandle(0.5, 100, 500, 24)).toBe(false);
    expect(hitsHandle(0.5, 275, 500, 24)).toBe(false);
    expect(hitsHandle(0.5, 225, 500, 24)).toBe(false);
  });

  test('when height is given, requires y near the vertical centre handle too', () => {
    expect(hitsHandle(0.5, 260, 500, 30, 210, 400)).toBe(true);
    expect(hitsHandle(0.5, 250, 500, 30, 170, 400)).toBe(true);
    expect(hitsHandle(0.5, 250, 500, 30, 230, 400)).toBe(true);
    // On the divider line horizontally, but near top/bottom: must not hijack vertical scroll
    expect(hitsHandle(0.5, 250, 500, 30, 40, 400)).toBe(false);
    expect(hitsHandle(0.5, 250, 500, 30, 360, 400)).toBe(false);
    expect(hitsHandle(0.5, 250, 500, 30, 200, 0)).toBe(false);
  });

  test('returns false for non-positive width or negative slop', () => {
    expect(hitsHandle(0.5, 0, 0, 24)).toBe(false);
    expect(hitsHandle(0.5, 250, 500, -1)).toBe(false);
  });
});
