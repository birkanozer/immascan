'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {Compare} from '@/components/compare';
import {FacePanel} from '@/components/face-panel';
import {api} from '@/lib/api';
import {errorCode} from '@/lib/errors';
import {type Box, boxBetween, type Face, MIN, move, type Person, resize, START, STEP} from '@/lib/faces';

type Drag = {id: string; start: [number, number]; box: Box};

/** Review: face boxes over the photo (before/after view) and the naming panel beside it. */
export function FaceEditor({
  photoId,
  before,
  after,
  beforeLabel,
  loupe,
  live,
}: {
  photoId: string;
  before: string;
  after: string;
  beforeLabel?: string;
  loupe?: string;
  live?: React.ComponentProps<typeof Compare>['live'];
}) {
  const t = useTranslations('faces');
  const qc = useQueryClient();
  const faces = useQuery({
    queryKey: ['faces', photoId],
    queryFn: () => api<Face[]>(`/photos/${photoId}/faces`),
    refetchInterval: 3000, // a detection job may still be running
  });
  const people = useQuery({queryKey: ['people'], queryFn: () => api<Person[]>('/people')});
  const [selected, setSelected] = useState<string | null>(null);
  const [draw, setDraw] = useState(false);
  const [sketch, setSketch] = useState<Box | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Box>>({});
  const [error, setError] = useState<string | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<Drag | null>(null);
  const origin = useRef<[number, number] | null>(null);
  const draftsRef = useRef(drafts);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const groups = useRef(new Map<string, SVGGElement>());
  const [focusId, setFocusId] = useState<string | null>(null);
  const list = faces.data ?? [];

  useEffect(() => {
    if (focusId && groups.current.get(focusId)) {
      groups.current.get(focusId)?.focus();
      setFocusId(null);
    }
  }, [focusId, faces.data]);

  async function act<T>(work: () => Promise<T>): Promise<T | undefined> {
    setError(null);
    try {
      const out = await work();
      await Promise.all([qc.invalidateQueries({queryKey: ['faces', photoId]}), qc.invalidateQueries({queryKey: ['people']})]);
      return out;
    } catch (err) {
      setError(errorCode(err));
      await qc.invalidateQueries({queryKey: ['faces', photoId]});
    }
  }
  const setDraft = (id: string, box: Box | null) => {
    const next = {...draftsRef.current};
    if (box) next[id] = box;
    else delete next[id];
    draftsRef.current = next;
    setDrafts(next);
  };
  async function saveBox(id: string) {
    const box = draftsRef.current[id];
    if (!box) return;
    await act(() => api(`/faces/${id}`, 'PATCH', {box}));
    setDraft(id, null);
  }
  async function addFace(box: Box = START) {
    const face = await act(() => api<Face>(`/photos/${photoId}/faces`, 'POST', {box}));
    if (face) {
      setSelected(face.id);
      setFocusId(face.id); // keyboard users land on the new box and can move it right away
    }
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLElement && e.target.matches('input, textarea, select')) return;
      if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return; // browser find, key repeat: no face data
      if (e.key === 'f' || e.key === 'F') addFace();
      else if (e.key === 'Escape') setDraw(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });
  useEffect(() => () => clearTimeout(timer.current), []);

  const point = (e: React.PointerEvent): [number, number] => {
    const r = svg.current!.getBoundingClientRect();
    return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
  };
  function onKeyBox(e: React.KeyboardEvent, f: Face) {
    const arrows: Record<string, [number, number]> = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    const box = draftsRef.current[f.id] ?? f.box;
    if (e.key in arrows) {
      const [dx, dy] = arrows[e.key];
      setDraft(f.id, e.shiftKey ? resize(box, dx * STEP, dy * STEP) : move(box, dx * STEP, dy * STEP));
      clearTimeout(timer.current); // one save (and re-embed) after the key presses stop
      timer.current = setTimeout(() => saveBox(f.id), 600);
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      act(() => api(`/faces/${f.id}`, 'DELETE')).then(() => setSelected(null));
    } else if (e.key === 'Enter' || e.key === ' ') setSelected(f.id);
    else return;
    e.preventDefault();
    e.stopPropagation(); // the Review screen's arrow keys browse photos
  }

  const nameOf = (f: Face) => people.data?.find((p) => p.id === (f.person_id ?? f.auto_person_id))?.name;
  const isAuto = (f: Face) => !f.person_id && !!f.auto_person_id;
  const label = (f: Face, i: number) => {
    const name = nameOf(f);
    if (name && isAuto(f)) return t('faceAuto', {n: i + 1, name});
    return name ? t('faceNamed', {n: i + 1, name}) : t('faceUnnamed', {n: i + 1});
  };

  return (
    <div className="faces-layout">
      <div>
        <Compare before={before} after={after} beforeLabel={beforeLabel} loupe={loupe} live={live}>
          <div className="face-layer">
            <svg
              ref={svg}
              viewBox="0 0 1 1"
              preserveAspectRatio="none"
              className={draw ? 'drawing' : undefined}
              onPointerDown={(e) => {
                if (!draw) return;
                e.stopPropagation(); // drawing a box, not panning the zoomed photo
                (e.target as Element).setPointerCapture(e.pointerId);
                origin.current = point(e);
              }}
              onPointerMove={(e) => {
                if (origin.current) setSketch(boxBetween(origin.current, point(e)));
                else if (drag.current) {
                  const d = drag.current;
                  const p = point(e);
                  setDraft(d.id, move(d.box, p[0] - d.start[0], p[1] - d.start[1]));
                }
              }}
              onPointerUp={() => {
                if (origin.current) {
                  const box = sketch;
                  origin.current = null;
                  setSketch(null);
                  setDraw(false);
                  if (box && box.w > MIN && box.h > MIN) addFace(box);
                } else if (drag.current) {
                  const {id} = drag.current;
                  drag.current = null;
                  saveBox(id);
                }
              }}
            >
              {list.map((f, i) => {
                const b = drafts[f.id] ?? f.box;
                return (
                  <g
                    key={f.id}
                    ref={(el) => {
                      if (el) groups.current.set(f.id, el);
                      else groups.current.delete(f.id);
                    }}
                    role="button"
                    tabIndex={0}
                    aria-pressed={selected === f.id}
                    aria-label={label(f, i)}
                    onClick={() => setSelected(f.id)}
                    onKeyDown={(e) => onKeyBox(e, f)}
                    onPointerDown={(e) => {
                      if (draw) return;
                      e.stopPropagation();
                      (e.target as Element).setPointerCapture(e.pointerId);
                      setSelected(f.id);
                      drag.current = {id: f.id, start: point(e), box: f.box};
                    }}
                  >
                    <rect className={f.person_id ? 'face-box named' : isAuto(f) ? 'face-box auto' : 'face-box'} x={b.x} y={b.y} width={b.w} height={b.h} />
                  </g>
                );
              })}
              {sketch && <rect className="face-box" x={sketch.x} y={sketch.y} width={sketch.w} height={sketch.h} />}
            </svg>
            {list.map((f, i) => {
              const b = drafts[f.id] ?? f.box;
              const name = nameOf(f);
              return (
                <span key={f.id} className="face-tag" style={{left: `${b.x * 100}%`, top: `${(b.y + b.h) * 100}%`}} aria-hidden="true">
                  {name ?? i + 1}
                  {f.confirmed && f.person_id ? ' ✓' : ''}
                  {name && isAuto(f) ? ` · ${t('auto')}` : ''}
                </span>
              );
            })}
          </div>
        </Compare>
        <small>{t('hint')}</small>
      </div>
      <FacePanel
        faces={list}
        people={people.data ?? []}
        selected={selected}
        onSelect={(id) => {
          setSelected(id);
          if (id) setFocusId(id);
        }}
        label={label}
        error={error}
        draw={draw}
        onDraw={() => setDraw((d) => !d)}
        onAdd={() => addFace()}
        act={act}
        photoId={photoId}
      />
    </div>
  );
}
