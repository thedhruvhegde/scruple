"""The service tests run on SQLite in memory. `test_store.py` holds SQLite and PostgreSQL to one
contract."""

from __future__ import annotations

import pytest

from .world import World


@pytest.fixture
def w() -> World:
    return World()
