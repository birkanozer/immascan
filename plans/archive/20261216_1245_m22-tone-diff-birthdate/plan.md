# m22-tone-diff-birthdate — plan

User request 2026-12-16 (in Turkish, recorded in English): build these at once with sub-agents, then
promote to `main`. Design agreed in chat; no separate design.md.

## t01 tone default (global + album)
A tri-state default for "keep print tone" that newly cut photos start from:
- `preset` (default, today's behaviour): the preset's own (Sepia keeps) and the automatic pick may
  keep the tone of a toned print.
- `always`: every new photo keeps its print tone, whatever the preset (colour, B&W, sepia…).
- `never`: the tone is always neutralised (also against the automatic pick).
Global setting in Settings > General next to colour correction; an album preset can override it
(None follows the global). The photo's own switch in Review still wins. Applies to photos cut
after the change, like the other defaults. Also: BACKLOG `## Incoming` gets the user's request
"every setting shows its explanation in a tooltip next to it" (conflicts with the m17 ruling
"hint line under the label, no tooltips": noted, not decided).

## t02 difference map toggle (Review compare)
A toggle on the compare view that marks where the two sides (before / after, including the live
in-browser preview) differ clearly: circles (or arrows) around the strongest changed regions, so
"did this setting change anything?" has a visible answer. Computed in the browser from the two
displayed images at preview size; no job. Pure logic in `apps/web/src/lib/` with `bun test`.

## t03 birth date precision (people)
A person's birth date as year only, month + year, or full date (birth month and day next to the
existing birth year; day needs month; a real date). Life stages: when both the birth date and the
photo date have at least a month, the age counts whether the birthday had passed; otherwise by
year, as now. Hand-set stages stay (v1.13.0 rule). People UI: precision choice with fields (EN/TR);
lists show the date at its precision. EXIF never carries birth data (unchanged).

## t04 compare UI mock-ups (not code)
Mock-ups of "hold to preview" (option 3) and a full-image preset switcher idea (option 2) for the
user to choose; snapshot A/B (option 4) is the fallback. Published as a private artifact.

Execution: t01, t02, t03 in parallel worktrees (implementer Sonnet/Opus high), one Sonnet reviewer
each, final Opus review, gate, release v1.15.0, promote to `main` (asked by the user).
