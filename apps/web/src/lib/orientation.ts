// Settings > General "Orientation model" (m31): the API's state and what the block says about it.
export type Model = 'v1' | 'v2';
export type Choice = 'auto' | Model;
export type Run = {ms: number; correct: number; photos?: number | null};
export type Benchmark = {v1: Run | null; v2: Run | null; total: number; measured_at: string; pick: Model};
export type OrientationState = {choice: Choice; active: Model; env: Model | null; v2_ready: boolean; benchmark: Benchmark | null; job_id: string | null; failed: boolean};
/** Settings > Debug (m32): the orientation log's switch and its lines by outcome. */
export type DebugState = {enabled: boolean; rows: number; accepted: number; corrected: number; pending: number; deleted: number};
/** The border-text log's rows per outcome (`/settings/ocr/debug`); it shares the switch and Clear. */
export type OcrDebugState = {
  rows: number;
  pending: number;
  applied: number;
  corrected: number;
  dismissed: number;
  ignored: number;
  no_text: number;
  failed: number;
  deleted: number;
};
/** Which Debug logs have rows (the border-text count may still be loading): each gets its
 *  downloads; either shows the Clear that empties both. */
export function debugLogs(orientationRows: number, ocrRows: number | undefined): {orientation: boolean; ocr: boolean; any: boolean} {
  const orientation = orientationRows > 0;
  const ocr = (ocrRows ?? 0) > 0;
  return {orientation, ocr, any: orientation || ocr};
}
export const CHOICES: Choice[] = ['auto', 'v1', 'v2'];

/** Time per photo: whole milliseconds, or seconds with one decimal from a second up. */
export function formatMs(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** What decides the model in use: the server's variable, the user's pick, the benchmark, the
 * default (nothing measured yet), or `missing` when v2 was asked for but its files are not there. */
export function decidedBy(s: OrientationState): 'env' | 'choice' | 'benchmark' | 'default' | 'missing' {
  const asked = s.env ?? (s.choice === 'auto' ? s.benchmark?.pick : s.choice);
  if (asked === 'v2' && s.active === 'v1') return 'missing';
  if (s.env) return 'env';
  if (s.choice !== 'auto') return 'choice';
  return s.benchmark ? 'benchmark' : 'default';
}
