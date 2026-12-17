# Restoration presets: before and after m25 (2026-12-17)

Raw tables: `before.txt`, `after.txt` (synthetic aged prints, ΔE to the clean source, lower is better; and the 51 licensed scans in the probe set), `synthetic.csv`.

## Question

On 2026-12-16 Faded colour and Strong colour cast differed by a mean 0.3 / max 1 level of 255 on most photos, and Dark did worse than Faded on the test set. Make them distinct and useful, or hide them (user ruling 2026-12-17: hidden presets keep working on photos already set to them).

## Result: both kept, both now distinct

| Case (synthetic) | Faded ΔE | Before m25 | After m25 |
|---|---|---|---|
| Dye fade, scene → Strong cast | 10.9 | ≈ Faded | **5.2** |
| Dye fade, portrait → Strong cast | 7.3 | ≈ Faded | **4.6** |
| Printed too dark, scene → Dark | 20.7 | worse than Faded | **3.4** |
| Printed too dark, portrait → Dark | 11.2 | worse than Faded | **3.1** |
| Plain underexposure → Dark | 0.85 / 1.69 | 4.2 / 3.7 | **0.85 / 1.18** |

Real scans (51): Strong cast's difference from Faded went from mean 0.9 / max 6 to **8.3 / 33** levels; the cast left on strongly cast prints went 3.69 → **2.53**. Dark's mean lightness 41.6 → 37.3 (Faded 22.1).

## Caveats

- The two big wins are on the two synthetic print types added in m25 (dye fade, printed dark), which model what each preset targets; they are evidence the presets do their job, not an independent test.
- On the older yellowed and magenta synthetic prints Strong cast got slightly worse (ΔE 0.6–1.4 → 1.3–2.3, still under the 5 target), because it now also removes some of a scene's own tint. Automatic restoration applies Cast to strong casts, so this reaches users. Needs the user's look (BACKLOG).
- No contact sheets were made: the looks are measured, not judged by eye.
- Still missed by the automatic pick: a dye-faded portrait (taken for Sepia) and a portrait printed too dark (nothing applied; automatic restoration never picks Dark, user ruling 2026-12-14).

## Other m25 results

- Yellowed colour portrait no longer picked as Sepia: ΔE 20.0 → 2.2 (new colours-across-the-tone measure); the picks on the 51 real scans are unchanged.
- Kept-tone clipping fixed; browser preview vs render worst miss 34 → 3 levels.
- Local-contrast preview: the server keeps the preview-size master, so a strength change takes 0.42 s instead of ~1.2 s (12 Mpx, x86 under load).
