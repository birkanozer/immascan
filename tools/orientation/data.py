"""Pick CC BY 2.0 Open Images photos, write the attribution CSV, download them small.

    .venv/bin/python data.py --cache DIR

DIR/meta holds the official metadata (fetched once), DIR/images the photos (320 px long side,
never committed). Re-runs resume. Only rows with Rotation 0.0 are used: their pixels are upright.
"""

import argparse
import csv
import hashlib
import random
import re
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

META = "https://storage.googleapis.com/openimages/2018_04/"
SUBSETS = ("validation", "test")
CC_BY = "https://creativecommons.org/licenses/by/2.0/"
ATTRIBUTION = Path(__file__).resolve().parents[2] / "models" / "orientation" / "images.csv"
LONG_SIDE = 320
# image-level label -> bucket; first bucket wins (a person in a kitchen counts as people)
BUCKETS = {
    "people": {"Person", "Man", "Woman", "Boy", "Girl", "Child", "Human face"},
    "indoor": {
        "Room",
        "Interior design",
        "Living room",
        "Bedroom",
        "Kitchen",
        "Furniture",
        "Table",
    },
    "landscape": {"Landscape", "Sky", "Mountain", "Nature", "Tree", "Grass", "Field", "Beach"},
    "outdoor": {"Building", "Street", "City", "House", "Road", "Car", "Vehicle"},
}


def fetch(url: str, dst: Path) -> None:
    if not dst.exists():
        tmp = dst.with_suffix(".part")
        tmp.write_bytes(urllib.request.urlopen(url, timeout=120).read())
        tmp.rename(dst)


def bucket_of(labels: set[str], names: dict[str, str]) -> str:
    words = {names.get(m, "") for m in labels}
    return next((b for b, spec in BUCKETS.items() if words & spec), "other")


def split_of(author_url: str) -> str:
    """By author, not image: one shoot never lands in both train and test."""
    h = int(hashlib.sha256(author_url.encode()).hexdigest(), 16) % 20
    return "test" if h == 0 else "val" if h == 1 else "train"


def select(meta: Path, count: int, seed: int) -> list[dict[str, str]]:
    fetch(META + "class-descriptions.csv", meta / "class-descriptions.csv")
    names = dict(csv.reader((meta / "class-descriptions.csv").open()))
    by_bucket: dict[str, list[dict[str, str]]] = defaultdict(list)
    for sub in SUBSETS:
        fetch(f"{META}{sub}/{sub}-images-with-rotation.csv", meta / f"{sub}-images.csv")
        fetch(f"{META}{sub}/{sub}-annotations-human-imagelabels.csv", meta / f"{sub}-labels.csv")
        labels: dict[str, set[str]] = defaultdict(set)
        for r in csv.DictReader((meta / f"{sub}-labels.csv").open()):
            if r["Confidence"] == "1":
                labels[r["ImageID"]].add(r["LabelName"])
        for r in csv.DictReader((meta / f"{sub}-images.csv").open()):
            if r["Rotation"] == "0.0" and r["License"] == CC_BY:
                by_bucket[bucket_of(labels[r["ImageID"]], names)].append(r)
    rng = random.Random(seed)
    per = count // (len(BUCKETS) + 1)  # four balanced buckets plus objects/animals/food
    picked = [r for rows in by_bucket.values() for r in rng.sample(rows, min(per, len(rows)))]
    # the public repo's leak scan reads an author like an e-mail address or a home path as a
    # leak: such photos are left out of the data, not only of the CSV
    picked = [r for r in picked if not re.search(r"@|/home/|/Users/", r["Author"])]
    print({b: len(rows) for b, rows in by_bucket.items()}, "->", len(picked))
    return sorted(picked, key=lambda r: r["ImageID"])


def download(row: dict[str, str], images: Path) -> bool:
    dst = images / f"{row['ImageID']}.jpg"
    if dst.exists():
        return True
    url = f"https://open-images-dataset.s3.amazonaws.com/{row['Subset']}/{row['ImageID']}.jpg"
    try:
        raw = np.frombuffer(urllib.request.urlopen(url, timeout=60).read(), np.uint8)
    except OSError:
        return False
    # Rotation 0.0 means the stored pixels are upright: never apply an EXIF tag
    img = cv2.imdecode(raw, cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if img is None:
        return False
    s = LONG_SIDE / max(img.shape[:2])
    if s < 1:
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(dst.with_suffix(".part.jpg")), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    dst.with_suffix(".part.jpg").rename(dst)
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--count", type=int, default=60000)  # v1: 50,985 after the bucket caps
    ap.add_argument("--seed", type=int, default=9)
    a = ap.parse_args()
    meta, images = a.cache / "meta", a.cache / "images"
    meta.mkdir(parents=True, exist_ok=True)
    images.mkdir(exist_ok=True)
    rows = select(meta, a.count, a.seed)
    # test and validation first, so evaluation can start while the training photos still load
    order = {"test": 0, "val": 1, "train": 2}
    rows.sort(key=lambda r: (order[split_of(r["AuthorProfileURL"])], r["ImageID"]))
    with ThreadPoolExecutor(32) as pool:
        ok = list(pool.map(lambda r: download(r, images), rows))
    rows = [r for r, good in zip(rows, ok, strict=True) if good]
    print(f"{len(rows)} images ({ok.count(False)} failed)")
    ATTRIBUTION.parent.mkdir(parents=True, exist_ok=True)
    with ATTRIBUTION.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["image_id", "split", "source", "author", "author_profile", "licence"])
        for r in sorted(rows, key=lambda r: r["ImageID"]):
            row = [r["OriginalLandingURL"], r["Author"], r["AuthorProfileURL"], r["License"]]
            w.writerow([r["ImageID"], split_of(r["AuthorProfileURL"]), *row])


if __name__ == "__main__":
    main()
