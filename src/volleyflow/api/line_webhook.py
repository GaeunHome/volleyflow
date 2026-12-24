"""Where LINE delivers messages sent to the Official Account.

Only text sent one to one is answered. Everything else LINE delivers
(groups, stickers, follows) is acknowledged and ignored.
"""

import base64
import hmac
import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, BackgroundTasks, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from volleyflow.api.error_reporting import report_unhandled_error
from volleyflow.assistant import replies
from volleyflow.assistant.topics import read_topic
from volleyflow.db.engine import get_session
from volleyflow.db.models import PlayerRow
from volleyflow.notify.line_client import reply_to_message

logger = logging.getLogger(__name__)
router = APIRouter()

_PATH = "/webhooks/line"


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
            case {
                "type": "message",
                "replyToken": str(reply_token),
                "source": {"type": "user", "userId": str(line_user_id)},
                "message": {"type": "text", "text": str(text)},
            }:
                background.add_task(answer, line_user_id, reply_token, text)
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
    """Reads what the message is about, then replies with the sender's own
    records.
    """
    try:
        messages = _messages_for(line_user_id, text)
    except Exception as exc:
        report_unhandled_error(_PATH, exc)
        messages = [replies.unavailable_reply()]
    try:
        reply_to_message(reply_token, messages)
    except Exception as exc:
        # The type only: the error quotes the request, with the reply in it.
        logger.warning("Couldn't reply to a message (%s)", type(exc).__name__)


def _messages_for(line_user_id: str, text: str) -> list[str]:
    with _reading() as db:
        player_id = db.scalar(
            select(PlayerRow.id).where(PlayerRow.line_user_id == line_user_id)
        )
    if player_id is None:
        return [replies.no_club_reply()]
    # Between the two sessions: a model may take seconds, and no database
    # connection should wait on it.
    topic = read_topic(text)
    logger.info("Answering a message about %s", topic)
    with _reading() as db:
        return replies.replies_to_member(db, player_id, topic)


@contextmanager
def _reading() -> Iterator[Session]:
    """A session whose transaction the database itself holds to reading."""
    with get_session() as db:
        db.connection(execution_options={"postgresql_readonly": True})
        yield db
