"""Every word the assistant says, laid out on cards.

Each reply is a fixed form filled in from the database; no model writes
any of it.
"""

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import groupby

from volleyflow.assistant.cards import (
    ACCENT,
    BAD,
    FAINT,
    GOOD,
    INK,
    PINK,
    SOFT,
    WARN,
    Part,
    bar,
    bubble,
    button,
    card,
    chip,
    columns,
    dated,
    fact,
    in_a_row,
    leads_on,
    opens,
    panel,
    says,
    sends_back,
    separator,
    side_by_side,
    stacked,
    text,
)
from volleyflow.assistant.days import WEEKDAYS, how_soon
from volleyflow.assistant.proposals import (
    Button,
    Money,
    Move,
    Outcome,
    Plan,
    Reason,
    RefusedError,
    Step,
)
from volleyflow.assistant.requests import Action, Which
from volleyflow.assistant.views import (
    Debt,
    MyClub,
    MyGame,
    Night,
    Roster,
    Standing,
    Unpaid,
)
from volleyflow.notify import reminders
from volleyflow.notify.line_client import Card

_APP = "VolleyFlow"

CANCELLED = "已取消，未變更任何紀錄。"
EXPIRED = "確認時間已過，請重新提出。"
UNAVAILABLE = f"目前無法處理，請至 {_APP} 查看。"
CANCEL_DATA = "cancel"

_NAMES = {
    Action.LEAVE: "請假",
    Action.CANCEL_LEAVE: "取消請假",
    Action.SUBSTITUTE: "指定代打",
    Action.SIGN_UP: "報名",
    Action.CANCEL_SIGNUP: "取消報名",
    Action.ROSTER: "查看名單",
    Action.UNPAID: "查看未繳名單",
}

_DONE = {
    Action.LEAVE: "已完成請假",
    Action.CANCEL_LEAVE: "已取消請假",
    Action.SUBSTITUTE: "已指定代打",
    Action.SIGN_UP: "已完成報名",
    Action.CANCEL_SIGNUP: "已取消報名",
}

_MOVE = {
    Move.STANDS_IN: "代打",
    Move.PLAYS: "報名",
    Move.QUEUES: "候補",
    Move.STAYS_ON: "改為臨打",
    Move.LEAVES_COURT: "取消報名",
    Move.LEAVES_QUEUE: "取消候補",
    Move.TAKES_FREED_PLACE: "遞補",
    Move.RETURNS_TO_QUEUE: "退回候補",
}

_MONEY = {
    Money.REFUND_AT_SETTLEMENT: [("退費", "季末結算時退回")],
    Money.REFUND_IF_COVERED: [("遞補", "目前無人"), ("退費", "有人遞補才退費")],
    Money.REFUND_WITHDRAWN: [("退費", "本場不再退費")],
    Money.FEE_EACH: [("費用", "每位 ${}")],
    Money.FEE_ONCE_PLAYING: [("候補費用", "遞補上場才收 ${}")],
    Money.FEE_REMOVED: [("費用", "取消收費 ${}")],
}

_STANDING = {
    Standing.EXPECTED: ("預計出席", GOOD),
    Standing.AWAY: ("已請假", WARN),
    Standing.SIGNED_UP: ("已報名", GOOD),
    Standing.QUEUED: ("候補第 {}", ACCENT),
    Standing.NOT_SIGNED_UP: ("未報名", SOFT),
    Standing.CALLED_OFF: ("本場取消", SOFT),
}


# --- Looking things up --------------------------------------------------


def games_card(clubs: Sequence[tuple[MyClub, list[MyGame]]], today: date) -> Card:
    return card(
        "您的場次",
        [
            bubble(
                club.name,
                "您的場次",
                [
                    stacked([_game_line(game, today) for game in games], spacing="lg")
                    if games
                    else text("目前無未來場次。", size="md")
                ],
                [button(opens("查看全部場次", reminders.APP_URL), "quiet")],
            )
            for club, games in clubs
        ],
    )


def _game_line(game: MyGame, today: date) -> Part:
    night = game.night
    words, color = _STANDING[game.standing]
    off = game.standing is Standing.CALLED_OFF
    line = dated(
        f"{night.day.month}/{night.day.day}",
        f"週{WEEKDAYS[night.day.weekday()]}",
        how_soon(night.day, today),
        night.time,
        [chip(words.format(game.place), color), *([] if off else [leads_on(FAINT)])],
    )
    return line if off else {**line, "action": _roster_action(night)}


def balance_card(balances: Sequence[tuple[MyClub, Decimal]]) -> Card:
    """The clubs are never added up: each is owed to somebody else."""
    lines: list[Part] = []
    for club, balance in balances:
        if balance < 0:
            words, color = "應繳", BAD
        else:
            words, color = ("餘額", GOOD) if balance > 0 else ("已結清", SOFT)
        amount = text(f"${abs(balance):,}", size="xxl", bold=True, color=color, flex=0)
        named = stacked(
            [text(club.name, size="md"), text(words, color=SOFT)],
            flex=1,
        )
        link = opens("帳務明細", reminders._ledger_link(club.club_id))
        lines += [separator(), side_by_side([named, amount], action=link)]
    club_to_open = min(balances, key=lambda pair: pair[1])[0]
    over = balances[0][0].name if len(balances) == 1 else _in_clubs(len(balances))
    details = opens("查看明細", reminders._ledger_link(club_to_open.club_id))
    return card(
        "您的帳務",
        [bubble(over, "您的帳務", lines[1:], [button(details, "quiet")])],
    )


_DEBTS_SHOWN = 12
_DEBTS_SHOWN_EACH = 3
"""With more clubs than two, so that all of them fit in one message."""


def unpaid_card(clubs: Sequence[Unpaid]) -> Card:
    """For an organizer: who still has to be asked, one club to a card."""
    title = "未繳名單"
    most = _DEBTS_SHOWN if len(clubs) <= 2 else _DEBTS_SHOWN_EACH
    link = button(opens(f"開啟 {_APP}", reminders.APP_URL), "quiet")
    return card(
        title,
        [bubble(each.club.name, title, _debts(each, most), [link]) for each in clubs],
    )


def _debts(unpaid: Unpaid, most: int) -> list[Part]:
    everybody = [*unpaid.fees, *unpaid.nights]
    if not everybody:
        return [text("全部已收", size="md", color=GOOD, bold=True)]
    total = sum(debt.amount for debt in everybody)
    parts = [
        side_by_side(
            [
                text(f"{len(everybody)} 人", size="md", flex=1),
                text(f"${total:,}", size="xxl", bold=True, color=BAD, flex=0),
            ]
        )
    ]
    for words, debts in (("季費", unpaid.fees), ("臨打", unpaid.nights)):
        if not debts:
            continue
        lines = [_debt(debt) for debt in debts[:most]]
        if len(debts) > most:
            lines.append(text(f"另有 {len(debts) - most} 人", color=SOFT))
        heading = text(f"{words} {len(debts)}", color=ACCENT, bold=True)
        parts += [separator(), stacked([heading, *lines], spacing="sm")]
    return parts


def _debt(debt: Debt) -> Part:
    name = text(debt.name, size="md")
    asked = (
        [text(f"{debt.through} 報名", size="xs", color=SOFT)] if debt.through else []
    )
    return side_by_side(
        [stacked([name, *asked], flex=1), text(f"${debt.amount:,}", size="md", flex=0)]
    )


def roster_card(roster: Roster, today: date, another: Button | None = None) -> Card:
    """Everybody on court by name, in columns, and what the reader can do
    about their own place.
    """
    night = roster.night
    free = roster.capacity - roster.playing
    count = side_by_side(
        [
            text(f"{roster.playing} / {roster.capacity} 人", size="xl", bold=True),
            chip(f"尚有 {free} 位", GOOD) if free > 0 else chip("已額滿", WARN),
        ]
    )
    groups = [
        stacked(
            [text(f"{label} {len(names)}", color=color, bold=True), columns(names)],
            spacing="sm",
        )
        for label, names, color in (
            ("男", roster.men, ACCENT),
            ("女", roster.women, PINK),
            ("未填性別", roster.unsaid, SOFT),
        )
        if names
    ]
    away = [
        name if substitute is None else f"{name}（代打 {substitute}）"
        for name, substitute in roster.away
    ]
    queued = [f"{place}. {name}" for place, name in enumerate(roster.queued, 1)]
    others = [
        fact(f"{label} {len(names)}", "\n".join(names))
        for label, names in (("請假", away), ("候補", queued))
        if names
    ]
    filled = [(len(roster.men), ACCENT), (len(roster.women), PINK)]
    return card(
        f"{night.club} {night.when} 名單",
        [
            bubble(
                f"{night.club}・{how_soon(night.day, today)}",
                night.when,
                [
                    stacked(
                        [
                            count,
                            bar([*filled, (len(roster.unsaid), SOFT)], roster.capacity),
                        ],
                        spacing="sm",
                    ),
                    *groups,
                    *([separator(), *others] if others else []),
                ],
                in_a_row([*_own_place(roster), *_another(another)]),
            )
        ],
    )


_OWN_PLACE = {
    Standing.EXPECTED: ("請假", Action.LEAVE),
    Standing.AWAY: ("取消請假", Action.CANCEL_LEAVE),
    Standing.SIGNED_UP: ("取消報名", Action.CANCEL_SIGNUP),
    Standing.QUEUED: ("取消候補", Action.CANCEL_SIGNUP),
    Standing.NOT_SIGNED_UP: ("報名", Action.SIGN_UP),
}


def _own_place(roster: Roster) -> list[Part]:
    """Brings up the card to confirm; changes nothing by itself."""
    if roster.standing not in _OWN_PLACE:
        return []
    label, action = _OWN_PLACE[roster.standing]
    about = action in (Action.SIGN_UP, Action.CANCEL_SIGNUP)
    plan = Plan(action, roster.night.game_id, (roster.reader,) if about else ())
    return [button(sends_back(label, Button(Step.SHOW, plan).packed()), "other")]


# --- Changes ------------------------------------------------------------


def confirm_card(
    outcome: Outcome,
    confirm: Button,
    today: date,
    another: Button | None = None,
    *,
    changed_since: bool = False,
) -> Card:
    """What pressing the first button will do."""
    label = f"確認{_name_of(outcome)}"
    cancel = button(sends_back("取消", CANCEL_DATA), "quiet", SOFT)
    buttons = [
        button(sends_back(label, confirm.packed())),
        *in_a_row([*_another(another), cancel]),
    ]
    warning = [text("名單已有異動，請重新確認。", size="md", color=WARN, bold=True)]
    return card(
        f"{label}：{outcome.night.club} {outcome.night.when}",
        [
            bubble(
                outcome.night.club,
                label,
                [*(warning if changed_since else []), *_what_happens(outcome, today)],
                buttons,
            )
        ],
    )


def done_card(outcome: Outcome, today: date) -> Card:
    title = _DONE[outcome.action]
    if outcome.whose is not None:
        title = f"已為{outcome.whose}{_NAMES[outcome.action]}"
    elif _only_queues(outcome):
        title = "已加入候補"
    return card(
        f"{title}：{outcome.night.club} {outcome.night.when}",
        [
            bubble(
                outcome.night.club,
                title,
                _what_happens(outcome, today),
                [button(_roster_action(outcome.night), "quiet")],
                color=GOOD,
            )
        ],
    )


def _what_happens(outcome: Outcome, today: date) -> list[Part]:
    # Whose leave it is, when not the reader's own, is in the title.
    moves = [
        fact(_MOVE[move], "、".join(name for _, name in names))
        for move, names in groupby(outcome.moves, key=lambda step: step[0])
        if move not in (Move.AWAY, Move.BACK)
    ]
    money = [
        fact(label, value.format(amount))
        for part, amount in outcome.money
        for label, value in _MONEY[part]
    ]
    details = [stacked([*moves, *money], spacing="md")] if moves or money else []
    return [_night_panel(outcome.night, today), *details]


def _name_of(outcome: Outcome) -> str:
    if outcome.whose is not None:
        return f"為{outcome.whose}{_NAMES[outcome.action]}"
    return "加入候補" if _only_queues(outcome) else _NAMES[outcome.action]


def _only_queues(outcome: Outcome) -> bool:
    moves = {move for move, _ in outcome.moves}
    return outcome.action is Action.SIGN_UP and moves == {Move.QUEUES}


def _another(another: Button | None) -> list[Part]:
    if another is None:
        return []
    return [button(sends_back("其他場次", another.packed()), "quiet")]


def _night_panel(night: Night, today: date) -> Part:
    return panel(night.when, how_soon(night.day, today))


def _roster_action(night: Night) -> Part:
    shown = Button(Step.SHOW, Plan(Action.ROSTER, night.game_id))
    return sends_back(_NAMES[Action.ROSTER], shown.packed())


# --- Asking, and saying no ----------------------------------------------

_WHY_ASK = {
    Which.UNSAID: None,
    Which.SEVERAL: "一次辦理一場，請逐場選擇。",
    Which.UNLISTED: "該日期沒有場次，以下為近期場次。",
}


def choices_card(
    why: Which,
    choices: Sequence[tuple[Plan, Night]],
    today: date,
    whose: str | None = None,
) -> Card:
    """Every choice leads to the card for that game, never to a change."""
    clubs = {night.club_id for _, night in choices}
    over = choices[0][1].club if len(clubs) == 1 else _in_clubs(len(clubs))
    actions = {plan.action for plan, _ in choices}
    title = f"{_NAMES[choices[0][0].action]}：選擇場次"
    if len(actions) > 1:
        # 不去了 can be a leave in one club and a cancelled signup in another.
        title = "選擇場次"
    if whose is not None:
        title = f"{whose}・{title}"
    reason = _WHY_ASK[why]

    def note(plan: Plan, night: Night) -> str:
        parts = [night.club] if len(clubs) > 1 else []
        parts.append(how_soon(night.day, today))
        if len(actions) > 1:
            parts.append(_NAMES[plan.action])
        return "・".join(parts)

    return card(
        title,
        [
            bubble(
                over,
                title,
                [
                    *([text(reason, size="md")] if reason else []),
                    *(
                        panel(
                            night.when,
                            note(plan, night),
                            action=sends_back(
                                f"{night.club} {night.when}",
                                Button(Step.SHOW, plan).packed(),
                            ),
                        )
                        for plan, night in choices
                    ),
                ],
            )
        ],
    )


def _in_clubs(count: int) -> str:
    return f"您參加的 {count} 個球隊"


_EXAMPLES = ["{}請假", "{}幫小美報名", "{}請假，小明代打", "{}有誰會來"]
"""Each is read by rules, so it works as written with no model."""


def menu_card(
    example: date,
    today: date,
    *,
    understood: bool = False,
    somebody: str | None = None,
) -> Card:
    """When a message cannot be placed, or help is asked for: what there is
    to choose from, and what to write instead, on a day there is a game. Each
    button says one of requests.COMMANDS.

    An organizer is shown more, with `somebody` they may act for in the
    example, since only a name in their club is read as one.
    """
    examples = [*_EXAMPLES, *([f"{somebody}{{}}請假"] if somebody else [])]
    organizers = [button(says("未繳名單"), "other")] if somebody else []
    soon = how_soon(example, today)
    # 3 週後 is no way to name a day.
    day = f"{example.month}/{example.day} " if soon.endswith("後") else soon
    return card(
        "請選擇事項",
        [
            bubble(
                _APP if understood else "無法確定您的意思",
                "請選擇事項",
                [
                    stacked(
                        [
                            text("也可以直接輸入，例如：", color=SOFT),
                            *(text(f"「{words.format(day)}」") for words in examples),
                        ],
                        spacing="sm",
                    )
                ],
                [
                    button(says("請假")),
                    button(says("報名")),
                    button(says("場次"), "other"),
                    button(says("名單"), "other"),
                    button(says("帳務"), "other"),
                    *organizers,
                ],
            )
        ],
    )


def no_club_card() -> Card:
    return card(
        "目前無所屬球隊",
        [
            bubble(
                _APP,
                "目前無所屬球隊",
                [text("請由球隊的邀請連結加入。", size="md")],
                [button(opens(f"開啟 {_APP}", reminders.APP_URL), "quiet")],
            )
        ],
    )


def refusal_card(
    refused: RefusedError | str,
    action: Action,
    today: date,
    night: Night | None = None,
    another: Button | None = None,
    whose: str | None = None,
) -> Card:
    """Why nothing was done: one of the assistant's own reasons, or the
    English detail of a refusal by the API.
    """
    title, color = f"無法{_NAMES[action]}", BAD
    if (
        isinstance(refused, RefusedError)
        and refused.reason is Reason.SUBSTITUTE_UNNAMED
    ):
        title, color = _NAMES[action], INK
    where = [_night_panel(night, today)] if night is not None else []
    buttons = _another(another)
    if night is not None and action is not Action.ROSTER:
        buttons.append(button(_roster_action(night), "quiet"))
    buttons = in_a_row(buttons)
    if not buttons:
        buttons.append(button(opens(f"開啟 {_APP}", reminders.APP_URL), "quiet"))
    return card(
        title,
        [
            bubble(
                night.club if night is not None else _APP,
                title,
                [*where, text(reason_for(refused, whose), size="md")],
                buttons,
                color=color,
            )
        ],
    )


def reason_for(refused: RefusedError | str, whose: str | None = None) -> str:
    who = whose or "您"
    if isinstance(refused, RefusedError):
        return _REASON[refused.reason].format(refused.detail, who=who)
    for pattern, words in _API_REFUSAL:
        if found := re.search(pattern, refused):
            return words.format(*found.groups(), who=who)
    return f"目前無法辦理，請至 {_APP} 查看。"


_REASON = {
    Reason.SOMEBODY_ELSES_LEAVE: "僅能辦理您本人的請假。",
    Reason.ONE_AT_A_TIME: "請假一次辦理一位，請分開輸入。",
    Reason.ORGANIZERS_ONLY: "僅管理員可以查看。",
    Reason.NO_GAMES: "目前無未來場次。",
    Reason.NOT_FIXED: "{who}不是固定成員，無需請假。如已報名，請取消報名。",
    Reason.FIXED_ALREADY: (
        "您是固定成員，本來就會出席，無需報名。"
        "為朋友報名時，請寫明姓名，例如：「幫小美報名」。"
    ),
    Reason.NO_LEAVE_AHEAD: "近期場次中，沒有{who}的請假紀錄。",
    Reason.NO_SIGNUP_AHEAD: "近期場次中，沒有報名紀錄。",
    Reason.SUBSTITUTE_UNNAMED: "請一併提供代打者的姓名，例如：「1/5 請假，小明代打」。",
    Reason.SUBSTITUTE_ALREADY: "{}已是{who}本場的代打。",
    Reason.NOBODY_BY_THAT_NAME: (
        f"球隊中查無「{{}}」。第一次參加的朋友，請至 {_APP} 報名。"
    ),
    Reason.SEVERAL_BY_THAT_NAME: "有多位成員符合「{}」，請提供完整姓名。",
    Reason.NO_LEAVE: "本場沒有{who}的請假紀錄。",
    Reason.NO_SIGNUP: "本場沒有{}的報名紀錄。",
    Reason.PAST_DEADLINE: "更動期限為 {}，已經截止。如有急事，請聯絡管理員。",
}

_API_REFUSAL = [
    (r"^Past this season's change deadline", "已過本場更動期限。"),
    (r"^Season is already settled$", "本季已結算，名單無法變更。"),
    (r"^This game is cancelled, so its roster", "本場已取消，名單無法變更。"),
    (r"^Player is not a fixed member of this", "{who}不是本季的固定成員，無需請假。"),
    (r"already has an absence recorded", "{who}本場已經請假。"),
    (r"^That person has their own account", "對方有 LINE 帳號，須由本人報名。"),
    (
        r"^(.+) is a fixed member of this season and is",
        "{}是本季固定成員，本來就會出席，無法代打。",
    ),
    (r"^(.+) is a fixed member of this season —", "{}是本季固定成員，無需報名。"),
    (r"^That player is already signed up", "對方已在本場名單上。"),
    (r"^(.+) is already signed up for this game$", "{}已在本場名單上。"),
    (r"^(.+) is already on the waitlist", "{}已在本場候補名單上。"),
    (r"^This game is full \(", "本場已額滿，且臨打皆為指定代打，無法再安排。"),
    (r"^Already cancelled$|^This absence was cancelled$", "先前已經取消。"),
    (
        r"^You can only do that for yourself|^Only this club's organizer can",
        "僅本人、報名者或管理員可以辦理。",
    ),
    (r"^You are not a member of this club$", "您不是這個球隊的成員。"),
    (r"^Waiting for the organizer to approve you$", "加入申請尚未核准。"),
]
