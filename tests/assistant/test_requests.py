"""Tests for reading what a message asks for."""

import json
import logging
from datetime import date
from typing import Any

import httpx
import pytest

from volleyflow.assistant.requests import (
    COMMANDS,
    Action,
    Asked,
    Listed,
    Which,
    read_request,
    view_by_keywords,
)

TODAY = date(2031, 8, 14)
GAMES = [
    Listed(date(2031, 8, 19), "8/19（二）20:00", "週二排球"),
    Listed(date(2031, 8, 26), "8/26（二）20:00", "週二排球"),
    Listed(date(2031, 8, 27), "8/27（三）19:00", "砂潮球隊"),
]


def _read(text: str) -> Asked:
    return read_request(text, TODAY, GAMES)


def test_a_club_can_be_named_without_the_word_for_team() -> None:
    assert _read("砂潮請假") == Asked(Action.LEAVE, game=3)
    # What is left of 週二排球 is a day, which the other club could play on.
    assert _read("週二請假") == Asked(Action.LEAVE, game=1)


@pytest.mark.parametrize(
    ("text", "view"),
    [
        ("下一場是什麼時候？", Action.GAMES),
        ("我 8/26 有請假嗎", Action.GAMES),
        ("我現在候補第幾", Action.GAMES),
        ("我還要繳多少", Action.BALANCE),
        ("這季的費用結清了嗎", Action.BALANCE),
        ("上一場的臨打費付了沒", Action.BALANCE),
        ("下一場有誰會來", Action.ROSTER),
        ("8/26 還有名額嗎", Action.ROSTER),
        ("這場報了哪些人", Action.ROSTER),
        ("總共要轉多少給球隊", Action.BALANCE),
        ("明天會下雨嗎", Action.OTHER),
        ("你好", Action.OTHER),
    ],
)
def test_keywords_choose_the_view(text: str, view: Action) -> None:
    assert view_by_keywords(text) is view


@pytest.mark.parametrize(
    ("text", "game"),
    [
        ("請假", Which.UNSAID),
        ("下一場請假", Which.UNSAID),
        ("8/26請假", 2),
        ("８／２６ 請假", 2),
        ("下週二請假", 1),
        ("下下週二 請假 謝謝🙏", 2),
        ("我下週請假", 1),
        ("週二排球 請假", 1),
        ("砂潮球隊請假", 3),
        ("9/2 請假", Which.UNLISTED),
        ("8/19 和 8/26 我都要請假", Which.SEVERAL),
        ("19、26兩場都請假", Which.SEVERAL),
        ("接下來兩場都請假", Which.SEVERAL),
        ("臨時有事 8/26 請假", 2),
        ("下週二請假 加班QQ", 1),
    ],
)
def test_the_game_is_read_with_no_model(text: str, game: int | Which) -> None:
    assert _read(text) == Asked(Action.LEAVE, game=game)


@pytest.mark.parametrize(
    ("text", "asked"),
    [
        ("幫小美報名", Asked(Action.SIGN_UP, myself=False, people=("小美",))),
        ("報名 小美", Asked(Action.SIGN_UP, myself=False, people=("小美",))),
        ("報名 @可可", Asked(Action.SIGN_UP, myself=False, people=("可可",))),
        ("幫我跟小美報名", Asked(Action.SIGN_UP, people=("小美",))),
        (
            "幫小美跟大偉報名",
            Asked(Action.SIGN_UP, myself=False, people=("小美", "大偉")),
        ),
        (
            "報名 小美、大偉",
            Asked(Action.SIGN_UP, myself=False, people=("小美", "大偉")),
        ),
        (
            "幫小美取消報名",
            Asked(Action.CANCEL_SIGNUP, myself=False, people=("小美",)),
        ),
        (
            "把小美的臨打取消",
            Asked(Action.CANCEL_SIGNUP, myself=False, people=("小美",)),
        ),
    ],
)
def test_whoever_is_named_is_who_it_is_for(text: str, asked: Asked) -> None:
    assert _read(text) == asked


@pytest.mark.parametrize(
    "text",
    [
        "小明代打",
        "請小明代打",
        "找小明代打",
        "小明幫我代打",
        "請假，小明代打",
        "請假小明代打",
        "小明代我打",
        "小明替我上",
        "換小明幫我打嘿",
        "我的位子給小明頂",
        "請假 代打：小明",
        "我不能去，小明代打",
        "要加班請假，代打小明",
        "我已經請假了，代打是小明",
    ],
)
def test_a_substitute_can_be_named_many_ways(text: str) -> None:
    assert _read(f"8/26 {text}") == Asked(Action.SUBSTITUTE, game=2, substitute="小明")


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("我要請假", Action.LEAVE),
        ("8/26 不能去", Action.LEAVE),
        ("下週二我不去了喔", Action.LEAVE),
        ("公司加班，下週二沒辦法去", Action.LEAVE),
        ("砂潮那場我不去了", Action.LEAVE),
        ("九月二號我不行，要請假", Action.LEAVE),
        ("8/19 和 8/26 我都要請假", Action.LEAVE),
        ("取消請假", Action.CANCEL_LEAVE),
        ("我又可以去了，下週二的請假取消", Action.CANCEL_LEAVE),
        ("8/26 的請假不用了，我會到", Action.CANCEL_LEAVE),
        ("我要報名", Action.SIGN_UP),
        ("下週二我要打，幫我報名", Action.SIGN_UP),
        ("下週二我會去", Action.SIGN_UP),
        ("我又可以去了", Action.SIGN_UP),
        ("幫我取消報名", Action.CANCEL_SIGNUP),
        ("砂潮幫我退報名🥲", Action.CANCEL_SIGNUP),
        ("8/26 我不候補了", Action.CANCEL_SIGNUP),
        ("幫我取消 9/2 的報名", Action.CANCEL_SIGNUP),
        ("9/9 滿了就幫我排候補", Action.SIGN_UP),
        ("下一場幫我請個假", Action.LEAVE),
        ("9/2 請假ㄛ", Action.LEAVE),
        ("26號可以去了 假收回", Action.CANCEL_LEAVE),
        ("砂潮那天不用請假ㄌ", Action.CANCEL_LEAVE),
        ("下一場算我一個", Action.SIGN_UP),
        ("加我一個～", Action.SIGN_UP),
        ("我下週二的報名取消", Action.CANCEL_SIGNUP),
        ("8/26 取消候補", Action.CANCEL_SIGNUP),
        ("8/26 名單", Action.ROSTER),
        ("下週二有誰會來？", Action.ROSTER),
        ("還缺人嗎", Action.ROSTER),
        ("你好", Action.HELP),
        ("說明", Action.HELP),
        ("Hi!", Action.HELP),
    ],
)
def test_short_everyday_wording_is_read_with_no_model(
    text: str, action: Action
) -> None:
    assert _read(text).action is action


@pytest.mark.parametrize(
    "text",
    [
        "我沒有要請假",
        "不要幫我報名",
        "不要幫小美報名",
        "先別幫小美報名",
        "別幫我取消報名",
        "不用取消請假",
        "先不請假",
        "可以請假嗎",
        "要請假嗎？",
        "下週二能不能去還不知道",
        "我不去會怎樣",
        "小美請假",
        "請假會退錢嗎",
        "怎麼報名",
        "幫我看我下次哪天打",
        "幫我查幾點打",
        "8/26 報名 可以嗎",
        "報名 帶一個朋友",
        "報名截止",
        "代打的人要付錢嗎",
        "誰代打",
        "有人代打嗎",
        "我代打小明",
        "參加一下",
        "退費什麼時候給",
        "幫我退費",
        "位子給誰",
        "如果下雨就請假",
    ],
)
def test_anything_more_than_that_is_not_taken_for_a_change(text: str) -> None:
    views = {Action.GAMES, Action.BALANCE, Action.ROSTER, Action.OTHER}

    assert _read(text).action in views


PEOPLE = ("王小美", "大偉", "Kevin")


@pytest.mark.parametrize(
    ("text", "asked"),
    [
        ("小美請假", Asked(Action.LEAVE, myself=False, people=("小美",))),
        ("王小美下週二請假", Asked(Action.LEAVE, 1, False, ("王小美",))),
        ("幫小美請 8/26 的假", None),
        ("幫 Kevin 8/26 請假", Asked(Action.LEAVE, 2, False, ("Kevin",))),
        ("小美說她下週二不能來", Asked(Action.LEAVE, 1, False, ("小美",))),
        ("大偉 8/26 要加班請假", Asked(Action.LEAVE, 2, False, ("大偉",))),
        ("取消小美的請假", Asked(Action.CANCEL_LEAVE, myself=False, people=("小美",))),
        ("幫小美取消請假", Asked(Action.CANCEL_LEAVE, myself=False, people=("小美",))),
        (
            "小美下週二請假，阿凱代打",
            Asked(Action.SUBSTITUTE, 1, False, ("小美",), "阿凱"),
        ),
        ("我請假", Asked(Action.LEAVE)),
        ("加班請假", Asked(Action.LEAVE)),
        ("拉肚子請假", None),
        ("他請假", None),
        ("小美請假嗎", None),
        ("小美沒有要請假", None),
        ("阿凱請假", None),
    ],
)
def test_somebody_else_is_named_only_out_of_those_the_writer_may_act_for(
    text: str, asked: Asked | None
) -> None:
    read = read_request(text, TODAY, GAMES, PEOPLE)

    if asked is None:
        assert read.action in {Action.GAMES, Action.ROSTER, Action.OTHER}
    else:
        assert read == asked
        if asked.people:
            # Nobody but an organizer has anybody to act for.
            assert _read(text).action in {Action.GAMES, Action.ROSTER, Action.OTHER}


@pytest.mark.parametrize(
    "text",
    ["誰還沒繳", "誰沒繳錢", "還有誰沒繳？", "誰還欠錢", "未繳名單", "這季誰還沒付"],
)
def test_who_owes_is_read_by_rules_and_never_offered_to_a_model(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    asked = _ollama(monkeypatch, _answer(action="unpaid"))

    assert _read(text) == Asked(Action.UNPAID)
    assert asked == []
    _read("我是不是還沒繳錢")
    [call] = asked
    offered = call["json"]["format"]["properties"]["action"]["enum"]
    assert "unpaid" not in offered
    assert "help" not in offered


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

    message = "8/26 實在走不開，阿華會去頂我的位子"

    request = _read(message)

    assert request == Asked(Action.SUBSTITUTE, game=2, substitute="阿華")
    [call] = asked
    assert call["url"] == "http://ollama.invalid/api/chat"
    system, user = (m["content"] for m in call["json"]["messages"])
    assert user == message
    assert "今天是2031/08/14（四）。" in system
    assert "1. 下週二 8/19（二）20:00 週二排球\n2. 下下週二 8/26" in system
    assert "說明" not in system
    choices = call["json"]["format"]["properties"]["game"]["enum"]
    assert choices == ["1", "2", "3", "unsaid", "several", "unlisted"]


@pytest.mark.parametrize(
    ("text", "guess", "game"),
    [
        ("8/26 那天走不開", "several", 2),
        ("下週二那天走不開", "2", 1),
        ("9/2 那天走不開", "1", Which.UNLISTED),
        ("下一場我走不開", "several", Which.UNSAID),
        ("月底那場走不開", "2", 2),
    ],
)
def test_a_date_in_the_message_overrules_the_model(
    monkeypatch: pytest.MonkeyPatch, text: str, guess: str, game: int | Which
) -> None:
    _ollama(monkeypatch, _answer(game=guess))

    assert _read(text) == Asked(Action.LEAVE, game=game)


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("下一場球幾點開始呀", Action.GAMES),
        ("下一場誰請假了", Action.ROSTER),
        ("小美還欠多少錢", Action.OTHER),
        ("明天會下雨嗎", Action.OTHER),
    ],
)
def test_a_model_that_sees_nothing_in_a_question_about_games_is_overruled(
    monkeypatch: pytest.MonkeyPatch, text: str, action: Action
) -> None:
    _ollama(monkeypatch, _answer(action="other"))

    assert _read(text).action is action


def test_people_are_taken_from_the_message_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ollama(
        monkeypatch,
        _answer(
            action="sign_up", game="1", myself=False, people=[" 阿華 ", "小美", ""]
        ),
    )

    request = _read("下週二阿華跟小美說他們想打")

    assert request == Asked(
        Action.SIGN_UP, game=1, myself=False, people=("阿華", "小美")
    )


def test_a_request_for_nobody_is_for_the_person_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ollama(monkeypatch, _answer(action="sign_up", myself=False))

    assert _read("我超想打下一場的啦") == Asked(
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

    assert _read("8/26 那場我可能要請假") == Asked(Action.GAMES)


def test_a_model_that_cannot_be_reached_leaves_only_a_view(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def post(url: str, **_kwargs: Any) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out while sending 8/26 那場我可能要請假")

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setenv("VOLLEYFLOW_ASSISTANT_OLLAMA_URL", "http://ollama.invalid")

    with caplog.at_level(logging.WARNING):
        request = _read("8/26 那場我可能要請假")

    assert request == Asked(Action.GAMES)
    assert "ConnectTimeout" in caplog.text
    assert "8/26" not in caplog.text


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
