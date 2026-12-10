"""Squaring up in cash while settling, rather than afterwards.

Settling is one pass: decide per person, then settle, rather than
writing the refunds first and collecting or handing back the difference
as a second errand down the member list.

The case that matters most here is the one that writes nothing — a
balance left alone is what carries into the next season, and 「保留至下一
季」 is precisely the absence of a payment.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tests.api.factories import auth_headers, create_club, identify, start_season
from volleyflow.api import auth
from volleyflow.api.dependencies import get_db
from volleyflow.api.main import app
from volleyflow.api.routes import season_settlement
from volleyflow.db.models import Base, SeasonRow


def _season_with_a_refund(client: TestClient) -> dict[str, Any]:
    """Alice is owed one game's share: she took the night off and a
    drop-in filled the slot."""
    season = start_season(
        client,
        member_names=["Alice", "Bob"],
        capacity=2,
        game_dates=["2026-08-18"],
    )
    game_id = season["games"][0]["id"]
    client.post("/absences", json={"player_name": "Alice", "game_id": game_id})
    client.post("/drop-ins", json={"player_name": "訪客", "game_id": game_id})
    members = client.get(f"/seasons/{season['id']}").json()["members"]
    season["alice_id"] = next(m["id"] for m in members if m["name"] == "Alice")
    season["bob_id"] = next(m["id"] for m in members if m["name"] == "Bob")
    return season


def _balance(client: TestClient, club_id: int, player_id: int) -> Decimal:
    rows = client.get(f"/clubs/{club_id}/balances").json()
    row = next(r for r in rows if r["player_id"] == player_id)
    return Decimal(row["balance"])


def test_settling_without_cash_leaves_every_balance_standing(
    client: TestClient,
) -> None:
    # 保留至下一季, which is the default and writes nothing at all.
    season = _season_with_a_refund(client)
    before = _balance(client, season["club_id"], season["bob_id"])

    response = client.post(f"/seasons/{season['id']}/settle", json={})

    assert response.status_code == 200, response.text
    assert _balance(client, season["club_id"], season["bob_id"]) == before, (
        "nothing handed over, so nothing moves — the balance carries"
    )


def test_cash_handed_over_is_recorded_in_the_same_pass(client: TestClient) -> None:
    season = _season_with_a_refund(client)
    owed_by_bob = -_balance(client, season["club_id"], season["bob_id"])
    assert owed_by_bob > 0, "the setup must leave Bob owing something"

    response = client.post(
        f"/seasons/{season['id']}/settle",
        json={"cash": [{"player_id": season["bob_id"], "amount": str(owed_by_bob)}]},
    )

    assert response.status_code == 200, response.text
    assert _balance(client, season["club_id"], season["bob_id"]) == 0


def test_duplicate_cash_rows_leave_the_season_and_ledger_unchanged(
    client: TestClient,
) -> None:
    season = _season_with_a_refund(client)
    club_id, bob = season["club_id"], season["bob_id"]
    before = _balance(client, club_id, bob)
    cash = {"player_id": bob, "amount": str(-before)}

    response = client.post(
        f"/seasons/{season['id']}/settle", json={"cash": [cash, cash]}
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Duplicate player in settlement cash"
    assert client.get(f"/seasons/{season['id']}").json()["settled_at"] is None
    assert _balance(client, club_id, bob) == before


def test_cash_from_a_preview_before_another_payment_is_refused(
    client: TestClient,
) -> None:
    season = _season_with_a_refund(client)
    sid, club_id, bob = season["id"], season["club_id"], season["bob_id"]
    preview = client.get(f"/seasons/{sid}/settlement").json()
    refund = Decimal(
        next(m["refund"] for m in preview["members"] if m["player_id"] == bob)
    )
    cash = {"player_id": bob, "amount": str(-(_balance(client, club_id, bob) + refund))}
    payment = client.post(
        f"/clubs/{club_id}/players/{bob}/payments", json={"amount": "25"}
    )
    assert payment.status_code == 200, payment.text
    before = _balance(client, club_id, bob)
    alice_before = _balance(client, club_id, season["alice_id"])

    response = client.post(f"/seasons/{sid}/settle", json={"cash": [cash]})

    assert response.status_code == 409
    assert (
        response.json()["detail"] == "Settlement balance changed; reload and try again"
    )
    assert client.get(f"/seasons/{sid}").json()["settled_at"] is None
    assert _balance(client, club_id, bob) == before
    assert _balance(client, club_id, season["alice_id"]) == alice_before


def test_unscoped_payment_after_balance_read_lands_after_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'settlement.db'}", poolclass=NullPool
    )
    Base.metadata.create_all(engine)
    payment_at_lock = Event()
    release_settlement = Event()
    balance_read = Event()

    def get_test_db() -> Iterator[Session]:
        with Session(engine) as db:
            yield db

    def mark_payment_lock(
        _conn: Any, _cursor: Any, statement: str, *_args: Any
    ) -> None:
        if balance_read.is_set() and statement.startswith("UPDATE clubs SET"):
            payment_at_lock.set()

    real_fee_dues = season_settlement._fee_dues

    def pause_after_read(db: Session, season: SeasonRow, selected: list[int]):
        dues = real_fee_dues(db, season, selected)
        assert dues[player_id][2] == Decimal("-500")
        balance_read.set()
        assert release_settlement.wait(10)
        return dues

    monkeypatch.setitem(app.dependency_overrides, get_db, get_test_db)
    monkeypatch.setattr(auth, "verify_id_token", lambda token: token)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        season = start_season(
            client,
            total_venue_cost="1000",
            capacity=2,
            member_names=["A"],
            game_dates=["2026-08-18"],
        )
        sid, cid = season["id"], season["club_id"]
        [player_id] = season["member_ids"]
        event.listen(engine, "before_cursor_execute", mark_payment_lock)
        monkeypatch.setattr(season_settlement, "_fee_dues", pause_after_read)

        settlement = pool.submit(
            client.post,
            f"/seasons/{sid}/settle",
            json={"cash": [{"player_id": player_id, "amount": "500"}]},
        )
        try:
            assert balance_read.wait(5)
            with TestClient(app, headers=dict(client.headers)) as other:
                payment = pool.submit(
                    other.post,
                    f"/clubs/{cid}/players/{player_id}/payments",
                    json={"amount": "125"},
                )
                assert payment_at_lock.wait(5)
                assert not payment.done()
                release_settlement.set()
                paid = payment.result(10)
        finally:
            release_settlement.set()
        settled = settlement.result(10)
        [balance] = client.get(f"/clubs/{cid}/balances?season_id={sid}").json()

    assert (settled.status_code, paid.status_code, balance["through_season"]) == (
        200,
        200,
        "125",
    )
    assert paid.json()["season_id"] is None
    assert paid.json()["recorded_at"] >= settled.json()["settled_at"]


def test_exact_decimal_cash_after_a_mismatch_settles_the_balance(
    client: TestClient,
) -> None:
    season = start_season(
        client,
        member_names=["A"],
        total_venue_cost="1000",
        capacity=2,
        game_dates=["2026-08-18"],
    )
    sid = season["id"]
    [player_id] = season["member_ids"]

    stale = client.post(
        f"/seasons/{sid}/settle",
        json={"cash": [{"player_id": player_id, "amount": "499"}]},
    )
    fresh = client.post(
        f"/seasons/{sid}/settle",
        json={"cash": [{"player_id": player_id, "amount": "5.00E+2"}]},
    )

    assert (stale.status_code, fresh.status_code) == (409, 200)
    assert _balance(client, season["club_id"], player_id) == Decimal("0")


def test_a_refund_paid_out_settles_against_the_refund_just_credited(
    client: TestClient,
) -> None:
    """Order matters: the payment is written after the absence refund, so
    handing back exactly what the settlement credited leaves zero."""
    season = _season_with_a_refund(client)
    club_id, alice = season["club_id"], season["alice_id"]

    # She paid her season fee up front, as members do, so the refund the
    # settlement credits is money the club then owes her.
    owed = -_balance(client, club_id, alice)
    client.post(
        f"/clubs/{club_id}/players/{alice}/payments", json={"amount": str(owed)}
    )
    assert _balance(client, club_id, alice) == 0

    preview = client.get(f"/seasons/{season['id']}/settlement").json()
    refund = Decimal(
        next(m for m in preview["members"] if m["player_id"] == alice)["refund"]
    )
    assert refund > 0, "the setup must leave Alice something to be paid back"

    client.post(
        f"/seasons/{season['id']}/settle",
        json={"cash": [{"player_id": alice, "amount": str(-refund)}]},
    )

    assert _balance(client, club_id, alice) == 0


def test_cash_for_an_earlier_season_leaves_the_later_fee_due(
    client: TestClient,
) -> None:
    season = _season_with_a_refund(client)
    sid, club_id, bob = season["id"], season["club_id"], season["bob_id"]
    cash = -_balance(client, club_id, bob)
    later = start_season(
        client,
        club_id=club_id,
        member_names=["Bob"],
        capacity=2,
        total_venue_cost="2000",
        game_dates=["2031-09-30"],
    )
    assert later["member_ids"] == [bob]

    response = client.post(
        f"/seasons/{sid}/settle",
        json={"cash": [{"player_id": bob, "amount": str(cash)}]},
    )

    assert response.status_code == 200, response.text
    assert _balance(client, club_id, bob) == Decimal("-1000")


def test_somebody_outside_the_season_is_refused(client: TestClient) -> None:
    # Writing money against the wrong id is worse than refusing.
    season = _season_with_a_refund(client)
    stranger = identify(client, "Stranger")

    response = client.post(
        f"/seasons/{season['id']}/settle",
        json={"cash": [{"player_id": stranger["id"], "amount": "100"}]},
    )

    assert response.status_code == 400
    assert str(stranger["id"]) in response.json()["detail"]
    assert client.get(f"/seasons/{season['id']}").json()["settled_at"] is None, (
        "a refused settlement must not have locked the season"
    )


def test_only_the_organizer_may_settle_with_cash(client: TestClient) -> None:
    season = _season_with_a_refund(client)
    outsider = identify(client, "Outsider")
    create_club(client, name="Another")

    response = client.post(
        f"/seasons/{season['id']}/settle",
        json={"cash": []},
        headers=auth_headers(outsider["token"]),
    )

    assert response.status_code == 403
