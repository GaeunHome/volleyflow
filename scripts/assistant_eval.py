"""Scores how well the assistant tells what a message is about.

    uv run python scripts/assistant_eval.py
    uv run python scripts/assistant_eval.py --ollama http://127.0.0.1:11434

Without --ollama only the keywords are scored. The replies themselves are
fixed forms and are covered by the test suite; choosing the topic is the
only part that can be right or wrong by degrees.
"""

import argparse
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from typing import TypedDict

import httpx
import yaml

from volleyflow.assistant.topics import (
    DEFAULT_MODEL,
    Topic,
    topic_by_keywords,
    topic_by_model,
)

MESSAGES = Path(__file__).resolve().parents[1] / "tests" / "assistant" / "messages.yaml"
_FAILURES = (httpx.HTTPError, ValueError, KeyError, TypeError)


class Message(TypedDict):
    message: str
    kind: str
    topics: list[str]
    set: str


def load_messages() -> list[Message]:
    messages: list[Message] = yaml.safe_load(MESSAGES.read_text(encoding="utf-8"))
    return messages


def misses(
    messages: list[Message], choose: Callable[[str], Topic], pause: float = 0
) -> tuple[list[tuple[Message, str]], list[float]]:
    """The messages given a topic that does not answer them, with what was
    chosen, and how long every choice took.
    """
    wrong = []
    seconds = []
    for message in messages:
        start = perf_counter()
        try:
            chosen = choose(message["message"]).value
        except _FAILURES as exc:
            chosen = type(exc).__name__
        seconds.append(perf_counter() - start)
        if chosen not in message["topics"]:
            wrong.append((message, chosen))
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
        *(f"  {chosen} <- {message['message']}" for message, chosen in wrong),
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
    print(report("keywords", messages, *misses(messages, topic_by_keywords)))
    if args.ollama:

        def ask(text: str) -> Topic:
            return topic_by_model(text, args.ollama, args.model)

        print(report(args.model, messages, *misses(messages, ask, args.pause)))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main())
