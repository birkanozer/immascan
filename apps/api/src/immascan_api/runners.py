"""Model runners as the core sees them (ADR 0004): HTTP only, on the compose network. The core
stores a URL, asks `/info`, sends 112 px crops to `/embed` and never controls Docker. A runner
URL is user input, so it passes the same LAN-only, address-pinned check as scanner URLs. Crops
and vectors cross the wire but are never logged and never put in an error."""

import json
import math
import re
from typing import Any
from urllib.parse import urlsplit

import cv2
import httpx2
import numpy as np

from immascan_api import escl
from immascan_api.jobs import JobError

MAX_INFO_BYTES = 64_000
RUNNER_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")  # it becomes a path segment and a settings key
MAX_VECTOR_DIM = 4096
MAX_EMBED_BYTES = 200_000  # 4096 floats as JSON is ~100 kB
INFO_SECONDS = 3
EMBED_SECONDS = 10


class RunnerError(Exception):
    """A runner failure; the message is a snake_case code."""


def normalize_url(raw: str) -> str:
    """`http(s)://host[:port]`: no credentials, path, query or fragment."""
    u = urlsplit(raw.strip())
    try:
        u.port  # noqa: B018  # raises ValueError on a bad port
    except ValueError:
        raise RunnerError("invalid_runner_url") from None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise RunnerError("invalid_runner_url")
    if u.path not in ("", "/") or u.query or u.fragment:
        raise RunnerError("invalid_runner_url")
    return f"{u.scheme}://{u.netloc}"


def _client(timeout: float) -> httpx2.Client:
    return httpx2.Client(timeout=httpx2.Timeout(timeout, connect=3), follow_redirects=False)


def _call(url: str, method: str, path: str, timeout: float, limit: int, **kw: Any) -> bytes:
    try:
        dev = escl.pin(url)
    except JobError as e:  # not on the LAN, or the name does not resolve
        raise RunnerError(
            "invalid_runner_url" if str(e) == "invalid_scanner_url" else "runner_unreachable"
        ) from e
    try:
        with _client(timeout) as client:
            resp = client.send(dev.request(client, method, dev.origin + path, **kw), stream=True)
            try:
                if resp.status_code != 200:
                    raise RunnerError("runner_failed")
                body = b""
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise RunnerError("runner_invalid_response")
                return body
            finally:
                resp.close()
    except httpx2.HTTPError as e:
        raise RunnerError("runner_unreachable") from e


def _json(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError:
        raise RunnerError("runner_invalid_response") from None
    if not isinstance(data, dict):
        raise RunnerError("runner_invalid_response")
    return data


def info(url: str) -> dict[str, Any]:
    """The runner's `/info`, checked: id, kind, licence, ready, and (embedders) a cosine
    threshold in 0..1."""
    data = _json(_call(url, "GET", "/info", INFO_SECONDS, MAX_INFO_BYTES))
    ident, kind = data.get("id"), data.get("kind")
    valid_id = isinstance(ident, str) and RUNNER_ID.fullmatch(ident) is not None
    if not valid_id or kind not in ("detect", "embed", "inpaint"):
        raise RunnerError("runner_invalid_response")
    threshold = data.get("threshold")
    if threshold is not None and not (isinstance(threshold, int | float) and 0 < threshold < 1):
        raise RunnerError("runner_invalid_response")
    return {
        "id": ident,
        "kind": kind,
        "licence": data["licence"] if isinstance(data.get("licence"), str) else None,
        "state": data["state"] if isinstance(data.get("state"), str) else None,
        "ready": data.get("ready") is True,
        "threshold": threshold,
    }


def embed(url: str, model_id: str, crop: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """The runner's vector for a 112 px BGR crop, as float32, checked."""
    ok, png = cv2.imencode(".png", crop)
    if not ok:
        raise RunnerError("embedding_invalid")
    data = _json(
        _call(url, "POST", "/embed", EMBED_SECONDS, MAX_EMBED_BYTES, content=png.tobytes(),
              headers={"Content-Type": "image/png"})
    )  # fmt: skip
    vector, dim = data.get("vector"), data.get("dim")
    if (
        data.get("model_id") != model_id
        or not isinstance(vector, list)
        or dim != len(vector)
        or not 0 < len(vector) <= MAX_VECTOR_DIM
        or not all(isinstance(v, int | float) and math.isfinite(v) for v in vector)
    ):
        raise RunnerError("embedding_invalid")
    return np.asarray(vector, np.float32)
