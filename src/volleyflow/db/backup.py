"""The JSON table layout shared by backup and restore."""

from typing import Any, cast

from volleyflow.db.models import Base

# Required tables at revision dd5f57cf2081, excluding the separately converted queue.
CORE_TABLES = frozenset(
    {
        "absences",
        "club_members",
        "clubs",
        "drop_ins",
        "games",
        "ledger_entries",
        "players",
        "problem_reports",
        "season_members",
        "seasons",
    }
)
LEGACY_QUEUE_TABLE = "waitlist_entries"


def validate_dump(data: object) -> dict[str, list[Any]]:
    if not isinstance(data, dict) or data.keys() != Base.metadata.tables.keys():
        raise ValueError("Backup must contain exactly the expected tables.")
    return _validate_rows(data)


def validate_restore_dump(data: object) -> dict[str, list[Any]]:
    if not isinstance(data, dict) or not (
        CORE_TABLES <= data.keys() <= Base.metadata.tables.keys()
    ):
        raise ValueError("Backup must contain all core tables and no unknown tables.")
    return _validate_rows(data)


def _validate_rows(data: dict[str, Any]) -> dict[str, list[Any]]:
    if not all(isinstance(rows, list) for rows in data.values()):
        raise ValueError("Backup must contain a list for each table.")
    return cast(dict[str, list[Any]], data)
