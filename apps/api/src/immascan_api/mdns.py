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


def _encode(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"


def query() -> bytes:
    """A standard query (id 0, no flags) with one PTR question per eSCL service."""
    questions = b"".join(_encode(n) + struct.pack("!2H", PTR, 1) for n in SERVICES)
    return struct.pack("!6H", 0, 0, len(SERVICES), 0, 0, 0) + questions


def _name(msg: bytes, off: int) -> tuple[str, int]:
    """The (possibly compressed) name at `off` and the offset just after it."""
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
            return ".".join(labels), off + 1 if end is None else end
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
            value: Any = _name(msg, start)[0]  # the instance name, as named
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


def scanners(packets: list[tuple[bytes, str]]) -> list[tuple[str, str, str]]:
    """(url, model, host name) per scanner found in the answers (packet, sender address), https
    preferred when a scanner offers both. The address is the host's A record, else the sender's."""
    known: dict[tuple[str, int], Any] = {}
    found: list[tuple[str, str, str]] = []  # service, instance, sender
    for msg, sender in packets:
        try:
            recs = records(msg)
        except ValueError, IndexError, struct.error:
            continue  # not ours to fix: skip the packet
        for name, rtype, value in recs:
            known[name, rtype] = value
            if rtype == PTR and name in SERVICES:
                found.append((name, value, sender))
    out: dict[str, tuple[str, str, str]] = {}
    for service, instance, sender in found:
        srv, txt = known.get((instance.lower(), SRV)), known.get((instance.lower(), TXT)) or {}
        if srv is None:  # shortcut: needs the SRV among the answers (RFC 6763 12.1 says send
            continue  # it); ask for SRV/TXT separately if a scanner ever sends the PTR alone
        port, host = srv
        ip = known.get((host, A)) or sender
        https = service.startswith("_uscans")
        rs = txt.get("rs", "eSCL").strip("/")
        default = port == (443 if https else 80)  # as a typed address would be, to match it
        url = f"{'https' if https else 'http'}://{ip}{'' if default else f':{port}'}/{rs}"
        model = (txt.get("ty") or instance.split("._")[0])[:MAX_MODEL]
        key = txt.get("uuid") or ip
        if key not in out or https:
            out[key] = (url, model, host.removesuffix("."))
    return sorted(out.values())


def discover(seconds: float = 2.0) -> list[tuple[str, str, str]]:
    """Ask once and collect the answers for `seconds`. shortcut: the query leaves through the
    default route's interface only; send it per interface if a multi-homed host misses scanners."""
    packets: list[tuple[bytes, str]] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.bind(("", 0))
        try:
            sock.sendto(query(), GROUP)
        except OSError:
            return []  # no multicast route: nothing to find
        deadline = time.monotonic() + seconds
        while len(packets) < MAX_PACKETS and (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data, (addr, _port) = sock.recvfrom(9000)
            except TimeoutError:
                break
            except OSError:
                continue
            packets.append((data, addr))
    return scanners(packets)
