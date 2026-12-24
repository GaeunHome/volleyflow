"""Builds the public demo: the app's own pages and its own backend, put
together so both run in the visitor's browser.

    uv run python scripts/build_demo.py build/demo
    uv run python -m http.server 5600 --directory build/demo

The pages are the ones in frontend/ with LINE's script taken out and two
of the demo's put in; the backend is src/volleyflow as it is, zipped. The
demo therefore has no copy of any rule to fall out of step.
"""

import argparse
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The developer's own screens have nobody to show themselves to.
_LEFT_OUT = {"developer.html", "reports.html"}
_BACKEND = "server.py"
_ARCHIVE = "backend.zip"


def _replace_once(page: str, pattern: str, replacement: str, name: str) -> str:
    changed, count = re.subn(pattern, replacement, page, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"{name}: expected one match for {pattern!r}, found {count}")
    return changed


def demo_page(page: str, name: str) -> str:
    """One of the app's pages, talking to the demo instead of LINE and the
    real API.
    """
    page = _replace_once(page, r'^<script src="[^"]*line-scdn[^\n]*\n', "", name)
    page = _replace_once(
        page, r'^<link rel="preconnect"[^\n]*onrender[^\n]*\n', "", name
    )
    page = _replace_once(
        page,
        r'(<script src="js/common/format\.js)',
        r'<script src="../page-first.js"></script>\n\1',
        name,
    )
    return _replace_once(
        page,
        r'(<script src="js/pages/)',
        r'<script src="../page-last.js"></script>\n\1',
        name,
    )


def _replace_invite_address(script: Path) -> None:
    """An invite made in the demo must not lead into the real app."""
    source = script.read_text(encoding="utf-8")
    changed = _replace_once(
        source,
        r"https://liff\.line\.me/\$\{LIFF_ID\}",
        "https://example.com/",
        script.name,
    )
    script.write_text(changed, encoding="utf-8")


def build(target: Path) -> None:
    if target.exists():
        # Only ever an earlier build is thrown away.
        if any(target.iterdir()) and not (target / _ARCHIVE).is_file():
            raise SystemExit(f"{target} is not an earlier build of the demo")
        shutil.rmtree(target)
    shutil.copytree(
        ROOT / "demo", target, ignore=shutil.ignore_patterns("*.py", "__pycache__")
    )
    app = target / "app"
    shutil.copytree(
        ROOT / "frontend", app, ignore=shutil.ignore_patterns("*.html", "shared.js")
    )
    for path in sorted((ROOT / "frontend").glob("*.html")):
        if path.name in _LEFT_OUT or path.name == "index.html":
            continue
        page = path.read_text(encoding="utf-8")
        (app / path.name).write_text(demo_page(page, path.name), encoding="utf-8")
    _replace_invite_address(app / "js" / "pages" / "organizer-members.js")

    with zipfile.ZipFile(
        target / _ARCHIVE, "w", zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        source = ROOT / "src"
        for path in sorted((source / "volleyflow").rglob("*.py")):
            archive.write(path, path.relative_to(source).as_posix())
        archive.write(ROOT / "demo" / _BACKEND, _BACKEND)
        archive.write(ROOT / "scripts" / "seed_dev.py", "seed_dev.py")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("target", type=Path, help="replaced if it exists")
    build(parser.parse_args().target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
