# ImmaScan brand guide

Turkish version: [brand-guide.tr.md](brand-guide.tr.md). Ready-to-use copy: [copy.md](copy.md).
Context block and prompts for AI tools: [ai-brief.md](ai-brief.md).

## 1. Name

- **Written:** `ImmaScan`. One word, capital I and capital S. Never "Immascan", "IMMASCAN",
  "Imma Scan" or "Imma-Scan". In code, URLs and package names: `immascan`.
- **Origin:** Sumerian *imma*, "record, clay tablet". The clay tablet was humanity's first
  durable record; ImmaScan turns fragile prints into durable digital records.
- **Pronunciation:** IM-ma-scan (/ˈɪmə skæn/).

## 2. What it is, in one breath

ImmaScan is a self-hosted helper for digitizing old family photos. Lay several prints on a
flatbed scanner, scan once, and ImmaScan splits them into separate photos, straightens them,
restores faded colour, and lets you add when, where and who before sending them on to your
photo library. It runs on your own hardware, in a container, with no cloud.

## 3. Audience

- **Primary:** self-hosters and home-lab people who already run Immich, Nextcloud or a NAS,
  and have a box of family prints they have meant to scan for years.
- **Secondary:** the family member who is "good with computers" and has inherited the photo
  archive; genealogy hobbyists; small non-profits and archives (non-commercial use).
- **Not for:** commercial scanning services (the licence forbids commercial use), people who
  want a cloud app.

## 4. Brand idea and tagline

**Tagline:** "Out of the shoebox, into the light." English only, never translated, including in Turkish material.


**From clay to code.** Five thousand years ago a record meant clay; today it means a file. ImmaScan is
the bridge for the in-between generation of memories: paper prints in shoeboxes. Ancient
care, modern tools.

Three pillars, in this order:

1. **Memories first.** The product exists for the people in the photos. Every feature is
   explained by what it does for a family's memory, not by its algorithm.
2. **Yours, locally.** Self-hosted, offline-capable, no telemetry, faces never leave your
   machine. Privacy is a fact about the architecture, not a promise.
3. **Careful craft.** Non-destructive processing, originals kept until you accept the result,
   one-click fixes when automation gets it wrong. Honest about limits.

## 5. Voice and tone

| We are | We are not |
|---|---|
| Warm, because it is about family | Sentimental or tear-jerking |
| Precise, because it is about records | Jargon-heavy ("leverages AI-powered pipelines") |
| Calm and confident | Hype ("revolutionary", "magic", "never lose a memory again") |
| Honest about status and limits | Promising features that have not shipped |
| Lightly curious about history | Lecturing about Sumer |

- Speak to one person ("you", "your grandmother's album"), not to "users".
- Prefer concrete images: shoebox, album, the back of a print, the 1970s colour cast.
- Say "face recognition runs on your machine", not "AI".
  Use "AI" only where a platform requires the keyword, and never as the headline.
- Sumerian references are seasoning: at most one per piece, and always explained.
- Turkish copy uses "siz" in marketing text and "sen" nowhere; product UI follows the app's
  own i18n.

### Preferred terms

| Say | Avoid |
|---|---|
| prints, old photos, family photos | assets, media items |
| scan once, split automatically | batch ingestion |
| restore faded colour | AI enhancement, upscaling |
| tag people, recognise faces locally | biometric identification |
| self-hosted, runs on your own hardware | cloud, SaaS, platform |
| staging area before your photo library | archive, DAM, backup |
| source-available, non-commercial licence | open source (it is not OSI open source) |

## 6. Claims guard

- **Only claim shipped features as available.** The truth is `CHANGELOG.md`. Everything else
  is "planned" or "on the roadmap" (see `BACKLOG.md` → Milestones).
- **Never claim:** "open source", "free for commercial use", "works with any scanner",
  "100% accurate", "never lose a photo", iCloud or Google Photos export (not built).
- **Platforms:** say "Linux (incl. Raspberry Pi) and Docker Desktop on macOS/Windows"; for
  scanner support always link the platform matrix in the README once it exists.
- **Privacy:** true as long as the user does not enable online geocoding or map tiles;
  phrase it as "works fully offline; online services are opt-in".
- **People in visuals:** no real family photos or faces in public material. Use illustrated
  or clearly synthetic imagery.

## 7. Visual identity

### Logo

- **Mark:** a rounded tile in night indigo with four viewfinder corners, a single downward
  cuneiform wedge in carnelian, and a teal scan line passing through it. In order: the camera
  or scanner frame, the oldest writing stroke, the act of digitising.
- **Files** (`logo/`):
  - `icon.svg`, plus PNGs at 16–1024 px and `favicon.ico`.
  - `icon-glyph-light.svg` and `icon-glyph-dark.svg`: single colour, no tile.
  - `wordmark-on-dark.svg` and `wordmark-on-light.svg`.
  - `lockup-on-dark.svg` and `lockup-on-light.svg` (icon + wordmark).
  - `disc-reader.svg` (and a 256 px PNG): the disc reader program. The four corners become parts of
    a disc, and two reflections of light replace the scan line. Its `icon.ico` in
    `apps/ripper/agent/packaging/` has simpler shapes at 16 and 24 px.
- **Wordmark:** "Imma" in the text colour, "Scan" in carnelian, set in Space Grotesk Bold
  and converted to outlines.
- **Clear space:** at least the height of the wedge (about ¼ of the tile) on every side.
- **Minimum size:** 16 px for the icon, 24 px tall for the lockup.
- **Don't:**
  - Recolour the wedge to anything but carnelian (except the single-colour glyphs).
  - Rotate the wedge or the tile.
  - Add effects (shadows, bevels, glows).
  - Put the full-colour tile on a busy photo.
  - Stretch it.
  - Retype the wordmark in another font.

### Colour

| Token | Name | Hex | RGB | Use |
|---|---|---|---|---|
| `night` | Ziggurat Night | `#1B1B33` | 27 27 51 | main dark background |
| `indigo` | Tablet Indigo | `#3A3A63` | 58 58 99 | gradient partner, surfaces on dark |
| `carnelian` | Carnelian | `#E4572E` | 228 87 46 | the wedge, accents, primary buttons |
| `teal` | Scan Teal | `#5EEAD4` | 94 234 212 | scan line, highlights and links on dark |
| `lavender` | Lavender Clay | `#ECE6FF` | 236 230 255 | frame corners, body text on dark |
| `ink` | Ink | `#121225` | 18 18 37 | body text on light |
| `paper` | Paper | `#FAF8FF` | 250 248 255 | light background |

- **Signature gradient:** `indigo → night`, top-left to bottom-right.
- **Proportions:** mostly night and indigo, lavender for text, carnelian and teal as small
  accents (roughly 70 / 20 / 10).
- **Machine-readable values:** `tokens/colors.json`, `tokens/colors.css`.
- **Swatch sheet:** `palette/palette.png`.

**Contrast (WCAG 2.x)**
- Text on night:
  - lavender 13.9:1 (AAA)
  - teal 11.4:1 (AAA)
  - carnelian 4.6:1: AA for body text, prefer it for headings and buttons
- Text on indigo:
  - lavender 8.8:1, teal 7.2:1
  - **carnelian 2.9:1: decoration only, never text**
- Text on paper:
  - ink 17.5:1, indigo 10.1:1
  - carnelian 3.5:1: large text only
  - **teal 1.4:1: never for text on light**
- Buttons: ink on carnelian is 5.0:1, so prefer it over white on carnelian (3.5:1).

### Typography (all SIL Open Font Licence, free)

- **Space Grotesk:** wordmark, headings, short UI labels. Weights 700 and 500.
- **Inter:** body text and long copy. Weights 400 and 600.
- **JetBrains Mono:** code, commands, hex values.

### Imagery

- **Allowed motifs:** clay texture, cuneiform wedges, the Standard of Ur's triangle borders,
  scanner light, shoeboxes and albums.
- **Style:** flat or lightly textured illustration in the palette; avoid photorealism with
  identifiable people.
- **Product screenshots:** synthetic or public-domain photos only (see `SOURCES.md` rules in
  the repo).

## 8. Assets index

| Folder | Contents |
|---|---|
| `logo/` | icon (SVG, PNG 16–1024, ICO), single-colour glyphs, wordmarks, lockups |
| `social/` | `github-social-1280x640` (repo social preview), `banner-1500x500` (X/Mastodon header) |
| `palette/` | swatch sheet |
| `tokens/` | `colors.json`, `colors.css` |
| `brand.json` | everything above in one machine-readable file for AI tools |

Regenerate the image assets with `scripts/brand_assets.py` (instructions in its docstring).
