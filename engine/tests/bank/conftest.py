"""Bank tests: remove the session's shared run/pack cache when the session ends (in the
xdist controller, or in the only process without xdist)."""

from __future__ import annotations

import os
import shutil

import pytest


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return
    from tests.bank.helpers import shared_root

    shutil.rmtree(shared_root(os.getpid()), ignore_errors=True)
