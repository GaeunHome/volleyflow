"""The public demo: built from the app's own pages and backend, so what can
go wrong is a page the build no longer recognises, or a backend that needs
something a browser does not have.
"""

import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_demo  # noqa: E402


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    target = tmp_path_factory.mktemp("site") / "demo"
    build_demo.build(target)
    return target


def _pages(site: Path) -> dict[str, str]:
    return {
        p.name: p.read_text(encoding="utf-8") for p in (site / "app").glob("*.html")
    }


def test_every_page_runs_between_the_demos_two_scripts(site: Path) -> None:
    pages = _pages(site)

    assert {"member.html", "organizer.html", "profile.html"} <= set(pages)
    for name, page in pages.items():
        scripts = re.findall(r'<script src="([^"]+)"', page)
        assert scripts[0] == "../page-first.js", name
        assert scripts[-2] == "../page-last.js", name
        assert scripts[-1].startswith("js/pages/"), name


def test_no_page_reaches_line_or_the_real_api(site: Path) -> None:
    for name, page in _pages(site).items():
        assert "line-scdn" not in page, name
        assert "onrender" not in page, name

    members = site / "app" / "js" / "pages" / "organizer-members.js"
    assert "liff.line.me" not in members.read_text(encoding="utf-8")


def test_the_developers_screens_are_left_out(site: Path) -> None:
    assert not {"developer.html", "reports.html"} & set(_pages(site))


def test_a_page_the_build_does_not_recognise_is_refused() -> None:
    with pytest.raises(ValueError, match=r"odd\.html: expected one match"):
        build_demo.demo_page("<html></html>", "odd.html")


def test_only_an_earlier_build_is_replaced(site: Path, tmp_path: Path) -> None:
    kept = tmp_path / "notes.txt"
    kept.write_text("mine", encoding="utf-8")

    with pytest.raises(SystemExit, match="not an earlier build"):
        build_demo.build(tmp_path)

    assert kept.read_text(encoding="utf-8") == "mine"
    build_demo.build(site)
    assert (site / "backend.zip").is_file()


_VISIT = """
import json
from urllib.parse import quote

import server

server.seed("示範球隊")


def ask(method, path, name, body=None):
    headers = {
        "authorization": "Bearer dev:" + quote(name),
        "content-type": "application/json",
    }
    sent = None if body is None else json.dumps(body)
    status, _, text = server.handle(method, path, headers, sent)
    return status, json.loads(text) if text else None


def next_game():
    season = ask("GET", "/seasons/1", "周恆")[1]
    return next(g for g in season["games"] if g["date"] >= season["games"][6]["date"])


before = next_game()
leave = {"player_name": "林書妤", "game_id": before["id"]}
taken = ask("POST", "/absences", "林書妤", leave)
after = next_game()
server.reset()
print(json.dumps({
    "club": ask("GET", "/clubs", "周恆")[1][0]["name"],
    "before": before,
    "leave": taken,
    "after": after,
    "reset": next_game(),
    "unknown": ask("GET", "/seasons/999", "周恆"),
    "signed_out": server.handle("GET", "/clubs", {}, None)[0],
}))
"""


@pytest.fixture(scope="module")
def visit(site: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The demo's backend, unpacked and used the way the page uses it. In a
    process of its own, because it replaces how the server runs its work.
    """
    home = tmp_path_factory.mktemp("backend")
    with zipfile.ZipFile(site / "backend.zip") as archive:
        archive.extractall(home)
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _VISIT],
        cwd=home,
        env={**os.environ, "PYTHONPATH": str(home), "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result: dict[str, Any] = json.loads(done.stdout.splitlines()[-1])
    return result


def test_the_backend_answers_without_a_server(visit: dict[str, Any]) -> None:
    assert visit["club"] == "示範球隊"
    assert visit["signed_out"] == 401
    assert visit["unknown"] == [404, {"detail": "No season with id 999"}]


def test_the_next_game_is_past_no_change_deadline(visit: dict[str, Any]) -> None:
    days_away = date.fromisoformat(visit["before"]["date"]) - date.today()

    assert days_away.days >= 3


def test_a_leave_is_filled_from_the_queue_and_undone_by_the_reset(
    visit: dict[str, Any],
) -> None:
    status, absence = visit["leave"]

    assert status == 200
    assert absence["promoted_from_waitlist"] is not None
    assert visit["after"] != visit["before"]
    assert visit["reset"] == visit["before"]
