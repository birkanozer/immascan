# ImmaScan brand kit

Everything needed to present ImmaScan consistently, by hand or with AI tools.

| File | Use |
|---|---|
| [brand-guide.md](brand-guide.md) / [brand-guide.tr.md](brand-guide.tr.md) | name, audience, voice, claims guard, logo, colour, type |
| [copy.md](copy.md) | tagline, pitches (10/25/50/100 words), feature blurbs, boilerplate: EN + TR |
| [ai-brief.md](ai-brief.md) | paste-in context blocks (EN/TR), prompt templates, publish checklist |
| [brand.json](brand.json) | machine-readable summary for AI tools and scripts |
| `logo/` | icon (SVG, PNG 16–1024, ICO), single-colour glyphs, wordmarks, lockups |
| `social/` | GitHub social preview 1280×640, banner 1500×500 |
| `palette/`, `tokens/` | swatch sheet; `colors.json`, `colors.css` |

Quick start with an AI tool: paste Block A (or B) from `ai-brief.md`, attach `brand.json`, then use a prompt template.
Regenerate images: `scripts/brand_assets.py` (see its docstring). All assets are original work under the repository licence.

GitHub social preview (manual, not in git): repo Settings > General > Social preview > Edit > upload `social/github-social-1280x640.png`.
The web app serves copies of the favicon, icons and header lockup from `apps/web/public/`; re-copy them there after regenerating.
