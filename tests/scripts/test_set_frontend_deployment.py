import os
import re
import runpy
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path("scripts/set_frontend_deployment.py")
AUDIT_SOURCE = Path("src/volleyflow/api/routes/_audit.py")
SETTINGS_TEST = "tests/frontend/settings_page.test.js"
SOURCE_DIRS = ("frontend", "tests/frontend", ".github/workflows", "tests/visual")
KEEP_WARM = ".github/workflows/keep-warm.yml"
SAMPLE_PAGE = "frontend/developer.html"
PRODUCTION_API = "https://volleyflow.onrender.com"
STORAGE_TEST = ROOT / "tests/scripts/frontend_storage_baseline.test.cjs"
FORK_SETTINGS = {
    "--api-base": "https://api.club.example/volleyflow/",
    "--member-liff-id": "1234567890-Member12",
    "--ledger-liff-id": "1234567890-Ledger34",
    "--report-liff-id": "1234567890-Report56",
    "--official-account-url": "https://lin.ee/clubExample",
}
PRODUCTION_ADDRESSES = (
    b"volleyflow.onrender.com",
    b"2011156233-6CouG6VI",
    b"2011156233-SWicoUre",
    b"2011156233-LiXoOfF4",
    b"https://line.me/R/ti/p/@363bopii",
    b"marksu1104.github.io",
)
NODE = shutil.which("node")
needs_production_sources = pytest.mark.skipif(
    (ROOT / "tests/frontend/boot.test.js").read_bytes().count(b'"pages.example"') == 2,
    reason="the deployment script has already configured this fork",
)


@pytest.fixture
def fork_tree(tmp_path: Path) -> Path:
    tracked = _git(ROOT, "ls-files", "--", *SOURCE_DIRS).decode().splitlines()
    for name in [*tracked, SCRIPT, AUDIT_SOURCE, ".gitignore"]:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    _git(tmp_path, "init", "--quiet", "--template=")
    _git(tmp_path, "config", "core.autocrlf", "false")
    _git(tmp_path, "config", "core.hooksPath", ".git/hooks")
    _checkpoint(tmp_path)
    return tmp_path


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=root)  # noqa: S603, S607


def _checkpoint(root: Path) -> None:
    _git(root, "add", "--all")
    _git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "commit",
        "--quiet",
        "--no-gpg-sign",
        "-m",
        "Fixture sources",
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for source in SOURCE_DIRS
        for path in (root / source).rglob("*")
        if path.is_file()
    }


def _run_script(root: Path, **overrides: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), *_cli_args(overrides)],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _cli_args(overrides: dict[str, str]) -> list[str]:
    return [arg for pair in (FORK_SETTINGS | overrides).items() for arg in pair]


@pytest.mark.skipif(NODE is None, reason="Node.js is required to run the copied tests")
@needs_production_sources
def test_fork_settings_replace_production_addresses_and_pass_node_tests(
    fork_tree: Path,
) -> None:
    assert NODE is not None
    extra = fork_tree / "tests/visual/probes/health.txt"
    extra.parent.mkdir()
    extra.write_bytes(b"https://volleyflow.onrender.com/health\r\n" * 2)
    _checkpoint(fork_tree)
    before = _snapshot(fork_tree)

    result = _run_script(fork_tree)

    assert result.returncode == 0, result.stderr
    after = _snapshot(fork_tree)
    for path, data in after.items():
        assert not any(literal in data for literal in PRODUCTION_ADDRESSES), path
    assert result.stdout.splitlines() == [
        f"{path}: {count} replacement(s)"
        for path, data in sorted(before.items())
        if (
            count := sum(data.count(literal) for literal in PRODUCTION_ADDRESSES)
            + (path == SETTINGS_TEST)
        )
    ]
    assert after["tests/visual/probes/health.txt"] == (
        b"https://api.club.example/volleyflow/health\r\n" * 2
    )
    assert b"MAP api.club.example ~NOTFOUND" in after["tests/visual/readme_shots.js"]
    assert (
        b'rel="preconnect" href="https://api.club.example"'
        in after["frontend/member.html"]
    )
    assert (
        b"https://api.club.example/volleyflow"
        in after[".github/workflows/keep-warm.yml"]
    )
    assert b"1234567890-Member12" in after["frontend/js/pages/member.js"]
    assert b"1234567890-Ledger34" in after["frontend/js/pages/ledger.js"]
    assert b"1234567890-Report56" in after["frontend/js/pages/report.js"]
    test_paths = sorted((fork_tree / "tests/frontend").glob("*.test.js"))
    node = subprocess.run(  # noqa: S603
        [NODE, "--test", *map(str, test_paths), str(STORAGE_TEST)],
        cwd=fork_tree,
        env=os.environ | {"VOLLEYFLOW_FORK_FRONTEND": str(fork_tree / "frontend")},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert node.returncode == 0, node.stdout + node.stderr


@needs_production_sources
@pytest.mark.parametrize(
    ("path", "literal", "replacement"),
    [
        ("frontend/js/pages/profile.js", b"2011156233-6CouG6VI", b"1111111111-Old"),
        ("tests/frontend/boot.test.js", b"marksu1104.github.io", b"other.example"),
    ],
)
def test_missing_literal_refuses_to_change_any_file(
    fork_tree: Path, path: str, literal: bytes, replacement: bytes
) -> None:
    page = fork_tree / path
    page.write_bytes(page.read_bytes().replace(literal, replacement, 1))
    _checkpoint(fork_tree)
    before = _snapshot(fork_tree)

    result = _run_script(fork_tree)

    assert result.returncode != 0
    assert f"{path} missing" in result.stderr
    assert _snapshot(fork_tree) == before


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--api-base", "http://api.club.example"),
        ("--api-base", "https://"),
        ("--api-base", "https://api.club.example/?mode=fixture"),
        ("--api-base", "https://api.club.example/v[1-2]"),
        ("--api-base", "https://api.club.example/v{one,two}"),
        ("--api-base", "https://api.club.example_bad"),
        ("--api-base", "https://api/fixture"),
        ("--api-base", "https://user:password@api.club.example/fixture"),
        ("--member-liff-id", "member-123"),
        ("--ledger-liff-id", "1234567890-"),
        ("--report-liff-id", "1234567890-fixture_id"),
        ("--official-account-url", "line.me/fixture"),
        ("--official-account-url", "https://line.me/R/ti/p/@clubexample"),
        ("--official-account-url", "https://lin.ee/clubExample?"),
        ("--official-account-url", "https://lin.ee/clubExample#"),
    ],
)
def test_malformed_input_refuses_to_change_any_file(
    fork_tree: Path, option: str, value: str
) -> None:
    before = _snapshot(fork_tree)

    result = _run_script(fork_tree, **{option: value})

    assert result.returncode != 0
    assert option in result.stderr
    assert _snapshot(fork_tree) == before


@needs_production_sources
@pytest.mark.parametrize(
    ("option", "upstream"),
    [
        ("--api-base", PRODUCTION_API),
        ("--api-base", PRODUCTION_API + "/"),
        ("--api-base", PRODUCTION_API.upper() + "/"),
        ("--member-liff-id", "2011156233-6CouG6VI"),
    ],
)
def test_upstream_fork_setting_refuses_to_change_any_file(
    fork_tree: Path, option: str, upstream: str
) -> None:
    before = _snapshot(fork_tree)

    result = _run_script(fork_tree, **{option: upstream})

    assert result.returncode != 0
    assert "An upstream deployment address remains" in result.stderr
    assert _snapshot(fork_tree) == before


@pytest.mark.parametrize("option", ["--api-base", "--official-account-url"])
@pytest.mark.parametrize(
    "host", ["api%zz.example", "api.example.123", "api.example.0x1a", "127.0.0.1"]
)
def test_malformed_hostname_refuses_to_change_any_file(
    fork_tree: Path, option: str, host: str
) -> None:
    before = _snapshot(fork_tree)

    result = _run_script(fork_tree, **{option: f"https://{host}"})

    assert result.returncode != 0
    assert option in result.stderr
    assert _snapshot(fork_tree) == before


@needs_production_sources
@pytest.mark.parametrize("state", ["unstaged", "staged", "untracked"])
def test_pending_source_changes_refuse_to_change_any_file(
    fork_tree: Path, state: str
) -> None:
    path = fork_tree / ("frontend/extra.html" if state == "untracked" else SAMPLE_PAGE)
    with path.open("ab") as page:
        page.write(b"\n<!-- Source change -->\n")
    if state == "staged":
        _git(fork_tree, "add", str(path))
    before = _snapshot(fork_tree)

    result = _run_script(fork_tree)

    assert result.returncode != 0
    assert "must be clean in Git" in result.stderr
    assert _snapshot(fork_tree) == before


@needs_production_sources
@pytest.mark.parametrize("failure", [PermissionError, KeyboardInterrupt])
def test_incomplete_write_reports_git_recovery(
    fork_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: type[BaseException],
) -> None:
    main = runpy.run_path(str(fork_tree / SCRIPT))["main"]
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_cli_args({})])
    before = _snapshot(fork_tree)
    write_bytes = Path.write_bytes

    def fail_at_second_file(path: Path, data: bytes) -> int:
        if path == fork_tree / SAMPLE_PAGE:
            raise failure("fixture write error")
        return write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_at_second_file)

    with pytest.raises(SystemExit) as exit_info:
        main()

    assert exit_info.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == (
        "set_frontend_deployment.py: Deployment files may be incomplete. "
        "Run `git checkout -- .` to restore them.\n"
    )
    after = _snapshot(fork_tree)
    assert [name for name in before if before[name] != after[name]] == [KEEP_WARM]
    _git(fork_tree, "checkout", "--", ".")
    assert _snapshot(fork_tree) == before


@needs_production_sources
def test_unreadable_source_directory_refuses_to_change_any_file(
    fork_tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    extra = fork_tree / "frontend/probes"
    extra.mkdir()
    (extra / "page.html").write_bytes(f"{PRODUCTION_API}/health\n".encode())
    _checkpoint(fork_tree)
    before = _snapshot(fork_tree)
    main = runpy.run_path(str(fork_tree / SCRIPT))["main"]
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_cli_args({})])
    scandir = os.scandir

    def refuse_directory(path: Path) -> Iterator[os.DirEntry[str]]:
        if path == extra:
            raise PermissionError("fixture scan error")
        return scandir(path)

    with monkeypatch.context() as scan:
        scan.setattr(os, "scandir", refuse_directory)
        with pytest.raises(SystemExit) as exit_info:
            main()

    assert exit_info.value.code == 1
    assert "fixture scan error" in capsys.readouterr().err
    assert _snapshot(fork_tree) == before


@needs_production_sources
def test_git_ignored_paths_and_shots_keep_original_bytes(
    fork_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (fork_tree / ".gitignore").open("ab") as rules:
        rules.write(b"\n!tests/visual/shots/\n/frontend/local/\n/frontend/local.txt\n")
    shots = fork_tree / "tests/visual/shots"
    shots.mkdir()
    record = shots / "health.md"
    record.write_bytes(b"Health record\n")
    _checkpoint(fork_tree)
    ignored = fork_tree / "frontend/local"
    ignored.mkdir()
    before = f"Health address {PRODUCTION_API}/health\n".encode()
    paths = (record, ignored / "health.txt", fork_tree / "frontend/local.txt")
    for path in paths:
        path.write_bytes(before)
    main = runpy.run_path(str(fork_tree / SCRIPT))["main"]
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *_cli_args({})])
    scandir = os.scandir
    read_bytes = Path.read_bytes

    def refuse_excluded_directories(path: Path) -> Iterator[os.DirEntry[str]]:
        assert path not in (shots, ignored)
        return scandir(path)

    def refuse_excluded_files(path: Path) -> bytes:
        assert path not in paths
        return read_bytes(path)

    with monkeypatch.context() as scan:
        scan.setattr(os, "scandir", refuse_excluded_directories)
        scan.setattr(Path, "read_bytes", refuse_excluded_files)
        main()

    assert all(path.read_bytes() == before for path in paths)
    assert (
        b"https://api.club.example/volleyflow" in (fork_tree / KEEP_WARM).read_bytes()
    )


@needs_production_sources
def test_frontend_and_its_tests_match_main_byte_for_byte() -> None:
    main_ref = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", "refs/heads/main"],  # noqa: S607
        cwd=ROOT,
        check=False,
    )
    if main_ref.returncode == 1:
        pytest.skip("The local checkout has no main branch")
    assert main_ref.returncode == 0

    dirs = ("frontend", "tests/frontend")
    paths = _git(ROOT, "ls-tree", "-r", "--name-only", "main", "--", *dirs)

    assert paths == _git(ROOT, "ls-files", "--", *dirs)
    for path in paths.decode().splitlines():
        assert (ROOT / path).read_bytes() == _git(
            ROOT, "cat-file", "--filters", f"main:{path}"
        ), path


@needs_production_sources
def test_frontend_deployment_literals_are_known_to_the_script() -> None:
    script = runpy.run_path(str(ROOT / SCRIPT))
    known = {value for name, value in script.items() if name.startswith("PRODUCTION_")}
    shared_urls = (
        b"https://fonts.googleapis.com/css2?",
        b"https://static.line-scdn.net/liff/edge/2/sdk.js",
        b"https://liff.line.me/",
    )
    urls = re.compile(rb"""https://[^\s"'<>$`]+""")
    liff_ids = re.compile(rb"\b[0-9]{7,}-[A-Za-z0-9]+\b")

    unknown = {
        (path.relative_to(ROOT).as_posix(), literal)
        for path in (ROOT / "frontend").rglob("*")
        if path.is_file()
        if (source := path.read_bytes())
        for literal in urls.findall(source) + liff_ids.findall(source)
        if literal not in known and not literal.startswith(shared_urls)
    }

    assert not unknown
