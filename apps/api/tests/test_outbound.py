"""The outbound guard: blocked addresses, pinning, redirects, body caps."""

from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from immascan_api import outbound
from immascan_api.jobs import JobError

PUBLIC = "93.184.216.34"  # leak-scan: allow
HOSTS = {"a.test": [PUBLIC], "b.test": ["169.254.169.254"]}  # leak-scan: allow


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[..., Any]], list[str]]:
    """Route every request to a handler; returns the hosts the code resolved."""
    asked: list[str] = []

    def resolve(host: str) -> list[str]:
        asked.append(host)
        return HOSTS[host]

    def install(handler: Callable[..., Any]) -> list[str]:
        def client(verify: bool = True, timeout: float = 30) -> httpx2.Client:
            return httpx2.Client(transport=httpx2.MockTransport(handler), timeout=timeout)

        monkeypatch.setattr(outbound, "client", client)
        return asked

    monkeypatch.setattr(outbound, "_resolve", resolve)
    return install


def read(url: str, **kw: Any) -> bytes:
    with outbound.stream(url, **kw) as r:
        return b"".join(r.iter_bytes())


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "127.9.9.9",
        "169.254.169.254",
        "0.0.0.0",
        "0.1.2.3",
        "224.0.0.1",
        "240.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1%eth0",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "fd00:ec2::254",
        "100.100.100.200",
        "2002:7f00:1::",
        "2001:0:4136:e378:8000:63bf:80ff:fffe",
        "64:ff9b::a9fe:a9fe",
    ],  # leak-scan: allow
)
def test_blocked_addresses(monkeypatch: pytest.MonkeyPatch, addr: str) -> None:
    monkeypatch.setattr(outbound, "_resolve", lambda host: [addr])
    with pytest.raises(JobError, match="invalid_config"):
        outbound.pin("http://h.test/x")


@pytest.mark.parametrize(
    "addrs",
    [["10.1.2.3"], ["192.168.1.5"], ["fd12::7"], [PUBLIC], ["2606:4700::1111"]],  # leak-scan: allow
)
def test_lan_and_public_addresses_pass(monkeypatch: pytest.MonkeyPatch, addrs: list[str]) -> None:
    monkeypatch.setattr(outbound, "_resolve", lambda host: addrs)
    assert outbound.pin("http://h.test:8080/x").origin.startswith("http://")


def test_one_bad_answer_is_enough_and_lan_mode_refuses_public(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outbound, "_resolve", lambda host: [PUBLIC, "127.0.0.1"])
    with pytest.raises(JobError, match="invalid_config"):
        outbound.pin("http://h.test/")
    monkeypatch.setattr(outbound, "_resolve", lambda host: [PUBLIC])
    with pytest.raises(JobError, match="invalid_config"):
        outbound.pin("http://h.test/", lan=True)


@pytest.mark.parametrize(
    ("addr", "ok"),
    [
        ("192.168.1.10", True),  # leak-scan: allow
        ("10.0.0.5", True),  # leak-scan: allow
        ("172.18.0.3", True),  # a compose service  # leak-scan: allow
        ("::ffff:192.168.1.10", True),  # leak-scan: allow
        ("fd12::7", True),
        ("fd00:ec2::254", False),  # AWS IPv6 IMDS sits inside fc00::/7
        ("::ffff:127.0.0.1", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),  # leak-scan: allow
        ("fe80::1", False),
        ("::ffff:169.254.169.254", False),  # leak-scan: allow
        ("fd20:ce::254", False),  # GCE IPv6 metadata
    ],
)
def test_lan_mode_still_applies_the_blocklist(
    monkeypatch: pytest.MonkeyPatch, addr: str, ok: bool
) -> None:
    monkeypatch.setattr(outbound, "_resolve", lambda host: [addr])
    if ok:
        assert outbound.pin("http://h.test/", lan=True)
    else:
        with pytest.raises(JobError, match="invalid_config"):
            outbound.pin("http://h.test/", lan=True)


@pytest.mark.parametrize("url", ["ftp://a.test/x", "file:///etc/passwd", "http:///x", "http://a:b"])
def test_only_http_with_a_host(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound, "_resolve", lambda host: [PUBLIC])
    with pytest.raises(JobError, match="invalid_config"):
        outbound.pin(url)


def test_save_time_check_refuses_blocked_but_accepts_unresolvable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def gone(host: str) -> list[str]:
        raise OSError("no dns")

    monkeypatch.setattr(outbound, "_resolve", gone)
    outbound.check("http://offline.test/")  # the network may be down now
    monkeypatch.setattr(outbound, "_resolve", lambda host: ["127.0.0.1"])
    with pytest.raises(JobError, match="invalid_config"):
        outbound.check("http://127.0.0.1/")


def test_redirects_are_refused(net: Any) -> None:
    calls: list[str] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        calls.append(req.url.host)
        return httpx2.Response(302, headers={"Location": "http://169.254.169.254/latest"})

    net(handler)
    with pytest.raises(JobError, match="unsupported"):
        read("http://a.test/x")
    assert calls == [PUBLIC]  # the target was never contacted


def test_redirect_hops_are_checked_like_the_first_request(net: Any) -> None:
    def handler(req: httpx2.Request) -> httpx2.Response:
        if req.url.host == PUBLIC and req.url.path == "/start":
            return httpx2.Response(302, headers={"Location": "http://b.test/x"})
        if req.url.path == "/loop":
            return httpx2.Response(302, headers={"Location": "/loop"})
        return httpx2.Response(200, content=b"ok")

    net(handler)
    with pytest.raises(JobError, match="invalid_config"):  # b.test resolves to metadata
        read("http://a.test/start", hops=3)
    with pytest.raises(JobError, match="unsupported"):  # out of hops
        read("http://a.test/loop", hops=2)
    assert read("http://a.test/fine", hops=1) == b"ok"


def test_dns_rebinding_between_check_and_request_cannot_redirect_the_request(
    net: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name resolves once per request; a later answer is never asked for or used."""
    answers = iter([[PUBLIC], ["169.254.169.254"], ["169.254.169.254"]])  # leak-scan: allow
    asked: list[str] = []
    seen: list[tuple[str, str, Any]] = []

    def resolve(host: str) -> list[str]:
        asked.append(host)
        return next(answers)

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append((req.url.host, req.headers["host"], req.extensions.get("sni_hostname")))
        return httpx2.Response(200, content=b"ok")

    net(handler)
    monkeypatch.setattr(outbound, "_resolve", resolve)
    assert read("https://a.test/x?q=1") == b"ok"
    assert asked == ["a.test"] and seen == [(PUBLIC, "a.test", "a.test")]


def test_error_status_is_unreachable_and_encoding_is_identity(net: Any) -> None:
    seen: list[str] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append(req.headers["accept-encoding"])
        return httpx2.Response(500 if req.url.path == "/bad" else 200, content=b"x")

    net(handler)
    with pytest.raises(JobError, match="unreachable"):
        read("http://a.test/bad")
    read("http://a.test/good")
    assert seen == ["identity", "identity"]


def test_body_is_capped_in_chunks(net: Any) -> None:
    net(lambda req: httpx2.Response(200, content=b"x" * 200_000))
    with outbound.stream("http://a.test/") as r, pytest.raises(JobError, match="too_big"):
        list(outbound.chunks(r, 1e18, 100_000, "too_big", "late"))
