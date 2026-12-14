"""Fail on anything that must not reach a public repo (feature-workflow skill, public-repos.md).

    python scripts/leak_scan.py                working tree: tracked + untracked-not-ignored files
    python scripts/leak_scan.py --range A..B   lines added by every commit in the range (pre-push)

Exit 0 clean, 1 findings, 2 bad call or git failure (never "clean" on an error).
Rules: secrets, e-mail addresses, home paths, LAN addresses, and every line of the personal
lists (~/.claude/leak-strings.txt, the git-ignored .leak-scan-personal.txt). Output is file:line,
the rule and a masked match; the line itself and the lists are never printed. The marker
`leak-scan: allow` on a line skips every rule except the personal lists. Binary files: personal
lists and paths only.
shortcut: a credential is a quoted value without spaces, or a bare `key=value` line; passphrases
with spaces and URL-embedded passwords are missed, upgrade if either shows up.
"""

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

MARKER = "leak-scan: allow"
PERSONAL_NAME = ".leak-scan-personal.txt"
GLOBAL_LIST = Path.home() / ".claude" / "leak-strings.txt"
MASK = "***"

# Public on purpose: the author's contact, Claude's commit trailer, GitHub noreply, RFC 2606
# example domains, the InsightFace licensing contacts (research report; the licence text the
# runner shows word for word), and the YuNet author's address that its MIT licence notice must
# keep verbatim.
EMAIL_OK = re.compile(
    r"hello@birkanozer\.tech|noreply@anthropic\.com|(recognition-oss-pack|contact)@insightface\.ai"
    r"|shiqi\.yu@gmail\.com"
    r"|[^@]+@([\w-]+\.)*(users\.noreply\.github\.com|example\.(com|org))",
    re.I,
)
# `logo@2x.png` is an asset name, not an address.
FILE_TLDS = {"png", "jpg", "jpeg", "gif", "webp", "avif", "svg", "ico", "css", "js", "ts", "json"}

# A literal after password=/secret:/token= ... References ($VAR, <x>, {x}, f(x)) do not count.
# Quoted: anywhere on a line. Bare: only a whole `key = value` line (env, YAML, shell), so code
# such as `password=PASSWORD,` is not hit.
KEY = r"[\w.-]*(?:password|passwd|pwd|secret|api[_-]?key|apikey|token)"
CRED_QUOTED = rf"""(?i)\b{KEY}["']?\s*[:=]\s*(?:"([^"\s$<{{%]{{6,}})"|'([^'\s$<{{%]{{6,}})')"""
CRED_BARE = (
    rf"""(?im)^\s*(?:export\s+|-\s+)?{KEY}\s*[:=]\s*([^\s"'$<>{{}}()\[\],;%]{{8,}})\s*(?:\#.*)?$"""
)
# Values after `password=` that are not secrets: filler, the key word itself, a version range.
# A single Title-case word ("Password", "Parola") is a UI label; see check_line.
PLACEHOLDER = re.compile(
    r"(?i)x+|\*+|\.+|changeme|example|placeholder|your[-_ ].*"
    r"|password|passwd|secret|token|api[_-]?key|[\^~]?\d+(\.\d+)+"
)

# (name, regex, text_only). text_only rules skip binary files: random bytes would match.
RULES = (
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY", True),
    ("aws key", r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])", True),
    ("github token", r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,})", True),
    ("slack token", r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9-]{10,}", True),
    ("api key", r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{20,}|sk_live_\w{16,}|AIza[\w-]{35})", True),
    ("jwt", r"(?<![A-Za-z0-9])eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}", True),
    ("credential", CRED_QUOTED, True),
    ("credential", CRED_BARE, True),
    ("email", r"(?<![\w.%+-])[\w.%+-]{1,64}@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}(?![\w-])", True),
    ("home path", r"/home/[\w.-]+|/Users/[\w.-]+|(?<![A-Za-z])[A-Za-z]:[\\/]+Users[\\/]", False),
    (
        "lan address",
        r"(?<![\w.])(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\w]|\.\d)",
        True,
    ),
)
COMPILED = tuple((n, re.compile(rx), t) for n, rx, t in RULES)

Hit = tuple[str, str]  # (rule, masked match)
Personal = list[tuple[re.Pattern[str], re.Pattern[str]]]


def personal_patterns(paths: Iterable[Path]) -> Personal:
    """(text, latin-1 view of the UTF-8 bytes) pattern pairs, one per list line; # = comment."""
    out = []
    for p in paths:
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                latin = s.encode().decode("latin-1")
                out.append((re.compile(re.escape(s), re.I), re.compile(re.escape(latin), re.I)))
    return out


def check_line(line: str, personal: Personal, binary: bool = False) -> list[Hit]:
    hits: list[Hit] = [
        ("personal list", MASK) for t, b in personal if (b if binary else t).search(line)
    ]
    if MARKER in line:
        return hits
    for name, rx, text_only in COMPILED:
        if binary and text_only:
            continue
        for m in rx.finditer(line):
            s = m.group()
            if name == "email" and (
                EMAIL_OK.fullmatch(s) or s.rsplit(".", 1)[-1].lower() in FILE_TLDS
            ):
                continue
            if name == "credential":
                value = m[m.lastindex or 0]
                if PLACEHOLDER.fullmatch(value) or (value.isalpha() and value.istitle()):
                    continue
            hits.append(
                (name, re.sub(r"[\w.-]+$", MASK, s) if name == "home path" else s[:2] + MASK)
            )
    return hits


def git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True).stdout


def tree_findings(root: Path, personal: Personal) -> Iterator[str]:
    names = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode()
    for name in filter(None, names.split("\0")):
        p = root / name
        if not p.is_file():  # deleted but still in the index, or a submodule
            continue
        data = p.read_bytes()
        binary = b"\0" in data[:8192]
        text = data.decode("latin-1" if binary else "utf-8", errors="replace")
        for n, line in enumerate(text.split("\n"), 1):
            for rule, shown in check_line(line, personal, binary):
                yield f"{name}:{n}: [{rule}] {shown}"


def range_patches(root: Path, rng: str) -> dict[str, list[tuple[str, int, str]]]:
    """Added lines per file: {path: [(commit, line number, text)]}. A leak added in one commit and
    removed in the next is still pushed, so this reads the log's patches, not the net diff."""
    out = git(
        root, "-c", "core.quotepath=off", "log", "-p", "-U0", "--text", "--no-color",
        "--format=commit %h", rng,
    ).decode("utf-8", errors="replace")  # fmt: skip
    files: dict[str, list[tuple[str, int, str]]] = {}
    commit = path = ""
    old_left = new_left = n = 0
    for line in out.split("\n"):
        if (
            old_left or new_left
        ):  # inside a hunk: count lines, so a content line "+++ x" is no header
            if line.startswith("+"):
                new_left -= 1
                if path:
                    files.setdefault(path, []).append((commit, n, line[1:]))
                n += 1
            elif line.startswith("-"):
                old_left -= 1
            continue
        if m := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            old_left = 1 if m[1] is None else int(m[1])
            n, new_left = int(m[2]), 1 if m[3] is None else int(m[3])
        elif line.startswith("commit "):
            commit = line[7:]
        elif line.startswith("+++ "):
            path = "" if line == "+++ /dev/null" else line[6:]
    return files


def range_findings(root: Path, rng: str, personal: Personal) -> Iterator[str]:
    for name, lines in range_patches(root, rng).items():
        binary = any("\0" in t for _, _, t in lines)
        for commit, n, text in lines:
            if binary:  # the same latin-1 view the working-tree scan uses
                text = text.encode("utf-8", errors="replace").decode("latin-1")
            for rule, shown in check_line(text, personal, binary):
                yield f"{name}:{n}: [{rule}] {shown} (commit {commit})"


def list_paths(root: Path, global_list: Path, extra: list[str]) -> list[Path]:
    """Global list, the repo's list (and the main checkout's, in a worktree), --personal files."""
    roots = [root]
    common = Path(
        git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    )
    if common.name == ".git":
        roots.append(common.parent)
    found = [global_list, *(r / PERSONAL_NAME for r in roots), *map(Path, extra)]
    return [p for p in dict.fromkeys(found) if p.is_file()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Leak guard for a public repo.")
    ap.add_argument("--range", help="scan the lines added by A..B instead of the working tree")
    ap.add_argument("--root", type=Path, default=Path(__file__).parents[1], help="repo root")
    ap.add_argument(
        "--personal", action="append", default=[], help="extra personal list (repeatable)"
    )
    ap.add_argument(
        "--global-list", type=Path, default=GLOBAL_LIST, help="the global list (tests move it)"
    )
    a = ap.parse_args(argv)
    try:
        paths = list_paths(a.root, a.global_list, a.personal)
        personal = personal_patterns(paths)
        if a.range:
            findings = list(range_findings(a.root, a.range, personal))
        else:
            findings = list(tree_findings(a.root, personal))
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError) as e:
        why = (
            e.stderr.decode(errors="replace").strip()
            if isinstance(e, subprocess.CalledProcessError)
            else e
        )
        print(f"leak_scan: error: {why or e}", file=sys.stderr)
        return 2
    print(
        f"leak_scan: {len(paths)} personal list(s) loaded, {len(personal)} string(s)",
        file=sys.stderr,
    )
    for f in findings:
        print(f)
    if findings:
        print(
            f"leak_scan: {len(findings)} finding(s); a public repo keeps none "
            f"(a documented example takes `{MARKER}` on its line)",
            file=sys.stderr,
        )
        return 1
    print("leak_scan: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
