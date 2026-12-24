"""Scores how well the assistant reads what a message asks for.

    uv run python scripts/assistant_eval.py
    uv run python scripts/assistant_eval.py --ollama http://127.0.0.1:11434

Without --ollama only what works with no model is scored: choosing a view by
keywords. What follows from a request is decided by
rules and covered by the test suite; reading it is the only part that can
be right or wrong by degrees.
"""

import argparse
import sys
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from typing import NotRequired, TypedDict

import httpx
import yaml

from volleyflow.assistant.requests import (
    DEFAULT_MODEL,
    Action,
    Asked,
    how_soon,
    request_by_model,
    view_by_keywords,
)

MESSAGES = Path(__file__).resolve().parents[1] / "tests" / "assistant" / "messages.yaml"
TODAY = date(2031, 8, 14)
GAMES = [
    f"{how_soon(day, TODAY)} {day.month}/{day.day}{rest}"
    for day, rest in (
        (date(2031, 8, 19), "（二）20:00 週二排球"),
        (date(2031, 8, 26), "（二）20:00 週二排球"),
        (date(2031, 8, 27), "（三）19:00 砂潮球隊"),
        (date(2031, 9, 2), "（二）20:00 週二排球"),
        (date(2031, 9, 9), "（二）20:00 週二排球"),
    )
]
_VIEWS = {Action.GAMES, Action.BALANCE, Action.OTHER}
_FAILURES = (httpx.HTTPError, ValueError, KeyError, TypeError)


class Message(TypedDict):
    message: str
    kind: str
    actions: list[str]
    set: str
    game: NotRequired[list[int | str]]
    people: NotRequired[list[str]]
    myself: NotRequired[bool]
    substitute: NotRequired[str]


def load_messages() -> list[Message]:
    messages: list[Message] = yaml.safe_load(MESSAGES.read_text(encoding="utf-8"))
    return messages


def what_is_wrong(message: Message, asked: Asked) -> str | None:
    """The first part of the request that was misread, or None."""
    if asked.action not in message["actions"]:
        return asked.action.value
    if asked.action in _VIEWS:
        return None
    if "game" in message and asked.game not in message["game"]:
        return f"{asked.action} game={asked.game}"
    if "people" in message and sorted(asked.people) != sorted(message["people"]):
        return f"{asked.action} people={list(asked.people)}"
    if "myself" in message and asked.myself != message["myself"]:
        return f"{asked.action} myself={asked.myself}"
    if "substitute" in message and asked.substitute != message["substitute"]:
        return f"{asked.action} substitute={asked.substitute}"
    return None


def misses(
    messages: list[Message], read: Callable[[str], Asked], pause: float = 0
) -> tuple[list[tuple[Message, str]], list[float]]:
    """The messages misread, with what was made of them, and how long every
    reading took.
    """
    wrong = []
    seconds = []
    for message in messages:
        start = perf_counter()
        try:
            mistake = what_is_wrong(message, read(message["message"]))
        except _FAILURES as exc:
            mistake = type(exc).__name__
        seconds.append(perf_counter() - start)
        if mistake is not None:
            wrong.append((message, mistake))
        sleep(pause)
    return wrong, seconds


def report(
    name: str,
    messages: list[Message],
    wrong: list[tuple[Message, str]],
    seconds: list[float],
) -> str:
    asked = Counter(message["kind"] for message in messages)
    missed = Counter(message["kind"] for message, _ in wrong)
    right = len(messages) - len(wrong)
    total = f"{right}/{len(messages)} ({right / len(messages):.0%})"
    lines = [
        f"{name}: {total}, median {median(seconds) * 1000:.0f} ms",
        *(f"  {kind:<12}{n - missed[kind]}/{n}" for kind, n in asked.items()),
        *(f"  {mistake} <- {message['message']}" for message, mistake in wrong),
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--ollama", metavar="URL", help="also score a local model")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--set", choices=("seen", "unseen"), help="only one set")
    parser.add_argument(
        "--pause", type=float, default=0, help="seconds to rest between messages"
    )
    args = parser.parse_args()

    messages = [m for m in load_messages() if args.set in (None, m["set"])]

    def without_a_model(text: str) -> Asked:
        return Asked(view_by_keywords(text))

    print(report("no model", messages, *misses(messages, without_a_model)))
    if args.ollama:

        def ask(text: str) -> Asked:
            return request_by_model(text, TODAY, GAMES, args.ollama, args.model)

        print(report(args.model, messages, *misses(messages, ask, args.pause)))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main())
