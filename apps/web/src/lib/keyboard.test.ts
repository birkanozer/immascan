import {describe, expect, test} from 'bun:test';
import {isInsideMap, isTypingTarget, type KeyTargetLike, shouldIgnoreArrowNav, shouldIgnoreGlobalKey} from './keyboard';

function target({
  matches = [],
  closest = [],
  isContentEditable = false,
}: {
  matches?: string[];
  closest?: string[];
  isContentEditable?: boolean;
} = {}): KeyTargetLike {
  return {
    isContentEditable,
    matches: (sel) => matches.some((m) => sel.includes(m)),
    closest: (sel) => closest.some((c) => sel.includes(c)) || null,
  };
}

describe('keyboard shortcut guards (M4)', () => {
  test('ignores arrow keys and global shortcuts when focus is inside the map', () => {
    const mapCanvas = target({closest: ['.map']});
    const appWidget = target({closest: ['[role="application"]']});

    expect(isInsideMap(mapCanvas)).toBe(true);
    expect(isInsideMap(appWidget)).toBe(true);
    expect(shouldIgnoreGlobalKey({defaultPrevented: false, target: mapCanvas})).toBe(true);
    expect(shouldIgnoreArrowNav({key: 'ArrowLeft', defaultPrevented: false, target: mapCanvas})).toBe(true);
    expect(shouldIgnoreArrowNav({key: 'ArrowRight', defaultPrevented: false, target: appWidget})).toBe(true);
  });

  test('ignores events already handled via defaultPrevented', () => {
    const plain = target();
    expect(shouldIgnoreGlobalKey({defaultPrevented: true, target: plain})).toBe(true);
    expect(shouldIgnoreArrowNav({key: 'ArrowRight', defaultPrevented: true, target: plain})).toBe(true);
  });

  test('ignores arrow navigation for inputs, selects, sliders, tabs, comboboxes, and contenteditable', () => {
    const cases = [
      target({matches: ['input']}),
      target({matches: ['textarea']}),
      target({matches: ['select']}),
      target({matches: ['[role="slider"]']}),
      target({matches: ['[role="tab"]']}),
      target({matches: ['[role="combobox"]']}),
      target({matches: ['[role="spinbutton"]']}),
      target({isContentEditable: true}),
      target({matches: ['video']}), // the player seeks
      target({matches: ['.video-strip']}), // scrolls
    ];
    for (const el of cases) {
      expect(shouldIgnoreArrowNav({key: 'ArrowLeft', defaultPrevented: false, target: el})).toBe(true);
      expect(shouldIgnoreArrowNav({key: 'ArrowRight', defaultPrevented: false, target: el})).toBe(true);
    }
    expect(isTypingTarget(target({matches: ['textarea']}))).toBe(true);
    expect(isTypingTarget(target({isContentEditable: true}))).toBe(true);
  });

  test('allows arrow navigation and global shortcuts on plain elements', () => {
    const button = target();
    expect(isInsideMap(button)).toBe(false);
    expect(isTypingTarget(button)).toBe(false);
    expect(shouldIgnoreGlobalKey({defaultPrevented: false, target: button})).toBe(false);
    expect(shouldIgnoreArrowNav({key: 'ArrowLeft', defaultPrevented: false, target: button})).toBe(false);
    expect(shouldIgnoreArrowNav({key: 'ArrowRight', defaultPrevented: false, target: button})).toBe(false);
  });
});
