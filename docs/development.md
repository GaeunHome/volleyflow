# Development

Everything needed to run VolleyFlow on your own machine. The README has
the short version, and `compose.yaml` runs all of it — API, Postgres and
pages — with `docker compose up --build --detach --wait`. The rest of
this page is the same without Docker.

## Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Node.js 20+ (frontend tests and browser checks)
- A PostgreSQL database. The project uses a [Neon](https://neon.tech)
  branch, but any Postgres works.

## First run

```bash
git clone https://github.com/marksu1104/volleyflow.git
cd volleyflow
uv sync
cp .env.example .env          # then set DATABASE_URL
uv run alembic upgrade head
```

Then start the API and the pages, each in its own terminal.

On Windows PowerShell:

```powershell
.\scripts\dev-api.ps1     # the API on :8000, with local sign-in on
.\scripts\dev-web.ps1     # the pages on :5500
```

On bash or zsh:

```bash
VOLLEYFLOW_DEV_LOGIN=1 DEVELOPER_LINE_USER_ID=dev-nobody \
INVITE_TOKEN_SECRET=dev-local-secret \
  uv run uvicorn volleyflow.api.main:app --host 0.0.0.0 --port 8000
cd frontend && python -m http.server 5500
```

`DEVELOPER_LINE_USER_ID` and `INVITE_TOKEN_SECRET` are placeholders for
the two settings production holds real values for; without them invite
links answer 503 and the problem-report page says it is not configured.

Set `VOLLEYFLOW_DOCS=1` as well to get the interactive API docs at
<http://localhost:8000/docs>. They are off by default because they map
the whole API.

A page talks to the API on whatever host served it, as long as that host
is this machine or a private network address. Public deployments use the
API base in the frontend source. The
[fork deployment checklist](deploy.md#5-fork-deployment-checklist) covers
the one-time address rewrite and the API and GitHub Actions variables.

## Sample data

The database starts empty, so the app opens on "no club yet".

```bash
uv run python scripts/seed_dev.py
```

This builds a full season through the HTTP API: a roster of 18, 12
games, leave with and without a substitute, a guest somebody brought, a
night whose air-conditioning forecast was wrong, and members who have
paid, part paid and overpaid. It goes through the API rather than
inserting rows, so every ledger entry is written by the real route
handlers. Re-running it replaces its own club.

Deleting a club never deletes players (a player is global), so repeated
seeding leaves people behind:

```bash
uv run python scripts/tidy_dev_db.py          # count them
uv run python scripts/tidy_dev_db.py --yes    # delete them
```

It removes only a player in no club with nothing pointing at them, and
needs `VOLLEYFLOW_DEV_LOGIN=1` before it deletes anything.

## The public demo

`demo/` holds what surrounds the app in the demo; everything else is built
from `frontend/` and `src/volleyflow`.

```bash
uv run python scripts/build_demo.py build/demo
uv run python -m http.server 5600 --directory build/demo
node tests/visual/demo.js        # with Playwright installed; see tests/visual
```

Then open <http://localhost:5600>. It needs the internet, for Pyodide, and
no database or API. `demo/server.py` fills it with `scripts/seed_dev.py`,
so a change to the sample data changes both.

## Signing in without LINE

Every page needs a verified identity, and a laptop has no LINE app to
provide one. `?as=<name>` signs you in as that person for the browser
session; `?as=` with nothing after it signs out.

```
http://localhost:5500/member.html?as=周恆        # a member's view
http://localhost:5500/organizer.html?as=周恆     # the same person, managing
```

It takes three things at once, so it cannot be opened by accident:

| Lock | Where |
|---|---|
| `VOLLEYFLOW_DEV_LOGIN=1` must be set | the server's environment; production never sets it |
| the token must look like `dev:<name>` | `api/auth.py`; nothing LINE issues looks like that |
| the page must be served from this machine or the local network | `frontend/js/common/api.js` |

These identities are stored with a `dev:` prefix, so they can never
collide with a real LINE account. See `tests/test_auth.py`.

## Testing on a phone

A desktop browser cannot show Safari's rendering, touch targets or the
on-screen keyboard. Both scripts print a `192.168.x.x` address; open it
from a phone on the same wifi:

```
http://192.168.1.101:5500/member.html?as=周恆
```

Allow Python through the Windows firewall for private networks only.
While the scripts run, anyone on the same wifi can sign in as anyone in
the development database, which is why this lives in a script and never
in a deployment.

The LINE-specific parts (LIFF sign-in, the rich menu) can only be tested
inside the LINE app itself.

## Production backups

The **Production backup** workflow runs daily at 18:17 UTC and is also
available under **Actions → Production backup → Run workflow**. Its encrypted
artifacts expire after 30 days. Signed-in GitHub users can download artifacts
from the public repository. [GitHub artifact downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)

### Set up the backup key once

1. Install `age` 1.4.0 or newer on your machine (on Windows,
   `winget install --id FiloSottile.age -e`). In Bash, generate a key pair
   in a private folder and print the public key. [age releases](https://github.com/FiloSottile/age/releases/tag/v1.4.0)

   ```bash
   umask 077
   mkdir -p "$HOME/.volleyflow-backup"
   age-keygen -o "$HOME/.volleyflow-backup/identity.txt"
   age-keygen -y "$HOME/.volleyflow-backup/identity.txt"
   ```

2. In the repository, open **Settings → Secrets and variables → Actions →
   Secrets → New repository secret**. Enter `BACKUP_AGE_RECIPIENT` as the
   name and paste the public key. Compare the full value with the output of
   `age-keygen -y` before clicking **Add secret**. Keep `identity.txt` private
   on your machine. It decrypts every backup encrypted to that public key.
   Keep a second copy offline, such as on a USB drive: if every copy of
   `identity.txt` is lost, no backup can be decrypted.

### Set up the read-only backup login

In the Neon console, select the production branch and open the **SQL Editor**
on the production database. Every block below runs there, as the editor's
default role. First confirm that this role owns the tables and so runs the
migrations: both columns must name the same role. The default privilege in
the next block applies only to tables this role creates.

```sql
SELECT current_user,
       string_agg(DISTINCT tableowner, ', ') AS table_owners
FROM pg_tables WHERE schemaname = 'public';
```

Replace `<throwaway-password>` with a random password that meets Neon's
password requirements, and run this block once. `NOLOGIN` prevents anyone from
connecting with the throwaway password.
[Neon restricted-role setup](https://neon.com/docs/manage/roles#create-a-restricted-role-without-exposing-its-password)

```sql
CREATE ROLE volleyflow_backup NOLOGIN NOINHERIT PASSWORD '<throwaway-password>';
DO $$
BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO volleyflow_backup',
                 current_database());
END
$$;
GRANT USAGE ON SCHEMA public TO volleyflow_backup;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO volleyflow_backup;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT ON TABLES TO volleyflow_backup;
```

Check the login's effective privileges, including grants through `PUBLIC` or
another role. `problem_tables` must be `0`, `tables` the number of tables in
the schema, and `can_create` `false`.

```sql
SELECT
  (SELECT count(*)
   FROM pg_catalog.pg_class AS relation
   JOIN pg_catalog.pg_namespace AS schema ON schema.oid = relation.relnamespace
   WHERE schema.nspname = 'public'
     AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
     AND (NOT has_table_privilege('volleyflow_backup', relation.oid, 'SELECT')
          OR has_table_privilege('volleyflow_backup', relation.oid,
                                 'INSERT, UPDATE, DELETE, TRUNCATE')
          OR has_any_column_privilege('volleyflow_backup', relation.oid,
                                      'INSERT, UPDATE'))) AS problem_tables,
  (SELECT count(*) FROM pg_tables WHERE schemaname = 'public') AS tables,
  has_schema_privilege('volleyflow_backup', 'public', 'CREATE') AS can_create;
```

Open **Roles** on the production branch and use **Reset password** for
`volleyflow_backup` to generate the live password. Keep the live password out
of SQL. Then, in the SQL Editor, run `ALTER ROLE volleyflow_backup LOGIN;`.

Use **Connect** in the Neon console to select the production branch, database,
and `volleyflow_backup` role. Turn off connection pooling, so the backup reads
one snapshot over a direct connection, and copy the connection string. In
GitHub, open **Settings → Secrets and variables → Actions → Secrets → New
repository secret** and paste the string as `BACKUP_DATABASE_URL`. The live
password needs no other copy: to change it, reset it again and replace the
secret.

### Run the first backup

On the default branch, open **Actions → Production backup → Run workflow**
and select the default branch. Open the successful run and confirm that
**Artifacts** contains `production-backup-<run-id>-<attempt>`.

The schedule uses the default branch. GitHub pauses scheduled workflows in a
public repository after 60 days without repository activity. If that happens,
open **Actions → Production backup** and enable the workflow. [GitHub schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

### Restore a backup into a scratch database

1. In **Actions → Production backup**, open the successful run for the desired
   date. Under **Artifacts**, download `production-backup-<run-id>-<attempt>`
   and extract `volleyflow-backup.json.age` into `$HOME/.volleyflow-backup`.
2. Decrypt the artifact on your machine.

   ```bash
   umask 077
   age --decrypt --identity "$HOME/.volleyflow-backup/identity.txt" \
     --output "$HOME/.volleyflow-backup/volleyflow-backup.json" \
     "$HOME/.volleyflow-backup/volleyflow-backup.json.age"
   ```

3. Create a disposable local PostgreSQL database with a login that can apply
   migrations and write rows. This example uses `postgres` on `localhost`
   port `5432`. Adjust the local username and port if needed.

   ```bash
   createdb --host localhost --port 5432 --username postgres volleyflow_scratch
   ```

   From the repository root, enter the scratch URL in the form
   `postgresql://postgres:<encoded-password>@localhost:5432/volleyflow_scratch`
   and display the target with a dry run. The preview uses URL options first,
   then libpq's environment settings and defaults. Unset `PGSERVICE` and
   enter a single endpoint directly in the URL.

   ```bash
   export PYTHON_DOTENV_DISABLED=1
   read -r -s -p 'Scratch database URL: ' DATABASE_URL
   printf '\n'
   export DATABASE_URL
   uv sync
   uv run python scripts/restore_db.py "$HOME/.volleyflow-backup/volleyflow-backup.json"
   ```

4. Compare the displayed host, port and database name with the scratch
   database you created. Apply the schema and restore the dump only after
   all three match. The restore replaces all rows in the target database.
   Tables absent from a supported older dump are left empty.

   ```bash
   uv run alembic upgrade head &&
     uv run python scripts/restore_db.py "$HOME/.volleyflow-backup/volleyflow-backup.json" --yes
   ```

   In the scratch database, compare the row counts with the restore output.
   Delete the decrypted JSON after you verify the restored data.

## Checks

The same checks CI runs:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src scripts
uv run lint-imports
npx @biomejs/biome@2.6.7 ci .
uv run pytest -n auto
node --test tests/frontend/*.test.js
```

Ruff (Python) and Biome (JavaScript and CSS) both format as well as lint:
`uv run ruff format .` and `npx @biomejs/biome@2.6.7 format --write .`
fix what the checks above complain about. Their rule choices, and the
reasons for each rule left off, are in `pyproject.toml` and `biome.jsonc`.

`uv run pytest -m postgres` runs the tests that need a real Postgres.
The browser checks under `tests/visual/` need both local servers and
sample data; see [tests/visual/README.md](../tests/visual/README.md).
