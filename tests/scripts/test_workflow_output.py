import ast
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy.engine import make_url

from volleyflow.api.error_reporting import report_unhandled_error
from volleyflow.db.models import Base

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


def _run_block(
    run: str, fake_tools: str, *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is required to execute GitHub Actions run blocks")
    return subprocess.run(  # noqa: S603
        [bash, "-e", "-o", "pipefail", "-s"],
        input=f"{fake_tools}\n{run}",
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        timeout=30,
    )


def test_backup_upload_requires_success_and_targets_only_ciphertext() -> None:
    source = (WORKFLOWS / "backup.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(source)
    assert set(workflow["on"]) == {"schedule", "workflow_dispatch"}
    assert workflow["on"]["schedule"][0]["cron"].split()[2:] == ["*", "*", "*"]
    assert set(workflow["jobs"]) == {"backup"}
    job = workflow["jobs"]["backup"]
    steps = job["steps"]
    (upload,) = [step for step in steps if "upload-artifact" in step.get("uses", "")]
    (encrypt,) = [step for step in steps if step.get("id") == "encrypt"]
    (validate,) = [
        step for step in steps if step.get("name") == "Validate backup recipient"
    ]
    assert steps.index(validate) < steps.index(encrypt) < steps.index(upload)
    assert "if" not in validate
    assert "if" not in encrypt
    assert not job.get("continue-on-error")
    assert all(not step.get("continue-on-error") for step in steps)
    assert upload["if"] == "${{ success() && steps.encrypt.outcome == 'success' }}"
    assert upload["with"]["path"] == "${{ runner.temp }}/volleyflow-backup.json.age"
    assert upload["with"]["retention-days"] == 30
    assert upload["with"]["if-no-files-found"] == "error"
    assert (
        validate["env"]["BACKUP_AGE_RECIPIENT"] == "${{ secrets.BACKUP_AGE_RECIPIENT }}"
    )
    assert (
        encrypt["env"]["BACKUP_AGE_RECIPIENT"] == "${{ secrets.BACKUP_AGE_RECIPIENT }}"
    )
    assert encrypt["env"]["BACKUP_DATABASE_URL"] == "${{ secrets.BACKUP_DATABASE_URL }}"
    assert encrypt["env"]["PYTHON_DOTENV_DISABLED"] == "1"
    assert "PRODUCTION_DATABASE_URL" not in source
    assert all(
        {"DATABASE_URL", "BACKUP_DATABASE_URL"}.isdisjoint(step.get("env", {}))
        for step in steps
        if step is not encrypt
    )


@pytest.mark.parametrize(
    "workflow", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.stem
)
def test_every_action_is_pinned_to_a_commit_with_its_version_noted(
    workflow: Path,
) -> None:
    # A tag can be moved to other code; a commit cannot. These steps run
    # beside the production credentials.
    used = re.findall(r"uses: *(.+)$", workflow.read_text(encoding="utf-8"), re.M)

    for action in used:
        assert re.fullmatch(r"[^@ ]+@[a-f0-9]{40} # v\d+\.\d+\.\d+", action), action


@pytest.mark.parametrize("checksum_status", [0, 1])
def test_backup_age_install_extracts_only_when_checksum_matches(
    tmp_path: Path, checksum_status: int
) -> None:
    tools = f"""
RUNNER_TEMP="$PWD"
GITHUB_PATH="$PWD/action-path"
curl() {{
    [[ "$6" == */v1.4.0/age-v1.4.0-linux-amd64.tar.gz ]]
}}
sha256sum() {{
    [[ "$*" == '--check --status' ]] || return 2
    read -r digest archive
    [[ "$digest" =~ ^[a-f0-9]{{64}}$ ]] || return 2
    [[ "$archive" == "$RUNNER_TEMP/age-v1.4.0-linux-amd64.tar.gz" ]] || return 2
    return {checksum_status}
}}
tar() {{ touch extracted; }}
"""
    result = _run_block(_steps("backup")["Install age"]["run"], tools, cwd=tmp_path)

    assert result.returncode == checksum_status
    assert (tmp_path / "extracted").exists() == (checksum_status == 0)
    assert (tmp_path / "action-path").exists() == (checksum_status == 0)
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    ("recipient", "age_called", "exit_code"),
    [
        ("", False, 1),
        ("--passphrase", False, 1),
        ("AGE-SECRET-KEY-FAKE", False, 1),
        ("age1invalidkey", True, 1),
        ("age1qpzr", True, 0),
        ("age1pq1qpzr", True, 0),
    ],
)
def test_backup_recipient_validation_fails_closed_for_invalid_keys(
    tmp_path: Path, recipient: str, age_called: bool, exit_code: int
) -> None:
    fake_age = f"""
BACKUP_AGE_RECIPIENT={shlex.quote(recipient)}
age() {{
    touch age-called
    echo 'fictional tool output'
    echo 'fictional tool diagnostic' >&2
    [[ "$#" == 2 && "$1" == --encrypt ]] &&
        [[ "$2" == "--recipient=$BACKUP_AGE_RECIPIENT" ]] &&
        [[ "$BACKUP_AGE_RECIPIENT" != age1invalidkey ]]
}}
"""
    step = _steps("backup")["Validate backup recipient"]
    result = _run_block(step["run"], fake_age, cwd=tmp_path)

    assert (tmp_path / "age-called").exists() == age_called
    assert result.returncode == exit_code
    assert result.stdout == ""
    expected = "BACKUP_AGE_RECIPIENT must contain a valid native age public key.\n"
    assert result.stderr == (expected if exit_code else "")


@pytest.mark.parametrize("sync_status", [0, 1])
def test_backup_dependency_install_keeps_tool_output_private(sync_status: int) -> None:
    fake_uv = f"""
uv() {{
    echo 'fictional tool output'
    echo 'fictional tool diagnostic' >&2
    return {sync_status}
}}
"""
    step = _steps("backup")["Install dependencies"]
    result = _run_block(step["run"], fake_uv)

    assert result.returncode == sync_status
    assert result.stdout == ""
    expected = "Backup dependency installation failed.\n" if sync_status else ""
    assert result.stderr == expected


def _run_backup_pipeline(
    tmp_path: Path,
    payload: str,
    *,
    database_url: str = "fictional-database-credential",
    dump_status: int = 0,
    age_status: int = 0,
    interrupt: str = "",
) -> subprocess.CompletedProcess[str]:
    python = shlex.quote(Path(sys.executable).as_posix())
    backup_script = shlex.quote((ROOT / "scripts" / "backup_db.py").as_posix())
    cancel = f'kill -{interrupt} "$main_pid"' if interrupt else ""
    fake_tools = f"""
RUNNER_TEMP="$PWD"
main_pid=$BASHPID
export DATABASE_URL=unrelated-database-credential
export BACKUP_DATABASE_URL={shlex.quote(database_url)}
BACKUP_AGE_RECIPIENT=age1qpzr
uv() {{
    [[ "$#" == 5 && "$1 $2 $3" == 'run --no-sync python' ]] || return 2
    [[ "$4" == scripts/backup_db.py ]] || return 2
    case "$5" in
        --stdout)
            touch dump-called
            [[ "$DATABASE_URL" == fictional-database-credential ]] || return 2
            printf '%s' {shlex.quote(payload)}
            echo "$DATABASE_URL fictional-player" >&2
            return {dump_status}
            ;;
        --validate-stream)
            {python} {backup_script} --validate-stream
            ;;
        *) return 2 ;;
    esac
}}
age() {{
    touch age-called
    [[ "$#" == 4 && "$1" == --encrypt && "$3" == --output ]] || return 2
    [[ "$2" == "--recipient=$BACKUP_AGE_RECIPIENT" ]] || return 2
    [[ "$4" == "$RUNNER_TEMP/volleyflow-backup.json.age" ]] || return 2
    [[ "$(cat)" == {shlex.quote(payload)} ]] || return 2
    printf '%s' 'fixture-ciphertext' > "$4"
    {cancel}
    echo 'fictional tool output'
    echo 'fictional tool diagnostic' >&2
    return {age_status}
}}
"""
    step = _steps("backup")["Encrypt production backup"]
    # The step enables pipefail itself, even without the runner's shell options.
    return _run_block(step["run"], f"set +o pipefail\n{fake_tools}", cwd=tmp_path)


@pytest.fixture
def backup_tables() -> dict[str, list[dict[str, str]]]:
    data: dict[str, list[dict[str, str]]] = {name: [] for name in Base.metadata.tables}
    data["players"] = [{"name": "fictional-player"}]
    return data


@pytest.mark.parametrize(
    ("dump_status", "age_status"), [(0, 0), (1, 0), (0, 1)], ids=["ok", "dump", "age"]
)
def test_backup_pipeline_publishes_only_on_success(
    tmp_path: Path,
    backup_tables: dict[str, list[dict[str, str]]],
    dump_status: int,
    age_status: int,
) -> None:
    result = _run_backup_pipeline(
        tmp_path,
        json.dumps(backup_tables),
        dump_status=dump_status,
        age_status=age_status,
    )

    error = "Production backup failed.\n" if dump_status or age_status else ""
    assert result.returncode == bool(error)
    assert result.stderr == error
    assert result.stdout == (
        "" if error else f"tables={len(backup_tables)} encrypted_bytes=18\n"
    )
    expected_files = {"dump-called", "age-called"}
    if not error:
        expected_files.add("volleyflow-backup.json.age")
    assert {path.name for path in tmp_path.iterdir()} == expected_files


def test_backup_without_database_secret_stops_before_dump(tmp_path: Path) -> None:
    result = _run_backup_pipeline(tmp_path, "{}", database_url="")

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "BACKUP_DATABASE_URL is not set.\n"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "shape",
    ["array", "empty", "partial", "missing", "extra", "non-list", "invalid-json"],
)
def test_backup_with_invalid_dump_stops_before_encryption(
    tmp_path: Path, backup_tables: dict[str, list[dict[str, str]]], shape: str
) -> None:
    if shape == "missing":
        backup_tables.pop("players")
    payload = {
        "array": "[]",
        "empty": "{}",
        "partial": '{"players": []}',
        "missing": json.dumps(backup_tables),
        "extra": json.dumps({**backup_tables, "other": []}),
        "non-list": json.dumps({**backup_tables, "players": {}}),
        "invalid-json": '{"players":',
    }[shape]

    result = _run_backup_pipeline(tmp_path, payload)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "Production backup failed.\n"
    assert {path.name for path in tmp_path.iterdir()} == {"dump-called"}


@pytest.mark.parametrize("interrupt", ["TERM", "KILL"])
def test_backup_cancellation_leaves_no_plaintext(
    tmp_path: Path, backup_tables: dict[str, list[dict[str, str]]], interrupt: str
) -> None:
    result = _run_backup_pipeline(
        tmp_path, json.dumps(backup_tables), interrupt=interrupt
    )

    assert result.returncode != 0
    assert result.stdout == ""
    files = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert files.pop("dump-called") == files.pop("age-called") == b""
    expected = {"volleyflow-backup.json.age": b"fixture-ciphertext"}
    assert files == (expected if interrupt == "KILL" else {})


def test_backup_cleanup_removes_ciphertext_even_after_failure(tmp_path: Path) -> None:
    step = _steps("backup")["Remove encrypted backup"]
    assert step["if"] == "${{ always() }}"
    encrypted = tmp_path / "volleyflow-backup.json.age"
    encrypted.touch()

    result = _run_block(step["run"], 'RUNNER_TEMP="$PWD"', cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert not encrypted.exists()
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize("api_base", [None, "https://api.club.example/v[1-2]/"])
def test_keep_warm_passes_the_api_path_to_curl_literally(api_base: str | None) -> None:
    step = _steps("keep-warm")["Ping /health"]
    fallback = re.fullmatch(
        r"\$\{\{ vars\.VOLLEYFLOW_API_BASE \|\| '([^']+)' \}\}",
        step["env"]["VOLLEYFLOW_API_BASE"],
    )
    assert fallback is not None
    configured = api_base or fallback[1]
    fake_curl = f"""
VOLLEYFLOW_API_BASE={shlex.quote(configured)}
curl() {{
    printf '%s\\n' "$@" >&2
    printf 200
}}
"""

    result = _run_block(step["run"], fake_curl)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "awake (HTTP 200) on attempt 1\n"
    args = result.stderr.splitlines()
    assert "--globoff" in args
    assert args[-2:] == ["--", f"{configured.rstrip('/')}/health"]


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
    step = _steps(workflow)[name]
    assert step["env"]["VOLLEYFLOW_APP_URL"] == "${{ vars.VOLLEYFLOW_APP_URL }}"
    fake_uv = "uv() { echo 'synthetic dependency startup error' >&2; return 2; }"

    result = _run_block(step["run"], fake_uv)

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
            "BACKUP_DATABASE_URL",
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
        "::add-mask::fixture",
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
        "uses": "actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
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
        "ask_to_join",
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


def test_only_the_listed_steps_hold_the_production_owner_credential() -> None:
    # Reading production needs only the read-only backup login. The owner
    # credential is for the migration and for the job that records which
    # notices it sent; any other step asking for it fails here.
    holders = sorted(
        (path.stem, name)
        for path in WORKFLOWS.glob("*.yml")
        for name, step in _steps(path.stem).items()
        if "secrets.PRODUCTION_DATABASE_URL" in json.dumps(step)
    )
    mentions = sum(
        path.read_text(encoding="utf-8").count("secrets.PRODUCTION_DATABASE_URL")
        for path in WORKFLOWS.glob("*.yml")
    )

    assert holders == [
        ("ci", "Migrate production"),
        ("deadline-notices", "Send deadline notices"),
    ]
    assert mentions == len(holders)


def test_deploy_names_the_commit_that_was_tested() -> None:
    fake_curl = """
RENDER_DEPLOY_HOOK_URL='https://deploy.invalid/hook?key=fictional'
GITHUB_SHA=0123456789abcdef0123456789abcdef01234567
curl() { printf '%s\\n' "$@" > requested; }
"""
    with tempfile.TemporaryDirectory() as folder:
        result = _run_block(
            _steps("ci")["Deploy to Render"]["run"], fake_curl, cwd=Path(folder)
        )
        requested = (Path(folder) / "requested").read_text(encoding="utf-8")

    assert result.returncode == 0, result.stderr
    assert requested.splitlines()[-1] == (
        "https://deploy.invalid/hook?key=fictional"
        "&ref=0123456789abcdef0123456789abcdef01234567"
    )


def test_pages_deploy_writes_the_build_into_the_line_the_scripts_check() -> None:
    # A cached page asks for its scripts by its own old stamps and is served
    # the current files, so only the build written into js/common/api.js can
    # tell it is stale. A renamed or reworded line would leave the check off
    # in every deploy; the step stops instead.
    run = _steps("deploy-pages")["Version the scripts and stylesheet"]["run"]
    api = (ROOT / "frontend" / "js" / "common" / "api.js").read_text(encoding="utf-8")
    checked_in = 'const SCRIPT_BUILD = "";'

    assert api.splitlines().count(checked_in) == 1
    assert f"s/^{checked_in}$/" in run
    assert re.search(r"if ! grep -qx 'const SCRIPT_BUILD = .*\n.*\n\s*exit 1", run)


def test_ci_runs_on_a_branch_wait_for_each_other_and_are_never_cut_short() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))

    assert workflow["concurrency"] == {
        "group": "ci-${{ github.ref }}",
        "cancel-in-progress": False,
    }
