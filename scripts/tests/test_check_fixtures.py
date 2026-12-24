import subprocess
import sys
from pathlib import Path

from check_fixtures import find_offenders

SCRIPT = Path(__file__).parents[1] / "check_fixtures.py"


def test_pass(tmp_path: Path) -> None:
    d = tmp_path / "docs" / "x"
    d.mkdir(parents=True)
    (d / "a.png").touch()
    (d / "SOURCES.md").write_text("a.png: own work, MIT licence\n")
    assert find_offenders(tmp_path) == []


def test_fail_missing_sources_or_licence(tmp_path: Path) -> None:
    t = tmp_path / "apps" / "api" / "tests"
    t.mkdir(parents=True)
    (t / "a.JPG").touch()  # no SOURCES.md
    d = tmp_path / "docs"
    d.mkdir()
    (d / "b.webp").touch()
    (d / "c.gif").touch()
    (d / "SOURCES.md").write_text("b.webp: from somewhere\nc.gif: CC0 licence\n")  # b: no licence
    assert sorted(p.name for p in find_offenders(tmp_path)) == ["a.JPG", "b.webp"]


def test_name_must_match_whole_token(tmp_path: Path) -> None:
    d = tmp_path / "docs"
    d.mkdir()
    for name in ("a.png", "b.png", "c.png"):
        (d / name).touch()
    (d / "SOURCES.md").write_text(
        "scan_a.png: CC0 licence\n"  # prefix of another name
        "b.png.bak: CC0 licence\n"  # name followed by more extension
        "`c.png`: CC0 licence\n"  # markdown code span is fine
    )
    assert sorted(p.name for p in find_offenders(tmp_path)) == ["a.png", "b.png"]


def test_directory_named_like_image_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "docs" / "x.png").mkdir(parents=True)
    assert find_offenders(tmp_path) == []


def test_scans_the_whole_repo_and_new_extensions(tmp_path: Path) -> None:
    for d in ("apps/web/public", "reports", "."):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
        for ext in ("svg", "avif", "bmp", "jxl", "ico", "vob", "xz"):
            (tmp_path / d / f"a.{ext}").touch()
    assert len(find_offenders(tmp_path)) == 21


def test_skips_vendored_dirs_without_git(tmp_path: Path) -> None:
    for d in ("node_modules/x", ".venv/y", ".git/z"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "a.png").touch()
    assert find_offenders(tmp_path) == []


def test_git_ignored_files_are_skipped(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("out/\n")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.png").touch()
    (tmp_path / "b.png").touch()
    assert [p.name for p in find_offenders(tmp_path)] == ["b.png"]


def test_script_exits_1_and_lists_offender_on_stderr(tmp_path: Path) -> None:
    # the script derives the repo root from its own location, so run a copy inside tmp_path
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "check_fixtures.py"
    script.write_text(SCRIPT.read_text())
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "zz.png").touch()
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert r.returncode == 1
    assert "zz.png" in r.stderr
    assert r.stdout == ""
