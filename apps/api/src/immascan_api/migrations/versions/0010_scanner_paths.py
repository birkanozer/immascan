"""scanner_paths: multiple ordered ways to reach one physical scanner, merged by serial.
Legacy eSCL rows without a stored serial stay unmerged on purpose (users merge them in Settings).

Revision ID: 0010
"""

import json
import uuid
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"


def _rank(kind: str, sane_device: str | None) -> int:
    if kind == "sane":
        dev = sane_device or ""
        if dev.startswith("epsonscan2:"):
            return 1 if ":network:" in dev else 0
        return 2
    return 3


def _clean(val: object) -> str | None:
    return val.strip() or None if isinstance(val, str) else None


def _serial_from_device(device: str | None) -> str | None:
    if not device or not device.startswith("epsonscan2:"):
        return None
    head, sep, _ = device.partition(":esci2:")
    if not sep:
        return None
    _, colon, serial = head.removeprefix("epsonscan2:").rpartition(":")
    return serial.strip() or None if colon else None


def _load_json(raw: object) -> Any:
    return json.loads(raw) if isinstance(raw, str) else raw


def upgrade() -> None:
    op.create_table(
        "scanner_paths",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column(
            "scanner_id",
            sa.String,
            sa.ForeignKey("scanners.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("sane_device", sa.String),
        sa.Column("url", sa.String),
        sa.Column("tls_verify", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("capabilities", sa.JSON),
        sa.Column("serial", sa.String),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("kind IN ('sane', 'escl_manual')", name="scanner_paths_kind"),
    )
    op.create_index("scanner_paths_scanner_id", "scanner_paths", ["scanner_id"])
    op.create_index("scanner_paths_serial", "scanner_paths", ["serial"])
    op.create_index(
        "scanner_paths_url_uniq",
        "scanner_paths",
        ["url"],
        unique=True,
        sqlite_where=sa.text("url IS NOT NULL"),
    )
    op.create_index(
        "scanner_paths_sane_device_uniq",
        "scanner_paths",
        ["sane_device"],
        unique=True,
        sqlite_where=sa.text("sane_device IS NOT NULL"),
    )

    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, name, kind, sane_device, url, tls_verify, capabilities, presets, "
            "created_at FROM scanners ORDER BY id"
        )
    ).all()

    seen_url: dict[str, str] = {}
    seen_dev: dict[str, str] = {}
    remap: dict[str, str] = {}
    by_serial: dict[str, list[tuple[str, str, str | None]]] = {}
    for row in rows:
        # Legacy rows had no uniqueness on url or sane_device; fold duplicates into the first row
        dup_of = (
            seen_url[row.url]
            if row.url is not None and row.url in seen_url
            else seen_dev[row.sane_device]
            if row.sane_device is not None and row.sane_device in seen_dev
            else None
        )
        if dup_of is not None:
            remap[row.id] = dup_of
            conn.execute(sa.text("DELETE FROM scanners WHERE id = :drop"), {"drop": row.id})
            continue

        caps = _load_json(row.capabilities)
        cap_serial = (
            _clean(caps.get("serial") or caps.get("serial_number"))
            if isinstance(caps, dict)
            else None
        )
        serial = (
            (_serial_from_device(row.sane_device) or cap_serial)
            if row.kind == "sane"
            else cap_serial
        )
        conn.execute(
            sa.text(
                "INSERT INTO scanner_paths "
                "(id, scanner_id, kind, sane_device, url, tls_verify, capabilities, serial, "
                "created_at) VALUES "
                "(:id, :scanner_id, :kind, :sane_device, :url, :tls_verify, :capabilities, "
                ":serial, :created_at)"
            ),
            {
                "id": str(uuid.uuid7()),
                "scanner_id": row.id,
                "kind": row.kind,
                "sane_device": row.sane_device,
                "url": row.url,
                "tls_verify": row.tls_verify,
                "capabilities": row.capabilities,
                "serial": serial,
                "created_at": row.created_at,
            },
        )
        if row.url is not None:
            seen_url[row.url] = row.id
        if row.sane_device is not None:
            seen_dev[row.sane_device] = row.id
        if serial is not None:
            by_serial.setdefault(serial, []).append((row.id, row.kind, row.sane_device))

    for group in by_serial.values():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: (_rank(item[1], item[2]), item[0]))
        keep_id = ordered[0][0]
        for drop_id, _, _ in ordered[1:]:
            remap[drop_id] = keep_id
            conn.execute(
                sa.text("UPDATE scanner_paths SET scanner_id = :keep WHERE scanner_id = :drop"),
                {"keep": keep_id, "drop": drop_id},
            )
            conn.execute(sa.text("DELETE FROM scanners WHERE id = :drop"), {"drop": drop_id})

    if remap:
        # Resolve chains when a duplicate row's first scanner was later merged by serial
        for drop_id in list(remap):
            target = remap[drop_id]
            while target in remap:
                target = remap[target]
            remap[drop_id] = target
        for album_id, raw_presets in conn.execute(
            sa.text("SELECT id, presets FROM albums WHERE presets IS NOT NULL")
        ).all():
            presets = _load_json(raw_presets)
            if isinstance(presets, dict) and presets.get("scanner_id") in remap:
                presets["scanner_id"] = remap[presets["scanner_id"]]
                conn.execute(
                    sa.text("UPDATE albums SET presets = :presets WHERE id = :id"),
                    {"presets": json.dumps(presets), "id": album_id},
                )
        for job_id, raw_payload in conn.execute(
            sa.text("SELECT id, payload FROM jobs WHERE kind = 'scan' AND payload IS NOT NULL")
        ).all():
            payload = _load_json(raw_payload)
            if isinstance(payload, dict) and payload.get("scanner_id") in remap:
                payload["scanner_id"] = remap[payload["scanner_id"]]
                conn.execute(
                    sa.text("UPDATE jobs SET payload = :payload WHERE id = :id"),
                    {"payload": json.dumps(payload), "id": job_id},
                )

    with op.batch_alter_table("scanners") as b:
        b.drop_constraint("scanners_kind", type_="check")
        for col in ("kind", "sane_device", "url", "tls_verify", "capabilities"):
            b.drop_column(col)


def downgrade() -> None:
    conn = op.get_bind()
    scanners = conn.execute(
        sa.text("SELECT id, name, presets, created_at FROM scanners ORDER BY id")
    ).all()
    paths = conn.execute(
        sa.text(
            "SELECT id, scanner_id, kind, sane_device, url, tls_verify, capabilities, created_at "
            "FROM scanner_paths ORDER BY id"
        )
    ).all()

    by_scanner: dict[str, list[Any]] = {}
    for p in paths:
        by_scanner.setdefault(p.scanner_id, []).append(p)

    op.drop_index("scanner_paths_sane_device_uniq", "scanner_paths")
    op.drop_index("scanner_paths_url_uniq", "scanner_paths")
    op.drop_index("scanner_paths_serial", "scanner_paths")
    op.drop_index("scanner_paths_scanner_id", "scanner_paths")
    op.drop_table("scanner_paths")
    op.drop_table("scanners")
    op.create_table(
        "scanners",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("sane_device", sa.String),
        sa.Column("url", sa.String),
        sa.Column("tls_verify", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("capabilities", sa.JSON),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("presets", sa.JSON),
        sa.CheckConstraint("kind IN ('sane', 'escl_manual')", name="scanners_kind"),
    )

    used_ids = {s.id for s in scanners}
    for s in scanners:
        ordered = sorted(
            by_scanner.get(s.id, []),
            key=lambda p: (_rank(p.kind, p.sane_device), p.id),
        )
        for i, p in enumerate(ordered):
            row_id = s.id if i == 0 else (p.id if p.id not in used_ids else str(uuid.uuid7()))
            used_ids.add(row_id)
            conn.execute(
                sa.text(
                    "INSERT INTO scanners "
                    "(id, name, kind, sane_device, url, tls_verify, capabilities, created_at, "
                    "presets) VALUES "
                    "(:id, :name, :kind, :sane_device, :url, :tls_verify, :capabilities, "
                    ":created_at, :presets)"
                ),
                {
                    "id": row_id,
                    "name": s.name,
                    "kind": p.kind,
                    "sane_device": p.sane_device,
                    "url": p.url,
                    "tls_verify": p.tls_verify,
                    "capabilities": p.capabilities,
                    "created_at": p.created_at,
                    "presets": s.presets,
                },
            )
