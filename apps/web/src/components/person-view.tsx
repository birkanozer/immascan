'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useState} from 'react';
import {Link, useRouter} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {birthBody, type BirthForm, birthForm, formatBirth} from '@/lib/birth-date';
import {errorCode, errorKey} from '@/lib/errors';
import {type Person, type Stage, stages} from '@/lib/faces';
import {BirthDateFields} from './birth-date-fields';

type Sample = {id: string; person_id: string | null; stage: Stage; source_photo_id: string | null};

export function PersonView({id}: {id: string}) {
  const t = useTranslations('people');
  const tf = useTranslations('faces');
  const te = useTranslations();
  const qc = useQueryClient();
  const router = useRouter();
  const locale = useLocale();
  const person = useQuery({queryKey: ['people', id], queryFn: () => api<Person>(`/people/${id}`)});
  const samples = useQuery({queryKey: ['samples', id], queryFn: () => api<Sample[]>(`/people/${id}/samples`)});
  const everyone = useQuery({queryKey: ['people'], queryFn: () => api<Person[]>('/people')});
  const refresh = () => Promise.all(['people', 'samples'].map((k) => qc.invalidateQueries({queryKey: [k]})));
  const save = useMutation({mutationFn: (body: object) => api(`/people/${id}`, 'PATCH', body), onSuccess: refresh});
  const sample = useMutation({
    mutationFn: (v: {id: string; body?: object}) => api(`/samples/${v.id}`, v.body ? 'PATCH' : 'DELETE', v.body),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: () => api(`/people/${id}`, 'DELETE'),
    onSuccess: async () => {
      await refresh();
      router.push('/people');
    },
  });
  const [draft, setDraft] = useState<({name: string; note: string} & BirthForm) | null>(null);
  const p = person.data;
  const error = person.error ?? samples.error ?? save.error ?? sample.error ?? remove.error;
  if (error && !p) return <p role="alert">{te(errorKey(errorCode(error)))}</p>;
  if (!p) return <p aria-busy="true">{te('app.loading')}</p>;
  const form = draft ?? {name: p.name, ...birthForm(p), note: p.note ?? ''};

  return (
    <section>
      <ConfirmDialog group="people" />
      <p>
        <Link href="/people">← {t('back')}</Link>
      </p>
      <h1>{p.name}</h1>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate({name: form.name, ...birthBody(form), note: form.note || null});
          setDraft(null);
        }}
      >
        <label>
          {t('name')}
          <input value={form.name} onChange={(e) => setDraft({...form, name: e.target.value})} required maxLength={200} />
        </label>
        <BirthDateFields value={form} onChange={(v) => setDraft({...form, ...v})} />
        <label>
          {t('note')}
          <input value={form.note} onChange={(e) => setDraft({...form, note: e.target.value})} maxLength={1000} />
        </label>
        <button type="submit" className="btn primary">
          {t('save')}
        </button>
        <button
          type="button"
          className="btn"
          onClick={() =>
            confirmDialog({
              group: 'people',
              message: t('confirmDelete', {name: p.name}),
              acceptLabel: te('app.confirm'),
              rejectLabel: te('app.cancel'),
              acceptClassName: 'p-button-danger',
              accept: () => remove.mutate(),
            })
          }
        >
          {t('delete')}
        </button>
      </form>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
      <h2>{t('samples')}</h2>
      {samples.data?.length === 0 && <p>{t('noSamples')}</p>}
      {stages.map((stage) => {
        const group = (samples.data ?? []).filter((s) => s.stage === stage);
        return (
          group.length > 0 && (
            <div key={stage}>
              <h3>
                {tf(`stages.${stage}`)} ({t('sampleCount', {count: group.length})})
              </h3>
              <ul className="people-grid">
                {group.map((s) => (
                  <li key={s.id}>
                    {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                    <img src={`/api/samples/${s.id}/crop`} alt={t('sampleLabel', {stage: tf(`stages.${s.stage}`)})} />
                    <select
                      aria-label={t('stage')}
                      value={s.stage}
                      onChange={(e) => sample.mutate({id: s.id, body: {stage: e.target.value}})}
                    >
                      {stages.map((st) => (
                        <option key={st} value={st}>
                          {tf(`stages.${st}`)}
                        </option>
                      ))}
                    </select>
                    <select
                      aria-label={t('move')}
                      value=""
                      onChange={(e) => e.target.value && sample.mutate({id: s.id, body: {person_id: e.target.value}})}
                    >
                      <option value="">{t('move')}…</option>
                      {(everyone.data ?? [])
                        .filter((o) => o.id !== id)
                        .map((o) => (
                          <option key={o.id} value={o.id}>
                            {o.name}
                            {o.birth_year ? ` (${formatBirth(o, locale)})` : ''}
                          </option>
                        ))}
                    </select>
                    <button type="button" className="btn" onClick={() => sample.mutate({id: s.id})}>
                      {t('deleteSample')}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )
        );
      })}
    </section>
  );
}
