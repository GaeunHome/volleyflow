"""The pieces a card is laid out from, in LINE's Flex Message format.

What a card says is in replies.py; this only knows how it looks. Limits
LINE sets: 30 KB a bubble, 50 KB and 12 bubbles a carousel, 40 characters
a button, 300 a postback.
"""

from collections.abc import Sequence
from typing import Any, Literal

from volleyflow.notify.line_client import Card

type Part = dict[str, Any]

# The app's own colours (frontend/css/shared.css, light).
INK = "#151b26"
SOFT = "#5c667a"
FAINT = "#a9b4c4"
ACCENT = "#15618f"
GOOD = "#157a53"
WARN = "#9a5d09"
BAD = "#a83232"
PINK = "#9c3f77"
_PANEL = "#f1f5f9"
_CHIPS = {
    GOOD: "#dcf0e7",
    WARN: "#fbeed6",
    ACCENT: "#dfeaf3",
    PINK: "#f6e3ee",
    SOFT: "#eef1f5",
}

BUBBLES_SHOWN = 8
"""As many as fit in 50 KB when each is full."""
_LABEL_LIMIT = 40


def text(
    words: str,
    *,
    size: str = "sm",
    color: str = INK,
    bold: bool = False,
    flex: int | None = None,
    align: str | None = None,
) -> Part:
    part: Part = {"type": "text", "text": words, "size": size, "color": color}
    if bold:
        part["weight"] = "bold"
    if align is not None:
        part["align"] = align
    if flex is not None:
        part["flex"] = flex
    return {**part, "wrap": True}


def side_by_side(parts: Sequence[Part], *, action: Part | None = None) -> Part:
    return _box("horizontal", parts, spacing="md", alignItems="center", action=action)


def stacked(
    parts: Sequence[Part], *, flex: int | None = None, spacing: str | None = None
) -> Part:
    return _box("vertical", parts, flex=flex, spacing=spacing)


def columns(names: Sequence[str], across: int = 3) -> Part:
    """Names in even columns, so that they can be scanned and counted."""
    lines = []
    for start in range(0, len(names), across):
        line = [text(name, size="md", flex=1) for name in names[start : start + across]]
        line += [_box("vertical", [], flex=1)] * (across - len(line))
        lines.append(_box("horizontal", line, spacing="sm"))
    return stacked(lines, spacing="sm")


def bar(parts: Sequence[tuple[int, str]], whole: int) -> Part:
    """How much of `whole` each part takes up."""
    rest = whole - sum(count for count, _ in parts)
    filled = [(count, color) for count, color in (*parts, (rest, _PANEL)) if count > 0]
    return _box(
        "horizontal",
        [
            _box("vertical", [], flex=count, backgroundColor=color)
            for count, color in filled
        ],
        height="8px",
        cornerRadius="4px",
    )


def fact(label: str, value: str) -> Part:
    return _box(
        "baseline",
        [text(label, color=SOFT, flex=2), text(value, size="md", flex=5)],
        spacing="md",
    )


def panel(title: str, note: str, *, action: Part | None = None) -> Part:
    """The one thing on a card to read first, or one of several to choose."""
    words = [text(title, size="lg" if action is None else "md", bold=True)]
    words.append(text(note, size="xs", color=SOFT))
    inside = [stacked(words, flex=1)]
    if action is not None:
        inside.append(leads_on())
    return _box(
        "horizontal",
        inside,
        alignItems="center",
        backgroundColor=_PANEL,
        cornerRadius="12px",
        paddingAll="12px",
        action=action,
    )


def chip(words: str, color: str) -> Part:
    return _box(
        "vertical",
        [text(words, size="xs", color=color, bold=True, align="center")],
        flex=0,
        backgroundColor=_CHIPS[color],
        cornerRadius="10px",
        paddingTop="3px",
        paddingBottom="3px",
        paddingStart="9px",
        paddingEnd="9px",
    )


def leads_on(color: str = ACCENT) -> Part:
    """The mark on a line that can be pressed."""
    return text("›", size="xl", color=color, flex=0)


def dated(date: str, weekday: str, title: str, note: str, end: Sequence[Part]) -> Part:
    """One game of several: its date as a block, to run the eye down."""
    block = _box(
        "vertical",
        [
            text(date, size="md", bold=True, align="center"),
            text(weekday, size="xs", color=SOFT, align="center"),
        ],
        flex=0,
        width="58px",
        backgroundColor=_PANEL,
        cornerRadius="10px",
        paddingTop="6px",
        paddingBottom="6px",
    )
    words = [text(title, size="md", bold=True)]
    if note:
        words.append(text(note, color=SOFT))
    return side_by_side([block, stacked(words, flex=1), *end])


def separator() -> Part:
    return {"type": "separator"}


def button(
    action: Part, kind: Literal["main", "other", "quiet"] = "main", color: str = ACCENT
) -> Part:
    style = {
        "main": {"style": "primary", "color": color},
        "other": {"style": "secondary", "color": _CHIPS[ACCENT]},
        "quiet": {"style": "link", "color": color},
    }[kind]
    return {"type": "button", "height": "sm", "action": action, **style}


def in_a_row(buttons: Sequence[Part]) -> list[Part]:
    """Buttons that share one line, to keep a card short."""
    if len(buttons) < 2:
        return [*buttons]
    return [_box("horizontal", buttons, spacing="sm")]


def sends_back(label: str, data: str) -> Part:
    """Shows the label in the chat as the member's own words."""
    return {
        "type": "postback",
        "label": label[:_LABEL_LIMIT],
        "displayText": label,
        "data": data,
    }


def says(label: str) -> Part:
    return {"type": "message", "label": label, "text": label}


def opens(label: str, url: str) -> Part:
    return {"type": "uri", "label": label, "uri": url}


def bubble(
    over: str,
    title: str,
    body: Sequence[Part],
    buttons: Sequence[Part] = (),
    *,
    color: str = INK,
) -> Part:
    heading = [
        stacked(
            [
                text(over, size="sm", color=SOFT),
                text(title, size="xl", bold=True, color=color),
            ]
        )
    ]
    part: Part = {
        "type": "bubble",
        "size": "mega",
        "body": _box("vertical", [*heading, *body], spacing="lg", paddingAll="18px"),
    }
    if buttons:
        part["footer"] = _box(
            "vertical",
            buttons,
            spacing="sm",
            paddingTop="none",
            paddingBottom="14px",
            paddingStart="18px",
            paddingEnd="18px",
        )
    return part


def card(summary: str, bubbles: Sequence[Part]) -> Card:
    """Several bubbles are swiped sideways."""
    if len(bubbles) == 1:
        return Card(summary, bubbles[0])
    return Card(summary, {"type": "carousel", "contents": [*bubbles[:BUBBLES_SHOWN]]})


def _box(layout: str, contents: Sequence[Part], **style: Any) -> Part:
    given = {key: value for key, value in style.items() if value is not None}
    return {"type": "box", "layout": layout, "contents": [*contents], **given}
