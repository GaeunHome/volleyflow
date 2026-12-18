"""Dumps the tables defined by the ORM to JSON from a read-only snapshot.

    uv run python scripts/backup_db.py                    # ./backups/
    uv run python scripts/backup_db.py --out somewhere.json
    uv run python scripts/backup_db.py --stdout

Reads the database named by DATABASE_URL.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from volleyflow.db.backup import validate_dump
from volleyflow.db.engine import database_url, get_engine
from volleyflow.db.models import Base


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"__decimal__": str(value)}
    if isinstance(value, datetime):
        return {"__datetime__": value.isoformat()}
    if isinstance(value, date):
        return {"__date__": value.isoformat()}
    if isinstance(value, time):
        return {"__time__": value.isoformat()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        # Screenshots on problem reports are the one binary column.
        return {"__bytes__": base64.b64encode(value).decode("ascii")}
    raise TypeError(f"Don't know how to back up a {type(value).__name__}")


def dump(out_path: Path | None) -> None:
    engine = get_engine()
    if out_path is not None:
        host = urlsplit(database_url()).hostname
        print(f"backing up from {host}")

    data: dict[str, list[dict[str, Any]]] = {}
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.exec_driver_sql(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
        # Parents before children, so restore_db.py can insert in the same
        # order without disabling foreign keys.
        for table in Base.metadata.sorted_tables:
            rows = [dict(row._mapping) for row in conn.execute(table.select())]
            data[table.name] = rows
            if out_path is not None:
                print(f"  {table.name}: {len(rows)} rows")

    payload = json.dumps(data, ensure_ascii=False, default=_json_default, indent=1)
    if out_path is None:
        sys.stdout.buffer.write(payload.encode("utf-8"))
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(payload, encoding="utf-8")
    total = sum(len(rows) for rows in data.values())
    print(f"wrote {total} rows across {len(data)} tables to {out_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output file (default: backups/volleyflow-<timestamp>.json)",
    )
    output.add_argument("--stdout", action="store_true", help="Write JSON to stdout")
    output.add_argument(
        "--validate-stream",
        action="store_true",
        help="Validate JSON from stdin and emit the table count followed by the JSON",
    )
    args = parser.parse_args()

    if args.validate_stream:
        payload = sys.stdin.buffer.read()
        data = validate_dump(json.loads(payload))
        sys.stdout.buffer.write(f"{len(data)}\n".encode("ascii"))
        sys.stdout.buffer.write(payload)
        return 0
    if args.stdout:
        dump(None)
        return 0
    out_path = args.out or Path("backups") / (
        f"volleyflow-{datetime.now():%Y%m%d-%H%M%S}.json"
    )
    dump(out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
