'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';

/** Before/after view: drag the split (or use the arrow keys on it); hold `\` or the button
 * to see the whole original. Both images must have the same aspect ratio. `children` are laid
 * over the photo (face boxes). */
/** Lets CSS size the photo to the window: the figure gets the image's aspect ratio as `--ar`. */
export const keepRatio = (e: React.SyntheticEvent<HTMLImageElement>) => {
  const img = e.currentTarget;
  img.closest('figure')?.style.setProperty('--ar', String(img.naturalWidth / img.naturalHeight));
};

export function Compare({
  before,
  after,
  beforeLabel,
  children,
}: {
  before: string;
  after: string;
  beforeLabel?: string;
  children?: React.ReactNode;
}) {
  const t = useTranslations('compare');
  const label = beforeLabel ?? t('before');
  const [pos, setPos] = useState(50);
  const [held, setHeld] = useState(false);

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

  const split = held ? 100 : pos;
  return (
    <figure className="compare-wrap">
      <div className="compare">
        {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
        <img src={before} alt={label} onLoad={keepRatio} />
        {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
        <img src={after} alt={t('after')} style={{clipPath: `inset(0 0 0 ${split}%)`}} />
        <span className="compare-line" style={{left: `${split}%`}} aria-hidden="true" />
        <input
          type="range"
          min={0}
          max={100}
          value={pos}
          onChange={(e) => setPos(Number(e.target.value))}
          aria-label={t('slider')}
        />
        {children}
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
        <span>{t('after')}</span>
      </figcaption>
    </figure>
  );
}
