"""The assistant's replies: a member's own games, or their own balance.

Each reply is a fixed form filled in from the database. It is chosen by
topic alone and never sees the member's message, so it can only state the
reader's own records, says whose they are, and says that nothing changed.
"""

from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from volleyflow.api.routes._money import _club_balances_up_to_now
from volleyflow.api.routes._people import _today_in_taiwan
from volleyflow.assistant.topics import Topic
from volleyflow.db.models import (
    PLAYING,
    AbsenceRow,
    ClubMemberRow,
    ClubRow,
    DropInRow,
    GameRow,
    SeasonMemberRow,
    SeasonRow,
)
from volleyflow.notify import reminders
from volleyflow.schedule import GameStatus

_APP = "VolleyFlow"
_GAMES_SHOWN = 4
_CLUBS_SHOWN = 5
"""LINE takes at most five messages in one reply."""

_NOTHING_CHANGED = ["僅供查詢，", "未變更任何紀錄。"]


def replies_to_member(db: Session, player_id: int, topic: Topic) -> list[str]:
    """One message for each club the member is in."""
    if topic is Topic.OTHER:
        return [help_reply()]
    clubs = (
        db.query(ClubRow)
        .join(ClubMemberRow, ClubMemberRow.club_id == ClubRow.id)
        .filter(ClubMemberRow.player_id == player_id, ClubMemberRow.status == "active")
        .order_by(ClubRow.id)
        .limit(_CLUBS_SHOWN)
        .all()
    )
    if not clubs:
        return [no_club_reply()]
    if topic is Topic.GAMES:
        return [_games_reply(db, player_id, club) for club in clubs]
    balances = _club_balances_up_to_now(db, player_id, _today_in_taiwan())
    return [_balance_reply(club, balances.get(club.id, Decimal(0))) for club in clubs]


def help_reply() -> str:
    return reminders._message(
        "查詢服務",
        _APP,
        [
            "可查詢您本人的",
            "場次與帳務。",
            "",
            "報名、請假等事項，",
            f"請至 {_APP}。",
        ],
        ("場次與報名", reminders.APP_URL),
    )


def no_club_reply() -> str:
    return reminders._message(
        "查詢服務",
        _APP,
        ["目前無所屬球隊。", "請由邀請連結加入。"],
        (_APP, reminders.APP_URL),
    )


def unavailable_reply() -> str:
    return reminders._message(
        "查詢服務",
        _APP,
        ["目前無法查詢，", f"請至 {_APP} 查看。"],
        (_APP, reminders.APP_URL),
    )


def _balance_reply(club: ClubRow, balance: Decimal) -> str:
    """The one figure the app shows as 應繳; the breakdown is a tap away."""
    if balance < 0:
        figure = f"應繳金額：${-balance}"
    elif balance > 0:
        figure = f"餘額：${balance}"
    else:
        figure = "目前已結清。"
    return reminders._message(
        "您的帳務",
        club.name,
        [figure, "", *_NOTHING_CHANGED],
        ("帳務明細", reminders._ledger_link(club.id)),
    )


def _games_reply(db: Session, player_id: int, club: ClubRow) -> str:
    start = func.coalesce(GameRow.start_time, SeasonRow.game_start_time)
    games = (
        db.query(GameRow, SeasonRow)
        .join(SeasonRow, SeasonRow.id == GameRow.season_id)
        .filter(SeasonRow.club_id == club.id, GameRow.date >= _today_in_taiwan())
        .order_by(GameRow.date, start, GameRow.id)
        .limit(_GAMES_SHOWN)
        .all()
    )
    body = [] if games else ["目前無未來場次。", ""]
    for game, season in games:
        body += [reminders._when(game, season), _my_place(db, player_id, game), ""]
    return reminders._message(
        "您的場次",
        club.name,
        [*body, *_NOTHING_CHANGED],
        ("場次與報名", reminders.APP_URL),
    )


def _my_place(db: Session, player_id: int, game: GameRow) -> str:
    """Where this player stands in one game: a person is in exactly one of
    playing, away or queued, or in none.
    """
    if game.status != GameStatus.SCHEDULED:
        return "本場已取消"
    if db.get(SeasonMemberRow, (game.season_id, player_id)) is not None:
        absence = (
            db.query(AbsenceRow)
            .filter(
                AbsenceRow.game_id == game.id,
                AbsenceRow.player_id == player_id,
                AbsenceRow.cancelled_at.is_(None),
            )
            .first()
        )
        if absence is None:
            return "預計出席"
        substitute = (
            db.query(DropInRow.id)
            .filter(DropInRow.covers_absence_id == absence.id, DropInRow.playing())
            .first()
        )
        return "已請假，已有代打" if substitute is not None else "已請假"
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
        return "尚未報名"
    if signup.status == PLAYING:
        return "已報名"
    queue = (
        db.query(DropInRow.id)
        .filter(DropInRow.game_id == game.id, DropInRow.queued())
        .order_by(DropInRow.queued_at, DropInRow.id)
        .all()
    )
    return f"候補第 {[row.id for row in queue].index(signup.id) + 1} 順位"
