"""Restoration probe (m20 t03): the synthetic aged prints of apps/api/tests/aged.py, measured
before and after their preset (exact: they have a ground truth).

    uv run python -I tools/restore_probe/synthetic.py reports/<STAMP>_restore-presets/synthetic.csv

writes the CSV and prints it as a Markdown table.
"""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api" / "tests"))
from aged import AGINGS, SOURCES, measure

rows = [measure(s, k) for s in SOURCES for k in AGINGS]
with Path(sys.argv[1]).open("w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
print("| " + " | ".join(rows[0]) + " |")
print("|---" * len(rows[0]) + "|")
for r in rows:
    print("| " + " | ".join("" if v is None else str(v) for v in r.values()) + " |")
