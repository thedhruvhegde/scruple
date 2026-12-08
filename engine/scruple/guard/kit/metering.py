"""Local metering for the Guard kit: a count of pre-flight checks per calendar month
(UTC), against the plan's free allowance (`scruple.guard.kit.plans`).

    meter = Meter(DEVELOPER, FileUsageStore(path))
    usage = meter.record()          # one check: Usage(month, checks, status, plan)

`status` is

- `free_tier`: within the month's free allowance;
- `over_free_tier`: past it and no API key is set. The check still runs and the payment
  decision is unchanged; the first such check in a `Meter` logs one warning;
- `metered`: past it with an API key (`SCRUMPLE_API_KEY`): the checks beyond the
  allowance would be billed at the plan's list price.

Billing never blocks a payment: a usage store that cannot be read or written is logged
once and the meter carries on counting in memory. Nothing here makes a network call;
the API key is only checked for shape (`api_key_looks_valid`, a local stub).

The file store is a small JSON document, `{"version": 1, "months": {"2026-12": 42}}`,
rewritten atomically on every check. Several processes sharing one file may lose an
increment to a race; the count is an estimate for the free allowance, not an invoice.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal, Protocol

from scruple.guard.kit.plans import Plan, get_plan

API_KEY_ENV: Final = "SCRUMPLE_API_KEY"
USAGE_FILE_ENV: Final = "SCRUMPLE_GUARD_USAGE_FILE"
STORE_VERSION: Final = 1

MeterStatus = Literal["free_tier", "over_free_tier", "metered"]

LOG = logging.getLogger("scruple.guard.kit")


def month_of(t: datetime) -> str:
    """The calendar month (UTC) of an aware datetime, as `YYYY-MM`."""
    if t.tzinfo is None:
        raise ValueError("metering needs a timezone-aware time")
    return t.astimezone(UTC).strftime("%Y-%m")


def default_usage_path() -> Path:
    """`$SCRUMPLE_GUARD_USAGE_FILE`, else `~/.scrumple/guard-usage.json`."""
    env = os.environ.get(USAGE_FILE_ENV)
    return Path(env) if env else Path.home() / ".scrumple" / "guard-usage.json"


def api_key_looks_valid(key: str | None) -> bool:
    """Whether `key` has the shape of a Scrumple API key (`scr_<16 hex>_<43 chars>`).

    TODO: validate against the account service (plan, status, revocation) once the
    hosted metering endpoint exists. Until then this is a local shape check only and
    makes no network call."""
    if not key:
        return False
    from scruple.auth.keys import TOKEN_RE

    return TOKEN_RE.fullmatch(key) is not None


class UsageStore(Protocol):
    """Where monthly check counts live. Implementations must be thread-safe."""

    def increment(self, month: str) -> int:
        """Add one check to `month` and return the month's new count."""
        ...

    def count(self, month: str) -> int:
        """Checks recorded in `month` so far."""
        ...


class MemoryUsageStore:
    """Counts in memory (tests, short-lived processes, servers with their own billing)."""

    def __init__(self, counts: dict[str, int] | None = None) -> None:
        self._counts = dict(counts or {})
        self._lock = threading.Lock()

    def increment(self, month: str) -> int:
        with self._lock:
            self._counts[month] = self._counts.get(month, 0) + 1
            return self._counts[month]

    def count(self, month: str) -> int:
        with self._lock:
            return self._counts.get(month, 0)


class FileUsageStore:
    """Counts in a small JSON file, rewritten atomically (temp file + rename)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else default_usage_path()
        self._lock = threading.Lock()

    def _read(self) -> dict[str, int]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(raw, dict) or raw.get("version") != STORE_VERSION:
            raise ValueError(f"{self.path}: not a version {STORE_VERSION} usage file")
        months = raw.get("months")
        if not isinstance(months, dict):
            raise ValueError(f"{self.path}: no months")
        return {
            str(k): v for k, v in months.items() if isinstance(v, int) and not isinstance(v, bool)
        }

    def _write(self, counts: dict[str, int]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"version": STORE_VERSION, "months": dict(sorted(counts.items()))})
        fd, tmp = tempfile.mkstemp(prefix=".guard-usage-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def increment(self, month: str) -> int:
        with self._lock:
            counts = self._read()
            counts[month] = counts.get(month, 0) + 1
            self._write(counts)
            return counts[month]

    def count(self, month: str) -> int:
        with self._lock:
            return self._read().get(month, 0)


@dataclass(frozen=True)
class Usage:
    """The meter after one check: the month, its checks so far, the status, the plan."""

    month: str
    checks: int
    status: MeterStatus
    plan: str
    free_checks_per_month: int

    @property
    def free_remaining(self) -> int:
        return max(0, self.free_checks_per_month - self.checks)


class _Unset:
    pass


_ENV = _Unset()


class Meter:
    """Counts checks per calendar month (UTC) and classifies each against the plan.

    `api_key` defaults to `$SCRUMPLE_API_KEY`; pass `None` for no key. `clock` returns an
    aware datetime (default: the system clock in UTC)."""

    def __init__(
        self,
        plan: Plan | str = "developer",
        store: UsageStore | None = None,
        *,
        api_key: str | _Unset | None = _ENV,
        clock: Callable[[], datetime] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.plan = get_plan(plan)
        self.store: UsageStore = store if store is not None else FileUsageStore()
        key = os.environ.get(API_KEY_ENV) if isinstance(api_key, _Unset) else api_key
        self.has_api_key = api_key_looks_valid(key)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._log = logger or LOG
        self._last: dict[str, int] = {}  # last count per month: the fallback's start
        self._store_failed = False
        self._warned_over = False
        self._lock = threading.Lock()

    def _status(self, checks: int) -> MeterStatus:
        if checks <= self.plan.free_checks_per_month:
            return "free_tier"
        return "metered" if self.has_api_key else "over_free_tier"

    def _usage(self, month: str, checks: int) -> Usage:
        return Usage(
            month=month,
            checks=checks,
            status=self._status(checks),
            plan=self.plan.name,
            free_checks_per_month=self.plan.free_checks_per_month,
        )

    def record(self) -> Usage:
        """Count one check. Never raises because of the store."""
        month = month_of(self._clock())
        try:
            checks = self.store.increment(month)
            with self._lock:
                self._last[month] = checks
        except Exception as exc:
            with self._lock:
                checks = self._last.get(month, 0) + 1
                self._last[month] = checks
                warn, self._store_failed = not self._store_failed, True
            if warn:
                self._log.warning(
                    "Scrumple Guard: usage store unavailable (%s); counting in memory. "
                    "Payment checks are not affected.",
                    exc,
                )
        usage = self._usage(month, checks)
        if usage.status == "over_free_tier":
            with self._lock:
                warn, self._warned_over = not self._warned_over, True
            if warn:
                self._log.warning(
                    "Scrumple Guard: %d checks this month (%s), past the %s plan's free "
                    "%d. Checks keep running and payments are never blocked for billing; "
                    "set %s to meter them (list price $%s per check).",
                    usage.checks,
                    month,
                    self.plan.name,
                    self.plan.free_checks_per_month,
                    API_KEY_ENV,
                    self.plan.price_per_check_usd,
                )
        return usage

    def usage(self) -> Usage:
        """This month's usage, without counting a check."""
        month = month_of(self._clock())
        try:
            checks = self.store.count(month)
        except Exception:
            with self._lock:
                checks = self._last.get(month, 0)
        return self._usage(month, checks)


__all__ = [
    "API_KEY_ENV",
    "USAGE_FILE_ENV",
    "FileUsageStore",
    "MemoryUsageStore",
    "Meter",
    "MeterStatus",
    "Usage",
    "UsageStore",
    "api_key_looks_valid",
    "default_usage_path",
    "month_of",
]
