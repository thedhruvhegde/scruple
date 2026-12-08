from __future__ import annotations

from collections.abc import Iterator

import pytest

from scruple.accounts.signing import SIGNING_KEY_ENV, SIGNING_KID_ENV, TRUST_ENV
from tests.accounts._support import SIGNING_KID, SIGNING_SEED, TRUST, Server, make_server


@pytest.fixture(autouse=True)
def _test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Servers sign key verifications with the synthetic test key; clients trust it."""
    monkeypatch.setenv(SIGNING_KEY_ENV, SIGNING_SEED)
    monkeypatch.setenv(SIGNING_KID_ENV, SIGNING_KID)
    monkeypatch.setenv(TRUST_ENV, TRUST[TRUST_ENV])


@pytest.fixture
def server() -> Iterator[Server]:
    yield from make_server()
