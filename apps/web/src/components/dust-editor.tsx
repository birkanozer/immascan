'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {keepRatio} from '@/components/compare';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {shouldIgnoreGlobalKey} from '@/lib/keyboard';
import {canvasPoint, moveCursor, toMask, toOverlay} from '@/lib/mask';
import {FIT, keepInView, MAX_SCALE, panBy, STEP, type View, wheelFactor, zoomAt} from '@/lib/zoom';

type Point = [number, number];

/** Paint over the photo to add to the detected dust mask or erase from it; saving approves
 * it. The mask comes and goes in the photo's displayed orientation (the API turns it).
 * Zoom with the wheel (at the pointer), a two-finger pinch, the buttons or `+`/`-`/`0`; pan
 * with the middle mouse button, or with one finger / the mouse once Move is on. The brush keeps
 * its size on screen at every zoom. */
export function DustEditor({
  photoId,
  version,
  image,
  after,
  onDone,
}: {
  photoId: string;
  version: string;
  image: string;
  after: string;
  onDone: (saved: boolean) => void;
}) {
  const t = useTranslations('restore');
  const tc = useTranslations('compare');
  const [split, setSplit] = useState(100); // % of the width showing the original (rest: processed)
  const [held, setHeld] = useState(false); // `\` or the button: the original alone, no mask
  const te = useTranslations();
  const canvas = useRef<HTMLCanvasElement>(null);
  const [erase, setErase] = useState(false);
  const [size, setSize] = useState(12);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const drawing = useRef(false);
  const [view, setView] = useState<View>(FIT);
  const [hand, setHand] = useState(false); // Move: a drag pans instead of painting
  const frame = useRef<HTMLDivElement>(null);
  const viewRef = useRef(view);
  const pointers = useRef(new Map<number, Point>());
  const gesture = useRef<{kind: 'pan'; start: Point; view: View} | {kind: 'pinch'; dist: number; view: View} | null>(null);

  const update = (f: (v: View, w: number, h: number) => View) => {
    const r = frame.current!.getBoundingClientRect();
    setView((viewRef.current = f(viewRef.current, r.width, r.height)));
  };
  const zoom = (factor: number) => update((v, w, h) => zoomAt(v, factor, w / 2, h / 2, w, h));
  const fit = () => update(() => FIT);
  const keyActions = useRef({zoom, fit});
  useEffect(() => {
    keyActions.current = {zoom, fit};
  });
  const [dims, setDims] = useState<[number, number]>([1, 1]); // canvas px, for the cursor ring

  useEffect(() => {
    const typing = (e: KeyboardEvent) => e.target instanceof HTMLElement && e.target.matches('input:not([type=range]), textarea');
    const down = (e: KeyboardEvent) => {
      if (e.key === '\\' && !typing(e)) setHeld(true);
      // with the canvas focused its own keys apply (`+` and `-` size the brush)
      else if (!shouldIgnoreGlobalKey(e) && !e.ctrlKey && !e.metaKey && !e.altKey) {
        if (e.key === '+' || e.key === '=') keyActions.current.zoom(STEP);
        else if (e.key === '-') keyActions.current.zoom(1 / STEP);
        else if (e.key === '0') keyActions.current.fit();
      }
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

  useEffect(() => {
    const img = new Image();
    img.onload = () => {
      const c = canvas.current;
      const ctx = c?.getContext('2d');
      if (!c || !ctx) return;
      c.width = img.naturalWidth;
      c.height = img.naturalHeight;
      setDims([c.width, c.height]);
      ctx.drawImage(img, 0, 0);
      const data = ctx.getImageData(0, 0, c.width, c.height);
      toOverlay(data.data);
      ctx.putImageData(data, 0, 0);
    };
    img.onerror = () => setError('dustmask_not_found');
    img.src = `/api/photos/${photoId}/dustmask?v=${encodeURIComponent(version)}`;
  }, [photoId, version]);

  const last = useRef<[number, number] | null>(null);
  const [cursor, setCursor] = useState<[number, number] | null>(null); // keyboard brush, canvas px
  const keyPainting = useRef(false);

  /** Brush stroke in canvas px from `from` to `to`; the size is in screen px (the canvas rect is
   * the zoomed one, so the stroke shrinks in canvas px as the view zooms in). */
  function stroke(from: [number, number], to: [number, number]) {
    const c = canvas.current;
    const ctx = c?.getContext('2d');
    if (!c || !ctx) return;
    ctx.globalCompositeOperation = erase ? 'destination-out' : 'source-over';
    ctx.strokeStyle = '#ff0000';
    ctx.lineWidth = (size * c.width) / c.getBoundingClientRect().width;
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(...from); // a stroke from the last point: a fast drag leaves no gaps
    ctx.lineTo(...to);
    ctx.stroke();
  }

  const local = (e: {clientX: number; clientY: number}): Point => {
    const r = frame.current!.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  };
  const pinchDist = (ps: Point[]) => Math.max(1, Math.hypot(ps[0][0] - ps[1][0], ps[0][1] - ps[1][1])); // never 0: it divides

  function paintAt(clientX: number, clientY: number) {
    const c = canvas.current;
    if (!c || !drawing.current) return;
    const p = canvasPoint(clientX, clientY, c.getBoundingClientRect(), c.width, c.height);
    stroke(last.current ?? p, p);
    last.current = p;
  }
  function begin(x: number, y: number) {
    drawing.current = true;
    last.current = null;
    paintAt(x, y);
  }
  // A finger paints only once it has moved a few px or rested a moment: a second finger landing
  // first (a pinch) must leave no dot on the mask, which has no undo. A tap still paints.
  const tap = useRef<{x: number; y: number; timer: ReturnType<typeof setTimeout>} | null>(null);
  function startTap() {
    const t = tap.current;
    if (!t) return;
    clearTimeout(t.timer);
    tap.current = null;
    begin(t.x, t.y);
  }
  function cancelTap() {
    if (tap.current) clearTimeout(tap.current.timer);
    tap.current = null;
  }
  useEffect(() => cancelTap, []);

  function onDown(e: React.PointerEvent<HTMLCanvasElement>) {
    if (e.pointerType === 'mouse' && e.button !== 0 && e.button !== 1) return;
    const p = local(e);
    if (e.pointerType === 'touch') pointers.current.set(e.pointerId, p);
    const ps = [...pointers.current.values()];
    cancelTap();
    if (ps.length >= 2) {
      // more than one finger never paints; whatever the first one began stays, then pinch
      drawing.current = false;
      last.current = null;
      if (ps.length === 2) gesture.current = {kind: 'pinch', dist: pinchDist(ps), view: viewRef.current};
    } else if (e.button === 1 || hand) {
      pointers.current.set(e.pointerId, p);
      gesture.current = {kind: 'pan', start: p, view: viewRef.current};
    } else if (e.pointerType === 'touch') tap.current = {x: e.clientX, y: e.clientY, timer: setTimeout(startTap, 60)};
    else begin(e.clientX, e.clientY);
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function onMove(e: React.PointerEvent<HTMLCanvasElement>) {
    const g = gesture.current;
    if (!g) {
      if (tap.current && Math.hypot(e.clientX - tap.current.x, e.clientY - tap.current.y) > 4) startTap();
      return paintAt(e.clientX, e.clientY);
    }
    const p = local(e);
    if (!pointers.current.has(e.pointerId)) return;
    pointers.current.set(e.pointerId, p);
    if (g.kind === 'pan') update((_, w, h) => panBy(g.view, p[0] - g.start[0], p[1] - g.start[1], w, h));
    else {
      const ps = [...pointers.current.values()];
      if (ps.length < 2) return;
      update((_, w, h) => zoomAt(g.view, pinchDist(ps) / g.dist, (ps[0][0] + ps[1][0]) / 2, (ps[0][1] + ps[1][1]) / 2, w, h));
    }
  }
  /** A stroke or gesture ends (lift, cancel, or the canvas lost the pointer, e.g. hidden by `\`). */
  function end(e: React.PointerEvent<HTMLCanvasElement>) {
    pointers.current.delete(e.pointerId);
    const left = [...pointers.current.values()];
    if (left.length === 0) gesture.current = null;
    else if (gesture.current?.kind === 'pinch') {
      // one finger of a pinch lifted: the other pans in Move mode, else it does nothing (no stray stroke)
      gesture.current = hand ? {kind: 'pan', start: left[0], view: viewRef.current} : null;
    }
    drawing.current = false;
    last.current = null;
  }
  function onUp(e: React.PointerEvent<HTMLCanvasElement>) {
    startTap(); // a tap
    end(e);
  }
  function onCancel(e: React.PointerEvent<HTMLCanvasElement>) {
    cancelTap();
    end(e);
  }

  // keyboard: arrows move the brush (Shift: faster), Space held paints or erases, + and - size
  function onKey(e: React.KeyboardEvent<HTMLCanvasElement>) {
    const c = canvas.current;
    if (!c || e.ctrlKey || e.metaKey || e.altKey) return; // the browser's own shortcuts
    const at = cursor ?? [c.width / 2, c.height / 2];
    const px = c.width / c.getBoundingClientRect().width; // canvas px per screen px
    const next = moveCursor(at, e.key, (e.shiftKey ? 32 : 8) * px, c.width, c.height);
    if (next) {
      if (keyPainting.current) stroke(at, next);
      setCursor(next);
      update((v, w, h) => keepInView(v, next[0] / c.width, next[1] / c.height, w, h));
    } else if (e.key === ' ') {
      if (!e.repeat) stroke(at, at);
      keyPainting.current = true;
      setCursor(at);
    } else if (e.key === '+' || e.key === '=') setSize((v) => Math.min(60, v + 2));
    else if (e.key === '-') setSize((v) => Math.max(4, v - 2));
    else if (e.key === 'z' || e.key === 'Z') zoom(e.shiftKey ? 1 / STEP : STEP);
    else if (e.key === '0') fit();
    else return;
    e.preventDefault();
  }

  async function save() {
    const c = canvas.current;
    const ctx = c?.getContext('2d');
    if (!c || !ctx) return;
    setSaving(true);
    setError(null);
    const out = document.createElement('canvas');
    out.width = c.width;
    out.height = c.height;
    const data = ctx.getImageData(0, 0, c.width, c.height);
    toMask(data.data);
    out.getContext('2d')?.putImageData(data, 0, 0);
    const png = await new Promise<Blob | null>((r) => out.toBlob(r, 'image/png'));
    try {
      if (!png) throw new Error();
      await api(`/photos/${photoId}/dustmask`, 'PUT', png);
      onDone(true);
    } catch (err) {
      setError(errorCode(err));
      setSaving(false);
    }
  }

  const zoomed = view.scale > 1;
  return (
    <figure className="compare-wrap">
      <div className="compare-frame">
        <div ref={frame} className={`compare dust-editor${zoomed ? ' zoomed' : ''}${hand ? ' hand' : ''}`}>
          <div className="stage" style={{transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`}}>
            {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
            <img src={image} alt={t('original')} onLoad={keepRatio} draggable={false} />
            {!held && split < 100 && (
              /* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */
              <img src={after} alt={tc('after')} className="dust-after" style={{clipPath: `inset(0 0 0 ${split}%)`}} draggable={false} />
            )}
            <canvas
              style={held ? {visibility: 'hidden'} : undefined}
              ref={canvas}
              tabIndex={0}
              role="application"
              aria-label={t('maskCanvas')}
              onKeyDown={onKey}
              onKeyUp={(e) => e.key === ' ' && (keyPainting.current = false)}
              onBlur={() => (keyPainting.current = false)}
              onPointerDown={onDown}
              onPointerMove={onMove}
              onPointerUp={onUp}
              onPointerCancel={onCancel}
              onLostPointerCapture={onCancel}
              onMouseDown={(e) => e.button === 1 && e.preventDefault()} // no middle-click autoscroll
            />
          </div>
          {cursor && (
            // outside the stage: the ring keeps its size and border on screen at every zoom
            <span
              className="brush-cursor"
              aria-hidden="true"
              style={{
                left: `calc(${view.x}px + ${(cursor[0] / dims[0]) * 100 * view.scale}%)`,
                top: `calc(${view.y}px + ${(cursor[1] / dims[1]) * 100 * view.scale}%)`,
                width: size,
                height: size,
              }}
            />
          )}
        </div>
      </div>
      <figcaption className="toolbar">
        <button type="button" className="btn" aria-pressed={!erase} onClick={() => setErase(false)}>
          {t('brushAdd')}
        </button>
        <button type="button" className="btn" aria-pressed={erase} onClick={() => setErase(true)}>
          {t('brushErase')}
        </button>
        <label className="check">
          {t('brushSize')}
          <input type="range" min={4} max={60} value={size} onChange={(e) => setSize(Number(e.target.value))} />
        </label>
        <label className="check">
          {tc('after')}
          <input type="range" min={0} max={100} value={100 - split} onChange={(e) => setSplit(100 - Number(e.target.value))} aria-label={tc('slider')} />
        </label>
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
          {tc('hold')}
        </button>
        <span className="toolbar" role="group" aria-label={tc('zoomTools')}>
          <button type="button" className="btn" onClick={() => zoom(1 / STEP)} disabled={!zoomed} aria-label={tc('zoomOut')} aria-keyshortcuts="-">
            −
          </button>
          <output>{Math.round(view.scale * 100)} %</output>
          <button type="button" className="btn" onClick={() => zoom(STEP)} disabled={view.scale >= MAX_SCALE} aria-label={tc('zoomIn')} aria-keyshortcuts="+">
            +
          </button>
          <button type="button" className="btn" onClick={fit} disabled={!zoomed} aria-keyshortcuts="0">
            {tc('fit')}
          </button>
          <button type="button" className="btn" aria-pressed={hand} onClick={() => setHand((h) => !h)}>
            {t('hand')}
          </button>
        </span>
        <span className="spacer" />
        <button type="button" className="btn" onClick={() => onDone(false)}>
          {t('cancel')}
        </button>
        <button type="button" className="btn primary" disabled={saving} onClick={save}>
          {t('saveMask')}
        </button>
      </figcaption>
      {error && <p role="alert">{te(errorKey(error))}</p>}
    </figure>
  );
}
