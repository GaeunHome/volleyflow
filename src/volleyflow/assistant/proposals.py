"""Carrying out what a member asked for: on trial first, then for real.

The card a member confirms is not a prediction. The change is made by the
same functions the app calls, under the same permission checks, in a
session that keeps nothing until told to; what happened is written on the
card, and the change is undone. When the member confirms, it is made
again and kept only if the outcome is the one the card showed.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple
from urllib.parse import parse_qs, urlencode

from sqlalchemy import or_
from sqlalchemy.orm import Session

from volleyflow.api.routes._attendance import (
    _deadline_at,
    _is_absence_covered,
    _within_change_deadline,
)
from volleyflow.api.routes._locks import _lock_game
from volleyflow.api.routes._money import _night_prices
from volleyflow.api.routes._people import _runs_club
from volleyflow.api.routes.attendance import (
    cancel_absence,
    cancel_drop_in,
    leave_waitlist,
    record_absence,
    set_substitute,
    sign_up_several,
)
from volleyflow.api.schemas import (
    AbsenceCreate,
    DropInBatchCreate,
    DropInBatchEntry,
    SubstituteCreate,
)
from volleyflow.assistant.days import WEEKDAYS
from volleyflow.assistant.requests import Action, Asked, Which
from volleyflow.assistant.views import Night, night_of
from volleyflow.db.models import (
    PLAYING,
    AbsenceRow,
    ClubMemberRow,
    DropInRow,
    GameRow,
    PlayerRow,
    SeasonMemberRow,
    SeasonRow,
)

CHANGES = frozenset(
    {
        Action.LEAVE,
        Action.CANCEL_LEAVE,
        Action.SUBSTITUTE,
        Action.SIGN_UP,
        Action.CANCEL_SIGNUP,
    }
)
_CHOICES_SHOWN = 5


class HeldSession(Session):
    """A session that keeps nothing until told to. Closing it without
    `keep` undoes everything, including what the code it was lent to
    believes it committed.
    """

    def commit(self) -> None:
        self.flush()

    def keep(self) -> None:
        super().commit()


class Reason(StrEnum):
    """Why a request goes no further, when it is not one of the API's own
    refusals.
    """

    SOMEBODY_ELSES_LEAVE = "somebody_elses_leave"
    ONE_AT_A_TIME = "one_at_a_time"
    ORGANIZERS_ONLY = "organizers_only"
    NO_GAMES = "no_games"
    NOT_FIXED = "not_fixed"
    FIXED_ALREADY = "fixed_already"
    NO_LEAVE_AHEAD = "no_leave_ahead"
    NO_SIGNUP_AHEAD = "no_signup_ahead"
    SUBSTITUTE_UNNAMED = "substitute_unnamed"
    SUBSTITUTE_ALREADY = "substitute_already"
    NOBODY_BY_THAT_NAME = "nobody_by_that_name"
    SEVERAL_BY_THAT_NAME = "several_by_that_name"
    NO_LEAVE = "no_leave"
    NO_SIGNUP = "no_signup"
    PAST_DEADLINE = "past_deadline"


_NO_GAME_FITS = {
    Action.LEAVE: Reason.NOT_FIXED,
    Action.SUBSTITUTE: Reason.NOT_FIXED,
    Action.CANCEL_LEAVE: Reason.NO_LEAVE_AHEAD,
    Action.SIGN_UP: Reason.FIXED_ALREADY,
    Action.CANCEL_SIGNUP: Reason.NO_SIGNUP_AHEAD,
}
"""What it means that `_could_be` turned down every game there is."""


class RefusedError(Exception):
    def __init__(self, reason: Reason, detail: str = "") -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Plan:
    """A request with every game and person in it settled."""

    action: Action
    game_id: int
    people: tuple[int, ...] = ()
    """Everybody a signup is for. For leave, the one person it is for when an
    organizer asks on their behalf, and nobody when it is the member's own.
    """
    substitute: int | None = None

    def whose(self, me: PlayerRow) -> int:
        """Whose leave it is."""
        return self.people[0] if self.people else me.id


@dataclass(frozen=True)
class Choices:
    """The games a request could be about, for the member to choose from."""

    why: Which
    plans: tuple[Plan, ...]


class Move(StrEnum):
    AWAY = "away"
    BACK = "back"
    STANDS_IN = "stands_in"
    PLAYS = "plays"
    QUEUES = "queues"
    STAYS_ON = "stays_on"
    """No longer anybody's 代打, and still on court."""
    LEAVES_COURT = "leaves_court"
    LEAVES_QUEUE = "leaves_queue"
    TAKES_FREED_PLACE = "takes_freed_place"
    RETURNS_TO_QUEUE = "returns_to_queue"


class Money(StrEnum):
    REFUND_AT_SETTLEMENT = "refund_at_settlement"
    REFUND_IF_COVERED = "refund_if_covered"
    REFUND_WITHDRAWN = "refund_withdrawn"
    FEE_EACH = "fee_each"
    FEE_ONCE_PLAYING = "fee_once_playing"
    FEE_REMOVED = "fee_removed"


@dataclass(frozen=True)
class Outcome:
    """What a change did, in the terms a card states it."""

    action: Action
    night: Night
    moves: tuple[tuple[Move, str], ...]
    money: tuple[tuple[Money, str], ...] = ()
    whose: str | None = None
    """Whose leave it is, when that is not the person asking."""

    @property
    def digest(self) -> str:
        return hashlib.sha256(repr(self).encode()).hexdigest()[:16]


# --- Settling what was asked --------------------------------------------


def settle(
    db: Session, me: PlayerRow, asked: Asked, nights: Sequence[Night]
) -> Plan | Choices:
    """Finds the game and the people a request means. `nights` is the list
    the message was read against, in the same order.

    A guess is made only where it is hard to get wrong: with one club, a
    request that names no game is about the next one. Anything that could
    be about two games in two clubs is the member's to choose.
    """
    action = asked.action
    if action is Action.LEAVE and asked.substitute is not None:
        action = Action.SUBSTITUTE
    if action is Action.SUBSTITUTE and asked.substitute is None:
        raise RefusedError(Reason.SUBSTITUTE_UNNAMED)

    if isinstance(asked.game, int):
        meant = nights[asked.game - 1]
        same_day = [night for night in nights if night.day == meant.day]
        if len(same_day) > 1:
            plans = _plans_for(db, me, action, asked, same_day)
            if len(plans) > 1:
                return Choices(Which.UNSAID, plans)
        return _plan_for(db, me, action, asked, meant)

    plans = _plans_for(db, me, action, asked, nights)
    if asked.game is Which.UNSAID:
        clubs = {night.club_id for night in nights if _is_in(night, plans)}
        if len(clubs) == 1:
            return plans[0]
    undone = tuple(plan for plan in plans if not _already_so(db, me, plan))
    return Choices(asked.game, undone[:_CHOICES_SHOWN]) if undone else plans[0]


def other_choices(
    db: Session, me: PlayerRow, plan: Plan, nights: Sequence[Night]
) -> Choices | None:
    """The other games the same request could be about."""
    others = [
        other
        for night in nights
        if night.game_id != plan.game_id
        and _could_be(
            db,
            me,
            other := Plan(plan.action, night.game_id, plan.people, plan.substitute),
        )
        and not _already_so(db, me, other)
    ]
    return Choices(Which.UNSAID, tuple(others[:_CHOICES_SHOWN])) if others else None


def _is_in(night: Night, plans: Sequence[Plan]) -> bool:
    return any(plan.game_id == night.game_id for plan in plans)


def _plans_for(
    db: Session, me: PlayerRow, action: Action, asked: Asked, nights: Sequence[Night]
) -> tuple[Plan, ...]:
    """The request as it would be for each game it could be about. Refused
    when there is none, for the first reason met.
    """
    if not nights:
        raise RefusedError(Reason.NO_GAMES)
    plans = []
    reasons = []
    for night in nights:
        try:
            plan = _plan_for(db, me, action, asked, night)
        except RefusedError as refused:
            reasons.append(refused)
            continue
        if _could_be(db, me, plan):
            plans.append(plan)
    if not plans:
        raise reasons[0] if reasons else RefusedError(_NO_GAME_FITS[action])
    return tuple(plans)


def _plan_for(
    db: Session, me: PlayerRow, action: Action, asked: Asked, night: Night
) -> Plan:
    if action is Action.ROSTER:
        return Plan(action, night.game_id)
    substitute = None
    if asked.substitute is not None:
        substitute = _person(db, night.club_id, asked.substitute).id
    named = [_person(db, night.club_id, name).id for name in asked.people]
    people = tuple(dict.fromkeys([me.id, *named] if asked.myself else named))
    if me.id in named and len(named) == 1:
        # People do write their own name.
        people = (me.id,)
    organizes = _runs_club(db, night.club_id, me)
    if len(people) == 1 and (people[0] == me.id or organizes):
        action = _as_they_stand(db, people[0], action, night)
    if action not in (Action.SIGN_UP, Action.CANCEL_SIGNUP):
        if people == (me.id,):
            people = ()
        elif not organizes:
            raise RefusedError(Reason.SOMEBODY_ELSES_LEAVE)
        elif len(people) > 1:
            raise RefusedError(Reason.ONE_AT_A_TIME)
    return Plan(action, night.game_id, people, substitute)


def _as_they_stand(db: Session, player_id: int, action: Action, night: Night) -> Action:
    """Not coming is leave for a fixed member and a cancelled signup for
    somebody who signed up; coming is a signup, or the end of a leave. People
    say 不去了 and 我會去 for both.
    """
    if (
        action is Action.LEAVE
        and not _is_fixed(db, player_id, night.game_id)
        and _live_signup(db, player_id, night.game_id)
    ):
        return Action.CANCEL_SIGNUP
    if action is Action.SIGN_UP and _live_absence(db, player_id, night.game_id):
        return Action.CANCEL_LEAVE
    return action


def _could_be(db: Session, me: PlayerRow, plan: Plan) -> bool:
    """Whether a request that names no game could be about this one. Only
    who is on its roster counts: a game past its deadline is still the one
    meant, and saying so beats quietly choosing the week after.
    """
    whose = plan.whose(me)
    match plan.action:
        case Action.LEAVE | Action.SUBSTITUTE | Action.CANCEL_LEAVE:
            if whose != me.id and not _runs_club(
                db, _season_of(db, plan.game_id).club_id, me
            ):
                return False
            if plan.action is Action.CANCEL_LEAVE:
                return _live_absence(db, whose, plan.game_id) is not None
            return _is_fixed(db, whose, plan.game_id)
        case Action.SIGN_UP:
            return me.id not in plan.people or not _is_fixed(db, me.id, plan.game_id)
        case Action.CANCEL_SIGNUP:
            return any(_live_signup(db, p, plan.game_id) for p in plan.people)
    return True


def _already_so(db: Session, me: PlayerRow, plan: Plan) -> bool:
    if plan.action is Action.LEAVE:
        return _live_absence(db, plan.whose(me), plan.game_id) is not None
    if plan.action is Action.SIGN_UP:
        return any(_live_signup(db, p, plan.game_id) for p in plan.people)
    return False


def _person(db: Session, club_id: int, name: str) -> PlayerRow:
    """The one member this name can mean: the whole name, or a part of it
    nobody else in the club shares.
    """
    members = (
        db.query(PlayerRow)
        .join(ClubMemberRow, ClubMemberRow.player_id == PlayerRow.id)
        .filter(ClubMemberRow.club_id == club_id, ClubMemberRow.status == "active")
        .all()
    )
    found = [player for player in members if player.name == name] or [
        player for player in members if name in player.name
    ]
    if not found:
        raise RefusedError(Reason.NOBODY_BY_THAT_NAME, name)
    if len(found) > 1:
        raise RefusedError(Reason.SEVERAL_BY_THAT_NAME, name)
    return found[0]


def _season_of(db: Session, game_id: int) -> SeasonRow:
    return db.query(SeasonRow).join(GameRow).filter(GameRow.id == game_id).one()


def _is_fixed(db: Session, player_id: int, game_id: int) -> bool:
    season_id = _season_of(db, game_id).id
    return db.get(SeasonMemberRow, (season_id, player_id)) is not None


def _live_absence(db: Session, player_id: int, game_id: int) -> AbsenceRow | None:
    return (
        db.query(AbsenceRow)
        .filter(
            AbsenceRow.player_id == player_id,
            AbsenceRow.game_id == game_id,
            AbsenceRow.cancelled_at.is_(None),
        )
        .first()
    )


def _live_signup(db: Session, player_id: int, game_id: int) -> DropInRow | None:
    return (
        db.query(DropInRow)
        .filter(
            DropInRow.player_id == player_id,
            DropInRow.game_id == game_id,
            or_(DropInRow.playing(), DropInRow.queued()),
        )
        .first()
    )


# --- Making the change --------------------------------------------------


def carry_out(db: HeldSession, me: PlayerRow, plan: Plan) -> Outcome:
    """Makes the change in full and says what it did. Nothing is kept
    until the caller says so.
    """
    game = db.query(GameRow).filter(GameRow.id == plan.game_id).one()
    season = _season_of(db, plan.game_id)
    signs = plan.action in (Action.SIGN_UP, Action.CANCEL_SIGNUP)
    whose = me.id if signs else plan.whose(me)
    absence = _live_absence(db, whose, game.id)
    names_only = plan.action is Action.SUBSTITUTE and absence is not None
    # Everybody acting for themselves is held to the deadline, the organizer
    # too. Naming a 代打 for a leave already taken has none, nor has recording
    # somebody else's leave, which only an organizer may.
    held = whose == me.id and not names_only
    if held and not _within_change_deadline(game, season):
        raise RefusedError(Reason.PAST_DEADLINE, _moment(_deadline_at(game, season)))

    match plan.action:
        case Action.LEAVE | Action.SUBSTITUTE:
            moves, money = _take_leave(db, me, plan, whose, absence, game, season)
        case Action.CANCEL_LEAVE:
            if absence is None:
                raise RefusedError(Reason.NO_LEAVE)
            moves, money = _come_back(db, me, whose, absence)
        case Action.SIGN_UP:
            moves, money = _sign_up(db, me, plan, season)
        case Action.CANCEL_SIGNUP:
            moves, money = _cancel_signups(db, me, plan, season)
        case _:
            raise ValueError(f"{plan.action} changes nothing")
    return Outcome(
        action=plan.action,
        night=night_of(db, game.id),
        moves=tuple((move, _name(db, player)) for move, player in moves if player),
        money=tuple(money),
        whose=whose_leave(db, me, plan),
    )


type _Did = tuple[list[tuple[Move, int | None]], list[tuple[Money, str]]]


def _take_leave(
    db: HeldSession,
    me: PlayerRow,
    plan: Plan,
    whose: int,
    absence: AbsenceRow | None,
    game: GameRow,
    season: SeasonRow,
) -> _Did:
    substitute = None
    if plan.substitute is not None:
        substitute = SubstituteCreate(player_name=_name(db, plan.substitute))
    if absence is not None and substitute is not None:
        # Naming the one already standing in takes them off and puts them
        # back: the same moves, so a second press of the same card would
        # pass for the first. Looked at under the game's lock, taken in the
        # order every write takes it, so two presses at once see each other.
        _lock_game(db, game, season)
        standing_in = (
            db.query(DropInRow.player_id)
            .filter(DropInRow.covers_absence_id == absence.id, DropInRow.playing())
            .first()
        )
        if standing_in is not None and standing_in.player_id == plan.substitute:
            raise RefusedError(Reason.SUBSTITUTE_ALREADY, substitute.player_name)
        named = set_substitute(absence.id, substitute, db, me)
        moves = [
            (Move.STANDS_IN, plan.substitute),
            (Move.RETURNS_TO_QUEUE, named.displaced_player_id),
        ]
        return moves, _refund(db, absence)
    taken = record_absence(
        AbsenceCreate(
            player_name=_name(db, whose), game_id=plan.game_id, substitute=substitute
        ),
        db,
        me,
    )
    recorded = db.query(AbsenceRow).filter(AbsenceRow.id == taken.id).one()
    moves = [
        (Move.AWAY, whose),
        (Move.STANDS_IN, plan.substitute),
        (Move.TAKES_FREED_PLACE, taken.promoted_from_waitlist),
        (
            Move.RETURNS_TO_QUEUE,
            taken.substitute.displaced_player_id if taken.substitute else None,
        ),
    ]
    return moves, _refund(db, recorded)


def _refund(db: HeldSession, absence: AbsenceRow) -> list[tuple[Money, str]]:
    covered = _is_absence_covered(db, absence)
    return [(Money.REFUND_AT_SETTLEMENT if covered else Money.REFUND_IF_COVERED, "")]


def _come_back(db: HeldSession, me: PlayerRow, whose: int, absence: AbsenceRow) -> _Did:
    was_covered = _is_absence_covered(db, absence)
    back = cancel_absence(absence.id, db, me)
    return (
        [(Move.BACK, whose), (Move.RETURNS_TO_QUEUE, back.released_player_id)],
        [(Money.REFUND_WITHDRAWN, "")] if was_covered else [],
    )


def _sign_up(db: HeldSession, me: PlayerRow, plan: Plan, season: SeasonRow) -> _Did:
    people = [
        DropInBatchEntry(player_name=_name(db, player), player_id=player)
        for player in plan.people
    ]
    results = sign_up_several(
        plan.game_id, DropInBatchCreate(people=people), db, me
    ).results
    playing = [r.player_id for r in results if r.status == "confirmed"]
    queued = [r.player_id for r in results if r.status == "waitlisted"]
    fee = f"{_night_prices(db, season)[plan.game_id]}"
    moves: list[tuple[Move, int | None]] = [(Move.PLAYS, p) for p in playing]
    moves += [(Move.QUEUES, p) for p in queued]
    money = [(Money.FEE_EACH, fee)] if playing else []
    return moves, money + ([(Money.FEE_ONCE_PLAYING, fee)] if queued else [])


def _cancel_signups(
    db: HeldSession, me: PlayerRow, plan: Plan, season: SeasonRow
) -> _Did:
    before = {}
    for player in plan.people:
        signup = _live_signup(db, player, plan.game_id)
        if signup is None:
            raise RefusedError(Reason.NO_SIGNUP, _name(db, player))
        before[player] = _Place.of(signup)
    promoted = []
    # The queue first, so that a place freed on court is not given for a
    # moment to somebody who is leaving as well.
    for place in sorted(before.values(), key=lambda place: place.playing):
        if place.playing:
            cancelled = cancel_drop_in(place.signup_id, db, me)
            promoted.append(cancelled.promoted_from_waitlist)
        else:
            leave_waitlist(place.signup_id, db, me)

    # Where each of them ended up, not every step on the way: a 代打 taken
    # off goes back to the queue, and may come straight off it again.
    moves: list[tuple[Move, int | None]] = []
    removed = Decimal(0)
    price = _night_prices(db, season)[plan.game_id]
    for player, place in before.items():
        left = _live_signup(db, player, plan.game_id)
        now = _Place.of(left) if left is not None else None
        if now is None:
            moves.append(
                (Move.LEAVES_COURT if place.playing else Move.LEAVES_QUEUE, player)
            )
        else:
            moves.append(
                (Move.STAYS_ON if now.playing else Move.RETURNS_TO_QUEUE, player)
            )
        if place.playing and not (now and now.playing):
            removed += price if place.fee is None else place.fee
    moves += [(Move.TAKES_FREED_PLACE, p) for p in promoted if p not in before]
    return moves, [(Money.FEE_REMOVED, f"{removed}")] if removed else []


class _Place(NamedTuple):
    """One signup as it stood, read out before the row changes."""

    signup_id: int
    playing: bool
    fee: Decimal | None

    @classmethod
    def of(cls, signup: DropInRow) -> "_Place":
        return cls(signup.id, signup.status == PLAYING, signup.charged_amount)


def _moment(at: datetime) -> str:
    return f"{at.month}/{at.day}（{WEEKDAYS[at.weekday()]}）{at:%H:%M}"


def whose_leave(db: Session, me: PlayerRow, plan: Plan) -> str | None:
    """The name of whoever's leave it is, when that is not `me`. Only an
    organizer of their club can ask, so nobody else is given a name.
    """
    if plan.action in (Action.SIGN_UP, Action.CANCEL_SIGNUP):
        return None
    if plan.whose(me) == me.id or not _runs_club(
        db, _season_of(db, plan.game_id).club_id, me
    ):
        return None
    return _name(db, plan.whose(me))


def _name(db: Session, player_id: int) -> str:
    return db.query(PlayerRow.name).filter(PlayerRow.id == player_id).scalar() or ""


# --- The buttons --------------------------------------------------------


class Step(StrEnum):
    """What pressing a button leads to."""

    CONFIRM = "do"
    SHOW = "see"
    CHOOSE_ANOTHER = "else"


@dataclass(frozen=True)
class Button:
    """What a button on a card sends back. It proves nothing about who
    pressed it: every permission is checked again, against the account LINE
    says it came from.
    """

    step: Step
    plan: Plan
    digest: str = ""
    """What the card said would happen, when the button confirms it."""
    expires: datetime | None = None

    def packed(self) -> str:
        """At most 300 characters, which is LINE's limit."""
        fields = {
            "k": self.step.value,
            "a": self.plan.action.value,
            "g": self.plan.game_id,
            "p": ".".join(map(str, self.plan.people)),
            "s": self.plan.substitute or "",
            "d": self.digest,
            "t": int(self.expires.timestamp()) if self.expires else "",
        }
        return urlencode({key: value for key, value in fields.items() if value != ""})

    @classmethod
    def unpacked(cls, data: str) -> "Button":
        """Raises ValueError or KeyError for anything `packed` did not make."""
        fields = {key: values[0] for key, values in parse_qs(data).items()}
        step, action = Step(fields["k"]), Action(fields["a"])
        looks_up = action is Action.ROSTER and step is not Step.CONFIRM
        if action not in CHANGES and not looks_up:
            raise ValueError("nothing a button does")
        if step is Step.CONFIRM and not ("d" in fields and "t" in fields):
            raise ValueError("a confirmation of nothing in particular")
        people = fields.get("p")
        substitute = fields.get("s")
        return cls(
            step=step,
            plan=Plan(
                action=action,
                game_id=int(fields["g"]),
                people=tuple(map(int, people.split("."))) if people else (),
                substitute=int(substitute) if substitute else None,
            ),
            digest=fields.get("d", ""),
            expires=(
                datetime.fromtimestamp(int(fields["t"]), UTC) if "t" in fields else None
            ),
        )
