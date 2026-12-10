"""Write locks follow one order: club balance, seasons, games, dependent rows.

When an operation locks several rows at the same level, it takes them
in ascending ID order. Read state used to make a write decision after
acquiring its enclosing lock. Authorize the caller before taking locks.
"""

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from volleyflow.api.routes._people import _require_organizer
from volleyflow.db.models import ClubRow, GameRow, PlayerRow, SeasonRow


def _lock_club_balance(db: Session, club_id: int) -> None:
    """Serialize settlement and balance changes until the transaction ends."""
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores row locks. A no-op write takes its transaction's write lock.
        locked_club_id = db.scalar(
            update(ClubRow)
            .where(ClubRow.id == club_id)
            .values(name=ClubRow.name)
            .returning(ClubRow.id)
        )
    else:
        # FOR NO KEY UPDATE lets foreign-key checks take a key-share lock.
        locked_club_id = db.scalar(
            select(ClubRow.id)
            .where(ClubRow.id == club_id)
            .with_for_update(key_share=True)
        )
    if locked_club_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No club with id {club_id}")


def _get_season_or_404(db: Session, season_id: int) -> SeasonRow:
    season = db.get(SeasonRow, season_id)
    if season is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No season with id {season_id}")
    return season


def _get_game_or_404(db: Session, game_id: int) -> GameRow:
    game = db.get(GameRow, game_id)
    if game is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No game with id {game_id}")
    return game


def _lock_season(db: Session, season: SeasonRow) -> SeasonRow:
    season_id = season.id
    with db.no_autoflush:
        _lock_club_balance(db, season.club_id)
        locked = db.get(
            SeasonRow, season_id, with_for_update=True, populate_existing=True
        )
    if locked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No season with id {season_id}")
    return locked


def _lock_season_for_organizer(
    db: Session, season_id: int, current_player: PlayerRow
) -> SeasonRow:
    season = _get_season_or_404(db, season_id)
    _require_organizer(db, season.club_id, current_player)
    season = _lock_season(db, season)
    _require_organizer(db, season.club_id, current_player)
    return season


def _lock_game(db: Session, game: GameRow, season: SeasonRow) -> GameRow:
    game_id = game.id
    with db.no_autoflush:
        _lock_season(db, season)
        locked = db.get(GameRow, game_id, with_for_update=True, populate_existing=True)
    if locked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No game with id {game_id}")
    return locked


def _lock_club_seasons(db: Session, club_id: int) -> list[SeasonRow]:
    _lock_club_balance(db, club_id)
    return (
        db.query(SeasonRow)
        .filter(SeasonRow.club_id == club_id)
        .order_by(SeasonRow.id)
        .populate_existing()
        .with_for_update()
        .all()
    )


def _lock_season_games(db: Session, season_id: int) -> list[GameRow]:
    return _lock_games(db, GameRow.season_id == season_id)


def _lock_games(db: Session, *criteria: ColumnElement[bool]) -> list[GameRow]:
    return (
        db.query(GameRow)
        .filter(*criteria)
        .order_by(GameRow.id)
        .autoflush(False)
        .populate_existing()
        .with_for_update()
        .all()
    )
