"""Thin wrapper around the LINE Messaging API's push and reply endpoints."""

import logging
import os
from dataclasses import dataclass
from typing import Any

import httpx

_PUSH_URL = "https://api.line.me/v2/bot/message/push"
_REPLY_URL = "https://api.line.me/v2/bot/message/reply"
_PROFILE_URL = "https://api.line.me/v2/bot/profile/{user_id}"

# Transport diagnostics can include the profile URL and its LINE user ID.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def is_reachable(user_id: str) -> bool | None:
    """Whether a push to this person would arrive: LINE delivers only to
    somebody who has added the Official Account and not blocked it.

    Asks the profile endpoint, which sends nothing: 200 for a friend,
    404 for anyone else (an answer, not an error). Returns None when
    it cannot say (no token, LINE unreachable), which callers must
    treat as unknown. Five-second timeout, because a page waits on it.
    """
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        return None
    try:
        response = httpx.get(
            _PROFILE_URL.format(user_id=user_id),
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
    except httpx.HTTPError:
        return None
    if response.status_code == 200:
        return True
    if response.status_code == 404:
        return False
    return None


@dataclass(frozen=True)
class Card:
    """A laid-out message, in LINE's Flex Message format."""

    summary: str
    """What the chat list and the notification show in its place."""
    contents: dict[str, Any]


def _payload(message: str | Card) -> dict[str, Any]:
    if isinstance(message, str):
        return {"type": "text", "text": message}
    return {"type": "flex", "altText": message.summary, "contents": message.contents}


def _send(url: str, to: dict[str, str], messages: list[str | Card]) -> None:
    token = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]
    response = httpx.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json={**to, "messages": [_payload(message) for message in messages]},
        timeout=10,
    )
    response.raise_for_status()


def push_to_user(user_id: str, text: str) -> None:
    """Sends a private text message to one person."""
    _send(_PUSH_URL, {"to": user_id}, [text])


def reply_to_message(reply_token: str, messages: list[str | Card]) -> None:
    """Answers one message somebody sent, with up to five of our own. A
    token works once and soon expires. Replies do not count towards the
    monthly quota of pushes.
    """
    _send(_REPLY_URL, {"replyToken": reply_token}, messages)


# Deliberately no push_to_group: nothing this app sends goes to a group
# chat.
