"""The season-end settlement engine: what each player owes or is owed.

Combines pricing, schedule, and attendance into the two numbers that
matter: a member's season fee net of refunds, and a drop-in's charge.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from volleyflow.attendance import Absence, DropIn
from volleyflow.players import Player
from volleyflow.pricing import ac_extra_by_game, shares_by_game
from volleyflow.schedule import Game, GameStatus, Season


def covered_absences(
    game: Game, absences: Sequence[Absence], drop_ins: Sequence[DropIn]
) -> list[Absence]:
    """Absences for this game that get refunded.

    A drop-in directly nominated as someone's substitute (`covers` set)
    always refunds that specific absence, regardless of FIFO order.
    Everyone else — absences with no substitute, drop-ins with nothing
    to cover — are each sorted earliest first and paired off one-to-one;
    a leftover drop-in is just filling open capacity, not covering
    anyone. See docs/billing-rules.md "FIFO when coverage falls short".
    """
    game_absences = [a for a in absences if a.game == game and a.is_active]
    game_drop_ins = [d for d in drop_ins if d.game == game and d.is_active]

    substituted = {
        d.covers
        for d in game_drop_ins
        if d.covers is not None and d.covers.game == game
    }
    fifo_absences = sorted(
        (a for a in game_absences if a not in substituted), key=lambda a: a.recorded_at
    )
    fifo_drop_ins = [d for d in game_drop_ins if d.covers is None]

    return list(substituted & set(game_absences)) + fifo_absences[: len(fifo_drop_ins)]


def open_slots(
    game: Game, absences: Sequence[Absence], drop_ins: Sequence[DropIn]
) -> int:
    """How many absences at this game nobody is filling — the 缺額 the
    roster shows. Every covered absence has somebody on court in its
    place; the rest left a slot empty."""
    active = [a for a in absences if a.game == game and a.is_active]
    return len(active) - len(covered_absences(game, absences, drop_ins))


@dataclass(frozen=True)
class MemberSettlement:
    player: Player
    season_fee: Decimal
    refund: Decimal
    refunded_absences: int = 0
    """How many of their absences were covered, and so refunded — what
    next season's 繳費通知 states next to the refund ("2 次")."""

    @property
    def net(self) -> Decimal:
        """Positive: the organizer owes the member. Negative: the member
        owes the organizer. Same convention as ledger.balance().
        """
        return self.refund - self.season_fee


def season_shares(season: Season) -> dict[int, Decimal]:
    """Each game's per-member share, keyed by game id.

    Every amount for a single game — a member's fee, a drop-in's charge,
    an absence refund — comes from here. Games can cost different amounts
    (see pricing.shares_by_game), so there is no single season share.
    """
    shares = shares_by_game(
        season.total_venue_cost,
        [game.air_conditioned for game in season.games],
        season.capacity,
        season.ac_surcharge,
        [game.venue_cost_delta for game in season.games],
    )
    return {game.id: share for game, share in zip(season.games, shares, strict=True)}


def ac_extras(season: Season) -> dict[int, Decimal]:
    """What the air conditioning adds to each game's share, keyed by game
    id, whether or not it ran."""
    extras = ac_extra_by_game(
        season.total_venue_cost,
        [game.air_conditioned for game in season.games],
        season.capacity,
        season.ac_surcharge,
        [game.venue_cost_delta for game in season.games],
    )
    return {game.id: extra for game, extra in zip(season.games, extras, strict=True)}


def settle_member(
    player: Player,
    season: Season,
    absences: Sequence[Absence],
    drop_ins: Sequence[DropIn],
) -> MemberSettlement:
    """A member's season fee and refund, ignoring CANCELLED_REFUNDED games."""
    shares = season_shares(season)
    billable = [g for g in season.games if g.status != GameStatus.CANCELLED_REFUNDED]

    # A sum, not share x count: games can cost different amounts.
    fee = sum((shares[g.id] for g in billable), Decimal("0"))

    refunded = [
        shares[game.id]
        for game in billable
        for absence in covered_absences(game, absences, drop_ins)
        if absence.player == player
    ]

    return MemberSettlement(
        player=player,
        season_fee=fee,
        refund=sum(refunded, Decimal("0")),
        refunded_absences=len(refunded),
    )


def settle_drop_in(drop_in: DropIn, season: Season) -> Decimal:
    """A drop-in's charge for the game they signed up for, at that game's
    own share; 0 if cancelled."""
    if not drop_in.is_active:
        return Decimal("0")
    return season_shares(season)[drop_in.game.id]
