"""Enforce ledger references.

Revision ID: 4e2b6c8d1f35
Revises: b5d2f8c1e930
"""

from collections.abc import Sequence

from alembic import op

revision: str = "4e2b6c8d1f35"
down_revision: str | Sequence[str] | None = "b5d2f8c1e930"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _lock_tables() -> None:
    # The exception block releases partial locks before each retry.
    # Take the DDL locks upfront to avoid blocking upgrades from weaker locks.
    op.execute("""
        DO $$
        DECLARE
            previous_timeout text := current_setting('lock_timeout');
            deadline timestamptz;
        BEGIN
            PERFORM set_config('lock_timeout', '3s', true);
            deadline := clock_timestamp() + current_setting('lock_timeout')::interval;
            LOOP
                BEGIN
                    LOCK TABLE clubs IN EXCLUSIVE MODE NOWAIT;
                    LOCK TABLE seasons, games, ledger_entries
                        IN ACCESS EXCLUSIVE MODE NOWAIT;
                    EXIT;
                EXCEPTION WHEN lock_not_available THEN
                    IF clock_timestamp() >= deadline THEN
                        RAISE EXCEPTION 'Ledger migration lock timeout'
                            USING ERRCODE = 'lock_not_available';
                    END IF;
                END;
                PERFORM pg_sleep(0.05);
            END LOOP;
            PERFORM set_config('lock_timeout', previous_timeout, true);
        END;
        $$
        """)


def upgrade() -> None:
    _lock_tables()
    op.create_unique_constraint("uq_seasons_id_club_id", "seasons", ["id", "club_id"])
    op.create_unique_constraint("uq_games_id_season_id", "games", ["id", "season_id"])

    op.execute("""
        DO $$
        DECLARE
            invalid_season_club bigint;
            invalid_game_season bigint;
            game_without_season bigint;
        BEGIN
            SELECT
                count(*) FILTER (WHERE l.season_id IS NOT NULL AND s.id IS NULL),
                count(*) FILTER (
                    WHERE l.game_id IS NOT NULL AND l.season_id IS NOT NULL
                      AND g.id IS NULL
                ),
                count(*) FILTER (WHERE l.game_id IS NOT NULL AND l.season_id IS NULL)
            INTO invalid_season_club, invalid_game_season, game_without_season
            FROM ledger_entries AS l
            LEFT JOIN seasons AS s ON (s.id, s.club_id) = (l.season_id, l.club_id)
            LEFT JOIN games AS g ON (g.id, g.season_id) = (l.game_id, l.season_id);

            IF invalid_season_club > 0 OR invalid_game_season > 0
               OR game_without_season > 0 THEN
                RAISE EXCEPTION
                    'Ledger reference violations: season_club=%, game_season=%, '
                    'game_without_season=%',
                    invalid_season_club, invalid_game_season, game_without_season
                    USING ERRCODE = 'check_violation';
            END IF;
        END;
        $$
        """)

    op.create_foreign_key(
        "fk_ledger_entries_season_club",
        "ledger_entries",
        "seasons",
        ["season_id", "club_id"],
        ["id", "club_id"],
        postgresql_not_valid=True,
    )
    op.create_foreign_key(
        "fk_ledger_entries_game_season",
        "ledger_entries",
        "games",
        ["game_id", "season_id"],
        ["id", "season_id"],
        postgresql_not_valid=True,
    )
    op.create_check_constraint(
        "ck_ledger_entries_game_requires_season",
        "ledger_entries",
        "game_id IS NULL OR season_id IS NOT NULL",
        postgresql_not_valid=True,
    )


def downgrade() -> None:
    _lock_tables()
    op.drop_constraint(
        "ck_ledger_entries_game_requires_season", "ledger_entries", type_="check"
    )
    op.drop_constraint(
        "fk_ledger_entries_game_season", "ledger_entries", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_ledger_entries_season_club", "ledger_entries", type_="foreignkey"
    )
    op.drop_constraint("uq_games_id_season_id", "games", type_="unique")
    op.drop_constraint("uq_seasons_id_club_id", "seasons", type_="unique")
