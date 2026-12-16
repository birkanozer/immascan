'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {LivePreview} from '@/components/live-preview';
import {dividerAfterDrag, hitsHandle} from '@/lib/drag';
import {shouldIgnoreGlobalKey} from '@/lib/keyboard';
import {diffRegions} from '@/lib/diffmap';
import {applyLut, type Lut} from '@/lib/lut';
import {FIT, keepInView, loupeLayout, MAX_SCALE, NUDGE, panBy, STEP, toPhoto, type View, wheelFactor, zoomAt} from '@/lib/zoom';

/** Lets CSS size the photo to the window: the figure gets the image's aspect ratio as `--ar`. */
export const keepRatio = (e: React.SyntheticEvent<HTMLImageElement>) => {
  const img = e.currentTarget;
  img.closest('figure')?.style.setProperty('--ar', String(img.naturalWidth / img.naturalHeight));
};

const LOUPE_CSS_PX = 160;
const LOUPE_TOUCH_OFFSET_PX = 96;
const HANDLE_HIT_PX = 30;
const LOUPE_PREVIEW_ZOOM = 4; // least magnification of the preview in the lens until the full render has loaded
const DIFF_PX = 480; // long side the two looks are compared at: light enough for a Pi-class client
type Point = [number, number];
type Gesture =
  | {kind: 'pan'; start: Point; view: View}
  | {kind: 'pinch'; dist: number; view: View}
  | {kind: 'divider'; start: number; startX: number; width: number}
  | {kind: 'loupe'};

/** The full-resolution render's decoded size for the loupe URL it was loaded from; 0 x 0 when it
 * could not be had (409 until the render exists, or a decode failure): the lens says so. */
type Full = {for: string; w: number; h: number};

/** A colour look drawn in the browser: the original through `lut`, blended by `strength` (0..1). */
export type Look = {lut: Lut | null; strength: number};

/** Where the looks `from` and `to` of the original at `base` differ visibly (see lib/diffmap), on
 * a copy at most DIFF_PX on the long side; null while the image or a look (null) is loading,
 * 'failed' when the image could not be loaded. */
function useDiffMap(base: string | null, from: Look | null, to: Look | null) {
  const [pixels, setPixels] = useState<{for: string; data: ImageData | null} | null>(null);
  const have = pixels?.for;
  useEffect(() => {
    if (!base || have === base) return;
    let current = true;
    const img = new Image();
    img.onload = () => {
      if (!current) return;
      const k = Math.min(1, DIFF_PX / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement('canvas');
      c.width = Math.max(1, Math.round(img.naturalWidth * k));
      c.height = Math.max(1, Math.round(img.naturalHeight * k));
      const ctx = c.getContext('2d', {willReadFrequently: true})!;
      ctx.drawImage(img, 0, 0, c.width, c.height);
      setPixels({for: base, data: ctx.getImageData(0, 0, c.width, c.height)});
    };
    img.onerror = () => current && setPixels({for: base, data: null}); // no image: no rings, no endless "Comparing…"
    img.src = base;
    return () => {
      current = false;
    };
  }, [base, have]);
  // primitive deps: the caller's look objects are new on every render, their tables are not
  const [fl, fs, tl, ts] = [from?.lut, from?.strength, to?.lut, to?.strength];
  return useMemo(() => {
    if (!base || !pixels || pixels.for !== base) return null;
    if (!pixels.data) return 'failed';
    if (fs === undefined || ts === undefined) return null;
    const {width: w, height: h, data} = pixels.data;
    const draw = (lut: Lut | null | undefined, strength: number) => {
      const out = new Uint8ClampedArray(data.length);
      if (lut) applyLut(data, out, lut, strength);
      else out.set(data);
      return out;
    };
    return {w, h, regions: diffRegions(draw(fl, fs), draw(tl, ts), w, h)};
  }, [base, pixels, fl, fs, tl, ts]);
}

/** Before/after view: drag the compare handle (or use the arrow keys on it); hold `\` or the button
 * to see the whole original. Zoom with the wheel, a pinch, the buttons or `+`/`-`/`0`; drag pans
 * while zoomed. The loupe (`l`) is a circular lens over the photo that follows the pointer or finger
 * (or arrow keys when focused), showing the full-resolution render at 100 % (the preview
 * magnified until it has loaded). `diff` adds "Show what changed" (`d`): circles around the regions
 * where two colour looks of the photo differ visibly. The lens is moved by direct style writes, not by React state. Both images must have
 * the same aspect ratio. `children` are laid over the photo (face boxes); `loupe` is the
 * full-resolution render's URL, fetched once when the loupe is first turned on; `live` replaces the processed image with the original mapped through a colour table. */
export function Compare({
  before,
  after,
  beforeLabel,
  loupe,
  live,
  overlay,
  diff,
  children,
}: {
  before: string;
  after: string;
  beforeLabel?: string;
  loupe?: string;
  live?: {base: string; lut: Lut | null; strength: number};
  overlay?: React.ReactNode;
  /** `fromOriginal`: `from` is the original (no earlier look of this photo was shown). */
  diff?: {on: boolean; toggle: () => void; base: string; from: Look | null; to: Look | null; fromOriginal: boolean};
  children?: React.ReactNode;
}) {
  const t = useTranslations('compare');
  const td = useTranslations('diffMap');
  const changes = useDiffMap(diff?.on ? diff.base : null, diff?.from ?? null, diff?.to ?? null);
  const diffText = !diff?.on || changes === 'failed'
    ? ''
    : `${td(diff.fromOriginal ? 'pairOriginal' : 'pairPrevious')} · ${!changes ? td('working') : changes.regions.length ? td('found', {count: changes.regions.length}) : td('none')}`;
  const label = beforeLabel ?? t('before');
  const [pos, setPos] = useState(50);
  const [held, setHeld] = useState(false);
  const [view, setView] = useState<View>(FIT);
  const [loupeOn, setLoupeOn] = useState(false);
  const [full, setFull] = useState<Full | null>(null);
  const placeRef = useRef<() => void>(() => {});
  const lens = useRef<HTMLDivElement>(null);
  const point = useRef<Point | null>(null); // the loupe's photo point (0..1)
  const lifted = useRef(false); // a finger drives the lens: it sits above the finger
  const frame = useRef<HTMLDivElement>(null);
  const handleRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef(view);
  const pointers = useRef(new Map<number, Point>());
  const gesture = useRef<Gesture | null>(null);

  const box = () => frame.current!.getBoundingClientRect();
  const local = (e: {clientX: number; clientY: number}): Point => {
    const r = box();
    return [e.clientX - r.left, e.clientY - r.top];
  };
  const update = (f: (v: View, w: number, h: number) => View) => {
    const r = box();
    setView((viewRef.current = f(viewRef.current, r.width, r.height)));
  };
  const zoom = (factor: number) => update((v, w, h) => zoomAt(v, factor, w / 2, h / 2, w, h));
  const fit = () => update(() => FIT);
  const toggleLoupe = () => {
    if (!loupeOn && !point.current) {
      const r = frame.current?.getBoundingClientRect();
      point.current = r && r.width > 0 && r.height > 0 ? toPhoto(viewRef.current, r.width / 2, r.height / 2, r.width, r.height) : [0.5, 0.5];
    }
    setLoupeOn((on) => !on);
  };
  const toggleDiff = () => diff?.toggle();
  const keyActions = useRef({zoom, fit, toggleLoupe, toggleDiff});
  useEffect(() => {
    keyActions.current = {zoom, fit, toggleLoupe, toggleDiff};
  });

  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      if (shouldIgnoreGlobalKey(e) || e.ctrlKey || e.metaKey || e.altKey) return;
      const a = keyActions.current;
      if (e.key === '\\') setHeld(true);
      else if (e.key === '+' || e.key === '=') a.zoom(STEP);
      else if (e.key === '-') a.zoom(1 / STEP);
      else if (e.key === '0') a.fit();
      else if ((e.key === 'l' || e.key === 'L') && !e.repeat) a.toggleLoupe();
      else if ((e.key === 'd' || e.key === 'D') && !e.repeat) a.toggleDiff();
    };
    const up = (e: KeyboardEvent) => e.key === '\\' && setHeld(false);
    const blur = () => setHeld(false);
    window.addEventListener('keydown', down);
    window.addEventListener('keyup', up);
    window.addEventListener('blur', blur);
    return () => {
      window.removeEventListener('keydown', down);
      window.removeEventListener('keyup', up);
      window.removeEventListener('blur', blur);
    };
  }, []);

  useEffect(() => {
    // native and not passive: React's onWheel cannot stop the page from scrolling
    const el = frame.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const f = wheelFactor(e.deltaY);
      const {scale} = viewRef.current;
      if ((f < 1 && scale <= 1) || (f > 1 && scale >= MAX_SCALE)) return; // nothing to zoom: scroll
      e.preventDefault();
      const r = el.getBoundingClientRect();
      setView((viewRef.current = zoomAt(viewRef.current, f, e.clientX - r.left, e.clientY - r.top, r.width, r.height)));
    };
    el.addEventListener('wheel', onWheel, {passive: false});
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  const cur = full && full.for === loupe ? full : null; // the render of this photo version
  const ready = Boolean(cur && cur.w > 0);
  useEffect(() => {
    if (!loupe || !loupeOn || ready) return;
    let stale = false;
    const img = new Image();
    img.src = loupe; // the URL names the render and is cached for good: the lens background reuses it
    img.decode().then(
      () => stale || setFull({for: loupe, w: img.naturalWidth, h: img.naturalHeight}),
      () => stale || setFull({for: loupe, w: 0, h: 0}),
    );
    return () => {
      stale = true;
    };
  }, [loupe, loupeOn, ready]);

  /** Put the lens and its image where the point is: style writes, no render per pointer move. */
  const placeLens = () => {
    const el = lens.current;
    const p = point.current;
    const f = frame.current;
    if (!el || !p || !f) return;
    const r = f.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const m = Math.max(LOUPE_PREVIEW_ZOOM, viewRef.current.scale * 2);
    // 1:1 device pixels once the render is there, else the preview magnified
    const imgW = ready && cur ? cur.w / dpr : r.width * m;
    const imgH = ready && cur ? cur.h / dpr : r.height * m;
    const l = loupeLayout(viewRef.current, p, r.width, r.height, LOUPE_CSS_PX / 2, lifted.current ? LOUPE_TOUCH_OFFSET_PX : 0, imgW, imgH);
    el.style.left = `${l.left}px`;
    el.style.top = `${l.top}px`;
    el.style.backgroundSize = `${imgW}px ${imgH}px`;
    el.style.backgroundPosition = `${l.bgX}px ${l.bgY}px`;
  };
  useLayoutEffect(() => {
    placeRef.current = placeLens;
    placeLens(); // after every render: a zoom, a pan or a new image moves the lens too
  });
  useEffect(() => {
    // the frame changes size without a render of ours (window, rotation, next photo's ratio)
    const el = frame.current;
    if (!el) return;
    const ro = new ResizeObserver(() => placeRef.current());
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  function onPointerDown(e: React.PointerEvent) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    const p = local(e);
    const r = box();
    if (e.pointerType === 'touch') pointers.current.set(e.pointerId, p);
    const ps = [...pointers.current.values()];
    if (ps.length === 2) {
      gesture.current = {kind: 'pinch', dist: Math.max(1, Math.hypot(ps[0][0] - ps[1][0], ps[0][1] - ps[1][1])), view: viewRef.current};
      frame.current?.setPointerCapture(e.pointerId);
      e.preventDefault();
      return;
    }

    const stageW = r.width * viewRef.current.scale;
    const stageX = p[0] - viewRef.current.x;
    const targetIsHandle = e.target instanceof Element && !!e.target.closest('.compare-handle');
    if (!held && (targetIsHandle || hitsHandle(pos / 100, stageX, stageW, HANDLE_HIT_PX, p[1], r.height))) {
      pointers.current.set(e.pointerId, p);
      gesture.current = {kind: 'divider', start: pos / 100, startX: p[0], width: stageW};
      frame.current?.setPointerCapture(e.pointerId);
      handleRef.current?.focus({preventScroll: true});
      e.preventDefault();
      return;
    }

    if (loupe && loupeOn && e.pointerType === 'touch') {
      pointers.current.set(e.pointerId, p);
      gesture.current = {kind: 'loupe'};
      lifted.current = true;
      point.current = toPhoto(viewRef.current, p[0], p[1], r.width, r.height);
      placeLens();
      frame.current?.setPointerCapture(e.pointerId);
      e.preventDefault();
      return;
    }

    if (viewRef.current.scale > 1) {
      pointers.current.set(e.pointerId, p);
      gesture.current = {kind: 'pan', start: p, view: viewRef.current};
      frame.current?.setPointerCapture(e.pointerId);
      e.preventDefault();
    }
  }
  function onPointerMove(e: React.PointerEvent) {
    const p = local(e);
    const g = gesture.current;
    if (pointers.current.has(e.pointerId)) {
      pointers.current.set(e.pointerId, p);
      if (g?.kind === 'divider') setPos(dividerAfterDrag(g.start, g.startX, p[0], g.width) * 100);
      else if (g?.kind === 'loupe') {
        const r = box();
        lifted.current = true;
        point.current = toPhoto(viewRef.current, p[0], p[1], r.width, r.height);
        placeLens();
      } else if (g?.kind === 'pan') update((_, w, h) => panBy(g.view, p[0] - g.start[0], p[1] - g.start[1], w, h));
      else if (g?.kind === 'pinch') {
        const ps = [...pointers.current.values()];
        if (ps.length < 2) return;
        const dist = Math.hypot(ps[0][0] - ps[1][0], ps[0][1] - ps[1][1]);
        update((_, w, h) => zoomAt(g.view, dist / g.dist, (ps[0][0] + ps[1][0]) / 2, (ps[0][1] + ps[1][1]) / 2, w, h));
      }
    }
    // the mouse lens follows the pointer in the view as it is now (a pan just moved it)
    if (loupe && loupeOn && e.pointerType !== 'touch' && g?.kind !== 'divider') {
      const r = box();
      lifted.current = false;
      point.current = toPhoto(viewRef.current, p[0], p[1], r.width, r.height);
      placeLens();
    }
  }
  function onPointerUp(e: React.PointerEvent) {
    pointers.current.delete(e.pointerId);
    if (pointers.current.size === 0 || gesture.current?.kind === 'pinch') gesture.current = null;
  }
  function onHandleKeyDown(e: React.KeyboardEvent) {
    const step = e.shiftKey ? 5 : 1;
    let next: number | null = null;
    if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') next = Math.max(0, pos - step);
    else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') next = Math.min(100, pos + step);
    else if (e.key === 'PageDown') next = Math.max(0, pos - 10);
    else if (e.key === 'PageUp') next = Math.min(100, pos + 10);
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = 100;
    else return;
    e.preventDefault();
    e.stopPropagation();
    setPos(next);
  }
  function onKeyDown(e: React.KeyboardEvent) {
    if (e.target !== e.currentTarget) return; // the handle and the face boxes have their own keys
    const arrows: Record<string, Point> = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    if (!(e.key in arrows)) return;
    e.preventDefault();
    e.stopPropagation(); // the Review screen's arrow keys browse photos
    const [dx, dy] = arrows[e.key];
    const [x, y] = point.current ?? [0.5, 0.5];
    const next: Point = [Math.min(1, Math.max(0, x + dx * NUDGE)), Math.min(1, Math.max(0, y + dy * NUDGE))];
    lifted.current = false;
    point.current = next;
    placeLens();
    update((v, w, h) => keepInView(v, next[0], next[1], w, h));
  }

  const split = held ? 100 : pos;
  const zoomed = view.scale > 1;
  const showLoupe = Boolean(loupe && loupeOn);
  const splitLeft = `calc(${view.x}px + ${split * view.scale}%)`;
  const frameClass = ['compare', zoomed && 'zoomed', showLoupe && 'loupe-on'].filter(Boolean).join(' ');

  return (
    <figure className="compare-wrap">
      <div className="compare-frame">
        <div
          ref={frame}
          className={frameClass}
          tabIndex={0}
          role="group"
          aria-label={t('viewer')}
          aria-describedby={diff ? 'compare-keys diff-keys' : 'compare-keys'}
          onKeyDown={onKeyDown}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
        >
          <div className="stage" style={{transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`}}>
            {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
            <img src={before} alt={label} onLoad={keepRatio} draggable={false} />
            {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
            <img src={after} alt={live ? '' : t('after')} style={{clipPath: `inset(0 0 0 ${split}%)`}} draggable={false} />
            {/* drawn over the server's image, which shows until the first frame is ready */}
            {live && <LivePreview {...live} alt={t('after')} style={{clipPath: `inset(0 0 0 ${split}%)`}} />}
            {diff?.on && changes && changes !== 'failed' && changes.regions.length > 0 && (
              <svg className="diff-layer" viewBox={`0 0 ${changes.w} ${changes.h}`} preserveAspectRatio="none" aria-hidden="true">
                {changes.regions.map((r) => {
                  const pad = Math.max(changes.w, changes.h) / 40;
                  const [cx, cy] = [r.x + r.w / 2, r.y + r.h / 2];
                  // padded around the box, but inside the photo: a whole-photo change keeps its ring
                  const [rx, ry] = [Math.min(r.w / 2 + pad, cx, changes.w - cx), Math.min(r.h / 2 + pad, cy, changes.h - cy)];
                  return <ellipse key={`${r.x},${r.y}`} cx={cx} cy={cy} rx={rx} ry={ry} />;
                })}
              </svg>
            )}
            {children}
          </div>
          <span className="compare-line" style={{left: splitLeft}} aria-hidden="true" />
          <div
            ref={handleRef}
            className="compare-handle"
            role="slider"
            tabIndex={0}
            aria-label={t('slider')}
            aria-orientation="horizontal"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(pos)}
            style={{left: splitLeft}}
            onKeyDown={onHandleKeyDown}
          >
            <span aria-hidden="true">↔</span>
          </div>
          {overlay}
          {diffText && (
            <span className="chip diff-chip" aria-hidden="true">
              {diffText}
            </span>
          )}
          {showLoupe && (
            <div
              ref={lens}
              className="loupe"
              role="img"
              aria-label={t('loupeLabel')}
              style={cur && !ready ? undefined : {backgroundImage: `url("${ready ? loupe : after}")`}}
            >
              {cur && !ready && <small aria-hidden="true">{t('loupePending')}</small>}
            </div>
          )}
        </div>
      </div>
      <figcaption>
        <span>{label}</span>
        <button
          type="button"
          className="btn"
          aria-pressed={held}
          onPointerDown={() => setHeld(true)}
          onPointerUp={() => setHeld(false)}
          onPointerLeave={() => setHeld(false)}
          onKeyDown={(e) => (e.key === ' ' || e.key === 'Enter') && setHeld(true)}
          onKeyUp={() => setHeld(false)}
        >
          {t('hold')}
        </button>
        <span className="toolbar" role="group" aria-label={t('zoomTools')}>
          <button type="button" className="btn" onClick={() => zoom(1 / STEP)} disabled={!zoomed} aria-label={t('zoomOut')} aria-keyshortcuts="-">
            −
          </button>
          <output>{Math.round(view.scale * 100)} %</output>
          <button type="button" className="btn" onClick={() => zoom(STEP)} disabled={view.scale >= MAX_SCALE} aria-label={t('zoomIn')} aria-keyshortcuts="+">
            +
          </button>
          <button type="button" className="btn" onClick={fit} disabled={!zoomed} aria-keyshortcuts="0">
            {t('fit')}
          </button>
          {loupe && (
            <button type="button" className="btn" aria-pressed={loupeOn} onClick={toggleLoupe} aria-keyshortcuts="L">
              {t('loupe')}
            </button>
          )}
          {diff && (
            <button type="button" className="btn" aria-pressed={diff.on} onClick={diff.toggle} aria-keyshortcuts="D" aria-describedby="diff-keys">
              {td('toggle')}
            </button>
          )}
        </span>
        <span>{t('after')}</span>
      </figcaption>
      <span className="sr-only" role="status">
        {showLoupe && cur && !ready ? t('loupePending') : diffText}
      </span>
      <small id="compare-keys" className="sr-only">
        {t('keys')}
      </small>
      {diff && (
        <small id="diff-keys" className="sr-only">
          {td('keys')}
        </small>
      )}
    </figure>
  );
}
