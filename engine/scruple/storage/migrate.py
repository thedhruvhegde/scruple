"""Run the PostgreSQL migrations from code (tests, the container entrypoint).

From a shell, `SCRUPLE_DATABASE_URL=postgresql://... uv run alembic upgrade head`
does the same using alembic.ini at the repository root.

Several replicas starting at once (a rolling deploy, a scale-up) each run the
container entrypoint's `python -m scruple.storage.migrate`. `upgrade_locked` holds a
PostgreSQL session advisory lock (`MIGRATION_LOCK_ID`) around the upgrade, so one
replica migrates and the others wait, then find the schema at head and do nothing.
The lock is released when the upgrade ends or the connection drops (a killed
container never leaves it held). Waiting is bounded by `lock_timeout_s`.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

MIGRATIONS = Path(__file__).parent / "migrations"
# pg_advisory_lock key: the first 8 bytes of sha256("scruple.storage.migrate"), signed.
MIGRATION_LOCK_ID = 0x4A53_B7EA_F8FE_C1E1
LOG = logging.getLogger(__name__)


class MigrationLockTimeoutError(RuntimeError):
    pass


def sqlalchemy_url(url: str) -> str:
    """libpq URL -> SQLAlchemy URL on the psycopg 3 driver."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    raise ValueError("migrations are for PostgreSQL URLs only")


def config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    # ConfigParser interpolation: a literal % in a password must be doubled.
    cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(url).replace("%", "%%"))
    return cfg


def upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(config(url), revision)


def upgrade_locked(
    url: str, revision: str = "head", *, lock_timeout_s: float = 300.0, poll_s: float = 0.5
) -> None:
    """`upgrade` under the migration advisory lock: replicas never migrate at once."""
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        deadline = time.monotonic() + lock_timeout_s
        waited = False
        while True:
            row = conn.execute("SELECT pg_try_advisory_lock(%s)", (MIGRATION_LOCK_ID,)).fetchone()
            if row is not None and row[0]:
                break
            if time.monotonic() >= deadline:
                raise MigrationLockTimeoutError(
                    f"another process held the migration lock for over {lock_timeout_s:.0f} s"
                )
            if not waited:
                LOG.info("migrations: another replica is migrating; waiting for its lock")
                waited = True
            time.sleep(poll_s)
        try:
            upgrade(url, revision)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))


def downgrade(url: str, revision: str = "base") -> None:
    command.downgrade(config(url), revision)


def main() -> int:
    """`python -m scruple.storage.migrate`: upgrade the configured database to head,
    under the migration lock."""
    from scruple.logging import configure_logging
    from scruple.settings import load_settings

    settings = load_settings()
    configure_logging(settings.log_level, settings.log_format)
    upgrade_locked(settings.database_dsn())
    return 0


def head() -> str:
    heads = ScriptDirectory.from_config(config("postgresql://")).get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"expected one migration head, found {heads}")
    return heads[0]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
