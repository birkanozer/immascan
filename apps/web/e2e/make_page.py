"""Writes a synthetic flatbed page (prints on a dark sheet) for the e2e run.

Usage: python make_page.py DIR [PICTURE ...]   (pictures: public-domain portraits for screenshots)
"""

import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).parents[2] / "api" / "tests"))
from synthetic import Print, page

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
pictures = [Path(a) for a in sys.argv[2:]]
if pictures:  # prints sized to their picture, in a 2 + 1 layout
    prints = []
    for pic, (cx, cy, angle) in zip(
        pictures, [(520, 640, 2), (1270, 600, -3), (900, 1700, 1.5)], strict=False
    ):
        h, w = cv2.imread(str(pic)).shape[:2]
        prints.append(
            Print(cx, cy, 440, round(440 * h / w), angle=angle, image=pic, seed=len(prints))
        )
else:
    prints = [
        Print(520, 560, 700, 520, angle=3, seed=1),
        Print(1250, 1500, 520, 700, angle=-4, seed=2),
    ]
page(out / "page.jpg", prints, lid=(20, 20, 24), paper=(236, 232, 224), jpeg=92)
