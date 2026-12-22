import socket
import struct
import time
import types
from typing import ClassVar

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


def labels(instance: str, service: str = "_uscan._tcp.local") -> tuple[str, ...]:
    """An instance's name as labels: the instance is one label, whatever dots it holds."""
    return (instance, *service.split("."))


def ptr_only(service: str, instance: str) -> bytes:
    ptr = rr(enc(service), PTR, mdns._encode(labels(instance, service)))
    return struct.pack("!6H", 0, 0x8400, 0, 1, 0, 0) + ptr


def srv_txt(full: tuple[str, ...], port: int, ip: str | None, *, txt: bool = True) -> bytes:
    """The follow-up answer: SRV and TXT of the instance, no PTR."""
    extra = [rr(mdns._encode(full), SRV, struct.pack("!3H", 0, 0, port) + enc("scan.local"))]
    if txt:
        extra.append(rr(mdns._encode(full), TXT, bytes([8]) + b"ty=Acme!"))
    if ip:
        extra.append(rr(enc("scan.local"), A, socket.inet_aton(ip)))
    return struct.pack("!6H", 0, 0x8400, 0, len(extra), 0, 0) + b"".join(extra)


def test_a_ptr_alone_is_asked_for_srv_and_txt_then_listed() -> None:
    first = (ptr_only("_uscan._tcp.local", "Office"), LAN)
    assert mdns.scanners([first]) == []
    asks = mdns.missing([first])
    assert asks == [(labels("Office"), SRV), (labels("Office"), TXT)]
    q = mdns.query(asks)
    assert struct.unpack_from("!6H", q)[2] == 2 and enc("Office._uscan._tcp.local") in q
    both = [first, (srv_txt(labels("Office"), 80, LAN), LAN)]
    assert mdns.missing(both) == []
    assert scans(both) == [(f"http://{LAN}/eSCL", "Acme!")]


def test_the_follow_up_asks_the_name_as_received_and_only_for_what_is_missing() -> None:
    dotted = (ptr_only("_uscan._tcp.local", "Acme MX v2.1"), LAN)
    (name, _t), _ = mdns.missing([dotted])
    assert mdns._encode(name) in mdns.query(mdns.missing([dotted]))  # the same label, dot inside
    assert mdns._labels(mdns.query(mdns.missing([dotted])), 12)[0] == labels("Acme MX v2.1")
    # SRV known, TXT missing: ask the TXT alone
    no_txt = [(ptr_only("_uscan._tcp.local", "Office"), LAN)]
    no_txt.append((srv_txt(labels("Office"), 80, LAN, txt=False), LAN))
    assert mdns.missing(no_txt) == [(labels("Office"), TXT)]
    # a name too long for a query is not asked; the rest are capped
    long = (ptr_only("_uscan._tcp.local", "x" * 250), LAN)
    assert mdns.missing([long]) == []
    many = [(ptr_only("_uscan._tcp.local", f"S{i}"), LAN) for i in range(40)]
    assert len(mdns.missing(many)) == mdns.MAX_ASKS


def test_a_label_that_grows_when_decoded_is_not_asked() -> None:
    """40 bytes of 0xff are one valid label on the wire; decoded with replacement it is 120 bytes,
    which `_encode` would write as a length byte over 63 (a compression pointer)."""
    raw = rr(enc("_uscan._tcp.local"), PTR, bytes([40]) + b"\xff" * 40 + enc("_uscan._tcp.local"))
    bad = struct.pack("!6H", 0, 0x8400, 0, 1, 0, 0) + raw
    good = ptr_only("_uscan._tcp.local", "Office")
    assert mdns.missing([(bad, LAN)]) == []
    assert mdns.missing([(bad, LAN), (good, LAN)]) == [
        (labels("Office"), SRV),
        (labels("Office"), TXT),
    ]


def test_a_non_ascii_name_is_encoded_by_its_utf8_bytes() -> None:
    name = "Büro Scanner"
    assert enc(name)[0] == len(name.encode()) == 13
    first = (ptr_only("_uscan._tcp.local", name), LAN)
    q = mdns.query(mdns.missing([first]))
    assert mdns._labels(q, 12)[0] == labels(name)  # every question parses


class FakeSock:
    """Records what is sent; answers the first query with a PTR alone and the follow-up with
    SRV+TXT of the name asked, like a sparse responder."""

    sent: ClassVar[list[tuple[bytes, int]]] = []

    def __init__(self, *_a: object) -> None:
        self.inbox: list[bytes] = []
        self.out = 0

    def __enter__(self) -> FakeSock:
        return self

    def __exit__(self, *_a: object) -> None:
        pass

    def setsockopt(self, _lvl: int, opt: int, val: bytes) -> None:
        if opt == socket.IP_MULTICAST_IF:
            self.out = struct.unpack("4s4si", val)[2]

    def bind(self, _addr: object) -> None:
        pass

    def settimeout(self, _t: float) -> None:
        pass

    def sendto(self, data: bytes, _addr: object) -> None:
        FakeSock.sent.append((data, self.out))
        if PTR in _types(data):
            self.inbox.append(ptr_only("_uscan._tcp.local", "Acme MX v2.1"))
        else:
            self.inbox.append(srv_txt(mdns._labels(data, 12)[0], 80, LAN))

    def recvfrom(self, _n: int) -> tuple[bytes, tuple[str, int]]:
        if not self.inbox:
            raise TimeoutError
        return self.inbox.pop(0), (LAN, 5353)


def _types(q: bytes) -> list[int]:
    off, out = 12, []
    for _ in range(struct.unpack_from("!H", q, 4)[0]):
        off = mdns._name(q, off)[1]
        out.append(struct.unpack_from("!H", q, off)[0])
        off += 4
    return out


def fake_net(monkeypatch: pytest.MonkeyPatch, sock: type[FakeSock], indexes: list[int]) -> None:
    ticks = iter(i * 0.05 for i in range(10_000))  # a fake clock: one tick per read
    monkeypatch.setattr(mdns, "time", types.SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(mdns, "socket", types.SimpleNamespace(**{**vars(socket), "socket": sock}))
    monkeypatch.setattr(mdns, "interfaces", lambda: indexes)
    sock.sent = []


def test_discover_sends_on_every_interface_and_follows_up(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_net(monkeypatch, FakeSock, [2, 5])
    assert mdns.discover(1.0) == [(f"http://{LAN}/eSCL", "Acme!", "scan.local")]
    sent = [(_types(d), out) for d, out in FakeSock.sent]
    assert sent[:2] == [([PTR, PTR], 2), ([PTR, PTR], 5)]  # first query, per interface
    assert sent[2:] == [([SRV, TXT], 2), ([SRV, TXT], 5)]  # then the follow-up


def test_no_multicast_route_finds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    class Down(FakeSock):
        def sendto(self, data: bytes, _addr: object) -> None:
            raise OSError("unreachable")

    fake_net(monkeypatch, Down, [])
    assert mdns.discover(0.1) == []


def test_interfaces_are_up_multicast_and_not_loopback() -> None:
    idx = mdns.interfaces()  # whatever this machine has
    names = {i: n for i, n in socket.if_nameindex()}
    assert all(i in names and names[i] != "lo" for i in idx)
