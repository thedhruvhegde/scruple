from __future__ import annotations

from collections.abc import Iterator

import pytest

import scruple.accounts.remote as remote
from scruple.accounts.signing import SIGNING_KEY_ENV, SIGNING_KID_ENV, TRUST_ENV
from tests.accounts._support import SIGNING_KID, SIGNING_SEED, T0, TRUST, Server, make_server


@pytest.fixture(autouse=True)
def _test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Servers sign key verifications with the synthetic test key; clients trust it."""
    monkeypatch.setenv(SIGNING_KEY_ENV, SIGNING_SEED)
    monkeypatch.setenv(SIGNING_KID_ENV, SIGNING_KID)
    monkeypatch.setenv(TRUST_ENV, TRUST[TRUST_ENV])


@pytest.fixture(autouse=True)
def _client_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clients share the in-process server's date (T0). On the real date the server would
    refuse their usage as dated in the future, and its signatures would expire."""
    monkeypatch.setattr(remote, "_now", lambda: T0)


@pytest.fixture
def server() -> Iterator[Server]:
    yield from make_server()
