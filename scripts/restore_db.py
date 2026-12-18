"""Restores a database from a backup_db.py dump. Destructive: every row
is deleted and replaced with the dump's, not merged.

Prints the target host, port and database before writing. Pass --yes
to restore into the target named by DATABASE_URL.

    uv run python scripts/restore_db.py backups/volleyflow-sample.json --yes
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg import pq
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from volleyflow.db.backup import LEGACY_QUEUE_TABLE, validate_restore_dump
from volleyflow.db.engine import database_url, get_engine
from volleyflow.db.models import Base


def _json_object_hook(obj: dict[str, Any]) -> Any:
    if "__decimal__" in obj:
        return Decimal(obj["__decimal__"])
    if "__datetime__" in obj:
        return datetime.fromisoformat(obj["__datetime__"])
    if "__date__" in obj:
        return date.fromisoformat(obj["__date__"])
    if "__time__" in obj:
        return time.fromisoformat(obj["__time__"])
    # The other half of backup_db's bytes encoding.
    if "__bytes__" in obj:
        return base64.b64decode(obj["__bytes__"])
    return obj


def _restore_enums(table: Any, rows: list[dict[str, Any]]) -> None:
    """Turns enum columns back into enum members for SQLAlchemy: the dump
    holds each enum's value ("scheduled"), while the column stores its
    name ("SCHEDULED").
    """
    for column in table.columns:
        enum_class = getattr(column.type, "enum_class", None)
        if enum_class is None:
            continue
        for row in rows:
            value = row.get(column.name)
            if value is not None and not isinstance(value, enum_class):
                row[column.name] = enum_class(value)


def _defer_self_references(table: Any, rows: list[dict[str, Any]]) -> list[Any]:
    """Empties columns that point into the same table and returns the
    updates that refill them after the insert. Tables are ordered
    against each other but rows within one are not, so a reversing
    ledger entry could arrive before the entry it reverses. Refilling
    works even if references form a cycle.
    """
    columns = [fk.parent.name for fk in table.foreign_keys if fk.column.table is table]
    if not columns:
        return []

    key = next(iter(table.primary_key.columns))
    updates: list[Any] = []
    for row in rows:
        pointing = {name: row[name] for name in columns if row.get(name) is not None}
        if not pointing:
            continue
        for name in pointing:
            row[name] = None
        updates.append(table.update().where(key == row[key.name]).values(**pointing))
    return updates


def _convert_signups(
    drop_ins: list[dict[str, Any]], queue: list[dict[str, Any]]
) -> None:
    """Converts legacy drop-in fields and queue rows into current signups."""
    for row in drop_ins:
        if "from_waitlist_at" in row:
            row["queued_at"] = row.pop("from_waitlist_at")
        row.setdefault("status", "playing")
    if not queue:
        return
    next_id = max((row["id"] for row in drop_ins), default=0) + 1
    for i, row in enumerate(queue):
        drop_ins.append(
            {
                "id": next_id + i,
                "player_id": row["player_id"],
                "game_id": row["game_id"],
                "signed_up_at": row["queued_at"],
                "cancelled_at": None,
                "status": "queued",
                "queued_at": row["queued_at"],
                "absorbed_at": None,
                "covers_absence_id": None,
                "brought_by_player_id": row.get("brought_by_player_id"),
                "charged_amount": None,
            }
        )


def restore(dump_path: Path) -> None:
    raw = json.loads(
        dump_path.read_text(encoding="utf-8"), object_hook=_json_object_hook
    )
    # A legacy dump stores its queue in a separate table.
    queue = raw.pop(LEGACY_QUEUE_TABLE, []) if isinstance(raw, dict) else []
    if not isinstance(queue, list):
        raise ValueError("Backup must contain a list for waitlist_entries.")
    data = validate_restore_dump(raw)
    _convert_signups(data["drop_ins"], queue)

    engine = get_engine()
    with engine.begin() as conn:
        # Children before parents, so a foreign key never points at a row
        # that's already gone.
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())

        # Parents before children, the reverse of above, so a foreign key
        # never points at a row that doesn't exist yet.
        for table in Base.metadata.sorted_tables:
            rows = data.get(table.name, [])
            _restore_enums(table, rows)
            if rows:
                deferred = _defer_self_references(table, rows)
                conn.execute(table.insert(), rows)
                for update in deferred:
                    conn.execute(update)
            print(f"  {table.name}: restored {len(rows)} rows")

            # Resync each IDENTITY sequence past the restored ids, or the
            # next insert collides. Asks Postgres which column has a
            # sequence (problem_reports.id is a text token). SQLite has no
            # sequences.
            if engine.dialect.name == "postgresql" and "id" in table.columns:
                sequence = conn.execute(
                    text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": table.name}
                ).scalar()
                if sequence:
                    conn.execute(
                        text(
                            "SELECT setval(:seq, "
                            "COALESCE((SELECT MAX(id) FROM " + table.name + "), 1), "
                            "(SELECT MAX(id) FROM " + table.name + ") IS NOT NULL)"
                        ),
                        {"seq": sequence},
                    )

    total = sum(len(rows) for rows in data.values())
    print(f"restored {total} rows across {len(data)} tables")


def _postgres_endpoint(target: URL) -> tuple[str, int, str | None]:
    args, options = target.get_dialect()().create_connect_args(target)
    if (
        any(args)
        or {"service", "conninfo", "dsn"}.intersection(options)
        or "PGSERVICE" in os.environ
        or any("\0" in str(value) for value in options.values())
    ):
        raise ValueError

    defaults = {
        option.keyword.decode(): (option.val or option.compiled or b"").decode()
        for option in pq.Conninfo.get_defaults()
        if option.keyword in {b"host", b"hostaddr", b"port", b"dbname", b"user"}
    }
    host = str(options.get("host") or defaults["host"])
    hostaddr = str(options.get("hostaddr") or defaults["hostaddr"])
    port = str(options.get("port") or defaults["port"])
    if any("," in value for value in (host, hostaddr, port)):
        raise ValueError
    if not port.isascii() or not port.isdecimal() or not 0 < int(port) < 65536:
        raise ValueError
    name = options.get("dbname") or defaults["dbname"]
    if not name:
        # libpq uses the connection user as the default database name.
        name = options.get("user") or defaults["user"]
    return hostaddr or host or "(local default)", int(port), str(name) if name else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path, help="A file written by backup_db.py")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Actually do it. Without this, only says what it would do.",
    )
    args = parser.parse_args()

    try:
        target = make_url(database_url())
    except (ArgumentError, KeyError, ValueError):
        print("DATABASE_URL must contain a valid database URL.", file=sys.stderr)
        return 1
    host, port, name = target.host, target.port, target.database
    if target.get_backend_name() == "postgresql":
        try:
            host, port, name = _postgres_endpoint(target)
        except (ArgumentError, KeyError, ValueError):
            print(
                "Use a PostgreSQL URL with a single host, port and database. "
                "Unset PGSERVICE and put the endpoint directly in the URL.",
                file=sys.stderr,
            )
            return 1
    print(f"target host: {host or '(default)'}")
    print(f"target port: {port or '(default)'}")
    print(f"target database: {name or '(default)'}")
    print(f"dump file: {args.dump}")
    if not args.yes:
        print("dry run only — pass --yes to actually delete and restore")
        return 0

    restore(args.dump)
    return 0


if __name__ == "__main__":
    sys.exit(main())
