"""Regenerate the brand kit in docs/brand/ (logos, PNG sizes, social cards, palette, tokens).

Run from the repo root:
    uvx --with cairosvg --with fonttools --with pillow python scripts/brand_assets.py FONT

FONT is Space Grotesk (OFL, github.com/google/fonts/tree/main/ofl/spacegrotesk); the
variable TTF works. Text is converted to paths, so the outputs need no installed font.
"""

import io
import json
import math
import sys
from pathlib import Path

import cairosvg  # type: ignore[import-not-found]
from fontTools.pens.svgPathPen import SVGPathPen  # type: ignore[import-not-found]
from fontTools.ttLib import TTFont  # type: ignore[import-not-found]
from fontTools.varLib.instancer import instantiateVariableFont  # type: ignore[import-not-found]
from PIL import Image

ROOT = Path(__file__).parents[1]
OUT = ROOT / "docs" / "brand"

COLORS = {
    "night": {"hex": "#1B1B33", "name": "Ziggurat Night", "role": "primary background, deepest"},
    "indigo": {"hex": "#3A3A63", "name": "Tablet Indigo", "role": "primary background, lighter"},
    "carnelian": {
        "hex": "#E4572E",
        "name": "Carnelian",
        "role": "the wedge; accent, calls to action",
    },
    "teal": {
        "hex": "#5EEAD4",
        "name": "Scan Teal",
        "role": "the scan line; highlights, links on dark",
    },
    "lavender": {"hex": "#ECE6FF", "name": "Lavender Clay", "role": "frame corners; text on dark"},
    "ink": {"hex": "#121225", "name": "Ink", "role": "text on light backgrounds"},
    "paper": {"hex": "#FAF8FF", "name": "Paper", "role": "light background"},
}
C = {k: v["hex"] for k, v in COLORS.items()}

CORNERS = (
    '<path d="M108 108 h108 l-22 22 h-64 z"/><path d="M108 108 v108 l22 -22 v-64 z"/>'
    '<path d="M404 108 h-108 l22 22 h64 z"/><path d="M404 108 v108 l-22 -22 v-64 z"/>'
    '<path d="M108 404 h108 l-22 -22 h-64 z"/><path d="M108 404 v-108 l22 22 v64 z"/>'
    '<path d="M404 404 h-108 l22 -22 h64 z"/><path d="M404 404 v-108 l-22 22 v64 z"/>'
)
WEDGE = '<path d="M186 196 h140 l-70 124 z"/>'
SCAN = '<rect x="140" y="250" width="232" height="10" rx="5"/>'


TILE = (
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    f'<stop offset="0" stop-color="{C["indigo"]}"/><stop offset="1" stop-color="{C["night"]}"/>'
    "</linearGradient></defs>"
    '<rect x="24" y="24" width="464" height="464" rx="104" fill="url(#g)"/>'
)


def icon_body(corners: str, wedge: str, scan: str, bg: bool = True) -> str:
    """The mark in a 512 box: rounded tile (optional), viewfinder corners, wedge, scan line."""
    return (
        f'{TILE if bg else ""}<g fill="{corners}">{CORNERS}</g>'
        f'<g fill="{wedge}">{WEDGE}</g><g fill="{scan}">{SCAN}</g>'
    )


def ring_part(outer: float, inner: float, middle: float, half: float, slant: float = 0) -> str:
    """A part of a ring around the middle of the 512 box; `slant`: degrees less on its inside."""

    def at(radius: float, deg: float) -> str:
        a = math.radians(deg)
        return f"{256 + radius * math.cos(a):.1f} {256 + radius * math.sin(a):.1f}"

    a, b, c, d = middle - half, middle + half, middle + half - slant, middle - half + slant
    return (
        f'<path d="M{at(outer, a)} A{outer} {outer} 0 0 1 {at(outer, b)} '
        f'L{at(inner, c)} A{inner} {inner} 0 0 0 {at(inner, d)} Z"/>'
    )


def disc_reader_body(small: bool = False) -> str:
    """The disc reader's mark: the corners bent to a disc, light across it instead of the scan
    line. `small`: fewer and thicker shapes, for 24 pixels and less."""
    ring = (208, 160, 38, 0) if small else (164, 142, 33, 8)
    light = (150, 84, 20) if small else (128, 76, 12)
    parts = "".join(ring_part(ring[0], ring[1], m, *ring[2:]) for m in (45, 135, 225, 315))
    shine = "".join(ring_part(*light[:2], m, light[2]) for m in (-45, 135))
    size = 1 if small else 0.8
    wedge = f'<g transform="translate(256 256) scale({size}) translate(-256 -237.3)">{WEDGE}</g>'
    return (
        f'{TILE}<g fill="{C["lavender"]}">{parts}</g>'
        f'<g fill="{C["carnelian"]}">{wedge}</g><g fill="{C["teal"]}">{shine}</g>'
    )


def disc_reader_icon() -> None:
    """Needs no font: `python -c "import brand_assets as b; b.disc_reader_icon()"` in scripts/."""
    icon, small = (
        svg(512, 512, disc_reader_body(small), "ImmaScan disc reader") for small in (False, True)
    )
    (OUT / "logo" / "disc-reader.svg").write_text(icon)
    png(icon, OUT / "logo" / "disc-reader-256.png", 256)
    sizes = (256, 64, 48, 32, 24, 16)
    frames = [
        Image.open(
            io.BytesIO(cairosvg.svg2png((small if s < 32 else icon).encode(), output_width=s))
        )
        for s in sizes
    ]
    frames[0].save(
        ROOT / "apps" / "ripper" / "agent" / "packaging" / "icon.ico",
        sizes=[(s, s) for s in sizes],
        append_images=frames[1:],
    )


def svg(w: float, h: float, body: str, title: str = "ImmaScan") -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:g} {h:g}" '
        f'width="{w:g}" height="{h:g}" role="img" aria-label="{title}">'
        f"<title>{title}</title>{body}</svg>\n"
    )


class Font:
    def __init__(self, path: str, weight: int) -> None:
        font = TTFont(path)
        if "fvar" in font:
            font = instantiateVariableFont(font, {"wght": weight})
        self.glyphs = font.getGlyphSet()
        self.cmap = font.getBestCmap()
        self.upm = font["head"].unitsPerEm
        self.ascent = font["hhea"].ascent

    def text(self, s: str, x: float, baseline: float, size: float, fill: str) -> tuple[str, float]:
        """Return (svg paths, advance width) for s set at size px with its baseline at y."""
        scale = size / self.upm
        out, pen_x = [], 0.0
        for ch in s:
            glyph = self.glyphs[self.cmap[ord(ch)]]
            pen = SVGPathPen(self.glyphs)
            glyph.draw(pen)
            d = pen.getCommands()
            if d:
                out.append(
                    f'<path transform="translate({x + pen_x * scale:.2f} {baseline}) '
                    f'scale({scale:.5f} {-scale:.5f})" d="{d}" fill="{fill}"/>'
                )
            pen_x += glyph.width
        return "".join(out), pen_x * scale


def wordmark(font: Font, x: float, baseline: float, size: float, imma: str) -> tuple[str, float]:
    a, wa = font.text("Imma", x, baseline, size, imma)
    b, wb = font.text("Scan", x + wa, baseline, size, C["carnelian"])
    return a + b, wa + wb


def placed(x: float, y: float, scale: float) -> str:
    """The full-colour mark placed at (x, y), scaled from its 512 box."""
    body = icon_body(C["lavender"], C["carnelian"], C["teal"])
    return f'<g transform="translate({x:.1f} {y:.1f}) scale({scale:.5f})">{body}</g>'


def png(svg_text: str, path: Path, width: int, height: int | None = None) -> None:
    data = cairosvg.svg2png(bytestring=svg_text.encode(), output_width=width, output_height=height)
    path.write_bytes(data)


def main(font_path: str) -> None:
    font = Font(font_path, 700)
    light = Font(font_path, 400)
    for sub in ("logo", "social", "palette", "tokens"):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    logo = OUT / "logo"

    # 1. Icon: full colour master + single-colour glyphs.
    icon = svg(512, 512, icon_body(C["lavender"], C["carnelian"], C["teal"]))
    (logo / "icon.svg").write_text(icon)
    for size in (16, 32, 48, 64, 128, 180, 192, 256, 512, 1024):
        png(icon, logo / f"icon-{size}.png", size)
    frames = [Image.open(io.BytesIO(cairosvg.svg2png(bytestring=icon.encode(), output_width=s)))
              for s in (16, 32, 48)]  # fmt: skip
    frames[2].save(logo / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    for name, col in (("glyph-light", C["lavender"]), ("glyph-dark", C["night"])):
        (logo / f"icon-{name}.svg").write_text(svg(512, 512, icon_body(col, col, col, bg=False)))

    disc_reader_icon()

    # 2. Wordmark and horizontal lockups (dark and light backgrounds).
    size, h = 120, 200
    wm_dark, ww = wordmark(font, 0, 150, size, C["lavender"])
    wm_light, _ = wordmark(font, 0, 150, size, C["ink"])
    (logo / "wordmark-on-dark.svg").write_text(svg(ww, h, wm_dark))
    (logo / "wordmark-on-light.svg").write_text(svg(ww, h, wm_light))
    for name, text_col, bg in (
        ("on-dark", C["lavender"], C["night"]),
        ("on-light", C["ink"], None),
    ):
        wm, w = wordmark(font, 230, 150, size, text_col)
        mark = placed(0, 0, h / 512)
        width = 230 + w + 20
        back = f'<rect width="{width:.0f}" height="{h}" fill="{bg}"/>' if bg else ""
        lock = svg(round(width), h, back + mark + wm)
        (logo / f"lockup-{name}.svg").write_text(lock)
        png(lock, logo / f"lockup-{name}.png", round(width) * 2)

    # 3. Social cards: GitHub preview (1280x640) and a wide banner (1500x500).
    def card(w: int, h: int, tagline: str) -> str:
        s = h / 640
        icon_px = 300 * s
        mark = placed(90 * s, (h - icon_px) / 2, icon_px / 512)
        tx = 90 * s + icon_px + 70 * s
        wm, _ = wordmark(font, tx, h / 2 + 10 * s, 120 * s, C["lavender"])
        t1, _ = light.text(tagline, tx, h / 2 + 80 * s, 44 * s, C["teal"])
        bg = (
            '<defs><linearGradient id="b" x1="0" y1="0" x2="1" y2="1">'
            f'<stop offset="0" stop-color="{C["indigo"]}"/>'
            f'<stop offset="1" stop-color="{C["night"]}"/></linearGradient></defs>'
            f'<rect width="{w}" height="{h}" fill="url(#b)"/>'
            f'<rect y="{h - 14 * s:.1f}" width="{w}" height="{14 * s:.1f}" '
            f'fill="{C["carnelian"]}"/>'
        )
        return svg(w, h, bg + mark + wm + t1)

    tagline = "Out of the shoebox, into the light."
    for name, (w, h) in {
        "github-social-1280x640": (1280, 640),
        "banner-1500x500": (1500, 500),
    }.items():
        c = card(w, h, tagline)
        (OUT / "social" / f"{name}.svg").write_text(c)
        png(c, OUT / "social" / f"{name}.png", w, h)

    # 4. Palette sheet and machine-readable tokens.
    sw = []
    for i, (key, v) in enumerate(COLORS.items()):
        x = 40 + i * 180
        txt = C["ink"] if key in ("teal", "lavender", "paper") else C["paper"]
        label, _ = font.text(v["name"], x + 14, 300, 20, C["ink"])
        hexs, _ = light.text(v["hex"], x + 14, 330, 20, C["ink"])
        sw.append(
            f'<rect x="{x}" y="40" width="160" height="220" rx="16" '
            f'fill="{v["hex"]}" stroke="#D8D4E6"/>'
        )
        sw.append(light.text(key, x + 14, 80, 20, txt)[0] + label + hexs)
    pal = svg(
        40 + len(COLORS) * 180,
        370,
        f'<rect width="100%" height="100%" fill="#FFFFFF"/>{"".join(sw)}',
    )
    (OUT / "palette" / "palette.svg").write_text(pal)
    png(pal, OUT / "palette" / "palette.png", (40 + len(COLORS) * 180) * 2)

    (OUT / "tokens" / "colors.json").write_text(
        json.dumps(COLORS, indent=2, ensure_ascii=False) + "\n"
    )
    css = "\n".join(f"  --imma-{k}: {v};  /* {COLORS[k]['name']} */" for k, v in C.items())
    (OUT / "tokens" / "colors.css").write_text(f":root {{\n{css}\n}}\n")


if __name__ == "__main__":
    main(sys.argv[1])
