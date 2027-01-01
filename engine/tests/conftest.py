from __future__ import annotations

import logging
import os
from collections.abc import Iterator

import pytest
from hypothesis import HealthCheck, settings

from scruple.audit.log import AuditLog
from scruple.clock import SteppingClock
from scruple.registry import Registry
from scruple.storage import SQLiteStorage

# Hypothesis profiles. "ci" is derandomized: the same examples on every run, so a
# CI failure always reproduces. "dev" explores fresh examples each run. "thorough"
# backs `make test-slow`. Pick one with HYPOTHESIS_PROFILE (default: dev).
_SLOW_OK = [HealthCheck.too_slow]
settings.register_profile(
    "ci",
    derandomize=True,
    max_examples=100,
    print_blob=True,
    deadline=None,
    suppress_health_check=_SLOW_OK,
)
settings.register_profile("dev", max_examples=50, deadline=None, suppress_health_check=_SLOW_OK)
settings.register_profile(
    "thorough", max_examples=1_000, deadline=None, suppress_health_check=_SLOW_OK
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


# `ci run` needs a paid plan: run its tests on a (stub) growth key, and keep them
# out of a real GitHub job summary. Set at import so module-scoped fixtures and
# subprocess environments see it too; tests/test_ci_plans.py covers having no plan.
os.environ["SCRUMPLE_API_KEY"] = "scr_growth_" + "0" * 16
# No test talks to the Scrumple API: keys are read from their shape (the offline stub)
# and no usage is reported. tests/accounts/ drive the API in process instead.
os.environ["SCRUMPLE_OFFLINE_KEYS"] = "1"
os.environ.pop("GITHUB_STEP_SUMMARY", None)


@pytest.fixture
def storage() -> Iterator[SQLiteStorage]:
    s = SQLiteStorage(":memory:")
    yield s
    s.close()


@pytest.fixture
def clock() -> SteppingClock:
    return SteppingClock()


@pytest.fixture
def audit(storage: SQLiteStorage, clock: SteppingClock) -> AuditLog:
    return AuditLog(storage, clock)


@pytest.fixture
def registry(storage: SQLiteStorage, audit: AuditLog, clock: SteppingClock) -> Registry:
    return Registry(storage, audit, clock)


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """Superuser URL of a throwaway PostgreSQL cluster (skips if none is available)."""
    from tests import pgcluster

    cluster = pgcluster.start()
    if cluster is None:
        pytest.skip("PostgreSQL binaries not found and SCRUPLE_TEST_POSTGRES_URL not set")
    yield cluster.url
    cluster.stop()


# --- the `sweep` marker (docs/TESTING_SCALE.md) ------------------------------------------
# Heavy seed sweeps and long property runs. They are deselected unless `--sweep` is given,
# so the default suite (with or without `-o addopts=""`) stays fast:
#   uv run pytest -n auto --sweep -m sweep    # only the sweeps (`make test-sweep`)
#   uv run pytest -n auto --sweep             # everything
def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--sweep",
        action="store_true",
        default=False,
        help="also run tests marked `sweep` (heavy seed sweeps; docs/TESTING_SCALE.md)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--sweep"):
        return
    keep: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        (dropped if item.get_closest_marker("sweep") else keep).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = keep


@pytest.fixture(autouse=True)
def _same_log_level() -> Iterator[None]:
    """A search for faults turns our log down. The next test must still see it."""
    log = logging.getLogger("scrumple")
    before = log.level
    yield
    log.setLevel(before)
