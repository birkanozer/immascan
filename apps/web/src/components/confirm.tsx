import {useTranslations} from 'next-intl';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useId} from 'react';

/** The one "are you sure" dialog: render `dialog`, call `ask` with the question and what to do on yes.
 * Cancel has the focus, so Enter never deletes. */
export function useConfirm() {
  const t = useTranslations('app');
  const group = useId();
  return {
    dialog: <ConfirmDialog group={group} />,
    ask: (message: string, accept: () => void, header?: string) =>
      confirmDialog({
        group,
        header: header ?? t('sure'),
        message,
        defaultFocus: 'reject',
        acceptLabel: t('confirm'),
        rejectLabel: t('cancel'),
        acceptClassName: 'p-button-danger',
        accept,
      }),
  };
}
