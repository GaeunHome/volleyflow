# Design decisions

The reasoning behind VolleyFlow's main choices. The README has the short
version; the billing rules themselves are in
[billing-rules.md](billing-rules.md).

## Architecture

Static pages (member and organizer share them, gated by role) talk to one
FastAPI service over HTTPS and JSON. The service is stateless — all state
is in Postgres — so the free hosting tier can let it sleep between visits
without losing anything. A scheduled `keep-warm` request makes that sleep
less noticeable and calls a `/health` route that never touches the
database.

The database sleeps too: Neon's free tier suspends its compute after a
few idle minutes and drops every open connection. The engine therefore
uses `pool_pre_ping`, so the first request after a quiet spell gets a
fresh connection instead of a dead one.

**The demo runs the real backend in the visitor's browser.** The app
sits behind LINE sign-in and a club's approval, so nobody else could see
it work. A hosted demo would need a second server and database on tiers
already in use, and a mock would need its own copy of the billing rules,
which would drift. Instead `scripts/build_demo.py` packs the same pages
and the same `src/volleyflow` for Pyodide, with SQLite as the database and
requests handed to the FastAPI app directly. The pages are lent a sign-in
and storage of their own, so the demo touches neither LINE, the real API,
nor what the published app has stored in the same browser. The trade-offs:
several seconds and some megabytes before it starts, and Python and
library versions chosen by Pyodide, which is why a workflow opens it in
real browsers.

## Money

**Costs are split by capacity, not by headcount.** A member's season fee
is the venue cost divided across the slots on court, not across the
names on the roster. Splitting by the roster would re-price everybody
retroactively whenever one person joins or leaves, and a drop-in filling
an empty slot would pay for a gap the members were already charged for.
The trade-off: an unfilled slot is money nobody pays.

**The ledger is append-only.** A corrected venue cost, a night whose air
conditioning did not run, a member added mid-season: each writes a new
adjustment entry and never touches the old one. "Why does this balance
say $470" is always answered by reading the history forward.

**Billing logic cannot import the database.** `pricing.py`,
`settlement.py` and `ledger.py` are pure Python with no I/O, and
`import-linter` fails the build if that stops being true. Money is tested
without a database, and a change to the web layer cannot quietly change
what somebody is charged. CI also holds these three modules at 100% line
coverage.

**Rounding happens once.** Every amount is a whole number of per-game
shares, and only the share is rounded. A refund therefore can never
exceed what was charged for the same night.

**A season asks only for what is due by it.** A fee is charged the moment
somebody joins a season, so a club that books January in October already
has January's fee on every ledger. Every figure anybody is asked to act on
— the fee screen, settlement, the fee notice, a member's own balance —
counts that season and earlier ones, never a later one.
`tests/api/test_two_season_flow.py` walks two seasons end to end and
requires every balance to reach zero.

**Settlement closes the books, and the screen stops offering.** Once a
season is settled every write against it is refused, attendance included:
a signup would charge somebody on closed books, and a leave would earn a
refund nothing will ever pay. The guard is separate from the change
deadline because the deadline exempts the organizer and settlement must
not. The controls come off the screen rather than staying there to be
pressed and refused.

## People and attendance

**A `Player` is one person, everywhere.** The same person in two clubs is
one `Player` with one LINE identity, related to each club through a
separate membership. A drop-in this season who becomes a fixed member next
season keeps their history, because it belongs to the person, not to a
role.

**The club is the tenant boundary.** `Club` scopes everything; `Game`,
`Absence`, `DropIn` and season membership reach their club through an
existing foreign key rather than carrying a copy of `club_id`.
`tests/api/test_tenant_isolation.py` sends every route in the API at one
club as an outsider and requires each to refuse.

**Joining takes the invite link, not the club id.** The link carries an
HMAC token, and `POST /clubs/{id}/join` refuses without the one that
matches. Without a secret configured the server answers 503 rather than
falling back to a default, because a security control should fail visibly.

**Playing and waiting are one table.** A signup has a `status`, and moving
somebody between court and queue changes that one column instead of
copying a row between two tables, which leaves nothing to forget to carry
over. The risk runs the other way — a query that counts who is on court
must leave the queue out — so every such query goes through one shared
condition, and the conversion into the billing engine refuses a queued
row outright.

**One column, one meaning.** Who signed a guest up is fixed for good and
never reused to mean who pays; the fee is on the guest's own ledger, and
the person who signed them up is whom the organizer asks. Active club
members can cancel a signup or queue place for a guest they bring. The
organizer can cancel either for any guest.

**A read that decides and a write that acts need a lock between them.**
Two overlapping "add this member" requests can both read "not a member
yet" and both insert. `add_member` locks the season row, as signing up
locks the game.
Settlement and every ledger write take the same club balance lock before
reading balances or applying changes. The lock lasts through commit or rollback.
Write routes authorize the caller before locking and recheck mutable
permissions under the lock. They acquire the club balance lock first,
then season and game locks, then dependent rows. A write that affects
several games takes every affected game lock in ascending ID order
before writing any dependent row.
Season and club deletion check for payments after acquiring the club and
affected season locks. A payment recorded against any affected season
prevents deletion.

## Messages

**A message that cannot be taken back is claimed before it is sent.** The
deadline notices run from a job every ten minutes and the fee notice from
a button. Each is marked and committed before sending, so overlapping
runs and repeated taps skip existing claims. A run that stops after
claiming a message can leave the recipient untold. The manual fee notice
clears a claim when LINE rejects the push, so the organizer can retry.

**Scheduled notices report delivery counts.** Each workflow prints one
line with the numbers of LINE pushes attempted, sent, and failed. An
interrupted run appends the exception class and exits nonzero. If the
command exits nonzero before emitting a valid summary, the workflow prints
`Notice command exited before emitting a delivery summary` and returns
the command's exit status. A completed run exits nonzero when it attempts
at least one push and every push fails. A failed delivery leaves its claim
in place. Cancellation delivery failures retain their tracebacks in the
restricted API log.

**Notifications are few and private.** The free tier allows 200 pushes a
month, so every message has to earn its place: no group messages, no crash
alerts, no reminders everybody already knows. Problem reports and errors
are stored and read on a developer-only page instead of being pushed.

**Notices are tested for how they read on a phone.** A LINE bubble on a
small phone fits about ten Chinese characters a line; a test holds every
line of every notice to that budget.

## Operations

**CI migrates production before it deploys.** `alembic upgrade head` runs
against production as its own CI step, gated on the secret being present,
before the deploy hook fires. On a push that changes no schema it is a
no-op.

**A crash reports itself without losing its error page.** Unhandled
exceptions are caught by middleware rather than
`@app.exception_handler(Exception)`, which attaches outside
`CORSMiddleware` and would make the browser report a CORS error instead
of the real 500. The middleware logs the deepest line of this project's
own code the exception passed through — a database error's own text is
the failing SQL and names no route — and stores the event for the
developer page.

**Backups are proven by restoring them.** `restore-drill.yml`, run by hand,
restores a production backup into a throwaway Postgres and compares every
row.

## Testing

**Invariants over examples.** `tests/api/test_fuzz.py` fires a few hundred
randomly chosen operations at a season and checks every invariant in
`tests/api/invariants.py` after each one: nobody on court twice, capacity
never exceeded, nobody owing for a night they didn't play. A rule only
holds against the sequences somebody thought to write down until
something else is doing the choosing.

**A real browser for what static checks cannot see.** `tests/visual/*.js`
drive the real pages with Playwright: `[hidden]` losing to a class's own
`display`, a background refresh overtaking the write it was meant to
confirm, a double tap racing a redraw. `firstrun.js` runs against an empty
database, because the screen every user sees exactly once is the one
seed data never shows.

**SQLite enforces foreign keys in tests.** It parses `REFERENCES` and then
ignores it unless every connection sets `PRAGMA foreign_keys=ON`, which
the test setup does, and a test fails if that line goes missing.

## Code layout

`api/routes/` layers one way, and `import-linter` fails the build if a
module reaches upward or one route module imports another:

```
routes (one module per resource): request in, response out
    v
_attendance   the rules about who is on court
    v
_money        what that costs, and what it writes to the ledger
    v
_audit        the record of who changed what
_locks        the row locks that order concurrent writes
    v
_people       who the caller is, and what they may do
```

The domain modules (`pricing.py`, `settlement.py`, `ledger.py`,
`schedule.py`, `players.py`, `attendance.py`) are pure Python: no
database, no web framework, no I/O.
