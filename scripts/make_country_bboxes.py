"""Builds apps/web/src/gazetteer/country-bboxes.json (ISO alpha-2 -> [west, south, east, north])
from Natural Earth 1:50m admin-0 map units (public domain, https://www.naturalearthdata.com/).

A country's box covers its map units that share the ISO code (England, Scotland ... for GB) but
not the overseas ones that have a code of their own (French Guiana is GF). A country that still
spans more than 180 degrees of longitude (the United States with the Aleutians, Russia, Fiji,
Kiribati) gets the box of its largest piece, so the box never wraps around the world.

Usage: uv run python scripts/make_country_bboxes.py   (needs network; not part of the gate)
"""

import json
import urllib.request
from pathlib import Path
from typing import Any

URL = (
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/"
    "ne_50m_admin_0_map_units.geojson"
)
OUT = Path(__file__).resolve().parents[1] / "apps/web/src/gazetteer/country-bboxes.json"


def polygons(geometry: dict[str, Any]) -> list[list[list[float]]]:
    """Outer ring of every polygon."""
    if geometry["type"] == "Polygon":
        return [geometry["coordinates"][0]]
    return [p[0] for p in geometry["coordinates"]]


def bbox(rings: list[list[list[float]]]) -> list[float]:
    xs = [x for r in rings for x, _ in r]
    ys = [y for r in rings for _, y in r]
    return [min(xs), min(ys), max(xs), max(ys)]


def main() -> None:
    data = json.load(urllib.request.urlopen(URL, timeout=120))
    rings: dict[str, list[list[list[float]]]] = {}
    for f in data["features"]:
        code = f["properties"]["ISO_A2_EH"]
        if len(code) == 2 and code.isalpha() and code != "AQ":  # Antarctica: the whole southern rim
            rings.setdefault(code, []).extend(polygons(f["geometry"]))
    out = {}
    for code, rs in sorted(rings.items()):
        w, s, e, n = bbox(rs)
        if e - w > 180:
            w, s, e, n = bbox(
                [
                    max(
                        rs,
                        key=lambda r: (bbox([r])[2] - bbox([r])[0]) * (bbox([r])[3] - bbox([r])[1]),
                    )
                ]
            )
        out[code] = [round(v, 2) for v in (w, s, e, n)]
    OUT.write_text(json.dumps(out, separators=(",", ":")) + "\n")
    print(len(out), "countries ->", OUT)


if __name__ == "__main__":
    main()
