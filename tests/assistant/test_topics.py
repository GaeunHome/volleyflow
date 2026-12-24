"""Tests for deciding what a message is about."""

import json
import logging
from typing import Any

import httpx
import pytest

from volleyflow.assistant import topics
from volleyflow.assistant.topics import Topic, read_topic, topic_by_keywords


@pytest.mark.parametrize(
    ("text", "topic"),
    [
        ("下一場是什麼時候？", Topic.GAMES),
        ("我 8/26 有請假嗎", Topic.GAMES),
        ("我現在候補第幾", Topic.GAMES),
        ("我還要繳多少", Topic.BALANCE),
        ("這季的費用結清了嗎", Topic.BALANCE),
        ("上一場的臨打費付了沒", Topic.BALANCE),
        ("明天會下雨嗎", Topic.OTHER),
        ("你好", Topic.OTHER),
    ],
)
def test_keywords_tell_games_from_money(text: str, topic: Topic) -> None:
    assert topic_by_keywords(text) is topic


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


def test_a_configured_model_decides_and_is_given_only_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _ollama(monkeypatch, json.dumps({"topic": "balance"}))

    topic = read_topic("下一場是什麼時候？")

    assert topic is Topic.BALANCE
    [call] = asked
    assert call["url"] == "http://ollama.invalid/api/chat"
    assert [m["content"] for m in call["json"]["messages"]] == [
        topics.PROMPT,
        "下一場是什麼時候？",
    ]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "balance",
        "[]",
        "{}",
        json.dumps({"topic": "everyone"}),
        json.dumps({"topic": None}),
        None,
    ],
)
def test_an_answer_outside_the_three_topics_is_left_to_the_keywords(
    monkeypatch: pytest.MonkeyPatch, content: Any
) -> None:
    _ollama(monkeypatch, content)

    assert read_topic("下一場是什麼時候？") is Topic.GAMES


def test_a_model_that_cannot_be_reached_is_left_to_the_keywords(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def post(url: str, **_kwargs: Any) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out while sending 下一場")

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setenv("VOLLEYFLOW_ASSISTANT_OLLAMA_URL", "http://ollama.invalid")

    with caplog.at_level(logging.WARNING):
        topic = read_topic("下一場是什麼時候？")

    assert topic is Topic.GAMES
    assert "ConnectTimeout" in caplog.text
    assert "下一場" not in caplog.text


def test_no_model_is_asked_unless_one_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _ollama(monkeypatch, json.dumps({"topic": "other"}))
    monkeypatch.delenv("VOLLEYFLOW_ASSISTANT_OLLAMA_URL")

    assert read_topic("我還要繳多少") is Topic.BALANCE
    assert asked == []
