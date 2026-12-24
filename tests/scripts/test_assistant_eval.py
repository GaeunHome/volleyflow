"""Tests for the assistant's scoring script and the messages it scores."""

import httpx

from scripts.assistant_eval import Message, load_messages, misses, report
from volleyflow.assistant.topics import Topic


def _message(text: str, kind: str, *topics: str) -> Message:
    return {"message": text, "kind": kind, "topics": list(topics), "set": "seen"}


def test_a_topic_that_does_not_answer_or_no_topic_at_all_is_a_miss() -> None:
    messages = [
        _message("right", "games", "games"),
        _message("either will do", "change", "games", "other"),
        _message("wrong", "balance", "balance"),
        _message("offline", "games", "games"),
    ]

    def choose(text: str) -> Topic:
        if text == "offline":
            raise httpx.ConnectError("refused")
        return Topic.GAMES

    wrong, seconds = misses(messages, choose)

    assert [(m["message"], chosen) for m, chosen in wrong] == [
        ("wrong", "games"),
        ("offline", "ConnectError"),
    ]
    assert len(seconds) == 4
    lines = report("test", messages, wrong, seconds).splitlines()
    assert lines[0].startswith("test: 2/4 (50%), median")
    assert lines[1:] == [
        "  games       1/2",
        "  change      1/1",
        "  balance     0/1",
        "  games <- wrong",
        "  ConnectError <- offline",
    ]


def test_every_message_is_scored_once_against_real_topics() -> None:
    messages = load_messages()

    assert len({m["message"] for m in messages}) == len(messages)
    assert {m["set"] for m in messages} == {"seen", "unseen"}
    assert all(m["topics"] and set(m["topics"]) <= set(Topic) for m in messages)
