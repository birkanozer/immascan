"""Outbound HTTP to a URL a person or operator configured (scanner, tile source, Nominatim,
GeoNames mirror). One guard for all: the host is resolved once per request, every address must be
allowed, and the request connects to that address, so DNS cannot change the target between check
and use. Redirects are never followed blindly: each hop is resolved and checked again, or refused.
Never log URLs here: they can hold a device address.

Allowed by default: any address but loopback, link-local (cloud metadata), unspecified, multicast
and reserved ones; a self-hosted server on the LAN is legitimate. `lan=True` (scanners) allows
only private LAN ranges.
"""

import contextlib
import ipaddress
import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import httpx2

from immascan_api.jobs import JobError


class Codes(NamedTuple):
    """The error codes of one feature (JobError messages)."""

    invalid: str  # URL or address not allowed
    unreachable: str  # no DNS answer, no connection, error status, or too slow
    unsupported: str  # a redirect, an oversized body, or a request off the pinned origin


DEFAULT = Codes("invalid_config", "unreachable", "unsupported")
LAN = [
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",  # leak-scan: allow
        "172.16.0.0/12",  # leak-scan: allow
        "192.168.0.0/16",  # leak-scan: allow
        "fc00::/7",
    )
]
NEVER = [
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "fd00:ec2::/32",
        "fd20:ce::/32",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
    )
]  # "this" net, CGNAT (some cloud metadata lives there), AWS IPv6 IMDS, GCE IPv6 metadata, NAT64


def _resolve(host: str) -> list[str]:
    return [str(i[4][0]) for i in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):  # IPv4 hidden in IPv6 is judged as that IPv4
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is not None and _blocked(inner):
            return True
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
        or any(ip in n for n in NEVER)
    )


def _where(u: httpx2.URL) -> tuple[str, str, int | None]:
    return u.scheme, u.host, u.port  # a default port is None on both sides


@dataclass(frozen=True)
class Device:
    """A server pinned to the address that passed the check. Every request of one sequence
    connects to `base` (the IP), so DNS cannot change the target between check and use; the
    original name travels in the Host header and, for TLS, as SNI/certificate name."""

    base: str  # scheme://ip[:port]/prefix
    origin: str  # scheme://ip[:port]
    host: str
    netloc: str
    unsupported: str  # code for a request off the pinned origin

    def request(self, client: httpx2.Client, method: str, url: str, **kw: Any) -> httpx2.Request:
        """Only the pinned scheme, address and port may be requested, whatever built `url`."""
        want, got = httpx2.URL(self.origin), httpx2.URL(url)
        if _where(got) != _where(want):
            raise JobError(self.unsupported)
        kw["headers"] = {"Host": self.netloc} | kw.get("headers", {})
        return client.build_request(method, url, extensions={"sni_hostname": self.host}, **kw)


def vet(host: str, lan: bool = False, codes: Codes = DEFAULT) -> list[str]:
    """Resolve `host` once; every address must be allowed (else `invalid`). In LAN mode an
    address must also be in a LAN range and pass the same loopback/metadata/embedded-IPv4 checks
    (fc00::/7 holds the AWS IPv6 IMDS)."""
    try:
        addrs = _resolve(host)
    except OSError as e:
        raise JobError(codes.unreachable) from e
    for addr in addrs:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if _blocked(ip) or (lan and not any(ip in n for n in LAN)):
            raise JobError(codes.invalid)
    return addrs


def pin(url: str, lan: bool = False, codes: Codes = DEFAULT) -> Device:
    """Resolve the host once; http(s) only and every address must be allowed (else `invalid`)."""
    return pins(url, lan, codes)[0]


def pins(url: str, lan: bool = False, codes: Codes = DEFAULT) -> list[Device]:
    """One Device per vetted address, in resolver order, for callers that retry the next address
    when a connect fails (a dual-stack host with an unreachable AAAA record)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        raise JobError(codes.invalid) from None
    if parts.scheme not in ("http", "https") or not host:
        raise JobError(codes.invalid)
    devices = []
    for addr in dict.fromkeys(a.split("%")[0] for a in vet(host, lan, codes)):
        ip_host = f"[{addr}]" if ":" in addr else addr
        netloc = f"{ip_host}:{port}" if port else ip_host
        origin = f"{parts.scheme}://{netloc}"
        devices.append(
            Device(
                origin + parts.path,
                origin,
                host,
                parts.netloc.rpartition("@")[2],
                codes.unsupported,
            )
        )
    return devices


def check(url: str, lan: bool = False, codes: Codes = DEFAULT) -> None:
    """Save-time check: refuse a URL that can never be fetched. An unresolvable host passes (the
    network may be down now); every request checks again."""
    try:
        pin(url, lan, codes)
    except JobError as e:
        if str(e) == codes.invalid:
            raise


def client(verify: bool = True, timeout: float = 30) -> httpx2.Client:
    # `verify` is False only for a scanner the user accepted as self-signed
    return httpx2.Client(
        verify=verify, timeout=httpx2.Timeout(timeout, connect=10), follow_redirects=False
    )


def chunks(
    r: httpx2.Response, deadline: float, limit: int, too_large: str, late: str
) -> Iterator[bytes]:
    total = 0
    for chunk in r.iter_bytes(65536):
        total += len(chunk)
        if total > limit:
            raise JobError(too_large)
        if time.monotonic() > deadline:
            raise JobError(late)
        yield chunk


@contextlib.contextmanager
def stream(
    url: str,
    headers: dict[str, str] | None = None,
    hops: int = 0,
    timeout: float = 30,
    codes: Codes = DEFAULT,
) -> Iterator[httpx2.Response]:
    """GET `url` and yield the open response (read it with `chunks`). A redirect is refused,
    or with `hops` > 0 followed up to that many times, each target checked like the first. An
    error status is `unreachable`."""
    with client(True, timeout) as c:
        for left in range(hops, -1, -1):
            dev = pin(url, codes=codes)
            p = urlsplit(url)
            target = dev.origin + (p.path or "/") + (f"?{p.query}" if p.query else "")
            try:
                r = c.send(
                    dev.request(
                        c, "GET", target, headers={"Accept-Encoding": "identity"} | (headers or {})
                    ),
                    stream=True,
                )
            except httpx2.HTTPError as e:
                raise JobError(codes.unreachable) from e
            if not r.is_redirect:
                break
            where = r.headers.get("location", "")
            r.close()
            if not left or not where:
                raise JobError(codes.unsupported)
            url = str(httpx2.URL(url).join(where))
        with contextlib.closing(r):
            if r.status_code >= 400:
                raise JobError(codes.unreachable)
            try:
                yield r
            except httpx2.HTTPError as e:  # a failure while the body is read
                raise JobError(codes.unreachable) from e
