/** What a runner's row offers in Settings > Models. */
export type RunnerState = {
  healthy: boolean;
  state: string | null;
  accepted: boolean | null;
  licence_text: string | null;
  licence_sha256: string | null;
};

/** The licence text and its Accept button: waiting for it, or in error with no acceptance of
 * this text on record (a "Download again" there would accept a text nobody was shown). */
export const showLicence = (m: RunnerState): boolean =>
  m.healthy &&
  !!m.licence_text &&
  !!m.licence_sha256 &&
  (m.state === 'licence_required' || (m.state === 'error' && m.accepted !== true));

/** "Download again": only in error and only with this licence text already accepted. */
export const canDownloadAgain = (m: RunnerState): boolean =>
  m.healthy && m.state === 'error' && m.accepted === true && !!m.licence_sha256;
