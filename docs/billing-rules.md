# Billing rules

Every rule the billing engine implements. The code translates this
document, not the other way around: to change a rule, change this file
first, then the code and its tests.

## Terms

Names here are the names used in the code. This table covers only the
billing-specific ones.

| Name | Meaning |
|---|---|
| `total_venue_cost` | Total court rental for the season, entered once when the season is created |
| `total_games` | Number of games generated when the season is created |
| `capacity` | How many play one game — and what the cost is divided between, see below |
| `share_per_game` | The atomic money unit, see below |
| `venue_cost_delta` | What one night costs the club above (or below) a normal night, see "A different venue for one night" |
| `billable_games` | Games that still have to be paid for, see "Game cancellation" |
| `surplus` | Money collected above the venue cost by rounding up, see "Surplus" |

## Core formula

```
ac_total    = ac_surcharge * (games with the air conditioning on)
delta_total = sum of venue_cost_delta over every game
base_each   = (total_venue_cost - ac_total - delta_total) / total_games
share(g)    = ceil((base_each
                    + (ac_surcharge if g is cooled else 0)
                    + venue_cost_delta(g)) / capacity)
```

Rounded up to whole dollars, once per game's share, and nowhere else.
Every other amount is one of those shares:

```
member_season_fee = sum of share(g) over their billable games
drop_in_fee       = share(the game they signed up for)
absence_refund    = share(the game they missed)   # per covered absence
```

With `ac_surcharge` and every `venue_cost_delta` at zero — the defaults —
every game's share is identical and the formula collapses to:

```
share_per_game = ceil(total_venue_cost / total_games / capacity)
```

### Who the cost is split between

`capacity`, not the number of fixed members. A share is what one *slot*
costs for one night, and every person filling a slot pays it — a fixed
member through their season fee, a drop-in on the night. The
consequences are the point:

- **Adding or removing a member changes only that person's bill.**
  Splitting by the current roster would re-price everybody, retroactively,
  every time one person joined or left, and every roster edit would
  rewrite the whole club's books.
- **A drop-in filling an empty slot costs the members nothing**, because
  they were never carrying that slot. Under a roster split the club would
  collect the gap twice — once from the members whose share had gone up,
  and again from the drop-in standing in it.
- **The price is knowable when the season is booked** and never moves
  again unless the venue cost does.

The trade the club accepts for that: a slot nobody fills is money nobody
pays. Eighteen filled slots recover the venue cost; sixteen members and
no drop-ins recover sixteen-eighteenths of it, and the rest is the
organizer's shortfall. Capacity is therefore a billing figure as much as
a roster limit, and worth setting to the number the club actually
expects on court.

### Correcting the fixed roster after the season starts

An organizer may correct an open season's fixed roster, up to its
`capacity`. Adding somebody charges that person's full billable season;
removing somebody reverses only that person's season fee. Neither action
re-prices the other fixed members.

A correction must not rewrite who could physically have been on court:

- If a game that has already started was full and the added person did not
  already occupy a drop-in slot, the correction records that person as
  absent for that game. The normal coverage rule then decides whether
  that absence earns a refund.
- Fixed members have priority on games still to come. If adding one
  would overfill a game, the most recently confirmed drop-in is moved
  back to the waitlist at their original signup time and their drop-in
  fee is reversed. A player who already occupies a drop-in slot on that
  game adds no new body; that drop-in is absorbed into their fixed
  membership instead, so nobody else is displaced.

This lets the organizer finish a roster correction after one night has
already happened without letting a later game exceed the hard court
limit or silently deleting a drop-in's place in line.

### Air conditioning

Games do not all cost the same. A night with the air conditioning on
costs the club `ac_surcharge` more than one without, so splitting the
season total evenly across every game would make a drop-in on a cool
night subsidise the hot ones, and would refund an absence from an
expensive game at a cheap game's rate.

`ac_surcharge` is whatever the air conditioning costs **on the same
terms as `total_venue_cost`** — both are what the club actually pays, so
if the venue discounts the season the surcharge entered here is the
discounted one. The two are subtracted from each other, so mixing a list
price with a discounted total would misprice every game.

`ac_surcharge` is **per game, not per person**. The venue charges the
same for the air conditioning whether twelve people or eighteen turn up,
so a roster change has to move what each of them pays for it — which it
does, because the division by `capacity` happens after.

`total_venue_cost` stays authoritative: it is what the club actually
transfers, discounts included, so the air-conditioning portion is taken
*out* of it rather than added on top.

Worked example:

```
12 games, 6 of them cooled, capacity 18
transferred 45900, air conditioning 450 a night

ac_total  = 450 x 6                  = 2700
base_each = (45900 - 2700) / 12      = 3600
cooled    = ceil((3600 + 450) / 18)  = 225
plain     = ceil(3600 / 18)          = 200
collected = (225 x 6 + 200 x 6) x 18 = 45900   exactly, no surplus
```

The surcharge to enter is the one that reconciles against what was
actually transferred:

```
base_each x games + ac_surcharge x cooled games = total_venue_cost
3600 x 12 + 450 x 6 = 45900
```

A venue's list price for the air conditioning, when the season as a
whole is discounted, gives plausible shares that no longer add back up
to the transfer. That reconciliation is the check that catches it.

Whether a given night is cooled is a **forecast** when the season is
booked and a **fact** on the evening itself. It is therefore the one
season parameter expected to change mid-season: flipping it moves
`total_venue_cost` by `ac_surcharge` (the venue bills for the air
conditioning it ran) and corrects every member's charge with an
adjustment entry — never by editing what they were already charged. See
"Keeping the charge in sync when the inputs change" below.

A drop-in pays **that night's price as it stands**, so a drop-in already
charged for the game gets an adjustment entry too, exactly like a
member. The same holds for every other change that re-prices a night
after somebody signed up: the forecast, the capacity, the venue cost,
the surcharge, a different venue. A covered absence is refunded at the
night's current price, so a drop-in charge left at an older price would
refund more, or less, than the drop-in paid. If a drop-in has already
paid and the price then moves, their balance shows the difference, and
the organizer settles it like any other balance.

There are therefore two different corrections, and they must not be
confused:

| | Correcting the forecast | Recording the night |
|---|---|---|
| When | the forecast was typed in wrongly | the AC ran, or didn't, unlike the forecast |
| Endpoint | `PUT /seasons/{id}/air-conditioned-dates` | `PUT /games/{id}/air-conditioning` |
| `total_venue_cost` | unchanged — only which nights carry the AC portion moves | moves by `ac_surcharge` |
| Members | every game re-priced; a season fee moves only by rounding | that night's share moves for everyone |
| Games | still to come only | any |

A forecast for a night already played is refused: what happened on that
night is recorded the second way, and allowing both would adjust the
same night twice, once each way. The settings page previews a corrected
forecast before it is saved through
`POST /seasons/{id}/air-conditioned-dates/preview`, which runs the same
`season_shares` as the books and writes nothing.

### A different venue for one night

A booking moves, the usual court is taken, and one night runs somewhere
that costs a different amount.

`venue_cost_delta` is what that night costs the club **above a normal
night**, and it behaves exactly like `ac_surcharge`, for the same
reason: it is taken *out* of the base before the split and added back on
the night it belongs to, so it lands on the people who played that night
and on nobody else. Zero — the default — leaves the formula unchanged.

**The delta moves `total_venue_cost`**, rather than holding the total
fixed and redistributing from the other nights. A pricier court means
the club really transfers more money; the other nights did not become
cheaper, and making them *look* cheaper would balance the books against
something that never happened. So setting a delta of +900 moves
`total_venue_cost` by +900, the same way flipping the air conditioning
moves it by `ac_surcharge`.

```
12 games, 6 of them cooled, capacity 18, transferred 45900, ac 450
one uncooled night moves to a court costing 900 more

total_venue_cost = 45900 + 900               = 46800
delta_total                                   = 900
base_each  = (46800 - 2700 - 900) / 12        = 3600      unchanged
plain      = ceil(3600 / 18)                  = 200       unchanged
cooled     = ceil((3600 + 450) / 18)          = 225       unchanged
that night = ceil((3600 + 900) / 18)          = 250
collected  = (225 x 6 + 200 x 5 + 250) x 18   = 46800     exactly
```

Every other night's price does not move at all. Only the night that
actually cost more gets more expensive, by $50 a head, and the shares
still reconcile against what was transferred — which is the check that
says the model is right.

**Changing it re-prices the season for everyone**, because
`share_per_game` and every member's `season_fee_charged` depend on
`total_venue_cost`. Each current member gets one adjustment entry for
the difference, never an edit to the original charge — the same
machinery as changing the venue cost by hand or flipping the air
conditioning. See "Keeping the charge in sync when the inputs change".
The screen says so before the change is made: this is the one per-game
edit that moves money, so it carries a warning and the venue's name or
the hour do not.

**A drop-in already charged for that night is adjusted to the new
price**, exactly as with the air conditioning and for the same reason:
they pay what the night they play actually costs.

**Cancellation.** The two cancelled statuses mean different things about
the money, so the delta follows each one's meaning:

| Status | `venue_cost_delta` | `total_venue_cost` |
|---|---|---|
| `CANCELLED_UNREFUNDED` | kept | unchanged — that court was paid for |
| `CANCELLED_REFUNDED` | cleared to 0 | drops by the delta — the venue gave it all back |

This one is explicit because the air-conditioning rule is not, and the
gap only matters once the numbers get bigger. `settlement.season_shares`
prices *every* game, including `CANCELLED_REFUNDED` ones, while
`settle_member` charges only the billable ones — so an amount subtracted
from the base for a night nobody pays for is an amount the club never
collects. For an air-conditioning surcharge that is a rounding-sized
leak; for a venue delta of several hundred it is real money. Clearing
the delta on a refunded cancellation closes it.

**Refusals.** A delta may be negative (a cheaper court), but never one
that would make `total_venue_cost` or `base_each` negative — the same
guard `shares_by_game` applies to `ac_surcharge`. A settled season
refuses the change outright, like every other re-pricing.

### Why rounding happens exactly once

Rounding the charge and the refund independently opens a gap, because
the two roundings can point in different directions. Example with
`total_venue_cost=10000`, `total_games=7`, `capacity=5`:

| Approach | Pays | Max refund | Result |
|---|---|---|---|
| Round the season fee and the refund separately | 2000 | 2002 | A member absent the whole season nets a 2-dollar profit |
| Round `share_per_game` only | 2002 | 2002 | Symmetric |

Charges and refunds share one rounded unit, so a refund can never exceed
what the member paid. This is the engine's safety guarantee, and a test
holds it.

### Precision

`Decimal` only, never `float`. `ROUND_CEILING` to whole dollars, applied
once when computing a share. Nothing else rounds.

## Absences and refunds

Recording an absence does not by itself produce a refund. A refund
happens only when a drop-in actually covers the slot and pays for it.

The venue cost is fixed regardless of who shows up, so an absence alone
doesn't free up any money. When a drop-in covers the slot, their payment
is what gets passed on as the refund — the net effect is zero. When
nobody covers it, the gap is the absent member's own loss; the organizer
does not absorb it.

### FIFO when coverage falls short

When a game has more absences than drop-ins covering it, there aren't
enough refunds to go around. Order absences by the time they were
recorded, earliest first, and cover them until the drop-ins run out.

Three members record an absence (Alice 08/01, Bob 08/02, Carol 08/03) and
two drop-ins cover the game: Alice and Bob are refunded, Carol is not.

Ordering by timestamp needs no human judgment call, and if it's ever
disputed, the timestamp is the answer.

### Consequence

```
covered_absences(game) == drop_ins_filled(game)
```

Drop-in income always equals refunds paid out, so coverage has no net
effect on the books.

## Game cancellation

| Status | Venue cost | Billable |
|---|---|---|
| `SCHEDULED` | paid | yes |
| `CANCELLED_UNREFUNDED` | paid, not recoverable | yes |
| `CANCELLED_REFUNDED` | returned by the venue | no |

```
billable_games = total_games - count(CANCELLED_REFUNDED)
```

`share_per_game` divides by `total_games`, not `billable_games`, so
cancelling a game never changes it — only the multiplier changes. Since
season fees are charged up front (see "Ledger" below), marking a game
`CANCELLED_REFUNDED` lowers every current member's `billable_games` by
one and writes a `+share_per_game` adjustment entry to each of their
ledgers — the organizer chooses this over `CANCELLED_UNREFUNDED`
specifically to give that credit back. Every confirmed drop-in's fee for
that night comes off in the same step, with an adjustment entry that
brings it to zero: the venue returned the money, so nobody pays for it.
One who had already paid is owed it back. The absence and drop-in rows
stay as a record; the refund rule ignores `CANCELLED_REFUNDED` games when
totaling covered absences.

`CANCELLED_UNREFUNDED` needs no special-case code. The court was paid
for, so the night stays billable with the roster it had when it was
called off: members and confirmed drop-ins pay as normal, and an absence
a drop-in was covering is still refunded, with that drop-in's fee. A
later change to the price moves both together, as on any other night.

Once a game is called off, its roster is closed: no signup, leave,
substitute or cancellation is accepted for it. Everybody expected there
has been told it is off and whether it costs them anything.

### Venue refund amount

Defaults to `round(total_venue_cost / total_games)`, overridable by the
organizer, since in practice the venue decides how much comes back. It
affects `surplus` only, never what anyone owes.

## Surplus

Rounding up collects more than the venue actually costs. That difference
needs somewhere to live, otherwise the books do not balance.

```
surplus          = member_fees + drop_in_income - refunds - venue_cost_paid
venue_cost_paid  = total_venue_cost - sum(venue refunds)
```

With `total_venue_cost=10000`, `total_games=7`, `capacity=5`:

```
share_per_game     = ceil(285.714...) = 286
member_season_fee  = 286 * 7          = 2002
member_fees        = 2002 * 5         = 10010
surplus            = 10010 - 10000    = 10
```

What the surplus gets spent on (balls, incidentals) is the organizer's
call. The system only computes and tracks it.

## Invariants

Each of these is held by a test.

```
I1  member_fees + drop_in_income - refunds == venue_cost_paid + surplus
I2  per member:  total_refunds <= season_fee_charged
I3  per game:    covered_absences == drop_ins_filled
I4  surplus >= 0
I5  every amount is a whole-dollar Decimal
```

## Ledger

Every player has a ledger: an append-only list of entries. The balance
is always the sum of the entries and is never stored as a value of its
own.

Storing events instead of a running balance means the system can always
answer "why is this the number" by pointing at the entries. It's also
what makes cross-season balance carry-over work, and it doubles as the
audit log.

Signs are from the player's point of view:

```
season fee charged            -2002
payment received              +2002
absence refund                 +286
drop-in fee charged            -286

balance > 0   the organizer owes the player
balance < 0   the player owes the organizer
```

A ledger spans every season in one club, so carrying a balance into the
next season is the absence of an entry, not an entry of its own: whatever
a member is owed or owes simply stays on their ledger and is part of what
the next season asks for (see "What is due by a season"). Squaring it in
cash instead is an ordinary `payment` entry. The `carried_over` entry
type exists in the schema, but nothing writes it.

Entries are never modified, and each records who, when, and why. A
payment recorded by mistake is undone by a second entry of the opposite
sign that names the one it reverses (`reverses_entry_id`), never by
deleting it.

### What is due by a season

Every figure the app asks somebody to pay, or offers to pay back, for a
season counts **that season and every earlier one** — never a season
that starts later. Seasons are ordered by their first game; entries tied
to no season at all (a payment recorded without one) always count.

```
due_by(S) = sum of the player's entries whose season starts on or
            before S's first game, plus entries with no season
```

The reason is the charge timing below: a member's fee is charged the
moment they join a season, so a club that books January in October
already has January's fee on everybody's ledger. Summing the whole
ledger would put that fee into October's settlement as money owed, and
recording it as 已收 would book January's money as October's. `due_by`
is what the 季費 tab collects, what 季末結算 settles, what the 繳費通知
states, and what a member's own 應繳 shows (for the season in play — the
one under way, else the next to start, else the last to finish). The
plain whole-ledger balance is still there for the books; it is just
never the figure anybody is asked to act on.

On the 季費 tab this is why a row reads, for example:

```
應收 $4230    本季季費 $4700 · 上季餘額扣除 $470
```

— last season's kept refund comes off this season's fee, and last
season's unpaid amount (上季未繳) goes on top of it.

### Who answers for a guest's fee

A guest's fees are charged to **the guest's own ledger**, never to
whoever signed them up. But a guest usually has no LINE account and
never opens the app, so the organizer needs to know whom to ask: that is
`brought_by_player_id`, shown as 「X 報名」.

The rule: **whoever put the person on the list, and it never changes** —
not when they move between court and queue, and not when they are named
somebody's 代打. A 代打 typed in fresh is brought by whoever typed them
in, the absent member or the organizer. The member whose absence a 代打
covers can still cancel that 代打 — found through the absence, not
through the bringer.

### Taking a drop-in's fee one night at a time

A drop-in owes a night's share only for a night they actually got a
place — on court, never queued — and it is collected on that night. So a
payment taken on 當天臨打 is recorded **against that night**
(`ledger_entries.game_id`), and a night counts as paid when:

- the payments recorded against it cover what that night's signup was
  charged, or
- the player owes nothing for the season at all — a guest who settles
  every night in one go at 季末結算 has every night paid.

已收 on one night records that night only and never marks another night
paid. A payment against a night is refused for somebody not on court
that night. An undo carries the same night. The balance is unchanged by
any of this: a night's payment is an ordinary `payment` entry, summed
like every other.

Somebody whose money is on a club's books can always be paid or refunded
there, member or not; and nobody can be taken out of a club while they
still owe or are owed, or hold a signup for a game still to come.

### Collecting the next season's fee

The 繳費通知 is the only money message, sent from the 季費 tab when the
organizer chooses, and states for each member who owes something:

```
本季季費        this season's fee
上季退費        last season's absence refund, if it is still on the ledger
上季未繳 / 上季餘額   anything else last season left, either way
應繳金額        due_by(this season)
```

It waits until the previous season is settled — until then that
season's refunds are not on the ledger and the figure is not final — and
is not offered for a season already over. Each member is sent it at most
once a season (`season_members.fee_notice_sent_at`): a LINE message
cannot be taken back, so the recipients are marked before anything is
sent, and anybody LINE refuses is unmarked again so a later send reaches
only them.

### When the season fee is charged

Season fees are collected **before the season starts**; drop-in fees
are collected **on the day, in person**. The engine matches that: a
member's `season_fee_charged` entry is written the moment they become a
fixed member of a season with games already scheduled — at season
creation for the initial roster, at the moment
`POST /seasons/{id}/members` adds someone mid-season — not at season
end.

Season end (`Settlement`) does not charge the season fee; it only
computes and records each member's `absence_refund` for the season just
finished, then locks the season. By the time a season ends, everyone's
season fee is already settled one way or another — the only open
question left is who gets refunded for a covered absence.

### Keeping the charge in sync when the inputs change

`share_per_game` depends on `total_venue_cost`, `total_games`, and
`capacity` — any of which can change after members have already been
charged: the organizer edits the venue cost, raises or lowers the
capacity, or cancels a game with a refund (which lowers
`billable_games`). Adding or removing a **member** does not belong on
that list, which is the point of splitting by capacity: it changes that
person's own charge and nobody else's. Each of these recomputes every
current member's correct `season_fee_charged` total and writes **one
adjustment entry** per member for the difference between that target
and what's already on their ledger for this season — never edits or
deletes the original entry. This keeps the append-only guarantee intact:
the full history of "what this person was charged, and why it changed"
stays on the ledger, not just the final number.

A member removed from the season gets their season-fee charge reversed to
zero the same way — one adjustment entry equal to the negative of
whatever they'd already been charged for this season. Their past absence
and drop-in ledger entries (if any) are untouched; only the season-fee
portion reverses.

```
target_charge(player)   = -share_per_game * billable_games   # via settle_member
already_charged(player) = sum of this season's season_fee_charged entries
adjustment               = target_charge - already_charged
```

No adjustment entry is written when `adjustment == 0` — an edit that
doesn't change anyone's math (e.g. changing the venue location) writes
nothing.

## Settlement

Settling a season records each member's absence refund, locks the
season, and — in the same step — records whatever money changes hands on
the spot.

### When a season can be settled

From **three weeks before its last game**, and only once **no game still
to come has an absence nobody is filling** (a 缺額). Both are enforced
by the server and stated on the 季末結算 tab instead of a button. Three
weeks because the roster is usually certain well before the final
night; no open slot because a slot still open could yet be filled, and
that would change who is refunded after the refunds were written. A slot
left open on a night already played does not matter — nobody can fill it
any more, and it simply goes unrefunded.

### What settling writes

```
for each member:
  absence_refund  +refund        if any of their absences were covered
  payment         -due_by(S)     only if the organizer chose 退款 / 已收
```

Each member whose `due_by(S)` (with the refund about to be credited
added in) is not zero gets a choice before settling: **保留至下一季**,
the default, which writes nothing and leaves the balance for the next
season's fee; or **退款 / 已收**, which writes the payment that squares
it. The choice is a selection, not a record, until 結算此季 is pressed.

### What settling locks

The roster, the venue cost and the air conditioning, and attendance on
every game — members can no longer take leave or sign up for the games
still to come, which is the point of settling early: the roster is
final. When something does change, the organizer undoes the settlement
(below), makes the change, and settles again.

### Undoing it

Every absence refund the settlement wrote gets an entry of the opposite
sign naming it; nothing is deleted. Cash already handed over at or after
settling is not taken back — it now reads as owed, and the organizer is
told whose it is.

### Deleting a season

Refused once it is settled, and refused once **anybody has paid into
it**: the fee charges mean nothing without the season, but a payment is
cash the organizer actually received, and deleting the season would
delete that record with it.

## Change deadline

Members can take leave, sign up, and cancel until **N hours before the
game starts** (`change_deadline_hours`, default 24; every season has
one). After it only the organizer can change the game, because they
record what actually happened on the night. The deadline does not change
any amount: a cancellation the organizer records after it refunds
exactly as one before it would, and an absence is refunded only if
somebody covers it, whenever it was recorded.

## Open questions

- Should a member's drop-in cancelled by the organizer after the
  deadline still be charged? Today it is refunded like any cancellation.
