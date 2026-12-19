"""Force overlapping requests to reach the same decision in separate transactions."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.api.routes import attendance, games, money, season_settlement, seasons
from volleyflow.api.routes._people import _now
from volleyflow.api.schemas import (
    AbsenceCreate,
    DropInCreate,
    GameUpdate,
    PaymentCreate,
    SeasonSettleRequest,
    SeasonUpdate,
    WaitlistPromote,
)
from volleyflow.db.engine import get_session
from volleyflow.db.models import (
    PLAYING,
    QUEUED,
    AbsenceRow,
    DropInRow,
    LedgerEntryRow,
    PlayerRow,
    SeasonRow,
)
from volleyflow.ledger import EntryType

pytestmark = pytest.mark.postgres


Operation = Callable[[Session, PlayerRow], object]


def _overlap(
    court: Court, first: Operation, second: Operation, *, unlocked_gate: str
) -> tuple[int, int]:
    first_ready = Event()
    second_ready = Event()
    release = Event()
    timeout = 30

    def pause_commit(_session: Session) -> None:
        first_ready.set()
        assert release.wait(timeout), "the second transaction does not start"

    def mark_decision(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        sql = " ".join(statement.split())
        club_lock = "FROM clubs WHERE " in sql and " FOR NO KEY UPDATE" in sql
        if unlocked_gate in sql or club_lock:
            second_ready.set()

    def run(operation: Operation, *, pauses: bool) -> int:
        with get_session() as db:
            actor = db.get(PlayerRow, court.organizer_id)
            assert actor is not None
            if pauses:
                event.listen(db, "before_commit", pause_commit)
            else:
                event.listen(db.connection(), "before_cursor_execute", mark_decision)
            try:
                operation(db, actor)
            except HTTPException as exc:
                return exc.status_code
            return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(run, first, pauses=True)
        try:
            assert first_ready.wait(timeout), "the first transaction does not commit"
            right = pool.submit(run, second, pauses=False)
            assert second_ready.wait(timeout), (
                "the second transaction misses the decision"
            )
        finally:
            release.set()
        return left.result(timeout), right.result(timeout)


def test_concurrent_settlement_books_one_refund_and_cash_payment(court: Court) -> None:
    with court.seed() as seed:
        season = seed.season()
        sid = season.id
        game_id = season.game_ids[0]
        player_id = season.member_ids[0]
        absence = AbsenceRow(player_id=player_id, game_id=game_id, recorded_at=_now())
        seed.db.add(absence)
        seed.db.flush()
        substitute = seed.signup(season, game_id, "Nimvo")
        substitute.covers_absence_id = absence.id
        assert substitute.status == PLAYING
        assert substitute.covers_absence_id == absence.id
        payment = seed.payment(player_id, Decimal("500"))
        assert payment.amount == Decimal("500")

    payload = SeasonSettleRequest.model_validate(
        {"cash": [{"player_id": player_id, "amount": "-500"}]}
    )

    def settle(db: Session, actor: PlayerRow) -> object:
        return season_settlement.settle_season(sid, payload, db, actor)

    outcomes = _overlap(court, settle, settle, unlocked_gate="UPDATE seasons SET")

    with get_session() as db:
        refunds, payments = db.execute(
            select(
                func.count().filter(
                    LedgerEntryRow.entry_type == EntryType.ABSENCE_REFUND
                ),
                func.count().filter(LedgerEntryRow.entry_type == EntryType.PAYMENT),
            ).where(LedgerEntryRow.season_id == sid)
        ).one()
        assert (outcomes, refunds, payments) == ((200, 400), 1, 1)


@pytest.mark.parametrize("scoped", [True, False])
def test_settlement_waiting_for_a_payment_rejects_the_stale_cash(
    court: Court, scoped: bool
) -> None:
    with court.seed() as seed:
        season = seed.season()
        sid, player_id = season.id, season.member_ids[0]

    cash = SeasonSettleRequest.model_validate(
        {"cash": [{"player_id": player_id, "amount": "500"}]}
    )
    payment = PaymentCreate(amount=Decimal("125"), season_id=sid if scoped else None)

    def record(db: Session, actor: PlayerRow) -> object:
        return money.record_payment(court.club_id, player_id, payment, db, actor)

    def settle(db: Session, actor: PlayerRow) -> object:
        return season_settlement.settle_season(sid, cash, db, actor)

    outcomes = _overlap(court, record, settle, unlocked_gate="UPDATE seasons SET")

    assert outcomes == (200, 409)
    with get_session() as db:
        assert db.get_one(SeasonRow, sid).settled_at is None
        payments = db.query(LedgerEntryRow).filter_by(
            season_id=payment.season_id,
            player_id=player_id,
            entry_type=EntryType.PAYMENT,
        )
        assert [row.amount for row in payments] == [Decimal("125")]


def test_unscoped_payment_during_settlement_waits_for_the_club_lock(
    court: Court, monkeypatch: pytest.MonkeyPatch
) -> None:
    with court.seed() as seed:
        season = seed.season()
        sid, player_id = season.id, season.member_ids[0]

    cash = SeasonSettleRequest.model_validate(
        {"cash": [{"player_id": player_id, "amount": "500"}]}
    )
    balance_read = Event()
    payment_ready = Event()
    payment_pid = None
    fee_dues = season_settlement._fee_dues

    def pause_after_read(db: Session, row: SeasonRow, selected: list[int]):
        dues = fee_dues(db, row, selected)
        assert dues[player_id][2] == Decimal("-500")
        # The server's own answer, not the driver's: behind a connection
        # pooler the driver holds the pooler's ID, which pg_blocking_pids
        # does not know.
        settlement_pid = db.scalar(text("SELECT pg_backend_pid()"))
        balance_read.set()
        assert payment_ready.wait(10)
        assert settlement_pid != payment_pid
        deadline = monotonic() + 10
        while monotonic() < deadline:
            blockers = db.scalar(
                text("SELECT pg_blocking_pids(:pid)"), {"pid": payment_pid}
            )
            if settlement_pid in blockers:
                return dues
            assert not payment.done(), (
                "payment commits before settlement releases the lock"
            )
            sleep(0.01)
        pytest.fail("payment does not wait on the settlement connection")

    def settle():
        with get_session() as db:
            return season_settlement.settle_season(
                sid, cash, db, db.get_one(PlayerRow, court.organizer_id)
            )

    def mark_lock(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        sql = " ".join(statement.split())
        if "FROM clubs " in sql and "FOR NO KEY UPDATE" in sql:
            payment_ready.set()

    def record():
        nonlocal payment_pid
        with get_session() as db:
            assert balance_read.wait(10)
            payment_pid = db.scalar(text("SELECT pg_backend_pid()"))
            event.listen(db.connection(), "before_cursor_execute", mark_lock)
            return money.record_payment(
                court.club_id,
                player_id,
                PaymentCreate(amount=Decimal("125")),
                db,
                db.get_one(PlayerRow, court.organizer_id),
            )

    monkeypatch.setattr(season_settlement, "_fee_dues", pause_after_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        payment = pool.submit(record)
        settlement = pool.submit(settle)
        settled, paid = settlement.result(25), payment.result(25)

    assert paid.season_id is None
    assert paid.recorded_at >= settled.settled_at
    balances = court.client.get(f"/clubs/{court.club_id}/balances?season_id={sid}")
    [balance] = balances.json()
    assert Decimal(balance["through_season"]) == Decimal("125")


def test_settlement_racing_with_an_uncovered_absence_is_refused(court: Court) -> None:
    with court.seed() as seed:
        season = seed.season()
        sid = season.id
        game_id = season.game_ids[0]

    def leave(db: Session, actor: PlayerRow) -> object:
        return attendance.record_absence(
            AbsenceCreate(game_id=game_id, player_name="Fenvik"), db, actor
        )

    def settle(db: Session, actor: PlayerRow) -> object:
        return season_settlement.settle_season(sid, None, db, actor)

    outcomes = _overlap(court, leave, settle, unlocked_gate="UPDATE seasons SET")

    assert outcomes == (200, 400)
    with get_session() as db:
        row = db.get(SeasonRow, sid)
        assert row is not None
        assert row.settled_at is None


@pytest.mark.parametrize("transition", ["double_cancel", "promote_then_leave"])
def test_concurrent_signup_transition_applies_once(
    court: Court, transition: str
) -> None:
    with court.seed() as seed:
        season = seed.season()
        game_id = season.game_ids[0]
        first, second = seed.signups(
            season, [(game_id, "Nimvo", PLAYING), (game_id, "Tivra", QUEUED)]
        )
        assert first.status == PLAYING
        assert second.status == QUEUED

    def cancel(db: Session, actor: PlayerRow) -> object:
        return attendance.cancel_drop_in(first.id, db, actor)

    def promote(db: Session, actor: PlayerRow) -> object:
        return attendance.promote_from_waitlist(
            second.id, WaitlistPromote(replacing_drop_in_id=first.id), db, actor
        )

    def leave(db: Session, actor: PlayerRow) -> object:
        return attendance.leave_waitlist(second.id, db, actor)

    winner, contender, expected = {
        "double_cancel": (cancel, cancel, 400),
        "promote_then_leave": (promote, leave, 404),
    }[transition]

    outcomes = _overlap(court, winner, contender, unlocked_gate="FOR UPDATE")

    with get_session() as db:
        refunds, charges = db.execute(
            select(
                func.count().filter(
                    LedgerEntryRow.player_id == first.player_id,
                    LedgerEntryRow.amount == 500,
                ),
                func.count().filter(
                    LedgerEntryRow.player_id == second.player_id,
                    LedgerEntryRow.amount == -500,
                ),
            ).where(LedgerEntryRow.season_id == season.id)
        ).one()
        on_court = db.get(DropInRow, second.id)
        assert on_court is not None
        assert (
            outcomes,
            refunds,
            charges,
            on_court.cancelled_at is None,
        ) == ((200, expected), 1, 1, True)


def test_concurrent_promotions_of_same_guest_only_replace_one_player(
    court: Court,
) -> None:
    with court.seed() as seed:
        season = seed.season(capacity=3)
        game_id = season.game_ids[0]
        first, second, queued = seed.signups(
            season,
            [
                (game_id, "Nimvo", PLAYING),
                (game_id, "Tivra", PLAYING),
                (game_id, "Zerfo", QUEUED),
            ],
        )
        assert queued.status == QUEUED

    def promote(replacement_id: int) -> Operation:
        def run(db: Session, actor: PlayerRow) -> object:
            return attendance.promote_from_waitlist(
                queued.id,
                WaitlistPromote(replacing_drop_in_id=replacement_id),
                db,
                actor,
            )

        return run

    outcomes = _overlap(
        court, promote(first.id), promote(second.id), unlocked_gate="FOR UPDATE"
    )

    with get_session() as db:
        still_playing = db.get(DropInRow, second.id)
        assert still_playing is not None
        charges = db.query(LedgerEntryRow).filter_by(player_id=queued.player_id).count()
        assert (outcomes, still_playing.status, charges) == ((200, 404), PLAYING, 1)


def test_season_shrink_racing_with_last_slot_signup_preserves_capacity(
    court: Court,
) -> None:
    with court.seed() as seed:
        season = seed.season()
        sid = season.id
        game_id = season.game_ids[0]

    def signup(db: Session, actor: PlayerRow) -> object:
        return attendance.sign_up(
            DropInCreate(game_id=game_id, player_name="Nimvo"), db, actor
        )

    def shrink(db: Session, actor: PlayerRow) -> object:
        return seasons.update_season(sid, SeasonUpdate(capacity=1), db, actor)

    outcomes = _overlap(court, signup, shrink, unlocked_gate="UPDATE seasons SET")

    assert outcomes == (200, 400)
    with get_session() as db:
        row = db.get(SeasonRow, sid)
        assert row is not None
        assert row.capacity == 2


def test_concurrent_price_edits_on_distinct_games_both_change_season_total(
    court: Court,
) -> None:
    with court.seed() as seed:
        season = seed.season(two_games=True)
        game1, game2 = season.game_ids

    def edit_first(db: Session, actor: PlayerRow) -> object:
        return games.update_game(
            game1, GameUpdate(venue_cost_delta=Decimal("100")), db, actor
        )

    def edit_second(db: Session, actor: PlayerRow) -> object:
        return games.update_game(
            game2, GameUpdate(venue_cost_delta=Decimal("200")), db, actor
        )

    outcomes = _overlap(
        court, edit_first, edit_second, unlocked_gate="UPDATE seasons SET"
    )

    with get_session() as db:
        row = db.get(SeasonRow, season.id)
        assert row is not None
        assert (outcomes, row.total_venue_cost) == ((200, 200), Decimal("1300"))
