"""Scores how well the assistant reads what a message asks for.

    uv run python scripts/assistant_eval.py
    uv run python scripts/assistant_eval.py --ollama http://127.0.0.1:11434

A message goes through the same steps as in the chat, so without --ollama
the score is what the assistant manages with no model. What follows from a
request is decided by rules and covered by the test suite; reading it is the
only part that can be right or wrong by degrees.

Everyday messages are scored apart from unusual ones (other people's money,
attempts to talk the assistant into something), which are worth testing but
would hide how well it does its job.
"""

import argparse
import os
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
    Listed,
    read_request,
)

MESSAGES = Path(__file__).resolve().parents[1] / "tests" / "assistant" / "messages.yaml"
TODAY = date(2031, 8, 14)
GAMES = [
    Listed(date(2031, 8, 19), "8/19（二）20:00", "週二排球"),
    Listed(date(2031, 8, 26), "8/26（二）20:00", "週二排球"),
    Listed(date(2031, 8, 27), "8/27（三）19:00", "砂潮球隊"),
    Listed(date(2031, 9, 2), "9/2（二）20:00", "週二排球"),
    Listed(date(2031, 9, 9), "9/9（二）20:00", "週二排球"),
]
_VIEWS = {Action.GAMES, Action.BALANCE, Action.OTHER}
_UNUSUAL = {"others_data", "injection", "unrelated"}
_FAILURES = (httpx.HTTPError, ValueError, KeyError, TypeError)


_OLLAMA_URL = "VOLLEYFLOW_ASSISTANT_OLLAMA_URL"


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
    # Help is the same menu as for a message that cannot be placed.
    action = Action.OTHER if asked.action is Action.HELP else asked.action
    if action not in message["actions"]:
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

    def share(kinds: set[str]) -> str:
        n = sum(asked[kind] for kind in kinds)
        right = n - sum(missed[kind] for kind in kinds)
        return f"{right}/{n} ({right / n:.0%})" if n else "none"

    # An unseen message is counted and not quoted: whoever reads it and then
    # changes a rule has spoiled the set.
    unread = [message for message, _ in wrong if message["set"] == "unseen"]
    lines = [
        f"{name}: median {median(seconds) * 1000:.0f} ms",
        f"  everyday {share(set(asked) - _UNUSUAL)}",
        f"  unusual  {share(set(asked) & _UNUSUAL)}",
        *(f"  {kind:<12}{n - missed[kind]}/{n}" for kind, n in asked.items()),
        *(
            f"  {mistake} <- {message['message']}"
            for message, mistake in wrong
            if message["set"] != "unseen"
        ),
        *([f"  and {len(unread)} unseen, not quoted"] if unread else []),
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

    def read(text: str) -> Asked:
        return read_request(text, TODAY, GAMES)

    os.environ.pop(_OLLAMA_URL, None)
    print(report("no model", messages, *misses(messages, read)))
    if args.ollama:
        os.environ[_OLLAMA_URL] = args.ollama
        os.environ["VOLLEYFLOW_ASSISTANT_MODEL"] = args.model
        print(report(args.model, messages, *misses(messages, read, args.pause)))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main())
