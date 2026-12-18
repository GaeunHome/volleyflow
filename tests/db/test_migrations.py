import re
from io import StringIO
from pathlib import Path

import pytest
import sqlalchemy
from alembic.config import Config
from sqlalchemy import Engine

from alembic import command
from volleyflow.db.backup import CORE_TABLES, LEGACY_QUEUE_TABLE


def test_oldest_backup_schema_matches_core_restore_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/scratch")
    output = StringIO()
    config = Config(output_buffer=output)
    migrations = Path(__file__).resolve().parents[2] / "alembic"
    config.set_main_option("script_location", str(migrations).replace("%", "%%"))

    command.upgrade(config, "dd5f57cf2081", sql=True)

    tables = set(re.findall(r"^CREATE TABLE (\w+) \(", output.getvalue(), re.M))
    assert tables - {"alembic_version"} == CORE_TABLES | {LEGACY_QUEUE_TABLE}


def test_migration_url_with_escaped_password_reaches_engine_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://scratch:p%40ss@localhost/scratch")
    config = Config()
    migrations = Path(__file__).resolve().parents[2] / "alembic"
    config.set_main_option("script_location", str(migrations).replace("%", "%%"))
    urls: list[str] = []

    def _local_engine(options: dict[str, str], **_kwargs: object) -> Engine:
        urls.append(options["sqlalchemy.url"])
        return sqlalchemy.create_engine("sqlite:///:memory:")

    monkeypatch.setattr(sqlalchemy, "engine_from_config", _local_engine)

    command.current(config)

    assert urls == ["postgresql+psycopg://scratch:p%40ss@localhost/scratch"]
