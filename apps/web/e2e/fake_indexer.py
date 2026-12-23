#!/usr/bin/env python3
"""Stand-in for `immascan-ripper index IMAGE MAP INFO` in the e2e run, which has no Rust binary: 130
photos, a video and a text file of 20 KiB each, one after another from sector 2030 on. What the
map calls anything but good inside a file is its damaged part; with any such place in the map the
list counts as incomplete."""

import json
import sys

START, SECTORS, SECTOR = 2030, 10, 2048
SIZE = SECTORS * SECTOR
with open(sys.argv[3]) as f:
    ranges = json.load(f)["ranges"]
names = [f"100PHOTO/IMG_{n:04}.JPG" for n in range(1, 131)] + ["Movies/Clip 1.AVI", "notes.txt"]
for i, path in enumerate(names):
    first = START + i * SECTORS
    bad = []
    for lba, count, state in ranges:
        a, b = max(lba, first), min(lba + count, first + SECTORS)
        if state != "good" and a < b:
            bad.append([(a - first) * SECTOR, (b - a) * SECTOR])
    print(
        json.dumps(
            {
                "path": path,
                "size": SIZE,
                "mtime": None,
                "extents": [[first * SECTOR, SIZE]],
                "bad": bad,
            }
        )
    )
warnings = ["directory_unreadable"] if any(r[2] != "good" for r in ranges) else []
print(json.dumps({"end": True, "filesystem": "iso9660", "warnings": warnings}))
