import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

from tests.scripts.test_workflow_output import ROOT, _run_block, _steps

RUNBOOK = ROOT / "docs/development.md"
OWNER = "backup_check_owner"
BACKUP = "volleyflow_backup"
ENABLE_LOGIN = "ALTER ROLE volleyflow_backup LOGIN;"


def _url(role: str, database: str) -> str:
    return f"postgresql://{role}@127.0.0.1:55446/{database}?hostaddr=127.0.0.1"


def _runbook_sql() -> tuple[str, str, str]:
    section = (
        RUNBOOK.read_text(encoding="utf-8")
        .split("### Set up the read-only backup login", 1)[1]
        .split("###", 1)[0]
    )
    setup, verification = re.findall(r"```sql\n(.*?)```", section, re.S)
    table_checks, schema_check, _ = verification.split(";")
    return setup, table_checks, schema_check


def test_neon_setup_keeps_the_live_password_out_of_sql() -> None:
    instructions = RUNBOOK.read_text(encoding="utf-8")
    setup, _, _ = _runbook_sql()

    assert r"\password" not in instructions
    assert not re.search(
        r"ALTER ROLE volleyflow_backup[^;\n]*\bPASSWORD\b", instructions
    )
    assert (
        instructions.index("NOLOGIN")
        < instructions.index("Reset password")
        < instructions.index(ENABLE_LOGIN)
        < instructions.index("connection string", instructions.index(ENABLE_LOGIN))
    )
    assert "NOLOGIN NOINHERIT PASSWORD '<throwaway-password>'" in setup
    assert ENABLE_LOGIN not in setup


@contextmanager
def _scratch_database(admin: psycopg.Connection[TupleRow]) -> Iterator[str]:
    name = f"backup_check_{uuid4().hex}"
    identifier = sql.Identifier(name)
    admin.execute(
        sql.SQL("CREATE DATABASE {} OWNER backup_check_owner").format(identifier)
    )
    try:
        yield name
    finally:
        admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))


@pytest.fixture
def local_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[psycopg.Connection[TupleRow]]:
    if os.environ.get("VOLLEYFLOW_BACKUP_TEST_POSTGRES") != "1":
        pytest.skip("Requires the disposable loopback Postgres on port 55446")
    monkeypatch.delenv("PGSERVICE", raising=False)
    with psycopg.connect(_url("postgres", "postgres"), autocommit=True) as admin:
        admin.execute("CREATE ROLE backup_check_owner LOGIN CREATEROLE")
        try:
            yield admin
        finally:
            admin.execute("DROP ROLE backup_check_owner")


@contextmanager
def _configured_backup(
    admin: psycopg.Connection[TupleRow], database: str
) -> Iterator[None]:
    setup, _, _ = _runbook_sql()
    setup = setup.replace("SELECT current_database() AS backup_db \\gset\n", "")
    setup = setup.replace(':"backup_db"', sql.Identifier(database).as_string(admin))
    setup = setup.replace("<throwaway-password>", "Fixture-Throwaway-91!")

    with psycopg.connect(_url(OWNER, database), autocommit=True) as owner:
        owner.execute(setup)
        try:
            assert admin.execute(
                "SELECT rolcanlogin, rolpassword IS NOT NULL FROM pg_authid "
                "WHERE rolname = %s",
                (BACKUP,),
            ).fetchone() == (False, True)
            owner.execute(ENABLE_LOGIN)
            yield
        finally:
            with psycopg.connect(_url("postgres", database)) as cleanup:
                cleanup.execute("DROP OWNED BY volleyflow_backup")
            admin.execute("DROP ROLE volleyflow_backup")


@pytest.mark.postgres
def test_documented_backup_login_passes_until_granted_effective_writes(
    local_admin: psycopg.Connection[TupleRow],
) -> None:
    _, table_checks, schema_check = _runbook_sql()
    with (
        _scratch_database(local_admin) as database,
        psycopg.connect(_url(OWNER, database), autocommit=True) as owner,
    ):
        owner.execute("CREATE TABLE public.backup_check (name text)")
        owner.execute("INSERT INTO public.backup_check VALUES ('before')")
        with (
            _configured_backup(local_admin, database),
            psycopg.connect(_url(BACKUP, database), autocommit=True) as backup,
        ):
            owner.execute("CREATE TABLE public.backup_future (id int)")

            assert backup.execute(table_checks).fetchall() == []
            assert backup.execute(schema_check).fetchone() == (False,)
            assert backup.execute(
                "SELECT count(*) FROM public.backup_future"
            ).fetchone() == (0,)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                backup.execute("UPDATE public.backup_check SET name = 'denied'")

            for privilege in (
                "INSERT",
                "UPDATE",
                "DELETE",
                "TRUNCATE",
                "INSERT (name)",
                "UPDATE (name)",
            ):
                owner.execute(
                    sql.SQL("GRANT {} ON public.backup_check TO PUBLIC").format(
                        sql.SQL(privilege)
                    )
                )

                assert backup.execute(table_checks).fetchall() == [("backup_check",)]
                if privilege == "UPDATE (name)":
                    assert (
                        backup.execute(
                            "UPDATE public.backup_check SET name = 'changed'"
                        ).rowcount
                        == 1
                    )

                owner.execute(
                    sql.SQL("REVOKE {} ON public.backup_check FROM PUBLIC").format(
                        sql.SQL(privilege)
                    )
                )

            owner.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
            assert backup.execute(schema_check).fetchone() == (True,)
            owner.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")

            local_admin.execute("CREATE ROLE backup_check_writer")
            try:
                local_admin.execute(
                    "GRANT backup_check_writer TO volleyflow_backup WITH INHERIT TRUE"
                )
                owner.execute(
                    "GRANT DELETE ON public.backup_check TO backup_check_writer"
                )

                assert backup.execute(table_checks).fetchall() == [("backup_check",)]
            finally:
                owner.execute(
                    "REVOKE DELETE ON public.backup_check FROM backup_check_writer"
                )
                local_admin.execute("DROP ROLE backup_check_writer")


def _cli(url: str, *args: str) -> bytes:
    return subprocess.check_output(  # noqa: S603
        [sys.executable, *args],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url, "PYTHON_DOTENV_DISABLED": "1"},
        timeout=30,
    )


@pytest.mark.postgres
@pytest.mark.parametrize("key_options", [[], ["-pq=false"]], ids=["pq", "classic"])
def test_encrypted_backup_restores_every_table_in_scratch_database(
    local_admin: psycopg.Connection[TupleRow], tmp_path: Path, key_options: list[str]
) -> None:
    age, keygen = shutil.which("age"), shutil.which("age-keygen")
    if not age or not keygen:
        pytest.skip("Requires age and age-keygen with native post-quantum key support")
    identity = tmp_path / "identity.txt"
    subprocess.run(  # noqa: S603
        [keygen, *key_options, "-o", identity],
        check=True,
        capture_output=True,
        timeout=30,
    )
    recipient = subprocess.check_output(  # noqa: S603
        [keygen, "-y", identity], text=True, timeout=30
    ).strip()
    encrypted = tmp_path / "volleyflow-backup.json.age"
    plaintext = tmp_path / "restore.json"
    steps = _steps("backup")
    assert (
        _run_block(
            steps["Validate backup recipient"]["run"],
            f"BACKUP_AGE_RECIPIENT={shlex.quote(recipient)}",
        ).returncode
        == 0
    )

    with (
        _scratch_database(local_admin) as source,
        _scratch_database(local_admin) as target,
    ):
        _cli(_url(OWNER, source), "-m", "alembic", "upgrade", "head")
        _cli(_url(OWNER, target), "-m", "alembic", "upgrade", "head")
        with psycopg.connect(_url(OWNER, source)) as owner:
            owner.execute(
                "INSERT INTO clubs (name, created_at) VALUES ('Fixture club', now())"
            )
        with _configured_backup(local_admin, source):
            python = shlex.quote(Path(sys.executable).as_posix())
            script = shlex.quote((ROOT / "scripts/backup_db.py").as_posix())
            tools = f"""
RUNNER_TEMP="$PWD"
BACKUP_DATABASE_URL={shlex.quote(_url(BACKUP, source))}
BACKUP_AGE_RECIPIENT={shlex.quote(recipient)}
export PYTHON_DOTENV_DISABLED=1
uv() {{ {python} {script} "$5"; }}
"""

            result = _run_block(
                steps["Encrypt production backup"]["run"], tools, cwd=tmp_path
            )

            assert result.returncode == 0, result.stderr
            assert re.fullmatch(r"tables=\d+ encrypted_bytes=\d+\n", result.stdout)
            assert result.stderr == ""
            assert set(tmp_path.iterdir()) == {identity, encrypted}

        subprocess.run(  # noqa: S603
            [age, "--decrypt", "-i", identity, "-o", plaintext, encrypted],
            check=True,
            timeout=30,
        )
        _cli(_url(OWNER, target), "scripts/restore_db.py", str(plaintext), "--yes")

        assert (
            _cli(_url(OWNER, target), "scripts/backup_db.py", "--stdout")
            == plaintext.read_bytes()
        )
