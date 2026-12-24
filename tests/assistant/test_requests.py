"""Tests for reading what a message asks for."""

import json
import logging
from datetime import date, timedelta
from typing import Any

import httpx
import pytest

from volleyflow.assistant.requests import (
    COMMANDS,
    Action,
    Asked,
    Which,
    how_soon,
    read_request,
    view_by_keywords,
)

TODAY = date(2031, 8, 14)
GAMES = ["下週二 8/19（二）20:00 週二排球", "下下週二 8/26（二）20:00 週二排球"]


def _read(text: str) -> Asked:
    return read_request(text, TODAY, GAMES)


@pytest.mark.parametrize(
    ("text", "view"),
    [
        ("下一場是什麼時候？", Action.GAMES),
        ("我 8/26 有請假嗎", Action.GAMES),
        ("我現在候補第幾", Action.GAMES),
        ("我還要繳多少", Action.BALANCE),
        ("這季的費用結清了嗎", Action.BALANCE),
        ("上一場的臨打費付了沒", Action.BALANCE),
        ("明天會下雨嗎", Action.OTHER),
        ("你好", Action.OTHER),
    ],
)
def test_keywords_tell_games_from_money(text: str, view: Action) -> None:
    assert view_by_keywords(text) is view


def _ollama(monkeypatch: pytest.MonkeyPatch, content: Any) -> list[dict[str, Any]]:
    """Stands in for Ollama, answering every call with `content`."""
    asked: list[dict[str, Any]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        asked.append({"url": url, **kwargs})
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": content}},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setenv("VOLLEYFLOW_ASSISTANT_OLLAMA_URL", "http://ollama.invalid/")
    return asked


def _answer(**changes: Any) -> str:
    answer = {
        "action": "leave",
        "game": "unsaid",
        "myself": True,
        "people": [],
        "substitute": "",
    }
    return json.dumps(answer | changes)


def test_the_model_is_given_the_message_the_day_and_the_games_to_choose_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _ollama(
        monkeypatch, _answer(action="substitute", game="2", substitute="阿華")
    )

    request = _read("8/26 我不能去，阿華代打")

    assert request == Asked(Action.SUBSTITUTE, game=2, substitute="阿華")
    [call] = asked
    assert call["url"] == "http://ollama.invalid/api/chat"
    system, user = (m["content"] for m in call["json"]["messages"])
    assert user == "8/26 我不能去，阿華代打"
    assert "今天是2031/08/14（四）。" in system
    assert "1. 下週二 8/19（二）20:00 週二排球\n2. 下下週二 8/26" in system
    choices = call["json"]["format"]["properties"]["game"]["enum"]
    assert choices == ["1", "2", "unsaid", "several", "unlisted"]


def test_people_are_taken_from_the_message_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ollama(
        monkeypatch,
        _answer(
            action="sign_up", game="1", myself=False, people=[" 阿華 ", "小美", ""]
        ),
    )

    request = _read("下週二幫阿華跟小美報名")

    assert request == Asked(
        Action.SIGN_UP, game=1, myself=False, people=("阿華", "小美")
    )


def test_a_request_for_nobody_is_for_the_person_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ollama(monkeypatch, _answer(action="sign_up", myself=False))

    assert _read("我要打下一場") == Asked(
        Action.SIGN_UP, game=Which.UNSAID, myself=True
    )


@pytest.mark.parametrize(
    "content",
    [
        "",
        "leave",
        "[]",
        "{}",
        _answer(action="settle_season"),
        _answer(action=None),
        _answer(game="next"),
        _answer(people=None),
        _answer(people=["小美"]),
        _answer(substitute="阿強"),
        None,
    ],
    ids=[
        "empty",
        "not json",
        "a list",
        "nothing in it",
        "an action off the list",
        "no action",
        "a game off the list",
        "no people list",
        "a person nobody mentioned",
        "a substitute nobody mentioned",
        "no content",
    ],
)
def test_an_answer_that_is_not_a_request_leaves_only_a_view(
    monkeypatch: pytest.MonkeyPatch, content: Any
) -> None:
    _ollama(monkeypatch, content)

    assert _read("8/26 我要請假") == Asked(Action.GAMES)


def test_a_model_that_cannot_be_reached_leaves_only_a_view(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def post(url: str, **_kwargs: Any) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out while sending 8/26 我要請假")

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setenv("VOLLEYFLOW_ASSISTANT_OLLAMA_URL", "http://ollama.invalid")

    with caplog.at_level(logging.WARNING):
        request = _read("8/26 我要請假")

    assert request == Asked(Action.GAMES)
    assert "ConnectTimeout" in caplog.text
    assert "請假" not in caplog.text


def test_a_command_said_on_its_own_needs_no_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _ollama(monkeypatch, _answer(action="other"))

    requests = {text: _read(f" {text}\n") for text in COMMANDS}

    assert requests == {text: Asked(action) for text, action in COMMANDS.items()}
    assert asked == []


def test_no_model_is_asked_unless_one_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _ollama(monkeypatch, _answer())
    monkeypatch.delenv("VOLLEYFLOW_ASSISTANT_OLLAMA_URL")

    assert _read("我還要繳多少") == Asked(Action.BALANCE)
    assert asked == []


def test_days_are_named_the_way_people_say_them() -> None:
    # Thursday, so the week turns after three more days.
    said = {
        ahead: how_soon(TODAY + timedelta(days=ahead), TODAY)
        for ahead in (0, 1, 2, 3, 4, 10, 11, 17, 18, 25)
    }

    assert said == {
        0: "今天",
        1: "明天",
        2: "後天",
        3: "本週日",
        4: "下週一",
        10: "下週日",
        11: "下下週一",
        17: "下下週日",
        18: "3 週後",
        25: "4 週後",
    }
