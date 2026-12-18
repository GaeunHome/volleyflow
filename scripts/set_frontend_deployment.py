"""Set the public deployment addresses in a fork's source tree."""

import argparse
import json
import re
import subprocess
from collections import Counter
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

PRODUCTION_API_BASE = b"https://volleyflow.onrender.com"
PRODUCTION_API_HOST = PRODUCTION_API_BASE.removeprefix(b"https://")
PRODUCTION_MEMBER_LIFF_ID = b"2011156233-6CouG6VI"
PRODUCTION_LEDGER_LIFF_ID = b"2011156233-SWicoUre"
PRODUCTION_REPORT_LIFF_ID = b"2011156233-LiXoOfF4"
PRODUCTION_OFFICIAL_ACCOUNT_URL = b"https://line.me/R/ti/p/@363bopii"
PRODUCTION_PAGES_FIXTURE_HOST = b"marksu1104.github.io"

_MEMBER_PAGES = (
    "developer",
    "member",
    "organizer-ledger",
    "organizer-members",
    "organizer-settings",
    "organizer",
    "profile",
    "reports",
)
_PRECONNECT = b'rel="preconnect" href="'
_PRODUCTION_PRECONNECT = _PRECONNECT + PRODUCTION_API_BASE + b'"'
_BOOT_TEST = "tests/frontend/boot.test.js"
_SETTINGS_TEST = "tests/frontend/settings_page.test.js"
_SEASON_REQUEST_PATH = b"/clubs/4/seasons"
_SEASON_REQUEST_LITERAL = b'"' + _SEASON_REQUEST_PATH + b'"'
_FORK_PAGES_FIXTURE_HOST = b"pages.example"
_EXPECTED_LOCATIONS = {
    _PRODUCTION_PRECONNECT: tuple(
        f"frontend/{page}.html" for page in (*_MEMBER_PAGES, "ledger", "report")
    ),
    PRODUCTION_API_BASE: (
        "frontend/js/common/api.js",
        _BOOT_TEST,
        ".github/workflows/keep-warm.yml",
    ),
    PRODUCTION_API_HOST: ("tests/visual/readme_shots.js",),
    PRODUCTION_MEMBER_LIFF_ID: tuple(
        f"frontend/js/pages/{page}.js" for page in _MEMBER_PAGES
    ),
    PRODUCTION_LEDGER_LIFF_ID: ("frontend/js/pages/ledger.js",),
    PRODUCTION_REPORT_LIFF_ID: ("frontend/js/pages/report.js",),
    PRODUCTION_OFFICIAL_ACCOUNT_URL: (
        "frontend/js/common/clubs.js",
        "tests/frontend/todos.test.js",
    ),
    PRODUCTION_PAGES_FIXTURE_HOST: (_BOOT_TEST, _BOOT_TEST),
    _SEASON_REQUEST_LITERAL: (_SETTINGS_TEST,),
}
_SOURCES = ("frontend", "tests/frontend", ".github/workflows", "tests/visual")
_SHOTS = Path("tests/visual/shots")
_SOURCE_PATHSPECS = (*_SOURCES, f":(exclude){_SHOTS.as_posix()}")
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HTTPS_URL = re.compile(
    rf"https://(?:{_DNS_LABEL}\.)+{_DNS_LABEL}(?::[0-9]+)?(?:/[a-z0-9/_.-]*)?",
    re.ASCII | re.IGNORECASE,
)
_IPV4_ENDING = re.compile(r"[0-9]+|0x[0-9a-f]*")
_INVALID_URL = (
    "expected an HTTPS URL with a DNS host and a path using A-Z, a-z, 0-9, /, _, . or -"
)
_RECOVER_WRITES = (
    "Deployment files may be incomplete. Run `git checkout -- .` to restore them."
)


def _https_url(value: str) -> SplitResult:
    if not _HTTPS_URL.fullmatch(value):
        raise argparse.ArgumentTypeError(_INVALID_URL)
    url = urlsplit(value)
    host = url.hostname
    assert host is not None
    # Browsers interpret a host ending in an IPv4 number as an IP address.
    if len(host) > 253 or _IPV4_ENDING.fullmatch(host.rsplit(".", 1)[-1]):
        raise argparse.ArgumentTypeError(_INVALID_URL)
    try:
        port = url.port
    except ValueError as exc:
        raise argparse.ArgumentTypeError(_INVALID_URL) from exc
    if port == 0:
        raise argparse.ArgumentTypeError(_INVALID_URL)
    return url


def _api_base(value: str) -> SplitResult:
    url = _https_url(value)
    return url._replace(path=url.path.rstrip("/"))


def _liff_id(value: str) -> bytes:
    if not re.fullmatch(r"[0-9]+-[A-Za-z0-9]+", value):
        raise argparse.ArgumentTypeError("expected a LIFF ID in digits-alnum form")
    return value.encode()


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(  # noqa: S603
        ["git", "--no-optional-locks", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def _raise_scan_error(error: OSError) -> None:
    raise error


def _plan_rewrite(
    root: Path, replacements: dict[bytes, bytes], api: SplitResult
) -> dict[Path, tuple[bytes, int]]:
    if _git(root, "rev-parse", "--show-prefix").strip():
        raise ValueError("The script must be in the root of a fork's Git checkout.")
    if _git(
        root, "status", "--porcelain", "--untracked-files=all", "--", *_SOURCE_PATHSPECS
    ):
        raise ValueError("Deployment source paths must be clean in Git.")
    ignored = _git(
        root,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "-z",
        "--",
        *_SOURCE_PATHSPECS,
    )
    excluded = {root / _SHOTS} | {
        root / Path(name.decode(errors="surrogateescape"))
        for name in ignored.split(b"\0")
        if name
    }
    pattern = re.compile(b"|".join(map(re.escape, replacements)))
    upstream = re.compile(pattern.pattern, re.IGNORECASE)
    settings_pattern = re.compile(
        pattern.pattern + b"|" + re.escape(_SEASON_REQUEST_LITERAL)
    )
    missing = Counter(
        (root / name, literal)
        for literal, paths in _EXPECTED_LOCATIONS.items()
        for name in paths
    )
    season_request = _SEASON_REQUEST_LITERAL
    if api.path:
        # This test compares the request's pathname, which includes the base path.
        url = api.geturl() + _SEASON_REQUEST_PATH.decode()
        season_request = f"new URL({json.dumps(url)}).pathname".encode()
    settings_replacements = replacements | {_SEASON_REQUEST_LITERAL: season_request}
    changes: dict[Path, tuple[bytes, int]] = {}
    for source in _SOURCES:
        source_path = root / source
        if source_path in excluded:
            continue
        for directory, folders, files in source_path.walk(on_error=_raise_scan_error):
            folders[:] = [
                name
                for name in folders
                if name != ".git" and directory / name not in excluded
            ]
            for filename in files:
                path = directory / filename
                if (
                    filename == ".env"
                    or path in excluded
                    or path.is_symlink()
                    or not path.is_file()
                ):
                    continue
                original = path.read_bytes()
                file_pattern = pattern
                file_replacements = replacements
                if path == root / _SETTINGS_TEST:
                    file_pattern = settings_pattern
                    file_replacements = settings_replacements
                matches = Counter(
                    file_pattern.findall(original) if b"\0" not in original else []
                )
                for literal, count in matches.items():
                    missing[path, literal] -= count

                def replace(
                    match: re.Match[bytes],
                    values: dict[bytes, bytes] = file_replacements,
                ) -> bytes:
                    return values[match[0]]

                updated = file_pattern.sub(replace, original) if matches else original
                if upstream.search(updated):
                    name = path.relative_to(root).as_posix()
                    raise ValueError(
                        f"An upstream deployment address remains in {name}."
                    )
                if updated != original:
                    count = sum(
                        count
                        for literal, count in matches.items()
                        if literal != file_replacements[literal]
                    )
                    changes[path] = updated, count

    missing = +missing
    if missing:
        details = "\n".join(
            f"  {path.relative_to(root).as_posix()} missing {literal.decode()}"
            for path, literal in sorted(missing)
        )
        raise ValueError(f"Expected production literals are missing:\n{details}")

    return changes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-base", type=_api_base, required=True)
    parser.add_argument("--member-liff-id", type=_liff_id, required=True)
    parser.add_argument("--ledger-liff-id", type=_liff_id, required=True)
    parser.add_argument("--report-liff-id", type=_liff_id, required=True)
    parser.add_argument("--official-account-url", type=_https_url, required=True)
    args = parser.parse_args()

    api: SplitResult = args.api_base
    origin = api._replace(path="").geturl().encode()
    replacements = {
        _PRODUCTION_PRECONNECT: _PRECONNECT + origin + b'"',
        PRODUCTION_API_BASE: api.geturl().encode(),
        PRODUCTION_API_HOST: (api.hostname or "").encode(),
        PRODUCTION_MEMBER_LIFF_ID: args.member_liff_id,
        PRODUCTION_LEDGER_LIFF_ID: args.ledger_liff_id,
        PRODUCTION_REPORT_LIFF_ID: args.report_liff_id,
        PRODUCTION_OFFICIAL_ACCOUNT_URL: args.official_account_url.geturl().encode(),
        PRODUCTION_PAGES_FIXTURE_HOST: _FORK_PAGES_FIXTURE_HOST,
    }
    root = Path(__file__).resolve().parents[1]
    try:
        changes = sorted(_plan_rewrite(root, replacements, api).items())
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")

    try:
        for path, (updated, _) in changes:
            path.write_bytes(updated)
    except (OSError, KeyboardInterrupt):
        parser.exit(1, f"{parser.prog}: {_RECOVER_WRITES}\n")

    for path, (_, count) in changes:
        print(f"{path.relative_to(root).as_posix()}: {count} replacement(s)")


if __name__ == "__main__":
    main()
