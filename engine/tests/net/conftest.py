"""Every service test runs on plain dicts and on SQLite."""

from __future__ import annotations

import pytest

from scruple.net.store import SqlDb
from scruple.storage import SQLiteStorage

from .memory import MemoryDb
from .world import World


@pytest.fixture(params=["memory", "sqlite"])
def w(request: pytest.FixtureRequest) -> World:
    return World(MemoryDb() if request.param == "memory" else SqlDb.of(SQLiteStorage(":memory:")))
