"""Committed fixture data for tests that race independent Postgres sessions."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import ClientCursor
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests.api.factories import auth_headers
from volleyflow.api import auth
from volleyflow.api.main import app
from volleyflow.api.routes._people import _now, _today_in_taiwan
from volleyflow.db.engine import get_engine
from volleyflow.db.models import (
    PLAYING,
    QUEUED,
    ClubMemberRow,
    DropInRow,
    GameRow,
    LedgerEntryRow,
    PlayerRow,
    SeasonMemberRow,
    SeasonRow,
)
from volleyflow.ledger import EntryType
from volleyflow.pricing import member_season_fee, share_per_game


@dataclass(frozen=True)
class SeededSeason:
    id: int
    game_ids: list[int]
    member_ids: list[int]
    share: Decimal


@dataclass
class Court:
    client: TestClient
    club_id: int
    organizer_id: int
    member_ids_by_name: dict[str, int] = field(default_factory=dict)
    seeded_player_ids: set[int] = field(default_factory=set)

    @contextmanager
    def seed(self) -> Iterator["CourtSeed"]:
        with Session(get_engine(), expire_on_commit=False) as db, db.begin():
            yield CourtSeed(self, db)

    def cleanup(self) -> None:
        with get_engine().begin() as connection:
            player_ids = set(
                connection.scalars(
                    select(ClubMemberRow.player_id).where(
                        ClubMemberRow.club_id == self.club_id
                    )
                )
            )
            player_ids.update(self.seeded_player_ids)
            player_ids.add(self.organizer_id)
            # Client-side binding sends the ordered deletes in one simple-query
            # message. Every delete belongs to the same transaction as the others.
            with ClientCursor(connection.connection.driver_connection) as cursor:
                cursor.execute(
                    """
                    DELETE FROM ledger_entries WHERE club_id = %(club)s;
                    DELETE FROM drop_ins WHERE game_id IN (
                        SELECT games.id FROM games JOIN seasons
                        ON games.season_id = seasons.id WHERE club_id = %(club)s
                    );
                    DELETE FROM absences WHERE game_id IN (
                        SELECT games.id FROM games JOIN seasons
                        ON games.season_id = seasons.id WHERE club_id = %(club)s
                    );
                    DELETE FROM games WHERE season_id IN (
                        SELECT id FROM seasons WHERE club_id = %(club)s
                    );
                    DELETE FROM season_members WHERE season_id IN (
                        SELECT id FROM seasons WHERE club_id = %(club)s
                    );
                    DELETE FROM seasons WHERE club_id = %(club)s;
                    DELETE FROM club_members WHERE club_id = %(club)s;
                    DELETE FROM audit_events WHERE club_id = %(club)s;
                    DELETE FROM clubs WHERE id = %(club)s;
                    DELETE FROM players WHERE id = ANY(%(players)s);
                    """,
                    {"club": self.club_id, "players": list(player_ids)},
                )


@dataclass
class CourtSeed:
    court: Court
    db: Session

    def _members(self, names: Sequence[str]) -> list[int]:
        new_names = [
            name
            for name in dict.fromkeys(names)
            if name not in self.court.member_ids_by_name
        ]
        self.db.flush()
        if new_names:
            new_members = self.db.execute(
                text("""
                    WITH new_players AS (
                        INSERT INTO players (name)
                        SELECT unnest(CAST(:names AS varchar[]))
                        RETURNING id, name
                    ), memberships AS (
                        INSERT INTO club_members (club_id, player_id, role, joined_at)
                        SELECT :club_id, id, 'member', :now FROM new_players
                        RETURNING player_id
                    )
                    SELECT new_players.name, new_players.id
                    FROM new_players JOIN memberships ON player_id = new_players.id
                    """),
                {"names": new_names, "club_id": self.court.club_id, "now": _now()},
            ).all()
            self.court.member_ids_by_name.update(
                {name: pid for name, pid in new_members}
            )
            self.court.seeded_player_ids.update(pid for _, pid in new_members)
        return [self.court.member_ids_by_name[name] for name in names]

    def player(
        self, name: str, *, identified: bool = False, member: bool = True
    ) -> PlayerRow:
        token = f"test-{uuid4()}" if identified else None
        row = PlayerRow(name=name, line_user_id=token)
        self.db.add(row)
        self.db.flush()
        if member:
            membership = ClubMemberRow(
                club_id=self.court.club_id,
                player_id=row.id,
                role="member",
                joined_at=_now(),
                status="active",
                wants_fixed_membership=False if identified else None,
            )
            self.db.add(membership)
            self.db.flush()
            assert membership.status == "active"
            self.court.member_ids_by_name[name] = row.id
        self.court.seeded_player_ids.add(row.id)
        return row

    def season(
        self,
        *,
        capacity: int = 2,
        two_games: bool = False,
        member_names: Sequence[str] = ("Fenvik",),
        total_venue_cost: Decimal = Decimal("1000"),
    ) -> SeededSeason:
        tomorrow = _today_in_taiwan() + timedelta(days=1)
        dates = [tomorrow, tomorrow + timedelta(days=7)] if two_games else [tomorrow]
        share = share_per_game(total_venue_cost, len(dates), capacity)
        season = SeasonRow(
            club_id=self.court.club_id,
            total_venue_cost=total_venue_cost,
            capacity=capacity,
            change_deadline_hours=0,
        )
        self.db.add(season)
        member_ids = list(dict.fromkeys(self._members(member_names)))
        games = [GameRow(season_id=season.id, date=date) for date in dates]
        self.db.add_all(games)
        self.db.add_all(
            SeasonMemberRow(season_id=season.id, player_id=player_id)
            for player_id in member_ids
        )
        self.db.add_all(
            LedgerEntryRow(
                club_id=self.court.club_id,
                player_id=player_id,
                season_id=season.id,
                entry_type=EntryType.SEASON_FEE_CHARGED,
                amount=-member_season_fee(share, len(dates)),
                recorded_at=_now(),
                note=f"Season {season.id} fee",
            )
            for player_id in member_ids
        )
        self.db.flush()
        return SeededSeason(season.id, [game.id for game in games], member_ids, share)

    def signups(
        self,
        season: SeededSeason,
        entries: Sequence[tuple[int, str, str]],
        *,
        brought_by: int | None = None,
    ) -> list[DropInRow]:
        """Seed the specified court and queue states, including their ledger charges."""
        now = _now()
        player_ids = self._members([name for _, name, _ in entries])
        rows = []
        for index, ((game_id, _, status), player_id) in enumerate(
            zip(entries, player_ids, strict=True)
        ):
            assert game_id in season.game_ids
            assert status in (PLAYING, QUEUED)
            signed_up_at = now + timedelta(microseconds=index)
            row = DropInRow(
                game_id=game_id,
                player_id=player_id,
                status=status,
                signed_up_at=signed_up_at,
                queued_at=signed_up_at if status == QUEUED else None,
                brought_by_player_id=brought_by or self.court.organizer_id,
                charged_amount=season.share if status == PLAYING else None,
            )
            rows.append(row)
            if status == PLAYING:
                self.db.add(
                    LedgerEntryRow(
                        club_id=self.court.club_id,
                        player_id=player_id,
                        season_id=season.id,
                        entry_type=EntryType.DROP_IN_FEE_CHARGED,
                        amount=-season.share,
                        recorded_at=signed_up_at,
                        note=f"Drop-in fee for game {game_id}",
                    )
                )
        self.db.add_all(rows)
        self.db.flush()
        return rows

    def signup(
        self, season: SeededSeason, game_id: int, name: str, status: str = PLAYING
    ) -> DropInRow:
        [row] = self.signups(season, [(game_id, name, status)])
        return row

    def payment(
        self,
        player_id: int,
        amount: Decimal,
        *,
        season_id: int | None = None,
        client_token: str | None = None,
    ) -> LedgerEntryRow:
        row = LedgerEntryRow(
            club_id=self.court.club_id,
            player_id=player_id,
            season_id=season_id,
            entry_type=EntryType.PAYMENT,
            amount=amount,
            client_token=client_token,
            recorded_at=_now(),
        )
        self.db.add(row)
        self.db.flush()
        return row


@pytest.fixture
def court(monkeypatch: pytest.MonkeyPatch) -> Iterator[Court]:
    monkeypatch.setattr(auth, "verify_id_token", lambda token: token)
    token = f"test-{uuid4()}"
    with get_engine().begin() as connection:
        club_id, organizer_id = connection.execute(
            text("""
                WITH organizer AS (
                    INSERT INTO players (name, line_user_id)
                    VALUES ('Test Organizer', :token) RETURNING id
                ), club AS (
                    INSERT INTO clubs (name, created_at)
                    VALUES ('Quartz Race Court', :now) RETURNING id
                )
                INSERT INTO club_members (club_id, player_id, role, joined_at)
                SELECT club.id, organizer.id, 'organizer', :now
                FROM club CROSS JOIN organizer
                RETURNING club_id, player_id
                """),
            {"token": token, "now": _now()},
        ).one()
    with TestClient(app, headers=auth_headers(token)) as client:
        seeded = Court(client, club_id, organizer_id)
        try:
            yield seeded
        finally:
            seeded.cleanup()
