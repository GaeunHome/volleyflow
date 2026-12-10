"""Nobody outside a club can read or change anything in it.

A club is the tenant boundary, so this is the property the
whole multi-club design rests on. Most tests check one route at a time;
this one sends every route in the API, aimed at one club's data, as three
different kinds of outsider — and checks two things for each:

  * the request is refused (401, 403 or 404), and the refusal carries none
    of the club's own words back;
  * afterwards the club is exactly as it was. A request that answers "no"
    but changed something on the way is the failure worth catching, and
    only comparing the whole club before and after can see it.

Written 2026-09-15, before the app was opened to clubs other than the
developer's own.
"""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.api.factories import auth_headers, create_club, identify, start_season
from volleyflow.api.invites import invite_token
from volleyflow.api.main import app
from volleyflow.db.models import AuditEventRow, LedgerEntryRow

# Words that exist only inside club A. None may appear in anything an
# outsider is sent back.
SECRETS = ["甲隊祕密", "祕密會員", "祕密臨打", "祕密候補"]
FUTURE = "2031-01-07"
REFUSED = (401, 403, 404)


def _club_a(client: TestClient) -> dict[str, Any]:
    """A club with one of everything in it: members, a game, an absence, a
    confirmed drop-in, a queue, and the season fees on the ledger."""
    club = create_club(client, name="甲隊祕密")
    season = start_season(
        client,
        club_id=club["id"],
        organizer_token=club["organizer_token"],
        member_names=["祕密會員", "另一位"],
        capacity=3,
        game_dates=[FUTURE],
    )
    game = season["games"][0]["id"]
    member = next(
        m
        for m in client.get(f"/seasons/{season['id']}").json()["members"]
        if m["name"] == "祕密會員"
    )
    absence = client.post(
        "/absences", json={"player_name": "祕密會員", "game_id": game}
    ).json()
    drop_in = client.post(
        "/drop-ins", json={"player_name": "祕密臨打", "game_id": game}
    ).json()
    client.post("/drop-ins", json={"player_name": "祕密臨打二", "game_id": game})
    queued = client.post(
        "/drop-ins", json={"player_name": "祕密候補", "game_id": game}
    ).json()
    assert drop_in["status"] == "confirmed", drop_in
    assert queued["status"] == "waitlisted", queued
    payment = client.post(
        f"/clubs/{club['id']}/players/{member['id']}/payments", json={"amount": "100"}
    ).json()
    return {
        "club": club["id"],
        "season": season["id"],
        "game": game,
        "member": member["id"],
        "absence": absence["id"],
        "drop_in": drop_in["id"],
        "entry": queued["id"],
        "organizer": club["organizer_token"],
        "payment": payment["id"],
    }


def _attempts(a: dict[str, Any], stranger_id: int) -> list[tuple[str, str, Any]]:
    """Every route that can name club A's data, with a body that would be
    accepted from somebody entitled to send it — so a refusal is about who
    is asking, never about a malformed request.

    Joining is last on purpose: if it were let through, everything after it
    would be asked as a member, and the results would say nothing about
    outsiders.
    """
    c, s, g, m = a["club"], a["season"], a["game"], a["member"]
    return [
        ("GET", f"/clubs/{c}", None),
        ("PATCH", f"/clubs/{c}", {"name": "外人改名"}),
        ("GET", f"/clubs/{c}/invite", None),
        ("GET", f"/clubs/{c}/my-guests", None),
        ("GET", f"/clubs/{c}/members", None),
        ("GET", f"/clubs/{c}/join-requests", None),
        ("POST", f"/clubs/{c}/members/{m}/approve", {"as_fixed": True}),
        ("GET", f"/clubs/{c}/seasons", None),
        ("GET", f"/clubs/{c}/balances?season_id={s}", None),
        ("GET", f"/clubs/{c}/players/{m}/ledger", None),
        ("GET", f"/players/{m}/clubs", None),
        ("GET", f"/seasons/{s}", None),
        ("GET", f"/seasons/{s}/join-pool", None),
        ("GET", f"/seasons/{s}/settlement", None),
        ("POST", "/absences", {"player_name": "另一位", "game_id": g}),
        ("POST", f"/absences/{a['absence']}/cancel", {}),
        (
            "PUT",
            f"/absences/{a['absence']}/substitute",
            {"player_name": "外人找的人", "gender": "male"},
        ),
        ("POST", "/drop-ins", {"player_name": "外人自己", "game_id": g}),
        (
            "POST",
            f"/games/{g}/drop-ins",
            {"people": [{"player_name": "外人朋友", "gender": "male"}]},
        ),
        ("POST", f"/waitlist/{a['entry']}/cancel", {}),
        ("POST", f"/waitlist/{a['entry']}/promote", {}),
        ("POST", f"/drop-ins/{a['drop_in']}/cancel", {}),
        ("POST", f"/clubs/{c}/players/{m}/link", {"line_player_id": stranger_id}),
        ("POST", f"/ledger-entries/{a['payment']}/reverse", {}),
        ("POST", f"/clubs/{c}/players/{m}/merge", {"duplicate_id": stranger_id}),
        ("PUT", f"/clubs/{c}/members/me/intent", {"wants_fixed_membership": True}),
        ("DELETE", f"/clubs/{c}/members/{m}", None),
        ("POST", f"/games/{g}/cancel", {"refunded": True}),
        ("PUT", f"/games/{g}/air-conditioning", {"air_conditioned": True}),
        (
            "POST",
            f"/clubs/{c}/players/{m}/payments",
            {"amount": "100", "season_id": s},
        ),
        ("PUT", f"/players/{m}/gender", {"gender": "male"}),
        ("PUT", f"/players/{m}/name", {"name": "被外人改名"}),
        ("PATCH", f"/seasons/{s}", {"capacity": 9}),
        ("POST", f"/seasons/{s}/members", {"player_name": "外人"}),
        ("DELETE", f"/seasons/{s}/members/{m}", None),
        ("POST", f"/seasons/{s}/settle", {}),
        (
            "POST",
            f"/clubs/{c}/seasons",
            {
                "total_venue_cost": "1000",
                "game_dates": [FUTURE],
                "member_names": ["外人"],
                "capacity": 5,
            },
        ),
        ("POST", f"/clubs/{c}/guests", {"name": "外人帶的人"}),
        ("PATCH", f"/games/{g}", {"location": "外人改的場地"}),
        ("PUT", f"/seasons/{s}/air-conditioned-dates", {"dates": [FUTURE]}),
        ("POST", f"/seasons/{s}/air-conditioned-dates/preview", {"dates": [FUTURE]}),
        ("GET", f"/seasons/{s}/fee-notice", None),
        ("POST", f"/seasons/{s}/fee-notice", {}),
        ("POST", f"/seasons/{s}/unsettle", {}),
        ("DELETE", f"/seasons/{s}", None),
        ("DELETE", f"/clubs/{c}", None),
        # A forged token: an outsider has no link to give.
        ("POST", f"/clubs/{c}/join", {"invite": f"{c}.00000000000000000000"}),
    ]


def _snapshot(client: TestClient, a: dict[str, Any]) -> Any:
    """Everything about club A its own organizer can see."""
    h = auth_headers(a["organizer"])
    return (
        client.get(f"/seasons/{a['season']}", headers=h).json(),
        client.get(
            f"/clubs/{a['club']}/balances?season_id={a['season']}", headers=h
        ).json(),
        client.get(f"/clubs/{a['club']}/members", headers=h).json(),
        client.get(f"/clubs/{a['club']}/seasons", headers=h).json(),
    )


def _let_through(
    client: TestClient, a: dict[str, Any], headers: dict[str, str], stranger_id: int
) -> list[str]:
    """Every request that got past, and every one that changed club A —
    whatever it answered. A snapshot after each request is what pins a
    change on the request that made it, rather than only reporting at the
    end that something, somewhere, did."""
    problems = []
    before = _snapshot(client, a)
    for method, path, body in _attempts(a, stranger_id):
        r = client.request(method, path, json=body, headers=headers)
        leaked = [word for word in SECRETS if word in r.text]
        after = _snapshot(client, a)
        changed = after != before
        if r.status_code not in REFUSED or leaked or changed:
            problems.append(
                f"{method} {path} -> {r.status_code}"
                + (f" LEAKS {leaked}" if leaked else "")
                + (" CHANGED CLUB A" if changed else "")
                + f"  {r.text[:90]}"
            )
        before = after
    return problems


def test_another_clubs_organizer_can_neither_read_nor_change_it(
    client: TestClient,
) -> None:
    # The strongest outsider there is: signed in, and an organizer — just
    # of a different club.
    a = _club_a(client)
    stranger = identify(client, "外人")
    client.post(
        "/clubs", json={"name": "乙隊"}, headers=auth_headers(stranger["token"])
    )
    before = _snapshot(client, a)

    problems = _let_through(client, a, auth_headers(stranger["token"]), stranger["id"])

    assert not problems, "let through:\n  " + "\n  ".join(problems)
    assert _snapshot(client, a) == before, "club A was changed by somebody outside it"


def test_nobody_signed_in_can_touch_it_at_all(client: TestClient) -> None:
    a = _club_a(client)
    before = _snapshot(client, a)

    problems = _let_through(client, a, {"Authorization": ""}, stranger_id=999_999)

    assert not problems, "let through:\n  " + "\n  ".join(problems)
    assert _snapshot(client, a) == before


def test_the_developer_may_run_any_club(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The back office can see everything and step in when needed, so the
    developer passes every organizer check (_runs_club) — and only the
    developer: the one LINE id in DEVELOPER_LINE_USER_ID, never a role
    anybody can be given through the app."""
    a = _club_a(client)
    dev = identify(client, "Developer")
    monkeypatch.setenv("DEVELOPER_LINE_USER_ID", dev["token"])
    h = auth_headers(dev["token"])

    seen = client.get(f"/seasons/{a['season']}", headers=h)
    listed = client.get("/clubs", headers=h).json()
    renamed = client.patch(f"/clubs/{a['club']}", json={"name": "甲隊改名"}, headers=h)

    assert seen.status_code == 200
    assert {
        "id": a["club"],
        "name": "甲隊祕密",
        "developer_view": True,
        "role": None,
    } in listed
    assert renamed.status_code == 200, renamed.text


def test_a_club_the_developer_merely_belongs_to_is_marked_for_them(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a club the developer had joined as a plain member was
    listed by GET /clubs as role "member" with no mark, so the management
    pages filtered it out and its 管理 opened the developer's own club."""
    a = _club_a(client)
    dev = identify(client, "Developer")
    monkeypatch.setenv("DEVELOPER_LINE_USER_ID", dev["token"])
    h = auth_headers(dev["token"])
    client.post("/clubs", json={"name": "自己的隊"}, headers=h)
    client.post(
        f"/clubs/{a['club']}/join", json={"invite": invite_token(a["club"])}, headers=h
    )
    client.post(
        f"/clubs/{a['club']}/members/{dev['id']}/approve",
        json={"as_fixed": False},
        headers=auth_headers(a["organizer"]),
    )

    listed = client.get("/clubs", headers=h).json()

    joined = next(c for c in listed if c["id"] == a["club"])
    own = next(c for c in listed if c["name"] == "自己的隊")
    assert joined["role"] == "member"
    assert joined["developer_view"] is True
    assert own == {**own, "role": "organizer", "developer_view": False}
    assert listed[0] == own, "their own club comes first"


def test_without_the_setting_nobody_is_the_developer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Fails closed: unset means no developer, not everybody.
    a = _club_a(client)
    dev = identify(client, "Developer")
    monkeypatch.delenv("DEVELOPER_LINE_USER_ID", raising=False)
    before = _snapshot(client, a)

    problems = _let_through(client, a, auth_headers(dev["token"]), dev["id"])

    assert not problems, "let through:\n  " + "\n  ".join(problems)
    assert _snapshot(client, a) == before


def test_somebody_waiting_to_be_let_in_can_neither_read_nor_change_it(
    client: TestClient,
) -> None:
    # They hold the real link and have asked to join; the organizer hasn't
    # said yes. Until then they are an outsider in everything but name.
    a = _club_a(client)
    waiting = identify(client, "等核准")
    headers = auth_headers(waiting["token"])
    client.post(
        f"/clubs/{a['club']}/join",
        json={"invite": invite_token(a["club"])},
        headers=headers,
    )
    before = _snapshot(client, a)

    problems = _let_through(client, a, headers, waiting["id"])

    assert not problems, "let through:\n  " + "\n  ".join(problems)
    assert _snapshot(client, a) == before


def test_batch_with_a_foreign_player_rolls_back_the_local_signup(
    client: TestClient, db_session: Session
) -> None:
    foreign = _club_a(client)
    home = start_season(
        client, member_names=["Fenvik"], game_dates=[FUTURE], capacity=3
    )
    game = home["games"][0]["id"]
    roster_url = f"/seasons/{home['id']}"
    before = client.get(roster_url).json()
    foreign_before = _snapshot(client, foreign)
    ledger_before = db_session.query(LedgerEntryRow).count()
    audit_before = db_session.query(AuditEventRow).count()

    response = client.post(
        f"/games/{game}/drop-ins",
        json={
            "people": [
                {"player_name": "Nimvo", "gender": "female"},
                {"player_name": "Veylo", "player_id": foreign["member"]},
            ]
        },
    )

    assert response.status_code == 400
    assert not any(word in response.text for word in SECRETS)
    assert client.get(roster_url).json() == before
    assert _snapshot(client, foreign) == foreign_before
    assert db_session.query(LedgerEntryRow).count() == ledger_before
    assert db_session.query(AuditEventRow).count() == audit_before


def test_promotion_with_a_foreign_replacement_leaves_both_clubs_unchanged(
    client: TestClient,
) -> None:
    foreign = _club_a(client)
    home = _club_a(client)
    before = (_snapshot(client, home), _snapshot(client, foreign))

    response = client.post(
        f"/waitlist/{home['entry']}/promote",
        json={"replacing_drop_in_id": foreign["drop_in"]},
    )

    assert response.status_code == 404
    assert not any(word in response.text for word in SECRETS)
    assert (_snapshot(client, home), _snapshot(client, foreign)) == before


# Routes that name no club's data, each with what guards it instead. A new
# route belongs either here or in _attempts; the test below fails until it
# is in one of them, so a route nobody thought to sweep cannot ship.
NOT_CLUB_SCOPED = {
    ("GET", "/health"): "no data at all",
    ("POST", "/clubs"): "creates the caller's own club",
    ("GET", "/clubs"): "lists the caller's own clubs",
    ("GET", "/invites/X"): "an HMAC-signed token; answers with a club name only",
    ("POST", "/players/identify"): "verifies the LINE ID token itself",
    ("GET", "/players/me/line-reachable"): "the caller's own account",
    ("POST", "/reports"): "anybody signed in may report a problem",
    ("GET", "/reports"): "developer only",
    ("POST", "/reports/read"): "developer only",
    ("GET", "/reports/X/image"): "developer only",
    ("GET", "/developer/clubs"): "developer only",
    ("GET", "/developer/overview"): "developer only",
    ("GET", "/developer/errors"): "developer only",
    ("GET", "/developer/activity"): "developer only",
    ("GET", "/developer/activity/nights"): "developer only",
}


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]+\}|(?<=/)\d+(?=/|$)", "X", path.split("?")[0])


def _api_routes() -> set[tuple[str, str]]:
    def walk(routes: list[Any]) -> Iterator[APIRoute]:
        for route in routes:
            if isinstance(route, APIRoute):
                yield route
            elif hasattr(route, "original_router"):
                yield from walk(route.original_router.routes)

    return {(m, _shape(r.path)) for r in walk(app.routes) for m in r.methods}


def test_every_route_is_swept_or_named_as_outside_any_club() -> None:
    ids = dict.fromkeys(
        ["club", "season", "game", "member", "absence", "drop_in", "entry", "payment"],
        1,
    )
    swept = {(m, _shape(p)) for m, p, _ in _attempts(ids, stranger_id=2)}

    unaccounted = _api_routes() - swept - set(NOT_CLUB_SCOPED)

    assert not unaccounted, sorted(unaccounted)
