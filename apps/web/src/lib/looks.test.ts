import {describe, expect, test} from 'bun:test';
import {type ColourSettings, lutKey, NO_ADVANCED} from './colour';
import {
  ALTERNATE_MS,
  clearGeometryPending,
  closePopover,
  type CompareState,
  confirmedGeometry,
  FAILED_DIFF,
  frozenLook,
  isOriginalLook,
  isTapGesture,
  keepPlaceholder,
  leftSide,
  lookKey,
  markGeometryPending,
  needsColourTable,
  needsLutPreview,
  needsServerPreview,
  nextAlternateSide,
  popoverOwnsEscape,
  ORIGINAL_DIFF,
  photoGeometry,
  pinLook,
  type PopoverState,
  previewLookKey,
  previousLook,
  type Rested,
  resolveDiffSide,
  resolvePin,
  resolveRested,
  rest,
  staleCacheEntries,
  syncCompareSource,
  syncPin,
  syncPreviewTarget,
  togglePopoverPin,
} from './looks';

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

  test('keep_tone resolved by the server after the rest time is not a second step', () => {
    let r: Rested<string> = rest([], 'p:faded,0', 'faded');
    r = rest(r, 'p:sepia,0', 'sepia'); // preset switched, keep_tone still null, rested after 400 ms
    expect(previousLook(r, 'p', 'p:sepia,0')).toBe('faded');
    r = resolveRested(r, 'p:sepia,0', 'p:sepia,1', 'sepia+tone'); // the answer: keep_tone true
    r = rest(r, 'p:sepia,1', 'sepia+tone'); // the resolved look rests
    expect(r.map((x) => x.look)).toEqual(['faded', 'sepia+tone']);
    expect(previousLook(r, 'p', 'p:sepia,1')).toBe('faded');
    // no rested look to replace (answer inside the rest time) or another look is newest: unchanged
    expect(resolveRested(r, 'p:other', 'p:x', 'x')).toBe(r);
    expect(resolveRested(r, 'p:sepia,1', 'p:sepia,1', 'y')).toBe(r);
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

describe('pinned look A is frozen at pin time (m32)', () => {
  const geom = '0:10,20,300,400,0';
  const base: ColourSettings = {enabled: true, strength: 100, clahe: false, advanced: NO_ADVANCED, preset: 'faded', keep_tone: true};

  test('a later tone change of the photo never reaches A', () => {
    const pinned = pinLook('p1', geom, frozenLook(base));
    const toggled = {...base, keep_tone: false};
    // a save of another look (explicit tone) leaves A alone
    expect(resolvePin(pinned, 'p1', toggled, toggled)).toBe(pinned);
    expect(lutKey(pinned.look)).toBe(lutKey(base));
    expect(previewLookKey(pinned.look)).not.toBe(previewLookKey(toggled));
  });

  test("an unset tone is written out (the preset's own), so the server never resolves A again", () => {
    expect(frozenLook<ColourSettings>({...base, keep_tone: null}).keep_tone).toBe(false);
    expect(frozenLook<ColourSettings>({...base, preset: 'sepia', keep_tone: null}).keep_tone).toBe(true);
    const explicit = {...base, keep_tone: false};
    expect(frozenLook(explicit)).toBe(explicit);
    expect(lutKey(frozenLook<ColourSettings>({...base, keep_tone: null}))).not.toContain('default');
  });

  test('a pin taken while its look was saving takes the tone the server wrote in, once', () => {
    const sent: ColourSettings = {...base, keep_tone: null};
    const pinned = pinLook('p1', geom, frozenLook(sent));
    const saved = {...base, keep_tone: true}; // default "always"
    const resolved = resolvePin(pinned, 'p1', sent, saved);
    expect(resolved?.look.keep_tone).toBe(true);
    // the user's next toggle (explicit tone) does not move A
    const next = {...base, keep_tone: false};
    expect(resolvePin(resolved, 'p1', next, next)).toBe(resolved);
    // another photo's save, or another look, leaves A alone
    expect(resolvePin(pinned, 'p2', sent, saved)).toBe(pinned);
    expect(resolvePin(pinned, 'p1', {...sent, preset: 'cast'}, {...saved, preset: 'cast'})).toBe(pinned);
    expect(resolvePin(null, 'p1', sent, saved)).toBeNull();
  });
});

describe('pinned look A and leftSide resolver', () => {
  const geom = '0:10,20,300,400,0';

  test('pin then switch preset -> left side resolves to pinned look', () => {
    let rested: Rested<string> = rest([], 'p1:faded', 'faded');
    const pinned = pinLook('p1', geom, 'faded');
    // switch preset to sepia
    rested = rest(rested, 'p1:sepia', 'sepia');
    const state: CompareState<string> = {photoId: 'p1', geometry: geom, shownKey: 'p1:sepia', rested, pinned};

    expect(leftSide('pinned', state)).toEqual({kind: 'pinned', look: 'faded'});
    expect(leftSide('original', state)).toEqual({kind: 'original', look: null});
    expect(leftSide('before', state)).toEqual({kind: 'before', look: 'faded'});
  });

  test('pinning again replaces A', () => {
    const a1 = pinLook('p1', geom, 'faded');
    const a2 = pinLook('p1', geom, 'sepia');
    expect(a1.look).toBe('faded');
    const state: CompareState<string> = {photoId: 'p1', geometry: geom, shownKey: 'p1:bw', rested: [], pinned: a2};
    expect(leftSide('pinned', state)).toEqual({kind: 'pinned', look: 'sepia'});
  });

  test('photo switch clears A', () => {
    const pinned = pinLook('p1', geom, 'faded');
    expect(syncPin(pinned, 'p1', geom)).toBe(pinned);

    const afterSwitch = syncPin(pinned, 'p2', geom);
    expect(afterSwitch).toBeNull();
    // even if a stale pin is passed directly, leftSide falls back to original on the new photo
    expect(leftSide('pinned', {photoId: 'p2', geometry: geom, shownKey: 'p2:bw', rested: [], pinned})).toEqual({
      kind: 'original',
      look: null,
    });
    // returning to p1 after syncPin cleared it keeps A cleared
    expect(leftSide('pinned', {photoId: 'p1', geometry: geom, shownKey: 'p1:bw', rested: [], pinned: afterSwitch})).toEqual({
      kind: 'original',
      look: null,
    });
  });

  test('geometry change (rotation or crop rect) clears A', () => {
    const pinned = pinLook('p1', geom, 'faded');
    const rotated = '90:10,20,300,400,0';
    const recropped = '0:15,20,280,400,0';

    expect(syncPin(pinned, 'p1', rotated)).toBeNull();
    expect(syncPin(pinned, 'p1', recropped)).toBeNull();
    expect(leftSide('pinned', {photoId: 'p1', geometry: rotated, shownKey: 'p1:faded', rested: [], pinned})).toEqual({
      kind: 'original',
      look: null,
    });
    expect(leftSide('pinned', {photoId: 'p1', geometry: recropped, shownKey: 'p1:faded', rested: [], pinned})).toEqual({
      kind: 'original',
      look: null,
    });
  });

  test('before with no previous look falls back to original', () => {
    expect(leftSide('before', {photoId: 'p1', geometry: geom, shownKey: 'p1:faded', rested: [], pinned: null})).toEqual({
      kind: 'original',
      look: null,
    });
    const onlyCurrent = rest([], 'p1:faded', 'faded');
    expect(
      leftSide('before', {photoId: 'p1', geometry: geom, shownKey: 'p1:faded', rested: onlyCurrent, pinned: null}),
    ).toEqual({kind: 'original', look: null});
  });

  test('pinned with no pin falls back to original', () => {
    expect(leftSide('pinned', {photoId: 'p1', geometry: geom, shownKey: 'p1:faded', rested: [], pinned: null})).toEqual({
      kind: 'original',
      look: null,
    });
  });
});

describe('look keys, geometry, server preview and alternate helpers', () => {
  const makeLook = (overrides: Partial<ColourSettings> = {}): ColourSettings => ({
    enabled: true,
    preset: 'faded',
    keep_tone: null,
    clahe: false,
    strength: 100,
    advanced: {...NO_ADVANCED},
    ...overrides,
  });

  test('lookKey distinguishes active settings and ignores inactive Advanced overrides', () => {
    expect(lookKey(makeLook({enabled: false, clahe: true}))).toBe('off');
    expect(lookKey(makeLook({clahe: false}))).not.toBe(lookKey(makeLook({clahe: true})));
    expect(lookKey(makeLook({preset: 'sepia', keep_tone: null}))).toBe(lookKey(makeLook({preset: 'sepia', keep_tone: true})));
    expect(lookKey(makeLook({strength: 80}))).not.toBe(lookKey(makeLook({strength: 100})));
    expect(lookKey(makeLook({advanced: {...NO_ADVANCED, gamma_r: 1.1}}))).not.toBe(lookKey(makeLook()));
    // active clahe_clip / balance affect the key
    expect(lookKey(makeLook({clahe: true, advanced: {...NO_ADVANCED, clahe_clip: 2.5}}))).not.toBe(
      lookKey(makeLook({clahe: true})),
    );
    expect(lookKey(makeLook({preset: 'faded', keep_tone: false, advanced: {...NO_ADVANCED, balance: 40}}))).not.toBe(
      lookKey(makeLook({preset: 'faded', keep_tone: false})),
    );
    // inactive clahe_clip (clahe off) and inactive balance (tone kept, explicit or sepia default) do not
    expect(lookKey(makeLook({clahe: false, advanced: {...NO_ADVANCED, clahe_clip: 2.5}}))).toBe(
      lookKey(makeLook({clahe: false})),
    );
    expect(lookKey(makeLook({preset: 'faded', keep_tone: true, advanced: {...NO_ADVANCED, balance: 40}}))).toBe(
      lookKey(makeLook({preset: 'faded', keep_tone: true})),
    );
    expect(lookKey(makeLook({preset: 'sepia', keep_tone: null, advanced: {...NO_ADVANCED, balance: 40}}))).toBe(
      lookKey(makeLook({preset: 'sepia', keep_tone: null})),
    );
  });

  test('previewLookKey preserves raw keep_tone for server with_tone resolution', () => {
    expect(previewLookKey(makeLook({enabled: false}))).toBe('off');
    expect(previewLookKey(makeLook({preset: 'sepia', keep_tone: null}))).not.toBe(
      previewLookKey(makeLook({preset: 'sepia', keep_tone: true})),
    );
    expect(previewLookKey(makeLook({clahe: true, strength: 80}))).not.toBe(
      previewLookKey(makeLook({clahe: true, strength: 60})),
    );
  });

  test('needsServerPreview, needsLutPreview and isOriginalLook handle strength 0 and clahe cleanly', () => {
    expect(isOriginalLook(null)).toBe(true);
    expect(isOriginalLook(makeLook({enabled: false, clahe: true, strength: 100}))).toBe(true);
    expect(isOriginalLook(makeLook({enabled: true, clahe: true, strength: 0}))).toBe(true);
    expect(isOriginalLook(makeLook({enabled: true, clahe: false, strength: 50}))).toBe(false);

    expect(needsServerPreview(null)).toBe(false);
    expect(needsServerPreview(makeLook({enabled: false, clahe: true}))).toBe(false);
    expect(needsServerPreview(makeLook({clahe: false}))).toBe(false);
    expect(needsServerPreview(makeLook({clahe: true, strength: 0}))).toBe(false);
    expect(needsServerPreview(makeLook({clahe: true, strength: 50}))).toBe(true);

    expect(needsLutPreview(null)).toBe(false);
    expect(needsLutPreview(makeLook({enabled: false}))).toBe(false);
    expect(needsLutPreview(makeLook({clahe: true, strength: 100}))).toBe(false);
    expect(needsLutPreview(makeLook({clahe: true, strength: 0}))).toBe(false);
    expect(needsLutPreview(makeLook({clahe: false, strength: 0}))).toBe(false);
    expect(needsLutPreview(makeLook({clahe: false, strength: 50}))).toBe(true);

    // the colour table also stands in for a local-contrast look while its server preview loads
    expect(needsColourTable(null)).toBe(false);
    expect(needsColourTable(makeLook({enabled: false}))).toBe(false);
    expect(needsColourTable(makeLook({clahe: true, strength: 0}))).toBe(false);
    expect(needsColourTable(makeLook({clahe: true, strength: 100}))).toBe(true);
    expect(needsColourTable(makeLook({clahe: false, strength: 50}))).toBe(true);
  });

  test('photoGeometry changes on rotation, deskew or crop rect changes and handles empty rect', () => {
    expect(photoGeometry({rotation: 0, deskew_deg: 0})).not.toBe(photoGeometry({rotation: 90, deskew_deg: 0}));
    expect(photoGeometry({rotation: 0, deskew_deg: 0})).not.toBe(photoGeometry({rotation: 0, deskew_deg: 1.5}));
    expect(photoGeometry({rotation: 0, deskew_deg: 1.5, rect: {}})).toBe('0:1.5');
    // moving/resizing crop box at the exact same angle changes geometry (and clears pinned A)
    const beforeCrop = photoGeometry({rotation: 0, deskew_deg: 0, rect: {cx: 10, cy: 20, w: 300, h: 400, angle: 0}});
    const afterCrop = photoGeometry({rotation: 0, deskew_deg: 0, rect: {cx: 15, cy: 20, w: 280, h: 400, angle: 0}});
    expect(beforeCrop).not.toBe(afterCrop);
    expect(syncPin(pinLook('p1', beforeCrop, 'faded'), 'p1', afterCrop)).toBeNull();
  });

  test('syncCompareSource resets before on photo switch and pinned when pin clears', () => {
    expect(syncCompareSource('before', 'p1', 'p2', false)).toBe('original');
    expect(syncCompareSource('before', 'p1', 'p1', false)).toBe('before');
    expect(syncCompareSource('pinned', 'p1', 'p1', true)).toBe('pinned');
    expect(syncCompareSource('pinned', 'p1', 'p1', false)).toBe('original');
    expect(syncCompareSource('pinned', 'p1', 'p2', true)).toBe('original');
  });

  test('syncPreviewTarget and keepPlaceholder prevent stale LUT or preview flash across mode toggles', () => {
    const claheTarget = {id: 'p1', geometry: '0:0', colour: makeLook({clahe: true})};
    expect(syncPreviewTarget(claheTarget, 'p1', '0:0', true)).toBe(claheTarget);
    expect(syncPreviewTarget(claheTarget, 'p1', '0:0', false)).toBeNull();
    expect(syncPreviewTarget(claheTarget, 'p1', null, true)).toBeNull();
    expect(syncPreviewTarget(claheTarget, 'p2', '0:0', true)).toBeNull();
    expect(syncPreviewTarget(claheTarget, 'p1', '90:0', true)).toBeNull();

    // Sepia LUT -> CLAHE on (clears target) -> switch to B&W -> CLAHE off: no stale Sepia target or placeholder
    const sepiaLut = {id: 'p1', geometry: '0:0', colour: makeLook({preset: 'sepia', clahe: false})};
    const afterClaheOn = syncPreviewTarget(sepiaLut, 'p1', '0:0', false);
    expect(afterClaheOn).toBeNull();
    expect(keepPlaceholder(false, ['lut', 'p1', '0:0', 'sepia'], 'p1', '0:0')).toBe(false);
    // once CLAHE turns off and B&W LUT starts loading after the cleared null key, placeholder stays off
    expect(keepPlaceholder(true, ['lut', 'p1', '0:0', null], 'p1', '0:0')).toBe(false);
    // direct active transition on the same photo/geometry keeps the previous LUT smoothly
    expect(keepPlaceholder(true, ['lut', 'p1', '0:0', 'sepia'], 'p1', '0:0')).toBe(true);
    expect(keepPlaceholder(true, ['lut', 'p1', '0:0', 'sepia'], 'p2', '0:0')).toBe(false);
    expect(keepPlaceholder(true, ['lut', 'p1', '0:0', 'sepia'], 'p1', '90:0')).toBe(false);
    expect(keepPlaceholder(true, ['lut', 'p1', '0:0', 'sepia'], 'p1', null)).toBe(false);
  });

  test('confirmedGeometry withholds server preview geometry while optimistic rotations are pending', () => {
    let pending = {};
    expect(confirmedGeometry('p1', '0:0', pending)).toBe('0:0');
    expect(confirmedGeometry(undefined, '0:0', pending)).toBeNull();
    expect(confirmedGeometry('p1', '', pending)).toBeNull();

    // single optimistic rotation blocks p1 preview while leaving p2 unaffected
    pending = markGeometryPending(pending, 'p1');
    expect(confirmedGeometry('p1', '90:0', pending)).toBeNull();
    expect(confirmedGeometry('p2', '0:0', pending)).toBe('0:0');

    // rapid second rotation keeps p1 blocked until both PATCHes settle
    pending = markGeometryPending(pending, 'p1');
    pending = clearGeometryPending(pending, 'p1');
    expect(confirmedGeometry('p1', '180:0', pending)).toBeNull();
    pending = clearGeometryPending(pending, 'p1');
    expect(confirmedGeometry('p1', '180:0', pending)).toBe('180:0');

    // extra clear is a safe no-op
    expect(clearGeometryPending(pending, 'p1')).toEqual({});
  });

  test('resolveDiffSide reports failed when preview or LUT query errors', () => {
    const claheLook = makeLook({clahe: true, strength: 80});
    const lutLook = makeLook({clahe: false, strength: 60});
    const fakeLut = {id: 'lut'};

    expect(resolveDiffSide(null, {isError: true}, {isError: true})).toEqual(ORIGINAL_DIFF);
    expect(resolveDiffSide(makeLook({clahe: true, strength: 0}), {isError: true}, {isError: true})).toEqual(ORIGINAL_DIFF);

    expect(resolveDiffSide(claheLook, {isError: false}, {isError: false})).toBeNull();
    expect(resolveDiffSide(claheLook, {data: 'data:image/jpeg;base64,abc', isError: false}, {isError: false})).toEqual({
      kind: 'image',
      src: 'data:image/jpeg;base64,abc',
    });
    expect(resolveDiffSide(claheLook, {isError: true}, {isError: false})).toEqual(FAILED_DIFF);

    expect(resolveDiffSide(lutLook, {isError: false}, {isError: false})).toBeNull();
    expect(resolveDiffSide(lutLook, {isError: false}, {data: fakeLut, isError: false})).toEqual({
      kind: 'lut',
      lut: fakeLut,
      strength: 0.6,
    });
    expect(resolveDiffSide(lutLook, {isError: false}, {isError: true})).toEqual(FAILED_DIFF);
  });

  test('popover click while pinned and hovered closes immediately', () => {
    const hovered: PopoverState = {source: 'pinned', pinned: false, hovered: true};
    const pinnedWhileHovered = togglePopoverPin(hovered);
    expect(pinnedWhileHovered).toEqual({source: 'pinned', pinned: true, hovered: true});
    expect(togglePopoverPin(pinnedWhileHovered)).toEqual({source: 'pinned', pinned: false, hovered: false});
    expect(closePopover(hovered)).toEqual({source: 'pinned', pinned: false, hovered: false});
    const closed: PopoverState = {source: 'pinned', pinned: false, hovered: false};
    expect(closePopover(closed)).toBe(closed);
  });

  test('staleCacheEntries evicts oldest inactive entries beyond the cap', () => {
    const entries = [
      {id: 'a', updatedAt: 30},
      {id: 'b', updatedAt: 10},
      {id: 'c', updatedAt: 40},
      {id: 'd', updatedAt: 20},
    ];
    expect(staleCacheEntries(entries, 4)).toEqual([]);
    expect(staleCacheEntries(entries, 2).map((e) => e.id)).toEqual(['b', 'd']);
  });

  test('alternate timing constant, side flip and tap detection', () => {
    expect(ALTERNATE_MS).toBe(2500);
    expect(nextAlternateSide('before')).toBe('after');
    expect(nextAlternateSide('after')).toBe('before');
    expect(isTapGesture([100, 100], [104, 105])).toBe(true);
    expect(isTapGesture([100, 100], [120, 100])).toBe(false);
  });
});

describe('popover Escape', () => {
  test('a hover-opened popover closes on Escape but lets it reach the page', () => {
    expect(popoverOwnsEscape({source: 'pinned', pinned: false, hovered: true}, false)).toBe(false);
  });
  test('a clicked or focused popover keeps Escape to itself', () => {
    expect(popoverOwnsEscape({source: 'pinned', pinned: true, hovered: false}, false)).toBe(true);
    expect(popoverOwnsEscape({source: 'pinned', pinned: false, hovered: true}, true)).toBe(true);
  });
});
