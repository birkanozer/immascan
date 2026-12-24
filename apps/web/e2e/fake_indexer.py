#!/usr/bin/env python3
"""Stand-in for `immascan-ripper index IMAGE MAP INFO` where there is no Rust binary (the e2e run,
`scripts/pi_bench.py --disc`). Its discs have a file system of their own: the image starts with one
line of JSON, `[[path, size, first sector], ...]`, as `write_disc` puts it there. What the map calls
anything but good inside a file is its damaged part; with any such place in the map the list
counts as incomplete."""

import json
import sys
from collections.abc import Iterable
from pathlib import Path

SECTOR = 2048


def write_disc(out: Path, files: Iterable[tuple[str, bytes]], first: int, sectors: int = 0) -> None:
    """An image of at least `sectors` with the files one after another from sector `first` on."""
    toc, at = [], first
    with out.open("wb") as f:
        for path, body in files:
            f.seek(at * SECTOR)
            f.write(body)
            toc.append([path, len(body), at])
            at += -(-len(body) // SECTOR)
        head = json.dumps(toc).encode() + b"\n"
        if len(head) > first * SECTOR:
            raise ValueError("the list does not fit before the first file")
        f.seek(0)
        f.write(head)
        f.truncate(max(at, sectors) * SECTOR)


def main(image: str, disc_map: str) -> None:
    with open(image, "rb") as f:
        files = json.loads(f.readline())
    with open(disc_map) as f:
        damaged = [r for r in json.load(f)["ranges"] if r[2] != "good"]
    for path, size, first in files:
        start, bad = first * SECTOR, []
        for lba, count, _ in damaged:
            a, b = max(lba * SECTOR, start), min((lba + count) * SECTOR, start + size)
            if a < b:
                bad.append([a - start, b - a])
        doc = {"path": path, "size": size, "mtime": None, "extents": [[start, size]], "bad": bad}
        print(json.dumps(doc))
    warnings = ["directory_unreadable"] if damaged else []
    print(json.dumps({"end": True, "filesystem": "iso9660", "warnings": warnings}))


if __name__ == "__main__":
    main(*sys.argv[2:4])
