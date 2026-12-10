'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useSearchParams} from 'next/navigation';
import {useTranslations} from 'next-intl';
import {Suspense, useEffect, useRef, useState} from 'react';
import {useRouter} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {runJob} from '@/lib/jobs';
import {angleTo, clamp, corners, type Point, type Rect, resizeCorner} from '@/lib/rect';

type Box = Rect & {id: string | null; key: number};
type Rects = {width: number; height: number; rects: (Rect & {id: string})[]; busy: boolean};
type Drag = {key: number; mode: 'move' | 'rotate' | number; start: Point; rect: Rect};

export default function Page() {
  return (
    <Suspense>
      <Split />
    </Suspense>
  );
}

function Split() {
  const t = useTranslations();
  const scan = useSearchParams().get('scan');
  const router = useRouter();
  const qc = useQueryClient();
  const data = useQuery({
    queryKey: ['rects', scan],
    queryFn: () => api<Rects>(`/scans/${scan}/rects`),
    enabled: !!scan,
    refetchInterval: (q) => (q.state.data?.busy ? 1000 : false), // the page was opened while the first split still ran
  });
  const [boxes, setBoxes] = useState<Box[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<Drag | null>(null);
  const nextKey = useRef(0);
  const groups = useRef(new Map<number, SVGGElement>());
  const [focusKey, setFocusKey] = useState<number | null>(null);

  useEffect(() => {
    if (focusKey === null) return;
    groups.current.get(focusKey)?.focus();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one-shot focus request
    setFocusKey(null);
  }, [focusKey, boxes]);

  useEffect(() => {
    if (!data.data) return;
    setBoxes(data.data.rects.map((r) => ({...r, key: nextKey.current++})));
    setSelected(null);
  }, [data.data]);

  if (!scan) return <p>{t('split.noScan')}</p>;
  if (data.isError) return <p role="alert">{t(errorKey(errorCode(data.error)))}</p>;
  if (!data.data) return <p aria-busy="true">{t('app.loading')}</p>;
  const {width, height} = data.data;
  const working = busy || data.data.busy;
  const step = width / 200;

  const update = (key: number, f: (r: Rect) => Rect) =>
    setBoxes((bs) => bs.map((b) => (b.key === key ? {...b, ...clamp(f(b), width, height)} : b)));
  const remove = (key: number) => {
    const i = boxes.findIndex((b) => b.key === key);
    const rest = boxes.filter((b) => b.key !== key);
    setBoxes(rest);
    setSelected(null);
    setFocusKey(rest[Math.min(i, rest.length - 1)]?.key ?? null); // keep keyboard users on a box
  };
  const point = (e: React.PointerEvent): Point => {
    const m = svg.current!.getScreenCTM()!.inverse();
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(m);
    return [p.x, p.y];
  };

  async function job(path: string, method: string, body?: unknown, then?: () => void) {
    setBusy(true);
    setError(null);
    try {
      await runJob(path, method, body);
      await qc.invalidateQueries({queryKey: ['rects', scan]});
      await qc.invalidateQueries({queryKey: ['photos']});
      then?.();
    } catch (err) {
      setError(errorCode(err));
    } finally {
      setBusy(false);
    }
  }

  function startDrag(e: React.PointerEvent, b: Box, mode: Drag['mode']) {
    if (working) return; // the boxes are about to be replaced
    e.stopPropagation();
    (e.target as Element).setPointerCapture(e.pointerId);
    setSelected(b.key);
    drag.current = {key: b.key, mode, start: point(e), rect: b};
  }
  function onMove(e: React.PointerEvent) {
    const d = drag.current;
    if (!d) return;
    const p = point(e);
    if (d.mode === 'move')
      update(d.key, () => ({...d.rect, cx: d.rect.cx + p[0] - d.start[0], cy: d.rect.cy + p[1] - d.start[1]}));
    else if (d.mode === 'rotate') update(d.key, () => ({...d.rect, angle: angleTo(d.rect, p)}));
    else update(d.key, () => resizeCorner(d.rect, d.mode as number, p));
  }

  function onKey(e: React.KeyboardEvent, b: Box) {
    if (working) return;
    const arrows: Record<string, Point> = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    const k = e.key;
    if (k in arrows) {
      const [dx, dy] = arrows[k];
      update(b.key, (r) =>
        e.shiftKey ? {...r, w: r.w + dx * step, h: r.h - dy * step} : {...r, cx: r.cx + dx * step, cy: r.cy + dy * step},
      );
    } else if (k === '[' || k === ']') update(b.key, (r) => ({...r, angle: r.angle + (k === ']' ? 1 : -1) * (e.shiftKey ? 0.1 : 0.5)}));
    else if (k === 'Delete' || k === 'Backspace') remove(b.key);
    else return;
    e.preventDefault();
  }

  const r = width / 150; // handle radius in scan px
  return (
    <section>
      <h1>{t('split.title')}</h1>
      <p>{t('split.hint')}</p>
      <div className="toolbar">
        <button
          type="button"
          className="btn"
          disabled={working}
          onClick={() => (boxes.length === 0 || confirm(t('split.redetectConfirm'))) && job(`/scans/${scan}/detect`, 'POST')}
        >
          {t('split.redetect')}
        </button>
        <button
          type="button"
          className="btn"
          disabled={working}
          onClick={() => {
            const key = nextKey.current++;
            setBoxes((bs) => [...bs, {id: null, key, cx: width / 2, cy: height / 2, w: width / 4, h: height / 4, angle: 0}]);
            setSelected(key);
            setFocusKey(key);
          }}
        >
          {t('split.add')}
        </button>
        <button type="button" className="btn" disabled={working || selected === null} onClick={() => remove(selected!)}>
          {t('split.delete')}
        </button>
        <span className="spacer" />
        {working && <span aria-live="polite">{t('split.working')}</span>}
        <button
          type="button"
          className="btn primary"
          disabled={working}
          onClick={() =>
            job(`/scans/${scan}/rects`, 'PUT', {rects: boxes.map(({key: _, ...b}) => b)}, () => router.push('/review'))
          }
        >
          {t('split.accept')}
        </button>
      </div>
      {error && <p role="alert">{t(errorKey(error))}</p>}
      <p className="tip">{t('split.tip')}</p>
      <div className="split">
        <div className="split-stage">
          {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
          <img src={`/api/scans/${scan}/preview`} alt={t('split.preview')} />
          <svg
            ref={svg}
            viewBox={`0 0 ${width} ${height}`}
            preserveAspectRatio="none"
            onPointerMove={onMove}
            onPointerUp={() => (drag.current = null)}
            onPointerDown={() => setSelected(null)}
          >
            {boxes.map((b, i) => {
              const c = corners(b);
              return (
                <g
                  key={b.key}
                  tabIndex={0}
                  role="button"
                  aria-pressed={selected === b.key}
                  aria-label={t('split.photo', {n: i + 1})}
                  ref={(el) => {
                    if (el) groups.current.set(b.key, el);
                    else groups.current.delete(b.key);
                  }}
                  onFocus={() => setSelected(b.key)}
                  onKeyDown={(e) => onKey(e, b)}
                >
                  <polygon className="box" points={c.map((p) => p.join(',')).join(' ')} onPointerDown={(e) => startDrag(e, b, 'move')} />
                  <text x={b.cx} y={b.cy} fontSize={r * 4} textAnchor="middle" dominantBaseline="middle">
                    {i + 1}
                  </text>
                  {selected === b.key && (
                    <>
                      {c.map(([x, y], j) => (
                        <circle key={j} className="handle" cx={x} cy={y} r={r} onPointerDown={(e) => startDrag(e, b, j)} />
                      ))}
                      {(() => {
                        const [hx, hy] = corners({...b, h: b.h + 8 * r}).slice(0, 2).reduce((a, p) => [a[0] + p[0] / 2, a[1] + p[1] / 2], [0, 0]);
                        return <circle className="handle" cx={hx} cy={hy} r={r * 1.2} onPointerDown={(e) => startDrag(e, b, 'rotate')} />;
                      })()}
                    </>
                  )}
                </g>
              );
            })}
          </svg>
        </div>
        <ol aria-label={t('split.photos')}>
          {boxes.map((b, i) => (
            <li key={b.key}>
              <button type="button" className="btn" aria-pressed={selected === b.key} onClick={() => setSelected(b.key)}>
                {t('split.photo', {n: i + 1})} <span aria-label={t(b.id ? 'split.saved' : 'split.unsaved')}>{b.id ? '✓' : '?'}</span>
              </button>
            </li>
          ))}
          {boxes.length === 0 && <li>{t('split.empty')}</li>}
        </ol>
      </div>
    </section>
  );
}
