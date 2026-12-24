from decimal import Decimal

import pytest

from volleyflow.pricing import (
    PricingError,
    ac_extra_by_game,
    member_season_fee,
    share_per_game,
    shares_by_game,
)


def test_share_per_game_divides_evenly_when_the_split_is_clean():
    total_venue_cost = Decimal("10000")

    result = share_per_game(total_venue_cost, total_games=8, capacity=5)

    assert result == Decimal("250")


def test_share_per_game_rounds_up_when_the_split_does_not_divide_evenly():
    total_venue_cost = Decimal("10000")

    result = share_per_game(total_venue_cost, total_games=7, capacity=5)

    assert result == Decimal("286")


def test_share_per_game_returns_a_decimal():
    result = share_per_game(Decimal("10000"), total_games=7, capacity=5)

    assert isinstance(result, Decimal)


def test_share_per_game_rejects_zero_games():
    with pytest.raises(ValueError, match="total_games must be positive"):
        share_per_game(Decimal("10000"), total_games=0, capacity=5)


def test_share_per_game_rejects_zero_capacity():
    with pytest.raises(ValueError, match="capacity must be positive"):
        share_per_game(Decimal("10000"), total_games=8, capacity=0)


def test_member_season_fee_multiplies_share_by_billable_games():
    result = member_season_fee(Decimal("286"), billable_games=7)

    assert result == Decimal("2002")


def test_member_season_fee_is_zero_when_no_games_are_billable():
    result = member_season_fee(Decimal("286"), billable_games=0)

    assert result == Decimal("0")


def test_shares_by_game_without_air_conditioning_matches_the_flat_split() -> None:
    # The whole point of the default: a season booked before air
    # conditioning was modelled must be charged exactly as it was.
    flat = share_per_game(Decimal("54990"), 13, 18)

    shares = shares_by_game(Decimal("54990"), [False] * 13, 18)

    assert shares == [flat] * 13
    assert flat == Decimal("235")


def test_a_cooled_game_costs_more_than_a_cool_one() -> None:
    # 12 games, 6 with the AC on, 45900 transferred, 450 for one night's
    # air conditioning: a season that divides exactly.
    shares = shares_by_game(
        Decimal("45900"), [True] * 6 + [False] * 6, 18, Decimal("450")
    )

    assert shares[:6] == [Decimal("225")] * 6
    assert shares[6:] == [Decimal("200")] * 6


def test_the_shares_still_cover_what_the_club_actually_pays() -> None:
    # The surplus from rounding each share up is expected — see
    # docs/billing-rules.md — but it must never go the other way. On
    # these particular numbers it divides exactly, which is worth pinning:
    # the shares add back up to the transfer to the dollar.
    cost = Decimal("45900")
    shares = shares_by_game(cost, [True] * 6 + [False] * 6, 18, Decimal("450"))

    collected = sum(shares) * 18

    assert collected == cost
    assert collected >= cost


def test_the_air_conditioning_bill_cannot_exceed_the_venue_bill() -> None:
    # A mistyped surcharge would otherwise produce a negative base cost
    # and silently charge less for the games that had no AC.
    with pytest.raises(ValueError, match="more than the whole venue bill"):
        shares_by_game(Decimal("1000"), [True, True], 5, Decimal("600"))


def test_a_negative_surcharge_is_refused() -> None:
    with pytest.raises(ValueError, match="cannot be negative"):
        shares_by_game(Decimal("1000"), [True], 5, Decimal("-10"))


def test_shares_by_game_rejects_an_empty_season() -> None:
    with pytest.raises(ValueError, match="total_games must be positive"):
        shares_by_game(Decimal("1000"), [], 5)


def test_shares_by_game_rejects_zero_capacity() -> None:
    with pytest.raises(ValueError, match="capacity must be positive"):
        shares_by_game(Decimal("1000"), [True], 0)


def test_a_night_at_a_pricier_court_leaves_every_other_night_alone() -> None:
    # The property that makes a per-game delta worth having: one uncooled
    # night moves to a court costing 900 more, so the club transfers 900
    # more — and nobody else's nights change price at all. See
    # docs/billing-rules.md, "A different venue for one night".
    deltas = [Decimal("0")] * 6 + [Decimal("900")] + [Decimal("0")] * 5

    shares = shares_by_game(
        Decimal("46800"), [True] * 6 + [False] * 6, 18, Decimal("450"), deltas
    )

    assert shares[:6] == [Decimal("225")] * 6, "the cooled nights do not move"
    assert shares[7:] == [Decimal("200")] * 5, "nor do the other plain ones"
    assert shares[6] == Decimal("250"), "only the night that cost more"


def test_a_delta_still_covers_what_the_club_actually_pays() -> None:
    # The check that says the model is right: whatever the deltas do, the
    # shares have to add back up to what was transferred.
    cost = Decimal("46800")
    deltas = [Decimal("0")] * 6 + [Decimal("900")] + [Decimal("0")] * 5

    shares = shares_by_game(cost, [True] * 6 + [False] * 6, 18, Decimal("450"), deltas)

    assert sum(shares) * 18 >= cost


def test_no_deltas_prices_a_season_exactly_as_before() -> None:
    # The invisibility guarantee, same as ac_surcharge's default: every
    # season booked before this existed must be charged identically.
    without = shares_by_game(
        Decimal("45900"), [True] * 6 + [False] * 6, 18, Decimal("450")
    )

    with_zeros = shares_by_game(
        Decimal("45900"),
        [True] * 6 + [False] * 6,
        18,
        Decimal("450"),
        [Decimal("0")] * 12,
    )

    assert with_zeros == without


def test_a_cheaper_court_is_allowed() -> None:
    # A negative delta is a real case — a night at a cheaper hall — and
    # only the aggregate is guarded, so it simply nets off.
    shares = shares_by_game(
        Decimal("900"),
        [False] * 3,
        5,
        Decimal("0"),
        [Decimal("-60")] + [Decimal("0")] * 2,
    )

    assert shares[0] < shares[1]
    assert shares[1] == shares[2]


def test_a_delta_bigger_than_the_whole_bill_is_refused() -> None:
    with pytest.raises(ValueError, match="more than the whole venue bill"):
        shares_by_game(
            Decimal("1000"),
            [False, False],
            5,
            Decimal("0"),
            [Decimal("2000"), Decimal("0")],
        )


def test_one_delta_per_game_or_none_at_all() -> None:
    # A list that does not line up with the games would silently price
    # the wrong nights, so it is refused rather than padded.
    with pytest.raises(ValueError, match="one entry per game"):
        shares_by_game(Decimal("1000"), [False, False], 5, Decimal("0"), [Decimal("0")])


def test_what_the_air_conditioning_adds_is_the_move_in_the_rounded_share() -> None:
    # 10100 over 10 games is 1010 a night: 57 each without the AC, 76 with
    # it. 350 over 18 people alone would round up to 20.
    extras = ac_extra_by_game(Decimal("10100"), [False] * 10, 18, Decimal("350"))

    assert extras == [Decimal("19")] * 10


def test_what_the_air_conditioning_adds_is_what_switching_the_night_moves() -> None:
    total, surcharge = Decimal("46800"), Decimal("450")
    nights = [True] * 6 + [False] * 6
    deltas = [Decimal("0")] * 11 + [Decimal("900")]
    extras = ac_extra_by_game(total, nights, 18, surcharge, deltas)
    before = shares_by_game(total, nights, 18, surcharge, deltas)

    for i, on in enumerate(nights):
        switched = [*nights[:i], not on, *nights[i + 1 :]]
        moved = total + (-surcharge if on else surcharge)
        after = shares_by_game(moved, switched, 18, surcharge, deltas)

        assert after[i] - before[i] == (-extras[i] if on else extras[i])
        assert after[:i] + after[i + 1 :] == before[:i] + before[i + 1 :]


def test_a_night_only_the_air_conditioning_makes_dear_can_still_be_read() -> None:
    # A cooled night at a court so cheap that, without the AC, it would
    # come to less than nothing: its price stands, and so does the season.
    extras = ac_extra_by_game(
        Decimal("1000"), [True, False], 5, Decimal("600"), [Decimal("-500"), Decimal(0)]
    )

    assert extras == [Decimal("120"), Decimal("120")]


def test_a_night_that_would_cost_less_than_nothing_is_refused() -> None:
    # 500 a night, and one court said to be 600 cheaper than the others.
    with pytest.raises(PricingError, match="would be negative"):
        shares_by_game(
            Decimal("400"),
            [False, False],
            5,
            venue_cost_deltas=[Decimal("-600"), Decimal("0")],
        )
