import {useTranslations} from 'next-intl';
import {errorCode, errorKey} from '@/lib/errors';

/** The error line of a page or card: the message for a caught API error or an error code, nothing without one. */
export function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(typeof error === 'string' ? error : errorCode(error)))}</p> : null;
}
