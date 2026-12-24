# VolleyFlow

[![CI](https://github.com/marksu1104/volleyflow/actions/workflows/ci.yml/badge.svg)](https://github.com/marksu1104/volleyflow/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)

Signup, waitlist and billing for weekly volleyball games, run inside
LINE. Members take leave, bring a friend or join the queue from their
phone; the organizer runs the roster and the money from the same app.

**[Try it in your browser](https://marksu1104.github.io/volleyflow/demo/)**:
no sign-in, a made-up club, and both sides of the app. The interface is in
Traditional Chinese.

A real club used to do all of this in a LINE group chat and from memory.
That stops working once a member's absence, the drop-in who fills the
slot, and nights that cost more because the air conditioning ran all
need settling up correctly. VolleyFlow does that bookkeeping with a
deterministic, fully tested rules engine.

<p align="center">
  <img src="docs/images/member.png" width="270" alt="A member's view of the next game">
  &nbsp;
  <img src="docs/images/roster.png" width="270" alt="A game's roster">
  &nbsp;
  <img src="docs/images/ledger.png" width="270" alt="The organizer's fee collection">
</p>

## Features

- **Members**: see the season's games and what each costs, take leave
  and name a substitute, sign up guests, join the waitlist when a game is
  full, and check their own balance.
- **Organizers**: manage the roster, record payments, correct a night's
  air conditioning, settle the season, and send each member one fee
  notice.
- **Waitlist**: a freed slot goes to the queue automatically, first come
  first served; the organizer can override the order.
- **Multiple clubs**: anyone can start a club. Each club's roster,
  seasons and books are invisible to every other club.
- **Private notifications**: a few LINE messages at the right moment
  (final roster, promotion off the waitlist, a cancelled game), never to
  the group chat.
- **LINE assistant** (off by default): answers a member's message with
  their own games or balance. It only reads, and is built so that
  misreading a message is harmless; [how, and how often it
  does](docs/assistant.md).

## Architecture

```mermaid
flowchart LR
    user(["Member or organizer<br/>in the LINE app"])
    fe["<b>Frontend</b><br/>HTML, CSS, JavaScript<br/><i>GitHub Pages</i>"]
    api["<b>API and rules engine</b><br/>FastAPI<br/><i>Render</i>"]
    db[("<b>PostgreSQL</b><br/><i>Neon</i>")]
    line["<b>LINE Platform</b><br/>sign-in and messaging"]
    gha["<b>GitHub Actions</b><br/>CI, deploys,<br/>scheduled notices"]

    user -->|opens| fe
    fe -->|"HTTPS + JSON"| api
    api -->|SQL| db
    api -->|verifies ID token| line
    gha -->|"tests, migrates, deploys"| api
    gha -->|sends notices| line
    line -.->|private messages| user

    classDef client fill:#e8f1fb,stroke:#3b78c4,color:#16324f
    classDef server fill:#e7f5ec,stroke:#2f8a55,color:#173d27
    classDef data fill:#fdf3e1,stroke:#c98a1b,color:#4d3407
    classDef external fill:#fcebf1,stroke:#c4477a,color:#4f1a30
    classDef ops fill:#eef0f3,stroke:#68717d,color:#262b31
    class user,fe client
    class api server
    class db data
    class line external
    class gha ops
```

The frontend is static files with no build step. The API is stateless,
so the free Render instance can sleep without losing anything; all state
lives in Postgres. The billing engine (`pricing.py`, `settlement.py`,
`ledger.py`) is pure Python with no database access, which is enforced by
`import-linter`.

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic |
| Database | PostgreSQL on Neon |
| Frontend | Plain HTML, CSS and JavaScript, opened through LINE LIFF |
| Notifications | LINE Messaging API |
| Hosting | Render (API), GitHub Pages (frontend) |
| CI and schedules | GitHub Actions |
| Quality | pytest, Node's test runner, Playwright, ruff, Biome, mypy --strict, import-linter |

## Key design decisions

- **Costs are split by capacity, not headcount.** A season fee is the
  venue cost divided across the slots on court, so one member leaving
  never re-prices everyone else.
- **The ledger is append-only.** Corrections are new adjustment entries,
  so every balance can be explained by reading its history.
- **Every change says who made it.** Payments, roster changes and each
  move between court, leave and the waitlist are recorded in the same
  transaction as the change, with who pressed the button and whose place
  moved, so a refused change leaves no record and an accepted one always
  does.
- **Billing never touches the database.** The money rules are pure
  functions, tested exhaustively and kept apart from the web layer by a
  lint rule that fails the build.
- **The club is the tenant boundary.** Every route checks membership,
  and a test sends every route at another club's data to prove it.
- **The demo is the app, not a copy of it.** The same Python backend runs
  inside the visitor's browser on Pyodide and SQLite, so the demo needs no
  server and has no second set of rules to keep in step.
- **Production is migrated by CI before each deploy**, and a hand-run
  restore drill proves the backups can actually be restored.

The reasoning behind these is in
[docs/design-decisions.md](docs/design-decisions.md). The billing rules
are specified in [docs/billing-rules.md](docs/billing-rules.md).

## Getting started

The quickest way, with [Docker](https://docs.docker.com/get-docker/): the
API, a local Postgres and the pages, with sample data.

```bash
git clone https://github.com/marksu1104/volleyflow.git
cd volleyflow
docker compose up --build --detach --wait
docker compose exec api python scripts/seed_dev.py
```

Then open <http://localhost:5500/member.html?as=周恆>; `docker compose down` stops it.

Without Docker, it needs Python 3.12+, [uv](https://docs.astral.sh/uv/),
Node.js 20+ and a PostgreSQL database:

```bash
git clone https://github.com/marksu1104/volleyflow.git
cd volleyflow
uv sync
cp .env.example .env              # set DATABASE_URL
uv run alembic upgrade head
```

Start the API and the pages (Windows PowerShell; bash commands are in
the development guide):

```powershell
.\scripts\dev-api.ps1     # API on :8000, with local sign-in
.\scripts\dev-web.ps1     # pages on :5500
uv run python scripts/seed_dev.py
```

Then open <http://localhost:5500/member.html?as=周恆>. `?as=` signs you
in locally without LINE. See [docs/development.md](docs/development.md)
for sample data, testing on a phone, and how local sign-in is locked
down.

## Testing

```bash
uv run pytest                          # backend: about 950 tests
node --test tests/frontend/*.test.js   # frontend logic: about 400 tests
```

CI also runs ruff, Biome, mypy, import-linter, the tests that need a real
Postgres, and a check that the billing modules keep 100% line coverage.
Other workflows build the Docker image and start the whole app with it, and
open the demo in Chromium and in Safari's engine. The remaining browser
checks with Playwright are run by hand; see
[tests/visual/README.md](tests/visual/README.md).

## Project structure

```
├── src/volleyflow/
│   ├── pricing.py, settlement.py, ledger.py   billing engine (pure Python)
│   ├── schedule.py, players.py, attendance.py domain models
│   ├── api/            FastAPI app, schemas, LINE sign-in, invite tokens
│   │   └── routes/     one module per resource, over shared rule helpers
│   ├── db/             SQLAlchemy models and engine
│   └── notify/         LINE messages and the scheduled jobs
├── frontend/
│   ├── *.html          one page per screen
│   ├── js/common/      shared scripts: API, formatting, the game sheet
│   ├── js/pages/       each page's own script
│   └── css/
├── demo/               the public demo: the app and its API in one browser tab
├── alembic/            database migrations
├── scripts/            local development, backup and restore
├── tests/              pytest, frontend unit tests, browser checks
├── docs/               billing rules, design decisions, development, deployment
├── Dockerfile          the API as a container image
├── compose.yaml        the whole app on one machine
└── render.yaml         a Render Blueprint for a new deployment
```

## Deployment

Pushing to `main` runs CI, which applies any pending migrations to
production and then triggers the Render deploy, in that order. The
frontend and the demo deploy to GitHub Pages when either changes. To run
your own, on free tiers, see [docs/deploy.md](docs/deploy.md).

## License

[MIT](LICENSE)
