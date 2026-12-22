"""One-shot mDNS discovery of eSCL (AirScan) scanners: a PTR query for `_uscan._tcp.local` and
`_uscans._tcp.local` sent to 224.0.0.251:5353 from an ephemeral port, so responders answer us
directly (RFC 6762 5.1, legacy unicast), and the answers read for a moment. Standard library
only: python-zeroconf is LGPL. Multicast needs the host network (`possible`).
Answers come from any host on the LAN: the parser is bounded and a malformed packet is skipped;
results are suggestions that still go through `POST /api/scanners` (LAN check, TLS trust)."""

import socket
import struct
import time
from pathlib import Path
from typing import Any

SYS_NET = Path("/sys/class/net")
GROUP = ("224.0.0.251", 5353)
SERVICES = ("_uscan._tcp.local", "_uscans._tcp.local")  # eSCL over http, over https
A, PTR, TXT, SRV = 1, 12, 16, 33
MAX_PACKETS = 256
MAX_RECORDS = 64
MAX_MODEL = 80
MAX_ASKS = 16  # questions in the follow-up query (an instance costs two: SRV and TXT)
MAX_LABEL = 63  # the DNS limit for one encoded label
MAX_NAME = 255  # the DNS limit for an encoded name
IFF_UP, IFF_LOOPBACK, IFF_MULTICAST = 0x1, 0x8, 0x1000


def possible() -> bool:
    """Heuristic: multicast discovery needs the host's network. Physical interfaces (they have a
    `device` link in sysfs, unlike veth/bridges) only show up with host networking or bare metal."""
    try:
        return any(
            (i / "device").exists() and (i / "operstate").read_text().strip() in ("up", "unknown")
            for i in SYS_NET.iterdir()
        )
    except OSError:
        return False


def _encode(name: str | tuple[str, ...]) -> bytes:
    """A name as a dotted string or as its labels (a label may itself hold a dot); each length is
    the label's UTF-8 byte count."""
    labels = name.split(".") if isinstance(name, str) else name
    return b"".join(bytes([len(b)]) + b for b in (p.encode() for p in labels)) + b"\0"


def query(asks: list[tuple[str | tuple[str, ...], int]] | None = None) -> bytes:
    """A standard query (id 0, no flags): by default one PTR question per eSCL service."""
    asks = asks or [(n, PTR) for n in SERVICES]
    questions = b"".join(_encode(n) + struct.pack("!2H", t, 1) for n, t in asks)
    return struct.pack("!6H", 0, 0, len(asks), 0, 0, 0) + questions


def _name(msg: bytes, off: int) -> tuple[str, int]:
    """The (possibly compressed) name at `off` and the offset just after it."""
    labels, end = _labels(msg, off)
    return ".".join(labels), end


def _labels(msg: bytes, off: int) -> tuple[tuple[str, ...], int]:
    """Like `_name`, as its labels."""
    labels: list[str] = []
    end: int | None = None
    for _ in range(128):  # a name has at most 127 labels; also ends pointer loops
        n = msg[off]
        if n & 0xC0 == 0xC0:
            end = off + 2 if end is None else end
            off = ((n & 0x3F) << 8) | msg[off + 1]
            continue
        if n & 0xC0 or off + 1 + n > len(msg):
            raise ValueError("bad label")
        if n == 0:
            return tuple(labels), off + 1 if end is None else end
        labels.append(msg[off + 1 : off + 1 + n].decode("utf-8", "replace"))
        off += 1 + n
    raise ValueError("name too long")


def _txt(data: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    i = 0
    while i < len(data):
        item = data[i + 1 : i + 1 + data[i]].decode("utf-8", "replace")
        i += 1 + data[i]
        key, _, value = item.partition("=")
        out.setdefault(key.lower(), value)
    return out


def records(msg: bytes) -> list[tuple[str, int, Any]]:
    """(lower-case owner name, type, value) of the A, PTR, SRV and TXT records in a message;
    ValueError, IndexError or struct.error when it is malformed."""
    qd, an, ns, ar = struct.unpack_from("!4H", msg, 4)
    if qd + an + ns + ar > MAX_RECORDS:  # an eSCL answer has < 10; bounds the work per packet
        raise ValueError("too many records")
    off = 12
    for _ in range(qd):
        off = _name(msg, off)[1] + 4
    out: list[tuple[str, int, Any]] = []
    for _ in range(an + ns + ar):
        name, off = _name(msg, off)
        rtype, _cls, _ttl, size = struct.unpack_from("!2HIH", msg, off)
        start, off = off + 10, off + 10 + size
        if off > len(msg):
            raise ValueError("short record")
        if rtype == PTR:
            value: Any = _labels(msg, start)[0]  # the instance name's labels, as named
        elif rtype == SRV:
            value = (struct.unpack_from("!3H", msg, start)[2], _name(msg, start + 6)[0].lower())
        elif rtype == TXT:
            value = _txt(msg[start:off])
        elif rtype == A and size == 4:
            value = socket.inet_ntoa(msg[start:off])
        else:
            continue
        out.append((name.lower(), rtype, value))
    return out


def _collect(
    packets: list[tuple[bytes, str]],
) -> tuple[dict[tuple[str, int], Any], list[tuple[str, tuple[str, ...], str]]]:
    """The records by (name, type), and the (service, instance labels, sender) of every eSCL PTR."""
    known: dict[tuple[str, int], Any] = {}
    found: list[tuple[str, tuple[str, ...], str]] = []
    for msg, sender in packets:
        try:
            recs = records(msg)
        except ValueError, IndexError, struct.error:
            continue  # not ours to fix: skip the packet
        for name, rtype, value in recs:
            known[name, rtype] = value
            if rtype == PTR and name in SERVICES:
                found.append((name, value, sender))
    return known, found


def missing(packets: list[tuple[bytes, str]]) -> list[tuple[str | tuple[str, ...], int]]:
    """Follow-up questions: the SRV and the TXT an instance's PTR came without; at most MAX_ASKS.
    The instance is asked by the labels it was named with (a dot may be inside one). The host's A
    is not asked: the sender's address stands in for it."""
    known, found = _collect(packets)
    asks: list[tuple[str | tuple[str, ...], int]] = []
    for _service, instance, _sender in found:
        full = ".".join(instance).lower()
        # hostile or broken: would not fit a query (an invalid UTF-8 label grows when decoded
        # with replacement: its re-encoded length byte would read as a compression pointer)
        if len(_encode(instance)) > MAX_NAME or any(len(p.encode()) > MAX_LABEL for p in instance):
            continue
        asks += [(instance, t) for t in (SRV, TXT) if (full, t) not in known]
    return list(dict.fromkeys(asks))[:MAX_ASKS]


def scanners(packets: list[tuple[bytes, str]]) -> list[tuple[str, str, str]]:
    """(url, model, host name) per scanner found in the answers (packet, sender address), https
    preferred when a scanner offers both. The address is the host's A record, else the sender's."""
    known, found = _collect(packets)
    out: dict[str, tuple[str, str, str]] = {}
    for service, labels, sender in found:
        instance = ".".join(labels)
        srv, txt = known.get((instance.lower(), SRV)), known.get((instance.lower(), TXT)) or {}
        if srv is None:  # not even the follow-up got an SRV: nothing to connect to
            continue
        port, host = srv
        ip = known.get((host, A)) or sender
        https = service.startswith("_uscans")
        rs = txt.get("rs", "eSCL").strip("/")
        default = port == (443 if https else 80)  # as a typed address would be, to match it
        url = f"{'https' if https else 'http'}://{ip}{'' if default else f':{port}'}/{rs}"
        model = (txt.get("ty") or labels[0])[:MAX_MODEL]
        key = txt.get("uuid") or ip
        if key not in out or https:
            out[key] = (url, model, host.removesuffix("."))
    return sorted(out.values())


def interfaces() -> list[int]:
    """Index of every up, multicast-capable, non-loopback interface (flags from sysfs, as
    `possible` does; the stdlib has no other way and `ip` is not in the image); empty if
    unreadable."""
    out: list[int] = []
    try:
        for index, name in socket.if_nameindex():
            try:
                flags = int((SYS_NET / name / "flags").read_text(), 16)
            except OSError, ValueError:
                continue
            if flags & IFF_UP and flags & IFF_MULTICAST and not flags & IFF_LOOPBACK:
                out.append(index)
    except OSError:
        pass
    return out


def _send(sock: socket.socket, data: bytes, indexes: list[int]) -> bool:
    """Send to the group out of each interface (the default route when none); whether any send
    worked."""
    ok = False
    for index in indexes or [0]:
        try:
            if index:  # ip_mreqn: no group, no address, this interface
                mreqn = struct.pack("4s4si", b"", b"", index)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, mreqn)
            sock.sendto(data, GROUP)
            ok = True
        except OSError:
            continue  # no multicast route there
    return ok


def discover(seconds: float = 2.0) -> list[tuple[str, str, str]]:
    """Ask on every interface and collect the answers for `seconds`; halfway, ask the follow-up
    for instances that answered without their SRV or TXT. shortcut: one follow-up at halfway, so
    a PTR arriving later (or past MAX_PACKETS) gets none; loop it if scanners are still missed."""
    packets: list[tuple[bytes, str]] = []
    indexes = interfaces()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.bind(("", 0))
        if not _send(sock, query(), indexes):
            return []  # no multicast route: nothing to find
        start = time.monotonic()
        followed = False
        while len(packets) < MAX_PACKETS and (left := start + seconds - time.monotonic()) > 0:
            if not followed and left <= seconds / 2:
                followed = True
                if asks := missing(packets):
                    _send(sock, query(asks), indexes)
            sock.settimeout(left if followed else left - seconds / 2)
            try:
                data, (addr, _port) = sock.recvfrom(9000)
            except TimeoutError:
                continue
            except OSError:
                continue
            packets.append((data, addr))
    return scanners(packets)
