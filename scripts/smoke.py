"""Container smoke test: run an image (any platform, arm64 under qemu works) and drive the flow
through its HTTP API: health, setup, import a synthetic page, split, ready, export to a folder.
`--worker` runs it with deploy/compose.yaml's `worker` profile instead: the app alone leaves the
import queued and reports the worker down; once the worker starts, every job runs there.

Usage: uv run python scripts/smoke.py IMAGE [linux/arm64]     (not part of the gate; needs docker)
       uv run python scripts/smoke.py IMAGE --worker           (needs docker compose)
"""

import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "smoke-password-1"  # leak-scan: allow (throw-away container)


class Api:
    def __init__(self, base: str) -> None:
        self.base = base
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def call(
        self, method: str, path: str, body: Any = None, raw: tuple[str, bytes] | None = None
    ) -> Any:
        headers = {"X-ImmaScan": "1"}
        data = None
        if raw:
            headers["Content-Type"] = raw[0]
            data = raw[1]
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data, headers, method=method)
        with self.opener.open(req, timeout=60) as res:
            text = res.read()
        return json.loads(text) if text else None

    def job(self, job_id: str, timeout: float = 600) -> None:
        end = time.time() + timeout
        while time.time() < end:
            job = self.call("GET", f"/api/jobs/{job_id}")
            if job["status"] == "failed":
                raise SystemExit(f"job {job_id} failed: {job['error']}")
            if job["status"] == "done":
                return
            time.sleep(1)
        raise SystemExit(f"job {job_id} timed out")


def wait(what: str, check: Any, timeout: float = 600) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        if got := check():
            return got
        time.sleep(1)
    raise SystemExit(f"timed out waiting for {what}")


def run(image: str, platform: str | None) -> None:
    work = Path(tempfile.mkdtemp(prefix="immascan-smoke-"))
    subprocess.run([sys.executable, ROOT / "apps/web/e2e/make_page.py", work], check=True)
    name = f"immascan-smoke-{uuid.uuid4().hex[:8]}"
    cmd = [
        "docker",
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-p",
        "127.0.0.1::8470",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/data:uid=10001",
        "--tmpfs",
        "/export:uid=10001",
    ]
    if platform:
        cmd += ["--platform", platform]
    subprocess.run([*cmd, image], check=True, capture_output=True)
    try:
        port = (
            subprocess.run(
                ["docker", "port", name, "8470"], check=True, capture_output=True, text=True
            )
            .stdout.split(":")[-1]
            .strip()
        )
        api = Api(f"http://127.0.0.1:{port}")
        arch = flow(api, work, lambda: docker_ls(name, "/export/smoke"))
        print("SMOKE OK", image, arch)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def docker_ls(container: str, path: str) -> list[str]:
    return subprocess.run(
        ["docker", "exec", container, "ls", path], check=True, capture_output=True, text=True
    ).stdout.split()


def run_worker(image: str) -> None:
    work = Path(tempfile.mkdtemp(prefix="immascan-smoke-"))
    subprocess.run([sys.executable, ROOT / "apps/web/e2e/make_page.py", work], check=True)
    (work / "data").mkdir()
    (work / "export").mkdir()
    user = f'"{os.getuid()}:{os.getgid()}"'  # owns ./data and ./export, as the README sets it
    (work / "compose.override.yaml").write_text(
        f"services:\n  immascan:\n    image: {image}\n    user: {user}\n"
        '    ports: !override ["127.0.0.1::8470"]\n'
        f"  worker:\n    image: {image}\n    user: {user}\n"
    )
    compose = ["docker", "compose", "-p", f"immascan-smoke-{uuid.uuid4().hex[:8]}"]
    compose += ["--project-directory", str(work), "-f", str(ROOT / "deploy/compose.yaml")]
    compose += ["-f", str(work / "compose.override.yaml")]
    env = {**os.environ, "COMPOSE_PROFILES": "worker", "IMMASCAN_DISPATCH": "worker"}

    def sh(*args: str) -> str:
        return subprocess.run(
            [*compose, *args], check=True, capture_output=True, text=True, env=env
        ).stdout

    try:
        sh("up", "-d", "immascan")  # the app alone first
        api = Api(f"http://127.0.0.1:{sh('port', 'immascan', '8470').split(':')[-1].strip()}")

        def start_worker(job_id: str) -> None:
            time.sleep(3)
            job = api.call("GET", f"/api/jobs/{job_id}")
            assert job["status"] == "queued", job  # the app leaves it to the worker
            assert api.call("GET", "/api/jobs")["worker"] == "down"
            assert api.call("GET", "/api/platform")["worker"] == "down"
            sh("up", "-d", "worker")
            print("worker started")

        arch = flow(api, work, lambda: os.listdir(work / "export/smoke"), start_worker)
        assert api.call("GET", "/api/jobs")["worker"] == "up"
        print("SMOKE OK (worker profile)", image, arch)
    finally:
        subprocess.run([*compose, "down", "-v"], capture_output=True, env=env)


def flow(
    api: Api,
    work: Path,
    exported: Callable[[], list[str]],
    before_import: Callable[[str], None] | None = None,
) -> str:
    """The user flow through the API; returns the container's architecture."""

    def health() -> Any:
        try:
            return api.call("GET", "/api/health")
        except OSError:
            return None

    print("health", wait("health", health, 300))
    for asset in ("favicon.ico", "icon.svg", "apple-touch-icon.png", "manifest.webmanifest",
                  "lockup-on-light.svg", "lockup-on-dark.svg"):  # fmt: skip
        # the web export's public/ files: .dockerignore once left them out of the image
        with urllib.request.urlopen(f"{api.base}/{asset}", timeout=30) as res:
            assert res.status == 200 and res.read(), asset
    api.call("POST", "/api/setup", {"password": PASSWORD})
    api.call("POST", "/api/login", {"password": PASSWORD})
    boundary = "immascan" + uuid.uuid4().hex
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="page.jpg"\r\n'
    body = head.encode() + b"Content-Type: image/jpeg\r\n\r\n" + (work / "page.jpg").read_bytes()
    body += f"\r\n--{boundary}--\r\n".encode()
    res = api.call("POST", "/api/imports", raw=(f"multipart/form-data; boundary={boundary}", body))
    import_job = res["items"][0]["job"]["id"]
    if before_import:
        before_import(import_job)
    api.job(import_job)
    scan = wait("scan", lambda: (api.call("GET", "/api/scans?limit=1")["items"] or [None])[0])["id"]

    def split_done() -> Any:
        r = api.call("GET", f"/api/scans/{scan}/rects")
        return r if not r["busy"] and len(r["rects"]) == 2 else None

    rects = wait("two boxes", split_done)
    print("split found", len(rects["rects"]), "prints")
    api.job(api.call("PUT", f"/api/scans/{scan}/rects", {"rects": rects["rects"]})["id"])
    photos = api.call("GET", "/api/photos?status=review&limit=10")["items"]
    assert len(photos) == 2, photos
    ids = [p["id"] for p in photos]
    api.call("PATCH", "/api/photos", {"ids": ids, "status": "ready"})
    target = api.call(
        "POST", "/api/targets", {"kind": "folder", "name": "smoke", "config": {"path": "smoke"}}
    )
    job = api.call("POST", "/api/exports", {"photo_ids": ids, "target_id": target["id"]})
    api.job(job["job_id"])
    rows = api.call("GET", f"/api/exports?limit=10&job_id={job['job_id']}")["items"]
    assert [r["status"] for r in rows] == ["done", "done"], rows
    files = exported()
    assert len(files) == 2, files
    print("exported", files)
    return str(api.call("GET", "/api/platform")["arch"])


if __name__ == "__main__":
    if sys.argv[2:] == ["--worker"]:
        run_worker(sys.argv[1])
    else:
        run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
