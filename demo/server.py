"""Runs the real API inside the browser, for the public demo.

The page's requests arrive through `handle` instead of a network. There
are no threads in a browser's Python, so the parts FastAPI would hand to
a thread run in place; a request then never waits on anything, and one
step runs it from start to finish.
"""

import json
import os
import shutil
import sys
from collections.abc import Awaitable, Callable, Coroutine
from datetime import date, timedelta
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlsplit

import anyio.to_thread

_DATABASE = "demo.db"
_SEEDED = "seeded.db"

os.environ.update(
    DATABASE_URL=f"sqlite:///{_DATABASE}",
    VOLLEYFLOW_DEV_LOGIN="1",
)

# Settings come from the lines above; there is no .env to read.
_dotenv = ModuleType("dotenv")
_dotenv.load_dotenv = lambda *_args, **_kwargs: False  # type: ignore[attr-defined]
sys.modules.setdefault("dotenv", _dotenv)


async def _in_place(func: Callable[..., Any], *args: Any, **_options: Any) -> Any:
    return func(*args)


anyio.to_thread.run_sync = _in_place  # type: ignore[assignment]

from sqlalchemy import event  # noqa: E402

from volleyflow.api.main import app  # noqa: E402
from volleyflow.db.engine import get_engine  # noqa: E402
from volleyflow.db.models import Base  # noqa: E402

# Cross-origin headers and crash reports are for a real network.
app.user_middleware.clear()


@event.listens_for(get_engine(), "connect")
def _enforce_foreign_keys(connection: Any, _record: Any) -> None:
    connection.execute("PRAGMA foreign_keys=ON")


def _run(request: Coroutine[Any, Any, None]) -> None:
    try:
        request.send(None)
    except StopIteration:
        return
    request.close()
    raise RuntimeError("a request waited for something the browser cannot provide")


def handle(
    method: str, url: str, headers: dict[str, str], body: str | None
) -> tuple[int, str, str]:
    """Answers one request: the status, the content type and the text."""
    parts = urlsplit(url)
    answer: dict[str, Any] = {"status": 500, "type": "", "body": b""}

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": (body or "").encode()}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            answer["status"] = message["status"]
            answer["type"] = dict(message["headers"]).get(b"content-type", b"").decode()
        else:
            answer["body"] += message.get("body", b"")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": unquote(parts.path),
        "raw_path": parts.path.encode(),
        "query_string": parts.query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("demo", 0),
        "server": ("demo", 80),
    }
    asgi: Callable[..., Awaitable[None]] = app
    _run(asgi(scope, receive, send))  # type: ignore[arg-type]
    return answer["status"], answer["type"], answer["body"].decode()


def _request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    json: Any = None,
    timeout: float | None = None,
) -> SimpleNamespace:
    """httpx.request, as far as the seed script uses it."""
    del timeout
    sent = {"content-type": "application/json", **(headers or {})}
    status, _, text = handle(method, url, sent, _dumps(json) if json else None)
    return SimpleNamespace(
        status_code=status, text=text, content=text, json=lambda: _loads(text)
    )


_dumps = json.dumps
_loads = json.loads


def _weekly_around_today(start: date, count: int) -> list[date]:
    """Half the games past, and the next one days away rather than hours:
    past the change deadline a member can change nothing.
    """
    del start
    next_game = date.today() + timedelta(days=4)
    return [next_game + timedelta(weeks=i - count // 2) for i in range(count)]


def _finish_the_club() -> None:
    """What the demo shows beyond the seed: the organizer's gender, and
    somebody waiting for the next game, so that a leave taken is filled.
    """
    import seed_dev

    organizer = seed_dev.ORGANIZER
    club = seed_dev.call("GET", "/clubs", organizer)[0]
    season = seed_dev.call("GET", f"/clubs/{club['id']}/seasons", organizer)[0]
    detail = seed_dev.call("GET", f"/seasons/{season['id']}", organizer)

    me = next(m["id"] for m in detail["members"] if m["name"] == organizer)
    seed_dev.call("PUT", f"/players/{me}/gender", organizer, {"gender": "male"})

    today = date.today().isoformat()
    to_come = (game for game in detail["games"] if game["date"] >= today)
    next_game = min(to_come, key=lambda game: game["date"])
    seed_dev.call(
        "POST",
        f"/games/{next_game['id']}/drop-ins",
        "阿凱",
        {"people": [{"player_name": "阿凱", "gender": "male"}]},
    )


def seed(club_name: str) -> None:
    """Fills an empty database with the same club the seed script gives a
    developer, then keeps a copy to go back to.
    """
    import seed_dev

    Base.metadata.create_all(get_engine())
    seed_dev.CLUB_NAME = club_name
    seed_dev.tuesdays_from = _weekly_around_today
    seed_dev.httpx = SimpleNamespace(  # type: ignore[assignment, attr-defined]
        request=_request,
        post=lambda url, **options: _request("POST", url, **options),
    )
    seed_dev.main()
    _finish_the_club()
    get_engine().dispose()
    shutil.copyfile(_DATABASE, _SEEDED)


def reset() -> None:
    get_engine().dispose()
    shutil.copyfile(_SEEDED, _DATABASE)
