'use client';
import {type CSSProperties, useEffect, useRef, useState} from 'react';
import {applyLut, type Lut} from '@/lib/lut';

/** The screen-sized original mapped through the server's colour table and blended by the
 * strength, in a canvas: what the render will look like, while a slider moves. */
export function LivePreview({
  base,
  lut,
  strength,
  alt,
  className = 'after',
  style,
}: {
  base: string;
  lut: Lut | null;
  strength: number;
  alt: string;
  className?: string;
  style?: CSSProperties;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [pixels, setPixels] = useState<ImageData | null>(null);
  useEffect(() => {
    let current = true;
    const img = new Image();
    img.onload = () => {
      if (!current) return;
      const c = document.createElement('canvas');
      c.width = img.naturalWidth;
      c.height = img.naturalHeight;
      const ctx = c.getContext('2d', {willReadFrequently: true})!;
      ctx.drawImage(img, 0, 0);
      setPixels(ctx.getImageData(0, 0, c.width, c.height));
    };
    img.src = base;
    return () => {
      current = false;
    };
  }, [base]);
  useEffect(() => {
    const c = canvas.current;
    if (!c || !pixels) return;
    const frame = requestAnimationFrame(() => {
      const out = new ImageData(pixels.width, pixels.height);
      if (lut) applyLut(pixels.data, out.data, lut, strength);
      else out.data.set(pixels.data);
      c.width = pixels.width;
      c.height = pixels.height;
      c.getContext('2d')!.putImageData(out, 0, 0);
    });
    return () => cancelAnimationFrame(frame);
  }, [pixels, lut, strength]);
  return <canvas ref={canvas} className={className} role="img" aria-label={alt} style={style} />;
}
