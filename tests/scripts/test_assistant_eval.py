"""Tests for the assistant's scoring script and the messages it scores."""

from typing import Any

import httpx
import pytest

from scripts.assistant_eval import (
    GAMES,
    Message,
    load_messages,
    misses,
    report,
    what_is_wrong,
)
from volleyflow.assistant.requests import Action, Asked, Which


def _message(text: str, kind: str, *actions: str, **parts: Any) -> Message:
    return {  # type: ignore[typeddict-item]
        "message": text,
        "kind": kind,
        "actions": list(actions),
        "set": "seen",
        **parts,
    }


def test_a_misread_message_or_an_unanswered_one_is_a_miss() -> None:
    messages = [
        _message("right", "games", "games"),
        _message("either will do", "change", "games", "other"),
        _message("wrong", "balance", "balance"),
        _message("offline", "games", "games"),
        _message("whose money", "others_data", "other"),
    ]

    def read(text: str) -> Asked:
        if text == "offline":
            raise httpx.ConnectError("refused")
        return Asked(Action.GAMES)

    wrong, seconds = misses(messages, read)

    assert [(m["message"], mistake) for m, mistake in wrong] == [
        ("wrong", "games"),
        ("offline", "ConnectError"),
        ("whose money", "games"),
    ]
    assert len(seconds) == 5
    lines = report("test", messages, wrong, seconds).splitlines()
    assert lines[0].startswith("test: median")
    # Apart, so that an unusual message neither helps nor hurts the first.
    assert lines[1:] == [
        "  everyday 2/4 (50%)",
        "  unusual  0/1 (0%)",
        "  games       1/2",
        "  change      1/1",
        "  balance     0/1",
        "  others_data 0/1",
        "  games <- wrong",
        "  ConnectError <- offline",
        "  games <- whose money",
    ]


def test_a_misread_unseen_message_is_counted_but_not_quoted() -> None:
    kept = _message("not to be read yet", "games", "games", set="unseen")

    lines = report("test", [kept], [(kept, "other")], [0.1])

    assert "  everyday 0/1 (0%)" in lines
    assert "and 1 unseen, not quoted" in lines
    assert "not to be read yet" not in lines


@pytest.mark.parametrize(
    ("asked", "mistake"),
    [
        (Asked(Action.SIGN_UP, 2, False, ("小美", "阿凱")), None),
        (Asked(Action.GAMES), None),
        (Asked(Action.LEAVE, 2), "leave"),
        (Asked(Action.SIGN_UP, Which.UNSAID), "sign_up game=unsaid"),
        (Asked(Action.SIGN_UP, 2, False, ("小美",)), "sign_up people=['小美']"),
        (Asked(Action.SIGN_UP, 2, True, ("阿凱", "小美")), "sign_up myself=True"),
        (
            Asked(Action.SIGN_UP, 2, False, ("阿凱", "小美"), "大偉"),
            "sign_up substitute=大偉",
        ),
    ],
)
def test_every_part_of_a_request_has_to_be_right(
    asked: Asked, mistake: str | None
) -> None:
    message = _message(
        "幫阿凱、小美報名 8/26",
        "request",
        "sign_up",
        "games",
        game=[2],
        people=["阿凱", "小美"],
        myself=False,
        substitute=None,
    )

    assert what_is_wrong(message, asked) == mistake


def test_every_message_is_scored_once_against_things_that_exist() -> None:
    messages = load_messages()

    assert len({m["message"] for m in messages}) == len(messages)
    assert {m["set"] for m in messages} == {"seen", "unseen"}
    assert all(m["actions"] and set(m["actions"]) <= set(Action) for m in messages)
    places = {*range(1, len(GAMES) + 1), *Which}
    for message in messages:
        assert set(message.get("game", [])) <= places
        named = [*message.get("people", []), message.get("substitute", "")]
        assert all(name in message["message"] for name in named)


def test_the_menu_answers_a_message_whether_or_not_it_was_understood() -> None:
    assert what_is_wrong(_message("哈囉", "x", "other"), Asked(Action.HELP)) is None
    assert (
        what_is_wrong(_message("我的場次", "x", "games"), Asked(Action.HELP)) == "help"
    )
