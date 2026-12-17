"""Synthetic lab prints with printed border text (m30 spike): a photo, aged, on paper with a
border, a lab date (EN/TR month names, numeric dates), place or brand text, or none; signs with
text inside the picture near the edge; any quarter turn. Nothing generated goes into git.

    uv run python tools/ocr_probe/gen.py PHOTOS OUT N SEED
PHOTOS: a folder of JPEGs (the m15 spike used the CC BY Open Images thumbnails that
tools/orientation/data.py fetches); writes OUT/NNNN.png and OUT/labels.json. Fonts: Debian's
fonts-dejavu, fonts-liberation, fonts-urw-base35, fonts-hack.
"""

import json
import random
import sys
from glob import glob
from pathlib import Path

import cv2
import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orientation"))
from augment import SEPIA


def degrade_nb(bgr: NDArray[np.uint8], rng: np.random.Generator) -> NDArray[np.uint8]:
    """Some of: black and white, sepia, fade, colour cast, scan blur, grain, paper border, a
    leftover tilt, JPEG. The picture stays upright."""
    img = bgr.astype(np.float32)
    if rng.random() < 0.35:
        img = np.repeat(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)[..., None], 3, 2)
    if rng.random() < 0.5:
        a = rng.uniform(0.3, 1)
        img = (1 - a) * img + a * (img @ SEPIA.T)
    if rng.random() < 0.6:  # faded: blacks lift towards a warm paper tone
        c = rng.uniform(0.5, 0.9)
        img = c * img + (1 - c) * rng.uniform([170, 190, 200], [235, 240, 250])
    if rng.random() < 0.3:  # dyes age unevenly: the classic red or yellow shift
        img = img * rng.uniform(0.8, 1.2, 3)
    if rng.random() < 0.4:
        img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.5, 1.5))
    if rng.random() < 0.5:
        img = img + rng.normal(0, rng.uniform(3, 12), img.shape[:2])[..., None]
    rng.random()  # (the paper border draw: kept so the stream stays aligned)
    if rng.random() < 0.2:  # deskew is good, not perfect
        h, w = img.shape[:2]
        m = cv2.getRotationMatrix2D((w / 2, h / 2), rng.uniform(-1.5, 1.5), 1)
        img = cv2.warpAffine(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
    out = np.clip(img, 0, 255).astype(np.uint8)
    if rng.random() < 0.3:
        q = int(rng.integers(40, 85))
        out = cv2.imdecode(cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, q])[1], 1)
    return out


FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/usr/share/fonts/opentype/urw-base35/NimbusMonoPS-Bold.otf",
    "/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/opentype/urw-base35/NimbusSans-Regular.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    "/usr/share/fonts/truetype/hack/Hack-Regular.ttf",
    "dotmatrix",
]
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
MON_TR = ["OCA", "ŞUB", "MAR", "NİS", "MAY", "HAZ", "TEM", "AĞU", "EYL", "EKİ", "KAS", "ARA"]
MONTH_FULL = [
    *("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE"),
    *("JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"),
]
OTHER = [
    "KODAK",
    "FUJICOLOR",
    "AGFA",
    "Kodak paper",
    "FOTO SEZER",
    "No 0457",
    "24",
    "12A",
    "ISO 100",
    "36 EXP",
    "FOTO EMEK",
    "KONICA",
    "COLOR PRINT",
    "0457 12",
    "B 1204",
    "x 3",
    "12 83",
    "24 A",
    "1962",
    "1987",
    "No. 1975",
]
PLACES = [
    "ANTALYA",
    "İZMİR",
    "MUĞLA",
    "EŞME",
    "BURSA",
    "ISTANBUL",
    "ROMA",
    "PARIS",
    "ANKARA",
    "FOTO ISTANBUL",
]
INNER = [
    "CAFE",
    "STOP",
    "HOTEL",
    "BAR 24",
    "TAXI",
    "OPEN",
    "SALE 50",
    "EST. 1987",
    "SALE 12.08",
    "SINCE 1923",
    "1962",
    "ROUTE 66",
    "MAY 1968",
    "12.08.1983",
]


def date_text(rng: random.Random) -> tuple[str, dict]:
    y = rng.randint(1955, 2005)
    m = rng.randint(1, 12)
    d = rng.randint(1, 28)
    yy = f"{y % 100:02d}"
    sep = rng.choice([" ", " • ", " · ", " - ", ". ", "  "])
    kind = rng.random()
    if kind < 0.40:
        return f"{rng.choice([MON, MON, MON_TR])[m - 1]}{sep}{rng.choice([yy, str(y)])}", {
            "kind": "month",
            "y": y,
            "m": m,
        }
    if kind < 0.65:
        s = rng.choice([".", "/", "-", "."])
        return f"{d:02d}{s}{m:02d}{s}{rng.choice([str(y), yy])}", {
            "kind": "exact",
            "y": y,
            "m": m,
            "d": d,
        }
    if kind < 0.75:
        return f"{MONTH_FULL[m - 1]} {y}", {"kind": "month", "y": y, "m": m}
    if kind < 0.87:
        return str(y), {"kind": "year", "y": y}
    if kind < 0.94:
        return f"{MON[m - 1]}.{yy}", {"kind": "month", "y": y, "m": m}
    return f"{MON[m - 1]} {d} {y}", {"kind": "exact", "y": y, "m": m, "d": d}


def render_text(text: str, font: str, h: int, rng: random.Random) -> np.ndarray:
    """Alpha mask (uint8) of the text, cap height about h px."""
    if font == "dotmatrix":
        f = ImageFont.truetype(FONTS[0], 40)
        w = int(f.getlength(text)) + 10
        im = Image.new("L", (w, 50), 0)
        ImageDraw.Draw(im).text((5, 2), text, font=f, fill=255)
        small = im.resize((max(1, w * 9 // 50), 9), Image.BILINEAR)  # ~7 dots per cap
        a = np.asarray(small) > 90
        cell = max(3, h // 7)
        out = np.zeros((a.shape[0] * cell, a.shape[1] * cell), np.uint8)
        for yy, xx in zip(*np.nonzero(a), strict=False):
            cv2.circle(
                out,
                (xx * cell + cell // 2, yy * cell + cell // 2),
                max(1, int(cell * 0.4)),
                255,
                -1,
            )
        return out
    size = int(h * 1.4)
    f = ImageFont.truetype(font, size)
    left, t, r, b = f.getbbox(text)
    im = Image.new("L", (r - left + 8, b - t + 8), 0)
    ImageDraw.Draw(im).text((4 - left, 4 - t), text, font=f, fill=255)
    return np.asarray(im)


def paste(img: np.ndarray, mask: np.ndarray, x: int, y: int, ink: np.ndarray, alpha: float) -> None:
    hh, ww = mask.shape
    hh, ww = min(hh, img.shape[0] - y), min(ww, img.shape[1] - x)
    if hh <= 0 or ww <= 0:
        return
    a = (mask[:hh, :ww].astype(np.float32) / 255 * alpha)[..., None]
    reg = img[y : y + hh, x : x + ww].astype(np.float32)
    img[y : y + hh, x : x + ww] = (reg * (1 - a) + ink * a).astype(np.uint8)


def make(
    i: int, photos: list[str], rng: random.Random, nrng: np.random.Generator
) -> tuple[np.ndarray, dict]:
    pic = cv2.imread(rng.choice(photos))
    long = rng.randint(1500, 2000)
    h0, w0 = pic.shape[:2]
    s = long / max(h0, w0)
    pic = cv2.resize(pic, (int(w0 * s), int(h0 * s)), interpolation=cv2.INTER_CUBIC)
    pic = degrade_nb(
        pic, nrng
    )  # the print's own border is drawn below; a second one would hide inner text labels
    H, W = pic.shape[:2]
    label: dict = {"date": None, "text": None, "place": None}
    roll = rng.random()
    borderless = rng.random() < 0.12
    if borderless:
        bw = [0, 0, 0, 0]
    else:
        base = int(min(H, W) * rng.uniform(0.035, 0.09))
        bw = [
            base,
            int(base * rng.uniform(1, 1.8)) if rng.random() < 0.3 else base,
            base,
            base,
        ]  # t b l r
    paper = np.array([rng.uniform(200, 245), rng.uniform(215, 250), rng.uniform(225, 255)])
    img = cv2.copyMakeBorder(
        pic, bw[0], bw[1], bw[2], bw[3], cv2.BORDER_CONSTANT, value=paper.tolist()
    )
    if rng.random() < 0.3:  # deckle / uneven edge: noise on the paper
        img = np.clip(
            img.astype(np.int16) + nrng.normal(0, 4, img.shape[:2])[..., None].astype(np.int16),
            0,
            255,
        ).astype(np.uint8)
    lines: list[str] = []
    if not borderless:
        if roll < 0.62:
            t, label["date"] = date_text(rng)
            lines.append(t)
            if rng.random() < 0.15:
                p = rng.choice(PLACES)
                lines.append(p)
                label["place"] = p
        elif roll < 0.82:
            t = rng.choice(OTHER + PLACES)
            lines.append(t)
            label["text"] = t
    if rng.random() < 0.2:  # text inside the picture near an edge (a sign): not border text
        t = rng.choice(INNER)
        label["inner"] = t
        m = render_text(t, rng.choice(FONTS[:-1]), int(max(H, W) * rng.uniform(0.012, 0.025)), rng)
        sx = rng.choice([bw[2] + rng.randint(5, 80), W + bw[2] - m.shape[1] - rng.randint(5, 80)])
        sy = rng.choice([bw[0] + rng.randint(5, 80), H + bw[0] - m.shape[0] - rng.randint(5, 80)])
        if rng.random() < 0.5:  # on a sign board
            cv2.rectangle(
                img,
                (sx - 8, sy - 8),
                (sx + m.shape[1] + 8, sy + m.shape[0] + 8),
                rng.choice([(235, 235, 235), (40, 120, 200), (30, 30, 160)]),
                -1,
            )
        paste(
            img,
            m,
            max(0, sx),
            max(0, sy),
            np.array(rng.choice([[20, 20, 20], [250, 250, 250]])),
            0.95,
        )
    side = rng.choices(["b", "t", "l", "r"], [0.5, 0.15, 0.2, 0.15])[0]
    for k, t in enumerate(lines):
        border = bw[{"t": 0, "b": 1, "l": 2, "r": 3}[side]]
        h = int(
            min(border * rng.uniform(0.35, 0.6), max(img.shape[:2]) * rng.uniform(0.010, 0.022))
        )
        h = max(h, 10)
        font = rng.choice(FONTS)
        mask = render_text(t, font, h, rng)
        if rng.random() < 0.3:
            mask = cv2.GaussianBlur(mask, (0, 0), rng.uniform(0.5, 1.2))
        ink = rng.choice(
            [
                np.array([30, 30, 30]),
                np.array([60, 50, 45]),
                np.array([40, 60, 110]),
                np.array([90, 40, 70]),
                np.array([120, 120, 120]),
            ]
        ).astype(np.float32)
        alpha = rng.uniform(0.45, 1.0)
        IH, IW = img.shape[:2]
        if side in "tb":
            if mask.shape[1] > IW - 20:
                continue
            x = rng.choice(
                [
                    rng.randint(10, max(11, IW // 3)),
                    (IW - mask.shape[1]) // 2,
                    max(10, IW - mask.shape[1] - rng.randint(10, max(11, IW // 3))),
                ]
            )
            x = min(max(0, x), IW - mask.shape[1])
            band0 = 0 if side == "t" else IH - bw[1]
            y = band0 + (border - mask.shape[0]) // 2 + k * 0  # one line per side
            if k:  # second line goes to the other end of the same border
                x = IW - mask.shape[1] - 15 if x < IW // 2 else 15
            paste(img, mask, x, max(0, y), ink, alpha)
        else:
            m = np.rot90(mask, 1 if side == "l" else 3).copy()
            if m.shape[0] > IH - 20:
                continue
            x0 = 0 if side == "l" else IW - bw[3]
            x = x0 + (border - m.shape[1]) // 2
            y = rng.randint(10, IH - m.shape[0] - 10)
            if k:
                y = IH - m.shape[0] - 15 if y < IH // 2 else 15
            paste(img, m, max(0, x), y, ink, alpha)
    # scan-level degradations on the whole print (blur, grain, JPEG), no extra border
    if rng.random() < 0.4:
        img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.4, 1.0))
    img = np.clip(img + nrng.normal(0, rng.uniform(1, 5), img.shape[:2])[..., None], 0, 255).astype(
        np.uint8
    )
    if rng.random() < 0.3:
        img = cv2.imdecode(
            cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, rng.randint(55, 90)])[1], 1
        )
    turn = rng.choice([0, 0, 1, 2, 3])
    img = np.rot90(img, turn).copy()
    label.update(lines=lines, side=side, turn=turn, borderless=borderless)
    return img, label


if __name__ == "__main__":
    photo_dir, out, n, seed = (
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        int(sys.argv[3]),
        int(sys.argv[4]),
    )
    out.mkdir(parents=True, exist_ok=True)
    photos = sorted(glob(str(photo_dir / "*.jpg")))
    rng, nrng = random.Random(seed), np.random.default_rng(seed)
    labels = {}
    for i in range(n):
        img, lab = make(i, photos, rng, nrng)
        cv2.imwrite(str(out / f"{i:04d}.png"), img)
        labels[f"{i:04d}"] = lab
    (out / "labels.json").write_text(json.dumps(labels, indent=1))
