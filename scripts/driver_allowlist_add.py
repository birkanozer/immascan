"""Print the allowlist lines for a genuine Epson Scan 2 release, for a reviewed change to
apps/api/src/immascan_api/drivers_allowlist.json (one line per release and per file, paste them
into "releases" and "files"; "models" is a hand-kept name -> USB id table, each with its source).

A bundle (amd64) gives three entries: the bundle and the core and plugin .deb inside it, which a
user may upload on their own; the plugin carries the bundle's release version, so it pairs with
that core. A source tarball gives one (arm64 builds from source). Supported scanners are the USB
product ids Epson's own finder matches (`ESProductID` in the model files, vendor 04b8); the model
names there are hashed, so ids are all the package tells. Needs dpkg-deb for bundles.

A file already on the allowlist (Epson reuses the plugin across releases) is refused on stderr
with a note, and the exit status is 1.

Usage: uv run python scripts/driver_allowlist_add.py <file>..."""

import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

ALLOWLIST = Path(__file__).parents[1] / "apps/api/src/immascan_api/drivers_allowlist.json"
MODEL = re.compile(r"Resources/Models/[^/]+/[^/]+/[^/]+\.json$")
PRODUCT_ID = re.compile(rb'"ESProductID"\s*:\s*\{\s*"string"\s*:\s*"([0-9A-Fa-f]{4})"')
SOURCE = re.compile(r"epsonscan2-(\d+(?:\.\d+)+)-\d+")


def usb_ids(tar: tarfile.TarFile) -> list[str]:
    ids = set()
    for m in tar:
        f = tar.extractfile(m) if m.isfile() and MODEL.search(m.name) else None
        if f and (found := PRODUCT_ID.search(f.read())):
            ids.add(f"04b8:{found[1].decode().lower()}")
    return sorted(ids)


def entry(path: Path, version: str, arch: str, kind: str, usb: list[str]) -> dict[str, Any]:
    if not usb and kind != "plugin":
        raise SystemExit(f"{path.name}: no supported USB ids (did Epson move its model files?)")
    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    return {"brand": "epson", "product": "Epson Scan 2", "name": path.name, "version": version,
            "arch": arch, "kind": kind, "sha256": sha, "size": path.stat().st_size,
            "usb": usb}  # fmt: skip


def dpkg(*args: str | Path) -> bytes:
    return subprocess.run(["dpkg-deb", *args], capture_output=True, check=True).stdout


def entries(path: Path) -> list[dict[str, Any]]:
    if path.name.endswith(".src.tar.gz"):
        with tarfile.open(path) as tar:
            if not (m := SOURCE.fullmatch(tar.getnames()[0].split("/")[0])):
                raise SystemExit(f"{path.name}: not an Epson Scan 2 source tarball")
            return [entry(path, m[1], "arm64", "source", usb_ids(tar))]
    if not path.name.endswith(".deb.tar.gz"):
        raise SystemExit(f"{path.name}: not an Epson Scan 2 bundle or source tarball")
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(path) as tar:
        tar.extractall(tmp, filter="data")
        cores = list(Path(tmp).glob("*/core/*.deb"))
        if len(cores) != 1:
            raise SystemExit(f"{path.name}: unexpected bundle layout, expected one core/*.deb")
        core = cores[0]
        version = dpkg("-f", core, "Version").decode().strip().rsplit("-", 1)[0]
        arch = dpkg("-f", core, "Architecture").decode().strip()
        with tarfile.open(fileobj=io.BytesIO(dpkg("--fsys-tarfile", core))) as files:
            usb = usb_ids(files)
        plugins = sorted(Path(tmp).glob("*/plugins/*.deb"))
        return [entry(path, version, arch, "bundle", usb), entry(core, version, arch, "core", usb),
                *(entry(p, version, arch, "plugin", []) for p in plugins)]  # fmt: skip


def split_known(
    new: list[dict[str, Any]], allowlist: dict[str, Any]
) -> tuple[list[str], list[str], list[str]]:
    """The lines to paste into "releases" (a release's USB ids, stored once) and into "files"
    (without the ids), and a refusal for each file already allowlisted (the app and the
    preparation key entries by hash, so one file keeps one entry and one release) or a known
    release whose ids differ."""
    known = {e["sha256"]: e for e in allowlist["files"]}
    ids = {e["version"]: e["usb"] for e in new if e["kind"] != "plugin"}
    refused = [
        f"refused {e['name']}: already allowlisted for release {known[e['sha256']]['version']}. "
        "Keep that entry and paste only the printed ones; this file, uploaded on its own, then "
        f"pairs only with release {known[e['sha256']]['version']} (a bundle holding it is fine)."
        for e in new
        if e["sha256"] in known
    ] + [
        f"refused release {v}: its USB ids differ from the allowlisted ones, check the package"
        for v, usb in ids.items()
        if allowlist["releases"].get(v, usb) != usb
    ]
    releases = [f"{json.dumps(v)}: {json.dumps(usb)}" for v, usb in ids.items()
                if v not in allowlist["releases"]]  # fmt: skip
    files = [json.dumps({k: x for k, x in e.items() if k != "usb"}) for e in new
             if e["sha256"] not in known]  # fmt: skip
    return releases, files, refused


if __name__ == "__main__":
    allowlist = json.loads(ALLOWLIST.read_text())
    new = [e for a in sys.argv[1:] for e in entries(Path(a))]
    releases, files, refused = split_known(new, allowlist)
    for key, lines in (("releases", releases), ("files", files)):
        if lines:
            print(f'add to "{key}":\n' + ",\n".join(lines))
    print("\n".join(refused), file=sys.stderr)
    sys.exit(1 if refused else 0)
