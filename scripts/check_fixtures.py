"""Fail when a tracked image or video file lacks a licence line in its folder's SOURCES.md."""

import re
import subprocess
import sys
from pathlib import Path

MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".gif", ".heic",
    ".svg", ".avif", ".bmp", ".jxl", ".ico",
    ".vob", ".avi", ".mts", ".mp4", ".mov", ".wmv", ".xz",
}  # fmt: skip
SKIP_DIRS = {".git", "node_modules", ".venv"}


def documented(image: Path) -> bool:
    sources = image.parent / "SOURCES.md"
    if not sources.is_file():
        return False
    # shortcut: the licence word may sit anywhere on the line, upgrade if that proves too loose
    name = re.compile(rf"(?<![\w.-]){re.escape(image.name)}(?![\w-]|\.\w)")
    return any(
        name.search(line) and re.search(r"licen[cs]e", line, re.I)
        for line in sources.read_text().splitlines()
    )


def repo_files(repo: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=repo, capture_output=True, check=True,
        ).stdout  # fmt: skip
        return [repo / n for n in out.decode().split("\0") if n]
    except OSError, subprocess.CalledProcessError:  # no git, or not a checkout
        # shortcut: only these dirs are skipped without git, upgrade if other build output appears
        return [p for p in repo.rglob("*") if not SKIP_DIRS & set(p.relative_to(repo).parts)]


def find_offenders(repo: Path) -> list[Path]:
    # tracked plus untracked-not-ignored: a new image fails before it is committed, not after
    files = (p for p in repo_files(repo) if p.is_file())
    return sorted(p for p in files if p.suffix.lower() in MEDIA_EXTS and not documented(p))


if __name__ == "__main__":
    offenders = find_offenders(Path(__file__).parents[1])
    for p in offenders:
        print(f"missing source/licence in SOURCES.md: {p}", file=sys.stderr)
    sys.exit(1 if offenders else 0)
