"""Race real API requests against the Postgres row locks.

Every other API test shares one SQLite session (see tests/api/conftest.py),
which is fine for correctness and useless for concurrency: there is nothing
to race against. These tests run against Postgres with no dependency
override, so each request gets its own session from the connection pool,
exactly as in production, and can genuinely race another request. They are
what exercises the SELECT ... FOR UPDATE lock in routes/_locks.py's
_get_game_or_404. SQLite ignores that clause entirely, so this is the only
place that catches it being removed.

The `court` fixture writes each test's starting state straight to the
database. Only the requests that race go through the API.
"""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.db.models import QUEUED

pytestmark = pytest.mark.postgres

_TEST_PLAYER_PREFIX = "ConcurrencyTest-"


def test_concurrent_signups_never_exceed_capacity(court: Court) -> None:
    capacity = 4
    open_slots = capacity - 1  # the fixed member already fills one slot
    contenders = open_slots + 3
    with court.seed() as seed:
        season = seed.season(
            capacity=capacity, member_names=[f"{_TEST_PLAYER_PREFIX}Member"]
        )
        assert len(season.member_ids) == 1
        [game_id] = season.game_ids

    # Every racer signs up under the organizer's identity. The race is about
    # the game's capacity, not about who may sign somebody up (see
    # routes/_people.py's _require_self_or_organizer), so one authorized
    # caller racing itself exercises the same lock.
    def sign_up(i: int) -> str:
        res = court.client.post(
            "/drop-ins",
            json={
                "player_name": f"{_TEST_PLAYER_PREFIX}P{i}",
                "game_id": game_id,
            },
        )
        assert res.status_code == 200
        status: str = res.json()["status"]
        return status

    with ThreadPoolExecutor(max_workers=contenders) as pool:
        results = list(pool.map(sign_up, range(contenders)))

    assert results.count("confirmed") == open_slots
    assert results.count("waitlisted") == contenders - open_slots


def test_adding_the_same_member_twice_at_once_is_refused_not_a_crash(
    court: Court,
) -> None:
    """Two overlapping POST /seasons/{id}/members for the same person.

    `add_member` reads "are they already a member", gets no, and inserts,
    and two requests that overlap both read no. The primary key catches the
    loser, which would otherwise surface as an unhandled IntegrityError.

    The roster screen produces this overlap by itself: adding somebody
    reloads the roster, the reload redraws the buttons, and a second tap
    lands on the redrawn button while the first request is still in the air.
    tests/visual/smoke.js, pressing every button on that page, reproduces it;
    this is the same thing without a browser.
    """
    with court.seed() as seed:
        season = seed.season(capacity=6, member_names=[f"{_TEST_PLAYER_PREFIX}Member"])

    newcomer = f"{_TEST_PLAYER_PREFIX}Newcomer"

    def add(_i: int) -> int:
        return court.client.post(
            f"/seasons/{season.id}/members", json={"player_name": newcomer}
        ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(add, range(4)))

    assert max(codes) < 500, f"a race must never be a crash: {codes}"
    assert codes.count(200) == 1, f"exactly one may win: {codes}"
    roster = court.client.get(f"/seasons/{season.id}").json()["members"]
    assert [m["name"] for m in roster].count(newcomer) == 1


def test_two_removals_at_once_promote_two_different_people(court: Court) -> None:
    """Regression: two overlapping roster removals returned a 500.

    Every path that frees a slot offers it to the queue, and the offer reads
    "who is first in line" and writes a drop-in for them. Two offers that
    overlap both read the same first name and both write it: one person, two
    slots at one game, which uq_drop_ins_active_player_game refuses outright.
    `remove_member` locks the season before it offers anything, so the
    second removal waits for the first and sees the queue it left. Two
    people coming off at once frees two places, and the queue moves up by
    two.
    """
    members = [f"{_TEST_PLAYER_PREFIX}M{i}" for i in range(3)]
    waiting = [f"{_TEST_PLAYER_PREFIX}W{i}" for i in range(2)]
    with court.seed() as seed:
        season = seed.season(
            capacity=3, member_names=members, total_venue_cost=Decimal("900")
        )
        [game_id] = season.game_ids
        queued = seed.signups(season, [(game_id, name, QUEUED) for name in waiting])
        for entry in queued:
            assert entry.status == QUEUED

    roster = dict(zip(members, season.member_ids, strict=True))

    def leave_roster(name: str) -> object:
        return court.client.delete(f"/seasons/{season.id}/members/{roster[name]}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(leave_roster, members[:2]))

    assert [a.status_code for a in answers] == [204, 204], [a.text for a in answers]

    playing = court.client.get(f"/seasons/{season.id}").json()["games"][0][
        "confirmed_drop_ins"
    ]
    names = sorted(p["player_name"] for p in playing)
    assert names == sorted(waiting), "two slots opened, so the queue moves up by two"
