"""Synthetic data only; leak-shaped literals are built from parts so the scanner passes here."""

import os
import subprocess
from pathlib import Path

import pytest
from leak_scan import check_line, main, personal_patterns

LAN = "192.168." + "7.7"
TOKEN = "ghp_" + "a1B2" * 9
KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
MAIL = "someone@" + "corp.test"
HOME = "/home/" + "someone"
LISTED = "zq-synthetic-" + "marker"  # stands in for a personal-list string


def rules(line: str, personal: list | None = None, binary: bool = False) -> set[str]:
    return {r for r, _ in check_line(line, personal or [], binary)}


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        (KEY, "private key"),
        (f"token {TOKEN}", "github token"),
        ("sk-" + "ant-" + "x9" * 12, "api key"),
        ("AKIA" + "ABCDEFGHIJKLMNOP", "aws key"),
        ('password = "' + "hunter2" + 'x"', "credential"),
        ("DB_PASSWORD=" + "s3cretvalue", "credential"),
        ('{"api_key": "' + "abc12345" + '"}', "credential"),
        ("mail someone@" + "corp.test", "email"),
        (f"cd {HOME}/work", "home path"),
        ("C:\\" + "Users\\x", "home path"),
        ("/Users/" + "someone/x", "home path"),
        (f"http://{LAN}:80", "lan address"),
        ("host 10." + "1.2.3", "lan address"),
        ("host 172." + "20.0.1", "lan address"),
    ],
)
def test_detects(line: str, rule: str) -> None:
    assert rule in rules(line)


@pytest.mark.parametrize(
    "line",
    [
        "hello@birkanozer.tech",
        "Co-Authored-By: X <noreply@anthropic.com>",
        "1+x@users.noreply.github.com",
        "a@example.com b@mail.example.org",
        "recognition-oss-pack@insightface.ai",
        "logo@2x.png",
        "password=$PASSWORD_FILE",
        'json={"password": PASSWORD}',
        'password: "<your password>"',
        'password = "changeme"',
        '"password": "Password"',
        '"js-tokens": "^4.0.0"',
        "secret_key = load(settings.data / 'secret.key')",
        "password: str",
        "host 172.15.0.1 and 192.169.0.1 and 1.10.2.3.4",
        "/home/<user> and /home/ and ~/home",
        LAN + "  # leak-scan: allow",
    ],
)
def test_clean(line: str) -> None:
    assert rules(line) == set()


def test_personal_list_is_masked_and_marker_never_skips_it(tmp_path: Path) -> None:
    lst = tmp_path / "list.txt"
    lst.write_text(f"# comment\n\n{LISTED}\n")
    personal = personal_patterns([lst])
    assert len(personal) == 1
    assert check_line(f"x {LISTED.upper()} y", personal) == [("personal list", "***")]
    assert rules(f"{LISTED} leak-scan: allow", personal) == {"personal list"}


def git(root: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    cmd = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=True, env=env).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    (r / ".gitignore").write_text("ignored.txt\n")
    (r / "a.txt").write_text("clean\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


def run(root: Path, tmp_path: Path, *args: str) -> int:
    # --global-list keeps the real ~/.claude list out of the tests
    return main(["--root", str(root), "--global-list", str(tmp_path / "none.txt"), *args])


def test_tree_clean_then_untracked_hit_not_ignored(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(repo, tmp_path) == 0
    (repo / "ignored.txt").write_text(KEY + "\n")
    assert run(repo, tmp_path) == 0  # git-ignored
    (repo / "new.txt").write_text(f"ok\nrun {LAN}\n")  # untracked, not ignored
    capsys.readouterr()
    assert run(repo, tmp_path) == 1
    out = capsys.readouterr().out
    assert out.strip() == "new.txt:2: [lan address] 19***"
    assert LAN not in out


def test_tree_personal_list_hits_text_and_binary_without_printing_it(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lst = tmp_path / "mine.txt"
    lst.write_text(LISTED + "\n")
    (repo / "t.txt").write_text(f"line\n{LISTED}\n")
    (repo / "b.bin").write_bytes(
        b"\0\1" + LISTED.encode() + b"\0" + MAIL.encode() + b"\0" + HOME.encode()
    )
    capsys.readouterr()
    assert run(repo, tmp_path, "--personal", str(lst)) == 1
    cap = capsys.readouterr()
    assert LISTED not in cap.out + cap.err
    assert sorted(cap.out.splitlines()) == [
        "b.bin:1: [home path] /home/***",
        "b.bin:1: [personal list] ***",
        "t.txt:2: [personal list] ***",
    ]  # no e-mail rule for binaries


def test_range_scans_each_commit_not_the_net_diff(repo: Path, tmp_path: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text(f"clean\n++ not a header\n+++ b/x\n{TOKEN}\n")
    git(repo, "commit", "-qam", "add leak")
    leak = git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("clean\n")
    git(repo, "commit", "-qam", "remove it again")
    assert run(repo, tmp_path) == 0  # the tree is clean
    assert run(repo, tmp_path, "--range", f"{base}..HEAD") == 1  # the history is not
    assert run(repo, tmp_path, "--range", f"{leak}..HEAD") == 0


def test_range_reports_file_line_and_commit(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text(f"clean\n++ x\n+++ y\nmail {MAIL} {LAN}\n")
    git(repo, "commit", "-qam", "x")
    short = git(repo, "rev-parse", "--short", "HEAD")
    capsys.readouterr()
    assert run(repo, tmp_path, "--range", f"{base}..HEAD") == 1
    assert capsys.readouterr().out.splitlines() == [
        f"a.txt:4: [email] so*** (commit {short})",
        f"a.txt:4: [lan address] 19*** (commit {short})",
    ]


def test_range_scans_binary_personal_strings(repo: Path, tmp_path: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    lst = tmp_path / "mine.txt"
    lst.write_text(LISTED + "\n")
    (repo / "b.bin").write_bytes(b"\0\1\2" + LISTED.encode() + b"\n\0")
    git(repo, "add", "b.bin")
    git(repo, "commit", "-qm", "bin")
    assert run(repo, tmp_path, "--range", f"{base}..HEAD", "--personal", str(lst)) == 1


def test_bad_call_never_reads_as_clean(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(repo, tmp_path, "--range", "nope..HEAD") == 2
    assert run(tmp_path / "missing", tmp_path) == 2
    assert "clean" not in capsys.readouterr().out
