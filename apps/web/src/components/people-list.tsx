'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {useState} from 'react';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {birthBody, emptyBirth, formatBirth} from '@/lib/birth-date';
import {errorCode, errorKey} from '@/lib/errors';
import {type Person, stages} from '@/lib/faces';
import {BirthDateFields} from './birth-date-fields';

export function PeopleList() {
  const t = useTranslations('people');
  const tf = useTranslations('faces');
  const tb = useTranslations('birthDate');
  const locale = useLocale();
  const te = useTranslations();
  const qc = useQueryClient();
  const people = useQuery({queryKey: ['people'], queryFn: () => api<Person[]>('/people')});
  const [name, setName] = useState('');
  const [birth, setBirth] = useState(emptyBirth);
  const add = useMutation({
    mutationFn: () => api('/people', 'POST', {name, ...birthBody(birth)}),
    onSuccess: () => {
      setName('');
      setBirth(emptyBirth);
      return qc.invalidateQueries({queryKey: ['people']});
    },
  });
  const error = people.error ?? add.error;
  return (
    <section>
      <h1>{t('title')}</h1>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate();
        }}
      >
        <label>
          {t('name')}
          <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
        </label>
        <BirthDateFields value={birth} onChange={setBirth} />
        <button type="submit" className="btn primary" disabled={add.isPending}>
          {t('add')}
        </button>
      </form>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
      {people.data && people.data.length === 0 && <p>{t('empty')}</p>}
      {people.data && people.data.length > 0 && (
        <div className="scroll" role="region" tabIndex={0} aria-label={t('title')}>
          <table>
            <thead>
              <tr>
                <th>{t('name')}</th>
                <th>{tb('label')}</th>
                {stages.map((s) => (
                  <th key={s}>{tf(`stages.${s}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {people.data.map((p) => (
                <tr key={p.id}>
                  <td>
                    <Link href={{pathname: '/people', query: {person: p.id}}}>{p.name}</Link>
                  </td>
                  <td>{formatBirth(p, locale)}</td>
                  {stages.map((s) => (
                    <td key={s}>{p.samples[s]}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
