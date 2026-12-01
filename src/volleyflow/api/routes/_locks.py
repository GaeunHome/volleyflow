"""Write locks follow one order: seasons, games, then dependent rows.

When an operation locks several rows at the same level, it takes them
in ascending ID order. Read state used to make a write decision after
acquiring its enclosing lock.
"""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from volleyflow.db.models import GameRow, SeasonRow


def _lock_season(db: Session, season_id: int) -> SeasonRow:
    season = db.get(SeasonRow, season_id, with_for_update=True, populate_existing=True)
    if season is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No season with id {season_id}")
    return season


def _lock_club_seasons(db: Session, club_id: int) -> list[SeasonRow]:
    return (
        db.query(SeasonRow)
        .filter(SeasonRow.club_id == club_id)
        .order_by(SeasonRow.id)
        .populate_existing()
        .with_for_update()
        .all()
    )


def _lock_season_games(db: Session, season_id: int) -> list[GameRow]:
    return (
        db.query(GameRow)
        .filter(GameRow.season_id == season_id)
        .order_by(GameRow.id)
        .populate_existing()
        .with_for_update()
        .all()
    )
