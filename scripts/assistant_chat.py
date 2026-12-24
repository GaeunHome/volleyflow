"""A chat window for trying the assistant without LINE.

    uv run python scripts/assistant_chat.py
    uv run python scripts/assistant_chat.py --ollama http://127.0.0.1:11434

Then open http://127.0.0.1:5601. The club, its people and its database are
the public demo's, made afresh in a temporary folder and deleted at the
end; no other database is read or written. Everything but LINE itself is
the real thing: the same functions answer a message and a pressed button.

Without --ollama only the commands said on their own (請假, 報名 and so on)
can change anything.
"""

import argparse
import json
import os
import sys
import tempfile
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib import import_module
from pathlib import Path
from time import perf_counter
from typing import Any

from sqlalchemy import select

from volleyflow.db.models import PlayerRow

HERE = Path(__file__).resolve().parent
PORT = 5601
CLUB = "週二排球"
SECOND_CLUB = "砂潮球隊"


class Chat:
    """The demo's club, and a stand-in for LINE that keeps what is sent."""

    def __init__(self) -> None:
        # Loaded here, not at the top, because the demo's server takes over
        # DATABASE_URL as it loads.
        sys.path[:0] = [str(HERE), str(HERE.parent / "demo")]
        self._server = import_module("server")
        self._seed = import_module("seed_dev")
        self._engine = import_module("volleyflow.db.engine")
        self._webhook = import_module("volleyflow.api.line_webhook")

        self._server.seed(CLUB)
        self._start_second_club()
        self._sent: list[Any] = []
        vars(self._webhook)["reply_to_message"] = lambda _token, messages: (
            self._sent.extend(messages)
        )
        self._seasons = [
            self._get(f"/clubs/{club['id']}/seasons")[0]["id"]
            for club in self._get("/clubs")
        ]

    def _start_second_club(self) -> None:
        """A smaller club the same organizer plays in, a day later in the
        week, with the demo's drop-in as a fixed member.
        """
        call, organizer = self._seed.call, self._seed.ORGANIZER
        [first] = self._get("/clubs")
        [season] = self._get(f"/clubs/{first['id']}/seasons")
        dates = [
            date.fromisoformat(game["date"]) + timedelta(days=1)
            for game in self._get(f"/seasons/{season['id']}")["games"]
        ]
        club = call("POST", "/clubs", organizer, {"name": SECOND_CLUB})
        self._seed.join(club["id"], "阿凱")
        call(
            "POST",
            f"/clubs/{club['id']}/seasons",
            organizer,
            {
                "total_venue_cost": "14400",
                "game_dates": [day.isoformat() for day in dates],
                "member_names": [organizer, "阿凱", "小美", "大偉"],
                "capacity": 6,
                "minimum_roster": 4,
                "game_start_time": "19:00",
                "game_end_time": "21:00",
            },
        )

    def _get(self, path: str) -> Any:
        as_organizer = self._seed.token_for(self._seed.ORGANIZER)
        return json.loads(self._server.handle("GET", path, as_organizer, None)[2])

    def says(self, name: str, text: str) -> dict[str, Any]:
        return self._answers(self._webhook.answer, name, text)

    def presses(self, name: str, data: str) -> dict[str, Any]:
        return self._answers(self._webhook.press, name, data)

    def _answers(self, handle: Any, name: str, said: str) -> dict[str, Any]:
        self._sent.clear()
        start = perf_counter()
        handle(f"dev:{name}", "reply-token", said)
        return {
            "seconds": round(perf_counter() - start, 1),
            "replies": [
                {"text": sent} if isinstance(sent, str) else {"card": sent.contents}
                for sent in self._sent
            ],
            "games": self.games(),
        }

    def people(self) -> list[dict[str, str]]:
        """Everybody with an account, and the clubs whose season they are in."""
        seasons = [self._get(f"/seasons/{season}") for season in self._seasons]
        fixed = [{member["name"] for member in s["members"]} for s in seasons]
        with self._engine.get_session() as db:
            names = db.scalars(
                select(PlayerRow.name)
                .where(PlayerRow.line_user_id.is_not(None))
                .order_by(PlayerRow.id)
            ).all()
        return [
            {
                "name": name,
                "role": "、".join(
                    club
                    for club, members in zip((CLUB, SECOND_CLUB), fixed, strict=True)
                    if name in members
                ),
            }
            for name in names
        ]

    def games(self) -> list[dict[str, Any]]:
        """The next four games of either club, as the roster screen has them."""
        coming = [
            game
            for season in self._seasons
            for game in self._get(f"/seasons/{season}")["games"]
            if game["date"] >= date.today().isoformat()
        ]
        return [
            {
                "date": game["date"],
                "請假": [
                    a["player_name"]
                    + (f"（代打 {a['covered_by']}）" if a["covered_by"] else "")
                    for a in game["absences"]
                ],
                "臨打": [d["player_name"] for d in game["confirmed_drop_ins"]],
                "候補": [w["player_name"] for w in game["waitlist_entries"]],
            }
            for game in sorted(coming, key=lambda game: game["date"])[:4]
        ]


def serve(chat: Chat, port: int) -> None:
    page = (HERE / "assistant_chat.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/":
                self._send("text/html; charset=utf-8", page)
            elif self.path == "/club":
                self._json({"people": chat.people(), "games": chat.games()})
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/say":
                self._json(chat.says(asked["as"], asked["text"]))
            elif self.path == "/press":
                self._json(chat.presses(asked["as"], asked["data"]))
            else:
                self.send_error(404)

        def _json(self, body: Any) -> None:
            self._send("application/json", json.dumps(body).encode())

        def _send(self, kind: str, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            """Quiet: the messages are the reader's own."""

    print(f"http://127.0.0.1:{port}", flush=True)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--ollama", metavar="URL", help="ask a model running there")
    parser.add_argument("--model", help="which of its models")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if args.ollama:
        os.environ["VOLLEYFLOW_ASSISTANT_OLLAMA_URL"] = args.ollama
    if args.model:
        os.environ["VOLLEYFLOW_ASSISTANT_MODEL"] = args.model

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.chdir(folder)
        try:
            serve(Chat(), args.port)
        except KeyboardInterrupt:
            return 0
        finally:
            os.chdir(HERE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
