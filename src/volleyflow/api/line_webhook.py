"""Where LINE delivers messages sent to the Official Account.

Only text sent one to one is answered, and a button pressed on one of our
own cards. Everything else LINE delivers (groups, stickers, follows)
is acknowledged and ignored.

A message alone never changes anything: it can only bring up a card. The
change is made when its 確認 button is pressed, by the account that pressed it.
"""

import base64
import hmac
import json
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from fastapi import (
    APIRouter,
    BackgroundTasks,
    HTTPException,
    Request,
    Response,
    status,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from volleyflow.api.error_reporting import report_unhandled_error
from volleyflow.api.routes._people import _today_in_taiwan, is_developer_account
from volleyflow.assistant import proposals, replies, views
from volleyflow.assistant.proposals import (
    Button,
    Choices,
    HeldSession,
    Plan,
    RefusedError,
    Step,
)
from volleyflow.assistant.requests import Action, Listed, Which, read_request
from volleyflow.db.engine import get_engine, get_session
from volleyflow.db.models import PlayerRow
from volleyflow.notify.line_client import Card, reply_to_message

logger = logging.getLogger(__name__)
router = APIRouter()

_PATH = "/webhooks/line"
_SWITCH = "VOLLEYFLOW_ASSISTANT"
_EVERYBODY = "1"
_DEVELOPER_ONLY = "developer"
_CONFIRM_WITHIN = timedelta(minutes=10)

type _Reply = str | Card


def is_switched_on() -> bool:
    return os.environ.get(_SWITCH) in (_EVERYBODY, _DEVELOPER_ONLY)


def _is_open_to(line_user_id: str) -> bool:
    """While the assistant is being tried by the developer, everybody else
    gets what they would without one: no reply.
    """
    switch = os.environ.get(_SWITCH)
    if switch == _EVERYBODY:
        return True
    return switch == _DEVELOPER_ONLY and is_developer_account(line_user_id)


@router.post(_PATH)
async def receive_line_events(
    request: Request, background: BackgroundTasks
) -> Response:
    """Acknowledges at once and answers afterwards, because LINE counts a
    slow webhook as a failed one.
    """
    body = await request.body()
    if not _signed_by_line(body, request.headers.get("X-Line-Signature", "")):
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    for event in json.loads(body).get("events", []):
        match event:
            case {"source": {"type": "user", "userId": str(line_user_id)}} if (
                not _is_open_to(line_user_id)
            ):
                logger.info("Ignored somebody the assistant is not open to")
            case {
                "type": "message",
                "replyToken": str(reply_token),
                "source": {"type": "user", "userId": str(line_user_id)},
                "message": {"type": "text", "text": str(text)},
            }:
                background.add_task(answer, line_user_id, reply_token, text)
            case {
                "type": "postback",
                "replyToken": str(reply_token),
                "source": {"type": "user", "userId": str(line_user_id)},
                "postback": {"data": str(data)},
            }:
                background.add_task(press, line_user_id, reply_token, data)
    return Response()


def _signed_by_line(body: bytes, signature: str) -> bool:
    """Whether the body carries LINE's signature. The sender's identity
    rests on this alone, so with no secret set nothing passes.
    """
    secret = os.environ.get("LINE_CHANNEL_SECRET")
    if not secret:
        logger.error("LINE_CHANNEL_SECRET is not set, so no message can be verified")
        return False
    expected = base64.b64encode(hmac.digest(secret.encode(), body, "sha256"))
    return hmac.compare_digest(expected, signature.encode())


def answer(line_user_id: str, reply_token: str, text: str) -> None:
    """Reads what the message asks for, then replies with the sender's own
    records or with a card to confirm.
    """
    _reply(reply_token, lambda: _reply_to_text(line_user_id, text))


def press(line_user_id: str, reply_token: str, data: str) -> None:
    """Does what the button pressed on a card is for."""
    _reply(reply_token, lambda: _reply_to_button(line_user_id, data))


def _reply(reply_token: str, compose: Callable[[], _Reply]) -> None:
    try:
        message = compose()
    except Exception as exc:
        report_unhandled_error(_PATH, exc)
        message = replies.UNAVAILABLE
    try:
        reply_to_message(reply_token, [message])
    except Exception as exc:
        # The type only: the error quotes the request, with the reply in it.
        logger.warning("Couldn't reply to a message (%s)", type(exc).__name__)


def _player(db: Session, line_user_id: str) -> PlayerRow | None:
    return db.scalar(select(PlayerRow).where(PlayerRow.line_user_id == line_user_id))


def _reply_to_text(line_user_id: str, text: str) -> _Reply:
    today = _today_in_taiwan()
    with _reading() as db:
        me = _player(db, line_user_id)
        if me is None or not views.my_clubs(db, me.id):
            return replies.no_club_card()
        nights = views.games_to_choose_from(db, me.id)
        known = views.people_i_run(db, me)
    # Between the two sessions: a model may take seconds, and no database
    # connection should wait on it.
    asked = read_request(
        text,
        today,
        [Listed(night.day, night.when, night.club) for night in nights],
        known,
    )
    logger.info("Answering a message: %s", asked.action)
    if asked.action in (Action.OTHER, Action.HELP):
        example = nights[0].day if nights else today
        return replies.menu_card(
            example,
            today,
            understood=asked.action is Action.HELP,
            somebody=known[0] if known else None,
        )
    with _holding() if asked.action in proposals.CHANGES else _reading() as db:
        me = _player(db, line_user_id)
        assert me is not None
        if asked.action is Action.GAMES:
            clubs = views.my_clubs(db, me.id)
            return replies.games_card(
                [(club, views.my_games(db, me.id, club)) for club in clubs], today
            )
        if asked.action is Action.BALANCE:
            return replies.balance_card(views.my_balances(db, me.id))
        if asked.action is Action.UNPAID:
            mine = views.clubs_i_run(db, me)
            if not mine:
                refusal = RefusedError(proposals.Reason.ORGANIZERS_ONLY)
                return replies.refusal_card(refusal, asked.action, today)
            return replies.unpaid_card([views.unpaid(db, me, club) for club in mine])
        try:
            settled = proposals.settle(db, me, asked, nights)
        except RefusedError as refused:
            whose = "、".join(asked.people) or None
            return replies.refusal_card(refused, asked.action, today, whose=whose)
        if isinstance(settled, Choices):
            return _choices(db, me, settled)
        return _show(db, me, settled, may_choose=asked.game is Which.UNSAID)


def _reply_to_button(line_user_id: str, data: str) -> _Reply:
    if data == replies.CANCEL_DATA:
        return replies.CANCELLED
    button = Button.unpacked(data)
    if button.expires is not None and button.expires < datetime.now(UTC):
        return replies.EXPIRED
    plan = button.plan
    with _holding() if plan.action in proposals.CHANGES else _reading() as db:
        me = _player(db, line_user_id)
        if me is None:
            return replies.no_club_card()
        match button.step:
            case Step.CONFIRM:
                return _carry_out(db, me, button)
            case Step.CHOOSE_ANOTHER:
                nights = views.games_to_choose_from(db, me.id)
                others = proposals.other_choices(db, me, plan, nights)
                if others is not None:
                    return _choices(db, me, others)
        return _show(db, me, plan)


def _show(db: Session, me: PlayerRow, plan: Plan, *, may_choose: bool = False) -> Card:
    """The card for one game: its roster, or what the change would do."""
    today = _today_in_taiwan()
    another = None
    if may_choose:
        nights = views.games_to_choose_from(db, me.id)
        if proposals.other_choices(db, me, plan, nights) is not None:
            another = Button(Step.CHOOSE_ANOTHER, plan)
    try:
        if plan.action is Action.ROSTER:
            roster = views.roster(db, me, plan.game_id)
            return replies.roster_card(roster, today, another)
        assert isinstance(db, HeldSession)
        outcome = proposals.carry_out(db, me, plan)
    except (RefusedError, HTTPException) as refused:
        db.rollback()
        return _refusal(db, me, refused, plan, another)
    return replies.confirm_card(outcome, _confirm(plan, outcome), today, another)


def _carry_out(db: Session, me: PlayerRow, button: Button) -> Card:
    """Makes the change, and keeps it only if it is the one confirmed."""
    assert isinstance(db, HeldSession)
    today = _today_in_taiwan()
    try:
        outcome = proposals.carry_out(db, me, button.plan)
    except (RefusedError, HTTPException) as refused:
        db.rollback()
        return _refusal(db, me, refused, button.plan)
    if outcome.digest != button.digest:
        again = _confirm(button.plan, outcome)
        return replies.confirm_card(outcome, again, today, changed_since=True)
    db.keep()
    logger.info("Carried out a confirmed request: %s", button.plan.action)
    return replies.done_card(outcome, today)


def _confirm(plan: Plan, outcome: proposals.Outcome) -> Button:
    expires = datetime.now(UTC) + _CONFIRM_WITHIN
    return Button(Step.CONFIRM, plan, outcome.digest, expires)


def _choices(db: Session, me: PlayerRow, choices: Choices) -> Card:
    nights = [(plan, views.night_of(db, plan.game_id)) for plan in choices.plans]
    whose = proposals.whose_leave(db, me, choices.plans[0])
    return replies.choices_card(choices.why, nights, _today_in_taiwan(), whose)


def _refusal(
    db: Session,
    me: PlayerRow,
    refused: RefusedError | HTTPException,
    plan: Plan,
    another: Button | None = None,
) -> Card:
    """A game of a club the reader is not in goes unnamed."""
    reason = refused if isinstance(refused, RefusedError) else str(refused.detail)
    night: views.Night | None = views.night_of(db, plan.game_id)
    if night and night.club_id not in {c.club_id for c in views.my_clubs(db, me.id)}:
        night = None
    whose = proposals.whose_leave(db, me, plan)
    today = _today_in_taiwan()
    return replies.refusal_card(reason, plan.action, today, night, another, whose)


@contextmanager
def _reading() -> Iterator[Session]:
    """A session whose transaction the database itself holds to reading."""
    with get_session() as db:
        db.connection(execution_options={"postgresql_readonly": True})
        yield db


@contextmanager
def _holding() -> Iterator[HeldSession]:
    """A session in which a change can be made and looked at. It is undone
    on the way out unless `keep` was called.
    """
    with HeldSession(get_engine()) as db:
        yield db
