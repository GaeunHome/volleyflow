"""What a member may look up: their own games and balance, and who is on a
game's roster in a club of theirs. An organizer may also look up who has not
paid.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import func
from sqlalchemy.orm import Session

from volleyflow.api.routes._attendance import _has_started
from volleyflow.api.routes._money import _club_balances_up_to_now, _season_in_play
from volleyflow.api.routes._people import (
    _require_club_access,
    _runs_club,
    _today_in_taiwan,
)
from volleyflow.api.routes.money import list_club_balances
from volleyflow.db.models import (
    PLAYING,
    AbsenceRow,
    ClubMemberRow,
    ClubRow,
    DropInRow,
    GameRow,
    PlayerRow,
    SeasonMemberRow,
    SeasonRow,
)
from volleyflow.notify.reminders import _when
from volleyflow.schedule import GameStatus

_GAMES_SHOWN = 4


@dataclass(frozen=True)
class Night:
    """One game, as a card names it."""

    game_id: int
    club_id: int
    club: str
    day: date
    when: str
    """Date, weekday and time, or without the time if none is set."""

    @property
    def time(self) -> str:
        return self.when.partition("）")[2]


class Standing(StrEnum):
    """Where a player stands in one game: in exactly one of playing, away
    or queued, or in none.
    """

    EXPECTED = "expected"
    AWAY = "away"
    SIGNED_UP = "signed_up"
    QUEUED = "queued"
    NOT_SIGNED_UP = "not_signed_up"
    CALLED_OFF = "called_off"


@dataclass(frozen=True)
class MyGame:
    night: Night
    standing: Standing
    place: int = 0
    """Their place in the queue, from 1, when they are in it."""


@dataclass(frozen=True)
class MyClub:
    club_id: int
    name: str


@dataclass(frozen=True)
class Roster:
    night: Night
    capacity: int
    men: tuple[str, ...]
    women: tuple[str, ...]
    unsaid: tuple[str, ...]
    """On court too, with no gender recorded."""
    away: tuple[tuple[str, str | None], ...]
    """Each with the 代打 they arranged, if any."""
    queued: tuple[str, ...]
    reader: int
    standing: Standing
    """Where the person looking stands in this game."""

    @property
    def playing(self) -> int:
        return len(self.men) + len(self.women) + len(self.unsaid)


@dataclass(frozen=True)
class Debt:
    name: str
    amount: Decimal
    through: str | None = None
    """Who signed a guest up, and so whom to ask."""


@dataclass(frozen=True)
class Unpaid:
    """Who owes what in one club, by the season the app opens on."""

    club: MyClub
    fees: tuple[Debt, ...]
    """Fixed members: this season's fee and anything earlier seasons left."""
    nights: tuple[Debt, ...]
    """Drop-ins: the nights played so far, since they pay on the night."""


def night_of(db: Session, game_id: int) -> Night:
    game, season, club = (
        db.query(GameRow, SeasonRow, ClubRow)
        .join(SeasonRow, SeasonRow.id == GameRow.season_id)
        .join(ClubRow, ClubRow.id == SeasonRow.club_id)
        .filter(GameRow.id == game_id)
        .one()
    )
    return Night(game.id, club.id, club.name, game.date, _when(game, season))


def my_clubs(db: Session, player_id: int) -> list[MyClub]:
    rows = (
        db.query(ClubRow.id, ClubRow.name)
        .join(ClubMemberRow, ClubMemberRow.club_id == ClubRow.id)
        .filter(ClubMemberRow.player_id == player_id, ClubMemberRow.status == "active")
        .order_by(ClubRow.id)
        .all()
    )
    return [MyClub(club_id, name) for club_id, name in rows]


def my_balances(db: Session, player_id: int) -> list[tuple[MyClub, Decimal]]:
    """The one figure the app shows as 應繳, for each club."""
    balances = _club_balances_up_to_now(db, player_id, _today_in_taiwan())
    return [
        (club, balances.get(club.club_id, Decimal(0)))
        for club in my_clubs(db, player_id)
    ]


def my_games(db: Session, player_id: int, club: MyClub) -> list[MyGame]:
    start = func.coalesce(GameRow.start_time, SeasonRow.game_start_time)
    games = (
        db.query(GameRow, SeasonRow)
        .join(SeasonRow, SeasonRow.id == GameRow.season_id)
        .filter(SeasonRow.club_id == club.club_id, GameRow.date >= _today_in_taiwan())
        .order_by(GameRow.date, start, GameRow.id)
        .limit(_GAMES_SHOWN)
        .all()
    )
    return [
        MyGame(
            Night(game.id, club.club_id, club.name, game.date, _when(game, season)),
            *_standing(db, player_id, game),
        )
        for game, season in games
    ]


def _standing(db: Session, player_id: int, game: GameRow) -> tuple[Standing, int]:
    if game.status != GameStatus.SCHEDULED:
        return Standing.CALLED_OFF, 0
    if db.get(SeasonMemberRow, (game.season_id, player_id)) is not None:
        away = (
            db.query(AbsenceRow.id)
            .filter(
                AbsenceRow.game_id == game.id,
                AbsenceRow.player_id == player_id,
                AbsenceRow.cancelled_at.is_(None),
            )
            .first()
        )
        return (Standing.EXPECTED if away is None else Standing.AWAY), 0
    signup = (
        db.query(DropInRow)
        .filter(
            DropInRow.game_id == game.id,
            DropInRow.player_id == player_id,
            DropInRow.playing() | DropInRow.queued(),
        )
        .first()
    )
    if signup is None:
        return Standing.NOT_SIGNED_UP, 0
    if signup.status == PLAYING:
        return Standing.SIGNED_UP, 0
    return Standing.QUEUED, [row.id for row in _queue(db, game.id)].index(signup.id) + 1


def _queue(db: Session, game_id: int) -> list[DropInRow]:
    return (
        db.query(DropInRow)
        .filter(DropInRow.game_id == game_id, DropInRow.queued())
        .order_by(DropInRow.queued_at, DropInRow.id)
        .all()
    )


def roster(db: Session, me: PlayerRow, game_id: int) -> Roster:
    """Who is on court, away and waiting, as the app's 名單 shows any member
    of the club. Refuses anybody else.
    """
    game = db.get_one(GameRow, game_id)
    season = db.get_one(SeasonRow, game.season_id)
    _require_club_access(db, season.club_id, me)

    absences = (
        db.query(AbsenceRow)
        .filter(AbsenceRow.game_id == game_id, AbsenceRow.cancelled_at.is_(None))
        .order_by(AbsenceRow.recorded_at, AbsenceRow.id)
        .all()
    )
    members = (
        db.query(PlayerRow)
        .join(SeasonMemberRow, SeasonMemberRow.player_id == PlayerRow.id)
        .filter(SeasonMemberRow.season_id == season.id)
        .order_by(PlayerRow.id)
        .all()
    )
    drop_ins = (
        db.query(DropInRow, PlayerRow)
        .join(PlayerRow, PlayerRow.id == DropInRow.player_id)
        .filter(DropInRow.game_id == game_id, DropInRow.playing())
        .order_by(DropInRow.signed_up_at, DropInRow.id)
        .all()
    )
    away = {absence.player_id: absence.id for absence in absences}
    playing = [member for member in members if member.id not in away]
    playing += [player for _, player in drop_ins]
    names = {member.id: member.name for member in members}
    stands_in = {
        signup.covers_absence_id: player.name
        for signup, player in drop_ins
        if signup.covers_absence_id is not None
    }
    queued = [db.get_one(PlayerRow, entry.player_id) for entry in _queue(db, game_id)]
    men, women, unsaid = (
        tuple(player.name for player in playing if player.gender == gender)
        for gender in ("male", "female", None)
    )
    return Roster(
        night=night_of(db, game_id),
        capacity=season.capacity,
        men=men,
        women=women,
        unsaid=unsaid,
        away=tuple(
            (names[player_id], stands_in.get(absence_id))
            for player_id, absence_id in away.items()
            if player_id in names
        ),
        queued=tuple(player.name for player in queued),
        reader=me.id,
        standing=_standing(db, me.id, game)[0],
    )


def games_to_choose_from(db: Session, player_id: int, limit: int = 8) -> list[Night]:
    """The coming games of every club the player is in, soonest first."""
    start = func.coalesce(GameRow.start_time, SeasonRow.game_start_time)
    coming = (
        db.query(GameRow, SeasonRow, ClubRow)
        .join(SeasonRow, SeasonRow.id == GameRow.season_id)
        .join(ClubRow, ClubRow.id == SeasonRow.club_id)
        .join(ClubMemberRow, ClubMemberRow.club_id == ClubRow.id)
        .filter(
            ClubMemberRow.player_id == player_id,
            ClubMemberRow.status == "active",
            GameRow.date >= _today_in_taiwan(),
            GameRow.status == GameStatus.SCHEDULED,
        )
        .order_by(GameRow.date, start, GameRow.id)
        .limit(limit)
        .all()
    )
    return [
        Night(game.id, club.id, club.name, game.date, _when(game, season))
        for game, season, club in coming
        if not _has_started(game, season)
    ]


def clubs_i_run(db: Session, me: PlayerRow) -> list[MyClub]:
    return [club for club in my_clubs(db, me.id) if _runs_club(db, club.club_id, me)]


def people_i_run(db: Session, me: PlayerRow) -> list[str]:
    """Everybody else in the clubs this person organizes: who they may act
    for, fixed members first.
    """
    clubs = [club.club_id for club in clubs_i_run(db, me)]
    fixed = (
        db.query(SeasonMemberRow.player_id)
        .join(SeasonRow, SeasonRow.id == SeasonMemberRow.season_id)
        .filter(SeasonRow.club_id.in_(clubs))
    )
    rows = (
        db.query(PlayerRow.name, PlayerRow.id.in_(fixed), PlayerRow.id)
        .join(ClubMemberRow, ClubMemberRow.player_id == PlayerRow.id)
        .filter(
            ClubMemberRow.club_id.in_(clubs),
            ClubMemberRow.status == "active",
            PlayerRow.id != me.id,
        )
        .distinct()
        .all()
    )
    return [name for name, _, _ in sorted(rows, key=lambda row: (not row[1], row[2]))]


def unpaid(db: Session, me: PlayerRow, club: MyClub) -> Unpaid:
    """The figures of the app's 帳務 page: a fixed member's is what is due by
    this season, a drop-in's the nights they have played. Refuses anybody but
    the club's organizer.
    """
    today = _today_in_taiwan()
    spans = {
        season_id: (first, last)
        for season_id, first, last in db.query(
            GameRow.season_id, func.min(GameRow.date), func.max(GameRow.date)
        )
        .join(SeasonRow, SeasonRow.id == GameRow.season_id)
        .filter(SeasonRow.club_id == club.club_id)
        .group_by(GameRow.season_id)
    }
    season_id = _season_in_play(spans, today)
    balances = list_club_balances(club.club_id, season_id, db, me)
    if season_id is None:
        return Unpaid(club, (), ())
    fixed = {
        player_id
        for (player_id,) in db.query(SeasonMemberRow.player_id).filter(
            SeasonMemberRow.season_id == season_id
        )
    }
    played = {
        game_id
        for (game_id,) in db.query(GameRow.id).filter(
            GameRow.season_id == season_id, GameRow.date <= today
        )
    }
    names = {
        player.id: player.name
        for player in db.query(PlayerRow).filter(
            PlayerRow.id.in_([balance.player_id for balance in balances])
        )
    }
    fees = []
    nights = []
    for balance in sorted(balances, key=lambda balance: balance.player_id):
        name = names[balance.player_id]
        if balance.player_id in fixed:
            if balance.through_season < 0:
                fees.append(Debt(name, -balance.through_season))
            continue
        owed = sum(
            (
                max(night.charged - night.paid, Decimal(0))
                for night in balance.nights
                if night.game_id in played
            ),
            Decimal(0),
        )
        # A payment can be recorded without its night, and then it is only the
        # season's total that shows it.
        owed = min(owed, max(-balance.season_total, Decimal(0)))
        if owed > 0:
            nights.append(Debt(name, owed, balance.brought_by))
    return Unpaid(club, tuple(fees), tuple(nights))
