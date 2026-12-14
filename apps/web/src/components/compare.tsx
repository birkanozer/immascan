'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {LivePreview} from '@/components/live-preview';
import {dividerAfterDrag, hitsHandle} from '@/lib/drag';
import type {Lut} from '@/lib/lut';
import {FIT, keepInView, MAX_SCALE, NUDGE, panBy, STEP, toPhoto, type View, wheelFactor, zoomAt} from '@/lib/zoom';

/** Lets CSS size the photo to the window: the figure gets the image's aspect ratio as `--ar`. */
export const keepRatio = (e: React.SyntheticEvent<HTMLImageElement>) => {
  const img = e.currentTarget;
  img.closest('figure')?.style.setProperty('--ar', String(img.naturalWidth / img.naturalHeight));
};

const LOUPE_CSS_PX = 160;
const LOUPE_TOUCH_OFFSET_PX = 96;
const HANDLE_HIT_PX = 30;
type Point = [number, number];
type Gesture =
  | {kind: 'pan'; start: Point; view: View}
  | {kind: 'pinch'; dist: number; view: View}
  | {kind: 'divider'; start: number; startX: number; width: number}
  | {kind: 'loupe'};

const typing = (e: KeyboardEvent) => e.target instanceof HTMLElement && e.target.matches('input:not([type=range]), textarea, select');
const round = (v: number) => Math.round(v * 500) / 500;

/** Before/after view: drag the compare handle (or use the arrow keys on it); hold `\` or the button
 * to see the whole original. Zoom with the wheel, a pinch, the buttons or `+`/`-`/`0`; drag pans
 * while zoomed. The loupe (`l`) is a circular lens over the photo that follows the pointer or finger
 * (or arrow keys when focused), showing the full-resolution render at 100 %. Both images must have
 * the same aspect ratio. `children` are laid over the photo (face boxes); `loupe` is the loupe
 * endpoint; `live` replaces the processed image with the original mapped through a colour table. */
export function Compare({
  before,
  after,
  beforeLabel,
  loupe,
  live,
  overlay,
  children,
}: {
  before: string;
  after: string;
  beforeLabel?: string;
  loupe?: string;
  live?: {base: string; lut: Lut | null; strength: number};
  overlay?: React.ReactNode;
  children?: React.ReactNode;
}) {
  const t = useTranslations('compare');
  const label = beforeLabel ?? t('before');
  const [pos, setPos] = useState(50);
  const [held, setHeld] = useState(false);
  const [view, setView] = useState<View>(FIT);
  const [loupeOn, setLoupeOn] = useState(false);
  const [loupeTouch, setLoupeTouch] = useState(false);
  const [point, setPoint] = useState<Point | null>(null);
  // the loupe image as an object URL; 'pending' while the render is not there (409)
  const [loupeSrc, setLoupeSrc] = useState<string | null>(null);
  const loupeBlob = useRef<string | null>(null);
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
    setView((v) => (viewRef.current = f(v, r.width, r.height)));
  };
  const zoom = (factor: number) => update((v, w, h) => zoomAt(v, factor, w / 2, h / 2, w, h));
  const fit = () => update(() => FIT);
  const toggleLoupe = () => {
    if (!loupeOn && !point) {
      const r = frame.current?.getBoundingClientRect();
      setPoint(r && r.width > 0 && r.height > 0 ? toPhoto(viewRef.current, r.width / 2, r.height / 2, r.width, r.height) : [0.5, 0.5]);
    }
    setLoupeOn((on) => !on);
  };
  const keyActions = useRef({zoom, fit, toggleLoupe});
  useEffect(() => {
    keyActions.current = {zoom, fit, toggleLoupe};
  });

  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      if (typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
      const a = keyActions.current;
      if (e.key === '\\') setHeld(true);
      else if (e.key === '+' || e.key === '=') a.zoom(STEP);
      else if (e.key === '-') a.zoom(1 / STEP);
      else if (e.key === '0') a.fit();
      else if ((e.key === 'l' || e.key === 'L') && !e.repeat) a.toggleLoupe();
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
      setView((v) => (viewRef.current = zoomAt(v, f, e.clientX - r.left, e.clientY - r.top, r.width, r.height)));
    };
    el.addEventListener('wheel', onWheel, {passive: false});
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  useEffect(() => {
    if (!loupe || !loupeOn || !point) return;
    const size = Math.min(512, Math.round(LOUPE_CSS_PX * (window.devicePixelRatio || 1)));
    const url = `${loupe}${loupe.includes('?') ? '&' : '?'}x=${round(point[0])}&y=${round(point[1])}&size=${size}`;
    // after the pointer rests 100 ms, and the newest point wins: a Pi crops one JPEG per request
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(url, {credentials: 'include', signal: abort.signal});
        const next = res.ok ? URL.createObjectURL(await res.blob()) : 'pending';
        if (loupeBlob.current) URL.revokeObjectURL(loupeBlob.current);
        loupeBlob.current = res.ok ? next : null;
        setLoupeSrc(next);
      } catch {
        // aborted by a newer point, or offline: the last image stays
      }
    }, 100);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [loupe, loupeOn, point]);
  useEffect(() => () => {
    if (loupeBlob.current) URL.revokeObjectURL(loupeBlob.current);
  }, []);

  function onPointerDown(e: React.PointerEvent) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    const p = local(e);
    const r = box();
    if (e.pointerType === 'touch') pointers.current.set(e.pointerId, p);
    const ps = [...pointers.current.values()];
    if (ps.length === 2) {
      gesture.current = {kind: 'pinch', dist: Math.hypot(ps[0][0] - ps[1][0], ps[0][1] - ps[1][1]), view: viewRef.current};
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
      setLoupeTouch(true);
      setPoint(toPhoto(viewRef.current, p[0], p[1], r.width, r.height));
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
    if (loupe && loupeOn && e.pointerType !== 'touch' && g?.kind !== 'divider') {
      const r = box();
      setLoupeTouch(false);
      setPoint(toPhoto(viewRef.current, p[0], p[1], r.width, r.height));
    }
    if (!pointers.current.has(e.pointerId)) return;
    pointers.current.set(e.pointerId, p);
    if (g?.kind === 'divider') setPos(dividerAfterDrag(g.start, g.startX, p[0], g.width) * 100);
    else if (g?.kind === 'loupe') {
      const r = box();
      setLoupeTouch(true);
      setPoint(toPhoto(viewRef.current, p[0], p[1], r.width, r.height));
    } else if (g?.kind === 'pan') update((_, w, h) => panBy(g.view, p[0] - g.start[0], p[1] - g.start[1], w, h));
    else if (g?.kind === 'pinch') {
      const ps = [...pointers.current.values()];
      if (ps.length < 2) return;
      const dist = Math.hypot(ps[0][0] - ps[1][0], ps[0][1] - ps[1][1]);
      update((_, w, h) => zoomAt(g.view, dist / g.dist, (ps[0][0] + ps[1][0]) / 2, (ps[0][1] + ps[1][1]) / 2, w, h));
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
    const [x, y] = point ?? [0.5, 0.5];
    const next: Point = [Math.min(1, Math.max(0, x + dx * NUDGE)), Math.min(1, Math.max(0, y + dy * NUDGE))];
    setLoupeTouch(false);
    setPoint(next);
    update((v, w, h) => keepInView(v, next[0], next[1], w, h));
  }

  const split = held ? 100 : pos;
  const zoomed = view.scale > 1;
  const showLoupe = Boolean(loupe && loupeOn && point);
  const splitLeft = `calc(${view.x}px + ${split * view.scale}%)`;
  const loupeRadius = LOUPE_CSS_PX / 2;
  const loupeOffsetY = loupeTouch ? LOUPE_TOUCH_OFFSET_PX : 0;
  const loupeStyle =
    showLoupe && point
      ? {
          left: `clamp(min(50%, ${loupeRadius}px), calc(${view.x}px + ${point[0] * 100 * view.scale}%), max(50%, calc(100% - ${loupeRadius}px)))`,
          top: `clamp(min(50%, ${loupeRadius}px), calc(${view.y}px + ${point[1] * 100 * view.scale}% - ${loupeOffsetY}px), max(50%, calc(100% - ${loupeRadius}px)))`,
        }
      : undefined;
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
          aria-describedby="compare-keys"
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
          {showLoupe && (
            <div className="loupe" style={loupeStyle} role="img" aria-label={t('loupeLabel')}>
              {loupeSrc && loupeSrc !== 'pending' ? (
                // eslint-disable-next-line @next/next/no-img-element -- static export, API-served image
                <img src={loupeSrc} alt="" />
              ) : (
                <small>{t(loupeSrc ? 'loupePending' : 'loupeHint')}</small>
              )}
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
          <output aria-live="polite">{Math.round(view.scale * 100)} %</output>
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
        </span>
        <span>{t('after')}</span>
      </figcaption>
      <small id="compare-keys" className="sr-only">
        {t('keys')}
      </small>
    </figure>
  );
}
