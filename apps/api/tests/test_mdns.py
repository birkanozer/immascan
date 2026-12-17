import socket
import struct
import time

import pytest
from immascan_api import mdns
from immascan_api.mdns import PTR, SRV, TXT, A

LAN = "192.168.7.9"  # leak-scan: allow


def scans(packets: list[tuple[bytes, str]]) -> list[tuple[str, str]]:
    return [(url, model) for url, model, _host in mdns.scanners(packets)]


def rr(name: bytes, rtype: int, data: bytes) -> bytes:
    return name + struct.pack("!2HIH", rtype, 1, 120, len(data)) + data


def enc(name: str) -> bytes:
    return mdns._encode(name)


def answer(service: str, instance: str, port: int, txt: dict[str, str], ip: str | None) -> bytes:
    """A responder's answer: the PTR, plus SRV, TXT and A as additional records; the SRV's
    owner name points back at the PTR's data (name compression)."""
    full = f"{instance}.{service}"
    ptr = rr(enc(service), PTR, enc(full))
    at = 12 + len(enc(service)) + 10  # where the PTR's data (the instance name) starts
    items = b"".join(bytes([len(s)]) + s.encode() for s in (f"{k}={v}" for k, v in txt.items()))
    extra = [
        rr(struct.pack("!H", 0xC000 | at), SRV, struct.pack("!3H", 0, 0, port) + enc("scan.local")),
        rr(enc(full), TXT, items),
    ]
    if ip:
        extra.append(rr(enc("scan.local"), A, socket.inet_aton(ip)))
    return struct.pack("!6H", 0, 0x8400, 0, 1, 0, len(extra)) + ptr + b"".join(extra)


def test_query_asks_for_both_escl_services() -> None:
    q = mdns.query()
    assert struct.unpack_from("!6H", q) == (0, 0, 2, 0, 0, 0)
    assert mdns.records(q) == []  # questions only
    assert enc("_uscan._tcp.local") in q and enc("_uscans._tcp.local") in q


def test_an_answer_gives_the_scanner_url_and_model() -> None:
    txt = {"rs": "eSCL", "ty": "Acme Scan 1", "UUID": "u-1"}
    msg = answer("_uscan._tcp.local", "Office", 8080, txt, LAN)
    sender = "192.168.7.1"  # leak-scan: allow
    assert scans([(msg, sender)]) == [(f"http://{LAN}:8080/eSCL", "Acme Scan 1")]
    # no A record: the sender's address; no TXT model: the instance name
    msg = answer("_uscan._tcp.local", "Office", 80, {"rs": "/eSCL/"}, None)
    assert scans([(msg, LAN)]) == [(f"http://{LAN}/eSCL", "Office")]  # default port


def test_https_is_preferred_when_a_scanner_offers_both() -> None:
    txt = {"ty": "Acme", "uuid": "u-1"}
    plain = answer("_uscan._tcp.local", "Office", 80, txt, LAN)
    tls = answer("_uscans._tcp.local", "Office", 443, txt, LAN)
    for order in ([plain, tls], [tls, plain]):
        assert scans([(m, LAN) for m in order]) == [(f"https://{LAN}/eSCL", "Acme")]


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"\x00" * 11,
        struct.pack("!6H", 0, 0x8400, 0, 1, 0, 0) + b"\xc0\x0c",  # a pointer to itself
        struct.pack("!6H", 0, 0x8400, 0, 1, 0, 0) + b"\x3f" + b"a" * 10,  # label past the end
        struct.pack("!6H", 0, 0x8400, 0, 1, 0, 0)
        + enc("x.local")
        + struct.pack("!2HIH", 12, 1, 1, 500),
    ],
)
def test_malformed_packets_are_skipped(bad: bytes) -> None:
    good = answer("_uscan._tcp.local", "Office", 80, {"ty": "Acme"}, LAN)
    assert scans([(bad, LAN), (good, LAN)]) == [(f"http://{LAN}/eSCL", "Acme")]


def test_a_flood_of_records_is_dropped_quickly() -> None:
    """One 9000-byte answer of 2-byte pointers to a 126-label name: refused by its record count
    before any name is read (it cost ~46 ms per packet, x256 packets per query, uncapped)."""
    name = b"".join(b"\x01a" for _ in range(126)) + b"\x00"
    count = (9000 - 12 - len(name) - 4) // 6
    body = name + struct.pack("!2H", PTR, 1) + (b"\xc0\x0c" + struct.pack("!2H", PTR, 1)) * count
    flood = struct.pack("!6H", 0, 0x8400, count + 1, 0, 0, 0) + body
    with pytest.raises(ValueError, match="too many records"):
        mdns.records(flood)
    start = time.perf_counter()
    assert scans([(flood, LAN)] * mdns.MAX_PACKETS) == []
    assert time.perf_counter() - start < 0.5
    good = answer("_uscan._tcp.local", "Office", 80, {"ty": "Acme"}, LAN)
    assert mdns.scanners([(good, LAN)])[0][2] == "scan.local"


def test_other_services_and_long_models_are_handled() -> None:
    other = answer("_ipp._tcp.local", "Printer", 631, {"ty": "Acme"}, LAN)
    assert scans([(other, LAN)]) == []
    long = answer("_uscan._tcp.local", "Office", 80, {"ty": "x" * 200}, LAN)
    assert scans([(long, LAN)])[0][1] == "x" * mdns.MAX_MODEL
