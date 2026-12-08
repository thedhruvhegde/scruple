"""Migrations under the advisory lock (`scruple.storage.migrate.upgrade_locked`): replicas
starting together migrate once, a held lock makes the others wait (bounded), and the
lock is released afterwards, also when the upgrade fails."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from scruple.storage import migrate as m

pytestmark = pytest.mark.postgres


@pytest.fixture
def empty_db(postgres_url: str) -> Iterator[str]:
    name = f"lock_{uuid.uuid4().hex[:16]}"
    with psycopg.connect(postgres_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    yield urlunsplit(urlsplit(postgres_url)._replace(path=f"/{name}"))
    with psycopg.connect(postgres_url, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


def _version(url: str) -> list[str]:
    with psycopg.connect(url) as c:
        return [r[0] for r in c.execute("SELECT version_num FROM alembic_version").fetchall()]


def _lock_free(url: str) -> bool:
    with psycopg.connect(url, autocommit=True) as c:
        row = c.execute("SELECT pg_try_advisory_lock(%s)", (m.MIGRATION_LOCK_ID,)).fetchone()
        got = bool(row and row[0])
        if got:
            c.execute("SELECT pg_advisory_unlock(%s)", (m.MIGRATION_LOCK_ID,))
        return got


def test_concurrent_replicas_all_succeed_at_head(empty_db: str) -> None:
    errors: list[BaseException] = []

    def replica() -> None:
        try:
            m.upgrade_locked(empty_db, lock_timeout_s=120)
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=replica) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
    assert errors == []
    assert _version(empty_db) == [m.head()]
    assert _lock_free(empty_db)


def test_a_held_lock_makes_a_replica_wait_then_time_out(empty_db: str) -> None:
    with psycopg.connect(empty_db, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (m.MIGRATION_LOCK_ID,))
        with pytest.raises(m.MigrationLockTimeoutError):
            m.upgrade_locked(empty_db, lock_timeout_s=0.5, poll_s=0.1)
    # The holder's connection closed: its lock went with it.
    m.upgrade_locked(empty_db, lock_timeout_s=5)
    assert _version(empty_db) == [m.head()]


def test_the_lock_is_released_when_the_upgrade_fails(
    empty_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(url: str, revision: str = "head") -> None:
        raise RuntimeError("migration failed")

    monkeypatch.setattr(m, "upgrade", broken)
    with pytest.raises(RuntimeError, match="migration failed"):
        m.upgrade_locked(empty_db, lock_timeout_s=5)
    assert _lock_free(empty_db)
