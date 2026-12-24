'use client';
import {keepPreviousData, useInfiniteQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {useDiscText} from '@/components/disc-text';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {conditions, type Disc, type DiscFile, type FileKind, fileRows, fileState, filesPath, listNotice, photosBusy, useDiscPhotos} from '@/lib/discs';

const KINDS: FileKind[] = ['photo', 'video', 'other'];

function FileState({file}: {file: DiscFile}) {
  const t = useTranslations('discs');
  const {condition, notes} = fileState(file);
  return (
    <td>
      {t(`file.${condition}`)}
      {notes.map((n) => (
        <span key={n} className="hint">
          {t(`fileNote.${n}`, {kind: file.kind})}
        </span>
      ))}
    </td>
  );
}

/** What is on the disc: counts, and the files with their condition and downloads. */
export function DiscFiles({disc}: {disc: Disc}) {
  const t = useTranslations('discs');
  const tj = useTranslations('jobs');
  const text = useDiscText();
  const kindId = useId();
  const [kind, setKind] = useState<FileKind | ''>('');
  const busy = photosBusy(useDiscPhotos(disc).data);
  const files = useInfiniteQuery({
    // these change when a new file list is ready (`indexing` can come and go between two polls), and when an
    // import or a check starts or ends, which leaves notes on the files: that loads it again
    queryKey: ['disc-files', disc.id, kind, disc.state, disc.indexing, disc.counts, busy],
    queryFn: ({pageParam}) => api<{items: DiscFile[]; next_cursor: string | null}>(filesPath(disc.id, kind, pageParam)),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
  const items = files.data?.pages.flatMap((p) => p.items) ?? [];
  const notice = disc.indexing ? [] : listNotice(disc);
  const total = KINDS.reduce((n, k) => n + disc.counts[k], 0);
  const {whole, partly, lost} = conditions(disc);
  return (
    <section aria-labelledby="files-h">
      <h2 id="files-h">{t('files')}</h2>
      {disc.indexing && (
        <p role="status" aria-busy="true">
          {t('indexing')}
        </p>
      )}
      {notice.length > 0 && (
        <p role="status">
          <span aria-hidden="true">⚠</span> {notice.map((n) => t(`listNotice.${n}`)).join(' ')}
        </p>
      )}
      <Err error={files.error} />
      {total > 0 && (
        <>
          <ul className="counts">
            {KINDS.map((k) => (
              <li key={k}>
                <b>{text.count(disc.counts[k])}</b>
                {t(`tiles.${k}`, {count: disc.counts[k]})}
              </li>
            ))}
          </ul>
          <ul className="chips">
            <li className="chip">{t('wholeCount', {n: text.count(whole)})}</li>
            {partly > 0 && <li className="chip">{t('partlyCount', {n: text.count(partly)})}</li>}
            {lost > 0 && <li className="chip">{t('lostCount', {n: text.count(lost)})}</li>}
          </ul>
          <div className="row">
            <div className="field">
              <label htmlFor={kindId}>{t('filter')}</label>
              <select id={kindId} value={kind} onChange={(e) => setKind(e.target.value as FileKind | '')}>
                <option value="">{t('all')}</option>
                {KINDS.map((k) => (
                  <option key={k} value={k}>
                    {t(`kinds.${k}`)}
                  </option>
                ))}
              </select>
            </div>
            {disc.good_bytes > 0 && (kind === '' || disc.counts[kind] > 0) && (
              // a plain link: the session cookie goes with it and the browser saves the file
              <a className="btn" href={`/api/discs/${disc.id}/files.zip${kind && `?kind=${kind}`}`} download>
                {t(`zip.${kind || 'all'}`)}
              </a>
            )}
          </div>
        </>
      )}
      {files.isSuccess && !items.length && !disc.indexing && <p>{t('filesEmpty')}</p>}
      {items.length > 0 && (
        <div className="scroll files" role="region" tabIndex={0} aria-label={t('files')}>
          <table>
            <thead>
              <tr>
                <th scope="col">{t('file.name')}</th>
                <th scope="col">{t('file.state')}</th>
                <th scope="col">{t('file.size')}</th>
                <th scope="col">{t('file.kind')}</th>
              </tr>
            </thead>
            <tbody>
              {fileRows(items, files.hasNextPage).map(({file: f, title, parts, menu}) => (
                <tr key={f.id}>
                  <td className="file-name">
                    <a href={`/api/discs/${disc.id}/files/${f.id}${title === null ? '' : '?item=true'}`} download>
                      {title === null ? f.path : t('dvdTitle', {title, count: parts})}
                    </a>
                    {/* two DVDs copied to one disc have the same titles */}
                    {title !== null && f.path.split('/').length > 2 && <span className="hint">{f.path.split('/').slice(0, -2).join('/')}</span>}
                  </td>
                  <FileState file={f} />
                  <td className="nowrap">{text.size(f.size)}</td>
                  <td>{menu ? t('dvdMenu') : t(`kinds.${f.kind}`)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {files.hasNextPage && (
        <button type="button" className="btn more" disabled={files.isFetchingNextPage} onClick={() => files.fetchNextPage()}>
          {tj('more')}
        </button>
      )}
    </section>
  );
}
