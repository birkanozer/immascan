'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {keepRatio} from '@/components/compare';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {canvasPoint, moveCursor, toMask, toOverlay} from '@/lib/mask';

/** Paint over the photo to add to the detected dust mask or erase from it; saving approves
 * it. The mask comes and goes in the photo's displayed orientation (the API turns it). */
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
  const [dims, setDims] = useState<[number, number]>([1, 1]); // canvas px, for the cursor ring

  useEffect(() => {
    const typing = (e: KeyboardEvent) => e.target instanceof HTMLElement && e.target.matches('input:not([type=range]), textarea');
    const down = (e: KeyboardEvent) => e.key === '\\' && !typing(e) && setHeld(true);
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

  /** Brush stroke in canvas px from `from` to `to`; the size is in screen px. */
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

  function paint(e: React.PointerEvent<HTMLCanvasElement>) {
    const c = canvas.current;
    if (!c || !drawing.current) return;
    const p = canvasPoint(e.clientX, e.clientY, c.getBoundingClientRect(), c.width, c.height);
    stroke(last.current ?? p, p);
    last.current = p;
  }

  // keyboard: arrows move the brush (Shift: faster), Space held paints or erases, + and - size
  function onKey(e: React.KeyboardEvent<HTMLCanvasElement>) {
    const c = canvas.current;
    if (!c) return;
    const at = cursor ?? [c.width / 2, c.height / 2];
    const px = c.width / c.getBoundingClientRect().width; // canvas px per screen px
    const next = moveCursor(at, e.key, (e.shiftKey ? 32 : 8) * px, c.width, c.height);
    if (next) {
      if (keyPainting.current) stroke(at, next);
      setCursor(next);
    } else if (e.key === ' ') {
      if (!e.repeat) stroke(at, at);
      keyPainting.current = true;
      setCursor(at);
    } else if (e.key === '+' || e.key === '=') setSize((v) => Math.min(60, v + 2));
    else if (e.key === '-') setSize((v) => Math.max(4, v - 2));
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

  return (
    <figure className="compare-wrap">
      <div className="compare-frame">
        <div className="compare dust-editor">
          {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
          <img src={image} alt={t('original')} onLoad={keepRatio} />
          {!held && split < 100 && (
            /* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */
            <img src={after} alt={tc('after')} className="dust-after" style={{clipPath: `inset(0 0 0 ${split}%)`}} />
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
            onPointerDown={(e) => {
              drawing.current = true;
              e.currentTarget.setPointerCapture(e.pointerId);
              paint(e);
            }}
            onPointerMove={paint}
            onPointerUp={() => {
              drawing.current = false;
              last.current = null;
            }}
          />
          {cursor && (
            <span
              className="brush-cursor"
              aria-hidden="true"
              style={{left: `${(cursor[0] / dims[0]) * 100}%`, top: `${(cursor[1] / dims[1]) * 100}%`, width: size, height: size}}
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
