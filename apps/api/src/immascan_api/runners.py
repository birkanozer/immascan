"""Model runners as the core sees them (ADR 0004): HTTP only, on the compose network. The core
stores a URL, asks `/info`, sends 112 px crops to `/embed` and never controls Docker. A runner
URL is user input, so it passes the same LAN-only, address-pinned check as scanner URLs. Crops
and vectors cross the wire but are never logged and never put in an error."""

import hashlib
import hmac
import json
import math
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

import cv2
import httpx2
import numpy as np

from immascan_api import escl
from immascan_api.config import Settings
from immascan_api.jobs import JobError
from immascan_api.outbound import Device

MAX_INFO_BYTES = 64_000
MAX_LICENCE_CHARS = 20_000
SHA256 = re.compile(r"[0-9a-f]{64}")
CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")  # a runner's error code, shown through the UI's table
MAX_PACKS = 8
LICENCE_URL = re.compile(r"https://[^\s\"'<>]{1,500}")  # becomes a link in the UI
RUNNER_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")  # it becomes a path segment and a settings key
MAX_VECTOR_DIM = 4096
MAX_EMBED_BYTES = 200_000  # 4096 floats as JSON is ~100 kB
INFO_SECONDS = 3
EMBED_SECONDS = 10


class RunnerError(Exception):
    """A runner failure; the message is a snake_case code."""


def normalize_url(raw: str) -> str:
    """`http(s)://host[:port]`, host lowercased (one spelling per runner, so the compose runner's
    address always compares equal): no credentials, path, query or fragment."""
    u = urlsplit(raw.strip())
    try:
        u.port  # noqa: B018  # raises ValueError on a bad port
    except ValueError:
        raise RunnerError("invalid_runner_url") from None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise RunnerError("invalid_runner_url")
    if u.path not in ("", "/") or u.query or u.fragment:
        raise RunnerError("invalid_runner_url")
    return f"{u.scheme}://{u.netloc.lower()}"


def _client(timeout: float) -> httpx2.Client:
    return httpx2.Client(timeout=httpx2.Timeout(timeout, connect=3), follow_redirects=False)


def _pin(url: str) -> Device:
    try:
        return escl.pin(url)
    except JobError as e:  # not on the LAN, or the name does not resolve
        raise RunnerError(
            "invalid_runner_url" if str(e) == "invalid_scanner_url" else "runner_unreachable"
        ) from e


def _call(
    url: str, method: str, path: str, timeout: float, limit: int,
    refusals: dict[int, str] | None = None, dev: Device | None = None, **kw: Any,
) -> bytes:  # fmt: skip
    """One request to the runner at `url`, or at the address `dev` was pinned to."""
    dev = dev or _pin(url)
    try:
        with _client(timeout) as client:
            resp = client.send(dev.request(client, method, dev.origin + path, **kw), stream=True)
            try:
                if resp.status_code != 200:
                    raise RunnerError((refusals or {}).get(resp.status_code, "runner_failed"))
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


def info(url: str, dev: Device | None = None) -> dict[str, Any]:
    """The runner's `/info` (at `dev`'s pinned address when given, e.g. the one that passed
    `check`), checked: id, kind, licence, ready, and (embedders) a cosine threshold in 0..1."""
    data = _json(_call(url, "GET", "/info", INFO_SECONDS, MAX_INFO_BYTES, dev=dev))
    ident, kind = data.get("id"), data.get("kind")
    valid_id = isinstance(ident, str) and RUNNER_ID.fullmatch(ident) is not None
    if not valid_id or kind not in ("detect", "embed", "inpaint"):
        raise RunnerError("runner_invalid_response")
    threshold = data.get("threshold")
    if threshold is not None and not (isinstance(threshold, int | float) and 0 < threshold < 1):
        raise RunnerError("runner_invalid_response")
    text, url_, sha = data.get("licence_text"), data.get("licence_url"), data.get("licence_sha256")
    if not (
        isinstance(text, str) and isinstance(sha, str)
        and hashlib.sha256(text.encode()).hexdigest() == sha
    ):  # fmt: skip
        text = sha = None  # the hash accepted must be the hash of the text shown
    return {
        "id": ident,
        "kind": kind,
        "licence": data["licence"] if isinstance(data.get("licence"), str) else None,
        "state": data["state"] if isinstance(data.get("state"), str) else None,
        "ready": data.get("ready") is True,
        "accepted": acc if isinstance(acc := data.get("accepted"), bool) else None,
        "threshold": threshold,
        # the text the user accepts, its source and hash: shown as plain text and a link
        "licence_text": text if isinstance(text, str) and len(text) <= MAX_LICENCE_CHARS else None,
        "licence_url": url_ if isinstance(url_, str) and LICENCE_URL.fullmatch(url_) else None,
        "licence_sha256": sha if isinstance(sha, str) and SHA256.fullmatch(sha) else None,
        "error": err if isinstance(err := data.get("error"), str) and CODE.fullmatch(err) else None,
        "progress": p
        if isinstance(p := data.get("progress"), int | float) and 0 <= p <= 1
        else None,
        # the packs Settings may switch this runner to
        "packs": [i for i in packs if isinstance(i, str) and RUNNER_ID.fullmatch(i)][:MAX_PACKS]
        if isinstance(packs := data.get("packs"), list)
        else [],
    }


def sign(token: str, message: str) -> str:
    """HMAC-SHA256 with the token the compose runner made (the runner's `main.sign`): the token
    itself never goes over the network."""
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


def prove(url: str, token: str, dev: Device | None = None) -> bool:
    """Does the runner at `url` (or at `dev`'s pinned address) hold `token`? A fresh challenge,
    so an answer cannot be replayed; nothing secret is sent. Something else answering on that
    name fails it."""
    nonce = secrets.token_hex(16)
    data = _json(_call(url, "GET", f"/prove?nonce={nonce}", INFO_SECONDS, MAX_INFO_BYTES,
                       dev=dev))  # fmt: skip
    proof = data.get("proof")
    return isinstance(proof, str) and hmac.compare_digest(
        proof.encode(), sign(token, f"prove:{nonce}").encode()
    )


def default_url() -> str | None:
    """The compose runner's address (`IMMASCAN_MODEL_RUNNER`), normalized; None if unset."""
    try:
        return normalize_url(Settings.from_env().model_runner) or None
    except RunnerError:
        return None


def compose_token() -> str | None:
    """The compose runner's token, from its volume (mounted read-only); None if not there."""
    try:
        return Settings.from_env().model_runner_token.read_text().strip() or None
    except OSError:
        return None


def _host(url: str) -> str:
    """The host of `url`, lowercased, trailing dot dropped ("" if it does not parse)."""
    try:
        host = (urlsplit(url.strip()).hostname or "").encode("idna").decode()  # "。", fullwidth
    except ValueError, UnicodeError:
        return ""
    return host.lower().rstrip(".")


def is_compose(url: str | None) -> bool:
    """`url` names the compose runner, in any spelling (case, trailing dot, port)."""
    default = default_url()
    return default is not None and _host(url or "") == _host(default)


def check(url: str, memo: dict[Any, Any]) -> Device | None:
    """Before crops go to the compose runner: pin its name to an address and have the runner
    there prove it holds the token, once per address per job or request (`memo` is that
    Session's `info`); the crops then go to that same address. When the runner is down, its
    name may resolve through the LAN's DNS to another host, which must get no face crops.
    None for an address the user typed (their explicit choice; LAN-only still applies).
    shortcut: proof per address and batch, not per request: an impostor on the same IP, or a
    relay to the real runner, is not caught; upgrade to signed responses if the runner ever
    leaves the compose network."""
    if not is_compose(url):  # every spelling of that name must prove itself
        return None
    token = compose_token()
    if token is None:  # e.g. an old override block mounts another folder as its /models
        raise RunnerError("runner_key_missing")
    dev = _pin(url)
    if not memo.get(("proved", dev.origin)):
        if not prove(url, token, dev):
            raise RunnerError("runner_unverified")
        memo[("proved", dev.origin)] = True
    return dev


def _signed(
    url: str, path: str, message: str, body: dict[str, str], token: str | None,
    refusals: dict[int, str], dev: Device | None = None,
) -> None:  # fmt: skip
    """A change on the runner, signed for exactly `message`; an address the user typed gets no
    signature (`token` None) and the runner refuses it."""
    headers = {"Authorization": f"ImmaScan {sign(token, message)}"} if token else {}
    _call(url, "POST", path, INFO_SECONDS, MAX_INFO_BYTES, {401: "runner_unauthorized"} | refusals,
          json=body, headers=headers, dev=dev)  # fmt: skip


def accept(
    url: str, model_id: str, licence_sha256: str, token: str | None, dev: Device | None = None
) -> None:
    """Tell the runner the user accepted this licence text; it records that and downloads. The
    request is signed for exactly this model and text (a replay accepts nothing else)."""
    _signed(url, "/accept", f"accept:{model_id}:{licence_sha256}",
            {"model": model_id, "licence_sha256": licence_sha256}, token,
            {409: "licence_changed"}, dev)  # fmt: skip


CHANGES = {404: "model_not_found", 409: "runner_busy"}


def select(url: str, model_id: str, token: str | None, dev: Device | None = None) -> None:
    """Switch the runner to another of its packs; it downloads it (same licence)."""
    _signed(url, "/select", f"select:{model_id}", {"model": model_id}, token, CHANGES, dev)


def remove(url: str, model_id: str, token: str | None, dev: Device | None = None) -> None:
    """Delete the runner's weights and its record of the licence acceptance."""
    _signed(url, "/remove", f"remove:{model_id}", {"model": model_id}, token, CHANGES, dev)


def embed(
    url: str, model_id: str, crop: np.ndarray[Any, Any], dev: Device | None = None
) -> np.ndarray[Any, Any]:
    """The runner's vector for a 112 px BGR crop, as float32, checked; sent to `dev`'s pinned
    address when given (the one that passed `check`)."""
    ok, png = cv2.imencode(".png", crop)
    if not ok:
        raise RunnerError("embedding_invalid")
    data = _json(
        _call(url, "POST", "/embed", EMBED_SECONDS, MAX_EMBED_BYTES, content=png.tobytes(),
              headers={"Content-Type": "image/png"}, dev=dev)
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
