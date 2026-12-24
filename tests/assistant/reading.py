"""What a person sees on a card, read back out of its layout."""

import json
from collections.abc import Iterator
from typing import Any

from volleyflow.notify.line_client import Card


def words(card: Card) -> list[str]:
    """Every text on it, top to bottom, buttons left out."""
    return [part["text"] for part in _parts(card.contents) if part["type"] == "text"]


def facts(card: Card) -> dict[str, str]:
    """Its label and value lines."""
    return {
        label["text"]: value["text"]
        for part in _parts(card.contents)
        if part.get("layout") == "baseline"
        for label, value in [part["contents"]]
    }


def actions(card: Card) -> dict[str, dict[str, Any]]:
    """What can be pressed, by its label: buttons, and lines to choose."""
    pressed = [part["action"] for part in _parts(card.contents) if "action" in part]
    return {action["label"]: action for action in pressed}


def beyond_lines_limits(card: Card) -> list[str]:
    """What LINE would refuse the card for."""
    whole = card.contents
    bubbles = whole["contents"] if whole["type"] == "carousel" else [whole]
    wrong = [f"{len(bubbles)} bubbles"] if len(bubbles) > 12 else []
    if not 0 < len(card.summary) <= 1500:
        wrong.append("summary")
    if _size(whole) > 50_000 or any(_size(bubble) > 30_000 for bubble in bubbles):
        wrong.append("size")
    wrong += [
        f"empty text in {part}" for part in _parts(whole) if part.get("text") == ""
    ]
    for label, action in actions(card).items():
        if not 0 < len(label) <= 40:
            wrong.append(f"label {label}")
        if (
            len(action.get("displayText", "")) > 300
            or len(action.get("data", "")) > 300
        ):
            wrong.append(f"data of {label}")
    return wrong


def _size(part: dict[str, Any]) -> int:
    return len(json.dumps(part, ensure_ascii=False).encode())


def _parts(part: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield part
    inside = part.get("contents", [])
    for child in [*inside, part.get("body"), part.get("footer")]:
        if child is not None:
            yield from _parts(child)
