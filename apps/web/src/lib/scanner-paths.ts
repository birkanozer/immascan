import {ApiError} from './api';
import type {Options, Scanner} from './scan';

/** The ways into a scanner, in preference order (codes of the API's `PathLabel`). */
export const PATH_LABELS = ['epsonscan2_usb', 'epsonscan2_network', 'sane', 'escl'] as const;
export type PathLabel = (typeof PATH_LABELS)[number];

const isLabel = (v: unknown): v is PathLabel => (PATH_LABELS as readonly unknown[]).includes(v);

/** Message key for a path label code; null for a code this build does not know. */
export const pathLabelKey = (code: unknown): string | null => (isLabel(code) ? `scanners.paths.${code}` : null);

/** A model name to compare: case-insensitive, without a leading vendor word ("EPSON L3350" and
 * "L3350 Series" both give "l3350"; SANE and eSCL word it differently). */
export function modelKey(model: string): string {
  const words = model.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length > 1 && words[words.length - 1] === 'series') words.pop();
  if (words.length > 1) words.shift();
  return words.join(' ');
}

/** The other scanners a scanner can be merged with, those of the same model first (the model
 * names of SANE and eSCL differ, so any other scanner stays a choice). */
export function mergeCandidates(scanner: Scanner, all: Scanner[]): Scanner[] {
  const key = modelKey(scanner.model);
  const same = (o: Scanner) => key !== '' && modelKey(o.model) === key;
  const others = all.filter((o) => o.id !== scanner.id);
  return [...others.filter(same), ...others.filter((o) => !same(o))];
}

/** Picker texts for detected devices: the model, with " (2)", " (3)"... on a repeated model.
 * The device name itself is never shown (it can carry a serial). */
export function deviceLabels(detected: {model: string}[]): string[] {
  const seen = new Map<string, number>();
  return detected.map(({model}) => {
    const n = (seen.get(model) ?? 0) + 1;
    seen.set(model, n);
    return n === 1 && detected.filter((d) => d.model === model).length === 1 ? model : `${model} (${n})`;
  });
}

/** What the Scan page says about a finished scan that did not go the preferred way: the label
 * codes of the path used and of the one that was not reachable, and the dpi when it differs from
 * the one asked for. Null when the scan went the first way (or the result has no path info). */
export type ScanNote = {used: PathLabel; failed: PathLabel | null; dpi: number | null};

export function scanNote(payload: Record<string, unknown> | undefined, preferred: PathLabel | undefined): ScanNote | null {
  const used = payload?.path_label;
  if (!payload?.fallback_reason || !isLabel(used)) return null;
  // the scan names the path that failed; older results fall back to today's preferred path
  const failedLabel = payload.failed_label;
  if (isLabel(failedLabel)) preferred = failedLabel;
  const asked = payload.dpi;
  const got = payload.resolution_used;
  return {
    used,
    failed: preferred && preferred !== used ? preferred : null,
    dpi: typeof got === 'number' && typeof asked === 'number' && got !== asked ? got : null,
  };
}

/** The way Settings offers to repair (a replugged USB scanner): the one the API names, in the
 * options when another way still answers, in the 409 when every way failed. */
export function movedPath(opts: Options | undefined, error: unknown): string | undefined {
  const named = opts?.missing_path ?? (error instanceof ApiError && error.code === 'scanner_device_missing' ? error.problem.missing_path : undefined);
  return typeof named === 'string' ? named : undefined;
}
