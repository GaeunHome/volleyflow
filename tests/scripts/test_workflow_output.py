import ast
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy.engine import make_url

from volleyflow.api.error_reporting import report_unhandled_error

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
MISSING_NOTICE_SUMMARY = "Notice command exited before emitting a delivery summary\n"


def _steps(workflow: str) -> dict[str, dict[str, Any]]:
    jobs = yaml.safe_load((WORKFLOWS / f"{workflow}.yml").read_text(encoding="utf-8"))[
        "jobs"
    ]
    return {
        step["name"]: step
        for job in jobs.values()
        for step in job["steps"]
        if "name" in step
    }


def _run_block(run: str, fake_tools: str) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is required to execute GitHub Actions run blocks")
    return subprocess.run(  # noqa: S603
        [bash, "-e", "-s"],
        input=f"{fake_tools}\n{run}",
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("workflow", "name"),
    [
        ("ci", "Migrate production"),
        ("ci", "Deploy to Render"),
        ("restore-drill", "Back up production"),
        ("restore-drill", "Restore the backup and dump it again"),
        ("docker", "Seed through the API"),
    ],
)
def test_workflow_tool_output_with_sensitive_data_stays_private(
    workflow: str, name: str
) -> None:
    step = _steps(workflow)[name]
    fake_tools = """
DATABASE_URL=fictional-database-credential
RENDER_DEPLOY_HOOK_URL=fictional-deploy-token
RUNNER_TEMP=.
fake_failure() {
    echo 'fictional-database-credential fictional-deploy-token'
    echo 'Veylo Ufictional-line-id fictional-invite-token' >&2
    return 1
}
uv() {
    if [[ "$*" == *restore_db.py* ]]; then
        echo 'Veylo Ufictional-line-id fictional-invite-token' >&2
        return 0
    fi
    fake_failure
}
curl() { fake_failure; }
docker() { fake_failure; }
"""
    if name == "Deploy to Render":
        assert step["env"]["RENDER_DEPLOY_HOOK_URL"] == (
            "${{ secrets.RENDER_DEPLOY_HOOK_URL }}"
        )
        assert "${{ secrets.RENDER_DEPLOY_HOOK_URL }}" not in step["run"]

    result = _run_block(step["run"], fake_tools)

    assert "fictional" not in result.stdout + result.stderr
    assert "Veylo" not in result.stdout + result.stderr
    assert result.returncode != 0
    assert "failed" in result.stderr


@pytest.mark.parametrize(
    ("workflow", "name"),
    [
        ("deadline-notices", "Send deadline notices"),
        ("reminders", "Send join request digests"),
    ],
)
@pytest.mark.parametrize(
    ("summary", "exit_code", "public_output"),
    [
        ("attempted=2 sent=1 failed=1", 0, "attempted=2 sent=1 failed=1\n"),
        ("attempted=1 sent=0 failed=1", 1, "attempted=1 sent=0 failed=1\n"),
        ("attempted=0 sent=0 failed=0", 0, "attempted=0 sent=0 failed=0\n"),
        (
            "attempted=0 sent=0 failed=0 error=RuntimeError",
            1,
            "attempted=0 sent=0 failed=0 error=RuntimeError\n",
        ),
        ("attempted=1 sent=1 failed=0 Ufictional-line-id", 1, MISSING_NOTICE_SUMMARY),
        (
            "attempted=0 sent=0 failed=0 error=RuntimeError: Ufictional-line-id",
            1,
            MISSING_NOTICE_SUMMARY,
        ),
    ],
)
def test_notice_workflow_displays_only_the_delivery_summary(
    workflow: str, name: str, summary: str, exit_code: int, public_output: str
) -> None:
    fake_uv = f"""
uv() {{
    echo 'fictional-database-credential'
    echo 'RuntimeError: Veylo Ufictional-line-id' >&2
    printf '%s\n' {shlex.quote(summary)}
    return {exit_code}
}}
"""

    result = _run_block(_steps(workflow)[name]["run"], fake_uv)

    assert result.returncode == exit_code
    assert result.stdout == public_output
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("workflow", "name"),
    [
        ("deadline-notices", "Send deadline notices"),
        ("reminders", "Send join request digests"),
    ],
)
def test_notice_command_start_failure_prints_only_the_fixed_diagnostic(
    workflow: str, name: str
) -> None:
    fake_uv = "uv() { echo 'synthetic dependency startup error' >&2; return 2; }"

    result = _run_block(_steps(workflow)[name]["run"], fake_uv)

    assert result.returncode == 2
    assert result.stdout == MISSING_NOTICE_SUMMARY
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("workflow", "name", "secret", "following", "password", "password_masks"),
    [
        (
            "ci",
            "Mask dev connection details",
            "DATABASE_URL",
            ("Migrate dev", "Postgres tests"),
            "fictional-%70assword",
            ("fictional-%2570assword", "fictional-password"),
        ),
        (
            "restore-drill",
            "Mask production connection details",
            "PRODUCTION_DATABASE_URL",
            ("Back up production",),
            "fictional-password",
            ("fictional-password",),
        ),
    ],
)
def test_database_connection_parts_are_masked_before_use(
    workflow: str,
    name: str,
    secret: str,
    following: tuple[str, ...],
    password: str,
    password_masks: tuple[str, ...],
) -> None:
    steps = _steps(workflow)
    step = steps[name]
    fake_python = (
        f"export DATABASE_URL=postgresql://fictional-user:{password}"
        "@fictional-host.invalid/fixture\n"
        f'python3() {{ {shlex.quote(Path(sys.executable).as_posix())} "$@"; }}'
    )

    result = _run_block(step["run"], fake_python)

    assert step["env"]["DATABASE_URL"] == f"${{{{ secrets.{secret} }}}}"
    step_order = list(steps)
    assert all(step_order.index(name) < step_order.index(other) for other in following)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        "::add-mask::fictional-host.invalid",
        "::add-mask::fictional-user",
        *(f"::add-mask::{part}" for part in password_masks),
        *(["::add-mask::fixture"] if workflow == "ci" else []),
    ]


def test_dev_migration_connection_error_masks_the_database_name() -> None:
    url = (
        "postgresql://fictional-user:fictional-pass@fictional-host.invalid/fictional-db"
    )
    steps = _steps("ci")
    python = shlex.quote(Path(sys.executable).as_posix())
    environment = f"export DATABASE_URL={shlex.quote(url)}\n"
    diagnostic = f'FATAL: database "{make_url(url).database}" does not exist'
    fake_uv = f"uv() {{ printf '%s\\n' {shlex.quote(diagnostic)} >&2; return 1; }}"

    masks = _run_block(
        steps["Mask dev connection details"]["run"],
        environment + f'python3() {{ {python} "$@"; }}',
    )
    migration = _run_block(
        steps["Migrate dev"]["run"],
        environment + fake_uv,
    )

    assert masks.returncode == 0, masks.stderr
    assert migration.returncode == 1
    published = migration.stderr
    for line in masks.stdout.splitlines():
        published = published.replace(line.removeprefix("::add-mask::"), "***")
    assert published.strip() == 'FATAL: database "***" does not exist'


@pytest.mark.parametrize(
    ("name", "commands", "exit_code"),
    [
        (
            "Migrate dev",
            ("run alembic current", "run alembic upgrade head", "run alembic current"),
            0,
        ),
        ("Postgres tests", ("run pytest -m postgres --durations=20",), 1),
    ],
)
def test_dev_database_steps_keep_full_tool_output(
    name: str, commands: tuple[str, ...], exit_code: int
) -> None:
    fake_uv = """
DATABASE_URL=postgresql://fictional-host.invalid/fixture
uv() {
    echo "output from: $*"
    echo "diagnostics from: $*" >&2
    if [[ "$*" == 'run pytest -m postgres --durations=20' ]]; then
        return 1
    fi
}
"""

    result = _run_block(_steps("ci")[name]["run"], fake_uv)

    assert result.returncode == exit_code
    assert result.stdout.splitlines() == [f"output from: {cmd}" for cmd in commands]
    assert result.stderr.splitlines() == [
        f"diagnostics from: {cmd}" for cmd in commands
    ]


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("Show service status on failure", "compose ps -a"),
        ("Logs on failure", "compose logs api db"),
    ],
)
def test_failed_docker_smoke_shows_container_diagnostics(
    name: str, command: str
) -> None:
    step = _steps("docker")[name]
    fake_docker = """
docker() {
    echo "stdout from: $*"
    echo "stderr from: $*" >&2
}
"""

    result = _run_block(step["run"], fake_docker)

    assert step["if"] == "failure()"
    assert result.returncode == 0
    assert result.stdout.strip() == f"stdout from: {command}"
    assert result.stderr.strip() == f"stderr from: {command}"


def test_docker_smoke_inputs_stay_synthetic_and_secret_free() -> None:
    source = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
    assert not re.search(r"\bsecrets\s*[.\[]", source, re.IGNORECASE)
    workflow = yaml.safe_load(source)
    job = workflow["jobs"]["compose"]
    assert set(workflow) == {"name", True, "permissions", "jobs"}
    assert set(job) == {"runs-on", "timeout-minutes", "steps"}
    assert job["runs-on"] == "ubuntu-latest"
    checkout, *steps = job["steps"]
    assert checkout == {
        "uses": "actions/checkout@v4",
        "with": {"persist-credentials": False},
    }
    assert all(set(step) <= {"name", "if", "run"} for step in steps)
    commands = [
        line.strip()
        for step in steps
        for line in step["run"].splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    probe = "test \"$(curl -s -o /dev/null -w '%{http_code}' http://localhost:"
    seed = "docker compose exec -T api python scripts/seed_dev.py"
    assert commands == [
        "docker compose up --build --detach --wait --wait-timeout 180",
        probe + '8000/health)" = 200',
        probe + '8000/clubs)" = 401',
        f"if ! {seed} > /dev/null 2>&1; then",
        'echo "Docker smoke test seed failed." >&2',
        "exit 1",
        "fi",
        probe + '5500/member.html)" = 200',
        "docker compose ps -a",
        "docker compose logs api db",
        "docker compose down --volumes",
    ]


def test_docker_smoke_stack_uses_only_local_fixture_sources() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    assert set(compose) == {"services", "volumes"}
    assert compose["volumes"] == {"db-data": None}
    assert set(compose["services"]) == {"db", "api", "web"}
    db, api, web = (compose["services"][service] for service in ("db", "api", "web"))
    assert set(db) == {"image", "environment", "volumes", "healthcheck"}
    assert set(api) == {
        "build",
        "environment",
        "command",
        "ports",
        "volumes",
        "depends_on",
        "healthcheck",
    }
    assert set(web) == {"image", "command", "ports", "volumes"}
    assert db["image"] == "postgres:17-alpine"
    assert db["environment"] == dict.fromkeys(
        ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"), "volleyflow"
    )
    assert db["volumes"] == ["db-data:/var/lib/postgresql/data"]
    assert api["build"] == "."
    assert api["environment"] == {
        "DATABASE_URL": "postgresql://volleyflow:volleyflow@db:5432/volleyflow",
        "VOLLEYFLOW_DEV_LOGIN": "1",
        "DEVELOPER_LINE_USER_ID": "dev:開發者",
        "INVITE_TOKEN_SECRET": "dev-local-secret",
    }
    assert api["volumes"] == ["./scripts:/app/scripts:ro"]
    assert api["command"] == (
        'sh -c "alembic upgrade head && '
        'exec uvicorn volleyflow.api.main:app --host 0.0.0.0 --port 8000"'
    )
    assert web["image"] == "python:3.12-slim"
    assert web["volumes"] == ["./frontend:/srv:ro"]
    assert web["command"] == "python -m http.server 5500 --directory /srv"
    assert db["healthcheck"]["test"] == ["CMD", "pg_isready", "-U", "volleyflow"]
    assert api["healthcheck"]["test"] == [
        "CMD",
        "python",
        "-c",
        "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')",
    ]

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert [
        line for line in dockerfile if line.startswith(("COPY ", "ADD ", "RUN "))
    ] == [
        "COPY --from=ghcr.io/astral-sh/uv:0.12.0 /uv /bin/uv",
        "COPY pyproject.toml uv.lock README.md ./",
        "RUN uv sync --locked --no-dev --no-install-project",
        "COPY src ./src",
        "COPY alembic ./alembic",
        "COPY alembic.ini ./",
        "RUN uv sync --locked --no-dev",
        "RUN useradd --create-home --uid 10001 app",
    ]
    assert {".env", ".env.*"} <= set(
        (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    )


def test_docker_smoke_seed_only_reads_the_local_api() -> None:
    seed = ast.parse((ROOT / "scripts/seed_dev.py").read_text(encoding="utf-8"))
    assert {
        ast.unparse(node)
        for node in ast.walk(seed)
        if isinstance(node, ast.Import | ast.ImportFrom)
    } == {
        "from __future__ import annotations",
        "import sys",
        "from datetime import date, timedelta",
        "from typing import Any",
        "from urllib.parse import quote",
        "import httpx",
    }
    assert [
        ast.unparse(node)
        for node in ast.walk(seed)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "API"
            for target in node.targets
        )
    ] == ["API = 'http://localhost:8000'"]
    assert {
        ast.unparse(node.func) for node in ast.walk(seed) if isinstance(node, ast.Call)
    } <= {
        "API.startswith",
        "SystemExit",
        "balances.get",
        "balances.get(by_name[name], {}).get",
        "call",
        "d.isoformat",
        "date.today",
        "float",
        "httpx.post",
        "httpx.request",
        "int",
        "join",
        "len",
        "main",
        "print",
        "quote",
        "range",
        "response.json",
        "sign_in",
        "start.weekday",
        "str",
        "sys.exit",
        "timedelta",
        "token_for",
        "tuesdays_from",
        "zip",
    }
    assert [
        ast.unparse(node.args[0 if node.func.attr == "post" else 1])
        for node in ast.walk(seed)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and ast.unparse(node.func) in {"httpx.post", "httpx.request"}
    ] == ["API + path", "API + '/players/identify'"]


def test_failed_docker_smoke_keeps_the_synthetic_exception_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    try:
        raise ValueError("fictional-person-name Ufictional-line-id")
    except ValueError as exc:
        report_unhandled_error("/smoke", exc)

    fake_docker = f"docker() {{ printf '%s\\n' {shlex.quote(caplog.text)}; }}"
    result = _run_block(_steps("docker")["Logs on failure"]["run"], fake_docker)

    assert result.returncode == 0, result.stderr
    assert "Traceback (most recent call last)" in result.stdout
    assert "ValueError: fictional-person-name Ufictional-line-id" in result.stdout
