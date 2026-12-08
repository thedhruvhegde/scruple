"""The client side of accounts: verify a key's plan and report usage, never blocking.

    status = KeyVerifier().verify(os.environ["SCRUMPLE_API_KEY"])
    status.plan          # PlanName, or None when the service says the key is not valid
    reporter = reporter_from_env()
    if reporter: reporter.add(Meter.CI_CASES, 2_400); reporter.flush()

Verification (`KeyVerifier`) calls `POST /v1/keys/verify` on `$SCRUMPLE_API_URL`
(default https://api.scrumple.org) through `scruple.client.Client`, with a short
timeout and no retries. A good answer is cached locally for 24 hours
(`$SCRUMPLE_KEY_CACHE`, default `~/.scrumple/key-cache.json`), keyed by a hash of the
key (never the key) and signed with an HMAC derived from the key, so an edited entry
or one copied from another key is ignored. Then:

- a fresh cache entry (under 24 hours) is used without a network call;
- the service answering 401 means the key is not valid (`plan` None);
- any other failure (no network, timeout, 5xx, a malformed answer) falls back to the
  cached plan however old, else to the free plan. Billing being down never stops a CI
  run or a payment check; it only means the free limits apply.

`SCRUMPLE_OFFLINE_KEYS=1` skips the network entirely: the plan is read from the key's
shape (`offline_plan`), as the old local stub did. Tests and air-gapped runs use it.

Usage reporting (`UsageReporter`) batches events in memory and sends them to
`POST /v1/usage` with idempotency keys, so a resend after a timeout is harmless. A
failed send keeps the events for the next try (bounded); nothing raises to the
caller. With `background=True` a daemon thread flushes every `flush_interval` and
at exit (bounded by the timeout).
"""

from __future__ import annotations

import atexit
import hashlib
import hmac
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from scruple.accounts.keys import parse_account_key
from scruple.accounts.plans import Meter, PlanName

if TYPE_CHECKING:
    from scruple.accounts.models import VerifyOut
    from scruple.client import Client

API_URL_ENV: Final = "SCRUMPLE_API_URL"
DEFAULT_API_URL: Final = "https://api.scrumple.org"
API_KEY_ENV: Final = "SCRUMPLE_API_KEY"
OFFLINE_ENV: Final = "SCRUMPLE_OFFLINE_KEYS"
CACHE_ENV: Final = "SCRUMPLE_KEY_CACHE"
CACHE_TTL: Final = timedelta(hours=24)
DEFAULT_TIMEOUT: Final = 3.0
CACHE_VERSION: Final = 1
MAX_PENDING: Final = 10_000

LOG = logging.getLogger("scruple.accounts")

# The local stub's key shape (`scruple.ci.plans.local_key_stub`), offline mode only.
_STUB_KEY = re.compile(r"^scr_(startup|growth)_[A-Za-z0-9]{16,128}$")

Source = Literal["api", "cache", "stale-cache", "fallback", "offline", "invalid"]
ClientFactory = Callable[[str, float], "Client"]
"""(base URL, timeout) -> a `scruple.client.Client` without an API key."""


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def offline_mode(env: Mapping[str, str] | None = None) -> bool:
    return _truthy((os.environ if env is None else env).get(OFFLINE_ENV))


def api_url(env: Mapping[str, str] | None = None) -> str:
    e = os.environ if env is None else env
    return (e.get(API_URL_ENV) or DEFAULT_API_URL).rstrip("/")


def offline_plan(key: str) -> PlanName | None:
    """The plan a key's shape names, with no network: an account key
    (`scr_<plan>_<16 hex>_<secret>`) or the old stub shape (`scr_startup_...`,
    `scr_growth_...`). Anything else is not a key (None). Offline mode only."""
    parsed = parse_account_key(key)
    if parsed is not None:
        return parsed[1]
    m = _STUB_KEY.match(key)
    return PlanName(m.group(1)) if m else None


def default_cache_path(env: Mapping[str, str] | None = None) -> Path:
    e = os.environ if env is None else env
    p = e.get(CACHE_ENV)
    return Path(p) if p else Path.home() / ".scrumple" / "key-cache.json"


def default_client_factory(base_url: str, timeout: float) -> Client:
    from scruple.client import NO_RETRY, Client

    return Client(base_url, timeout=timeout, retry=NO_RETRY)


@dataclass(frozen=True)
class KeyStatus:
    """What a key is worth right now, and where that answer came from."""

    plan: PlanName | None  # None: the key is not valid
    source: Source
    note: str = ""  # one plain line when the answer is not the service's own
    account_id: str | None = None
    remaining: Mapping[str, int | None] = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        """The plan came from the service (now or cached), not a fallback."""
        return self.plan is not None and self.source in ("api", "cache", "stale-cache")


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _sign(key: str, body: Mapping[str, object]) -> str:
    mac_key = hashlib.sha256(b"scrumple-key-cache:" + key.encode()).digest()
    msg = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(mac_key, msg, hashlib.sha256).hexdigest()


class KeyCache:
    """Signed per-key verification results in a small JSON file. Never raises."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _read_all(self) -> dict[str, dict[str, object]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION:
            return {}
        entries = raw.get("entries")
        return (
            {k: v for k, v in entries.items() if isinstance(v, dict)}
            if isinstance(entries, dict)
            else {}
        )

    def get(self, key: str) -> tuple[PlanName, str | None, datetime] | None:
        """(plan, account id, verified at) for `key`, if signed for it."""
        with self._lock:
            entry = self._read_all().get(_fingerprint(key))
        if entry is None:
            return None
        body = {k: v for k, v in entry.items() if k != "sig"}
        sig = entry.get("sig")
        if not isinstance(sig, str) or not hmac.compare_digest(sig, _sign(key, body)):
            return None
        try:
            plan = PlanName(str(body["plan"]))
            at = datetime.fromisoformat(str(body["verified_at"]))
        except (KeyError, ValueError):
            return None
        account = body.get("account_id")
        return plan, account if isinstance(account, str) else None, at

    def put(self, key: str, plan: PlanName, account_id: str | None, at: datetime) -> None:
        body: dict[str, object] = {
            "plan": plan.value,
            "account_id": account_id,
            "verified_at": at.astimezone(UTC).isoformat(),
        }
        self._update(key, {**body, "sig": _sign(key, body)})

    def drop(self, key: str) -> None:
        self._update(key, None)

    def _update(self, key: str, entry: dict[str, object] | None) -> None:
        with self._lock:
            try:
                entries = self._read_all()
                fp = _fingerprint(key)
                if entry is None:
                    if fp not in entries:
                        return
                    entries.pop(fp)
                else:
                    entries[fp] = entry
                self.path.parent.mkdir(parents=True, exist_ok=True)
                body = json.dumps({"version": CACHE_VERSION, "entries": entries}, sort_keys=True)
                fd, tmp = tempfile.mkstemp(prefix=".key-cache-", dir=self.path.parent)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(body)
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, self.path)
                except BaseException:
                    Path(tmp).unlink(missing_ok=True)
                    raise
            except OSError as exc:
                LOG.debug("key cache not written: %s", exc)


class KeyVerifier:
    """Verify account keys against the service with a cache and a safe fallback."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        client_factory: ClientFactory | None = None,
        cache: KeyCache | None = None,
        clock: Callable[[], datetime] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        e = os.environ if env is None else env
        self.offline = offline_mode(e)
        self.base_url = api_url(e)
        self.timeout = timeout
        self._factory = client_factory or default_client_factory
        self.cache = cache or KeyCache(default_cache_path(e))
        self._clock = clock or (lambda: datetime.now(UTC))

    def verify(self, key: str) -> KeyStatus:
        """Never raises."""
        key = key.strip()
        if self.offline:
            plan = offline_plan(key)
            return KeyStatus(plan, "offline" if plan else "invalid")
        if parse_account_key(key) is None:
            return KeyStatus(None, "invalid", "not a Scrumple account key")
        now = self._clock()
        cached = self.cache.get(key)
        if cached is not None and timedelta(0) <= now - cached[2] < CACHE_TTL:
            return KeyStatus(cached[0], "cache", account_id=cached[1])
        try:
            out = self._call(key)
        except _RejectedError:
            self.cache.drop(key)
            return KeyStatus(None, "invalid", "the Scrumple API says this key is not valid")
        except Exception as exc:
            where = f"could not verify the key with {self.base_url} ({type(exc).__name__})"
            if cached is not None:
                return KeyStatus(
                    cached[0],
                    "stale-cache",
                    f"{where}; using the plan verified at {cached[2]:%Y-%m-%d %H:%M} UTC",
                    cached[1],
                )
            return KeyStatus(PlanName.FREE, "fallback", f"{where}; running on the free plan")
        self.cache.put(key, out.plan, out.account_id, now)
        remaining = {u.meter.value: u.remaining for u in out.usage.meters}
        return KeyStatus(out.plan, "api", account_id=out.account_id, remaining=remaining)

    def _call(self, key: str) -> VerifyOut:
        from scruple.client import UnauthorizedError

        client = self._factory(self.base_url, self.timeout)
        try:
            return client.verify_account_key(key)
        except UnauthorizedError:
            raise _RejectedError from None
        finally:
            client.close()


class _RejectedError(Exception):
    pass


@dataclass(frozen=True)
class _Pending:
    meter: Meter
    quantity: int
    occurred_at: datetime
    idempotency_key: str


class UsageReporter:
    """Batched, fire-and-forget usage reporting for one account key. Never raises."""

    def __init__(
        self,
        key: str,
        *,
        env: Mapping[str, str] | None = None,
        client_factory: ClientFactory | None = None,
        batch_size: int = 100,
        flush_interval: float = 10.0,
        timeout: float = DEFAULT_TIMEOUT,
        background: bool = False,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._key = key.strip()
        self.base_url = api_url(env)
        self.timeout = timeout
        self.batch_size = max(1, min(batch_size, 1_000))
        self.flush_interval = flush_interval
        self._factory = client_factory or default_client_factory
        self._clock = clock or (lambda: datetime.now(UTC))
        self._pending: list[_Pending] = []
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._wake = threading.Event()
        self._stopped = False
        self._warned = False
        self.sent = 0
        self._thread: threading.Thread | None = None
        if background:
            self._thread = threading.Thread(target=self._run, name="scrumple-usage", daemon=True)
            self._thread.start()
            atexit.register(self.close)

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def add(
        self,
        meter: Meter | str,
        quantity: int = 1,
        *,
        idempotency_key: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        try:
            ev = _Pending(
                Meter(meter),
                int(quantity),
                occurred_at or self._clock(),
                idempotency_key or f"u-{uuid.uuid4().hex}",
            )
        except Exception:  # a bad meter is a bug in the caller, never a payment problem
            LOG.exception("usage event not recorded")
            return
        with self._lock:
            self._pending.append(ev)
            if len(self._pending) > MAX_PENDING:
                del self._pending[: len(self._pending) - MAX_PENDING]
            full = len(self._pending) >= self.batch_size
        if full:
            self._wake.set()

    def flush(self) -> bool:
        """Send everything pending now. True if nothing is left. Never raises."""
        with self._send_lock:
            while True:
                with self._lock:
                    batch = self._pending[: self.batch_size]
                if not batch:
                    return True
                if not self._send(batch):
                    return False
                with self._lock:
                    del self._pending[: len(batch)]
                    self.sent += len(batch)

    def _send(self, batch: list[_Pending]) -> bool:
        try:
            from scruple.accounts.models import UsageIn

            events = [
                UsageIn(
                    meter=p.meter,
                    quantity=p.quantity,
                    occurred_at=p.occurred_at,
                    idempotency_key=p.idempotency_key,
                )
                for p in batch
            ]
            client = self._factory(self.base_url, self.timeout)
            try:
                client.report_usage(self._key, events)
            finally:
                client.close()
            return True
        except Exception as exc:
            if not self._warned:
                self._warned = True
                LOG.warning(
                    "Scrumple usage could not be reported to %s (%s); will retry. "
                    "Runs and payment checks are not affected.",
                    self.base_url,
                    type(exc).__name__,
                )
            return False

    def _run(self) -> None:
        while not self._stopped:
            self._wake.wait(self.flush_interval)
            self._wake.clear()
            self.flush()

    def close(self) -> None:
        """Stop the background thread and make one last bounded attempt."""
        self._stopped = True
        self._wake.set()
        self.flush()


def reporter_from_env(
    env: Mapping[str, str] | None = None,
    *,
    key: str | None = None,
    client_factory: ClientFactory | None = None,
    background: bool = False,
) -> UsageReporter | None:
    """A reporter for `$SCRUMPLE_API_KEY` (or `key`), or None: offline mode, no key, or
    not an account key."""
    e = os.environ if env is None else env
    k = (key if key is not None else e.get(API_KEY_ENV, "")).strip()
    if offline_mode(e) or not k or parse_account_key(k) is None:
        return None
    return UsageReporter(k, env=e, client_factory=client_factory, background=background)


def report_once(
    meter: Meter | str,
    quantity: int,
    idempotency_key: str,
    env: Mapping[str, str] | None = None,
    *,
    client_factory: ClientFactory | None = None,
) -> bool:
    """Report one usage event for `$SCRUMPLE_API_KEY`'s account: one bounded attempt.

    The path the CI gate (`ci_cases`), the red-team pack (`redteam_runs`) and the agent
    audit (`audit_runs`) share. Fire-and-forget: never raises; False when nothing was
    sent (no account key, offline mode, nothing to report, or the API could not be
    reached; the reporter logs one warning)."""
    try:
        meter = Meter(meter)
        if quantity <= 0:
            return False
        e = os.environ if env is None else env
        reporter = reporter_from_env({**os.environ, **e}, client_factory=client_factory)
        if reporter is None:
            return False
        key = re.sub(r"[^A-Za-z0-9._:@-]", "-", idempotency_key)[:200]
        reporter.add(meter, quantity, idempotency_key=key)
        return reporter.flush()
    except Exception:  # metering never changes a run's outcome
        LOG.debug("usage not reported", exc_info=True)
        return False


def run_idempotency_key(kind: str) -> str:
    """A key for one run of `kind` (`redteam`, `audit`): unique per invocation, with the
    GitHub Actions run id when there is one, for reading the usage log."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    tag = f"gh-{run_id}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}-" if run_id else ""
    return f"{kind}:{tag}{uuid.uuid4().hex}"


__all__ = [
    "API_KEY_ENV",
    "API_URL_ENV",
    "CACHE_ENV",
    "CACHE_TTL",
    "DEFAULT_API_URL",
    "OFFLINE_ENV",
    "ClientFactory",
    "KeyCache",
    "KeyStatus",
    "KeyVerifier",
    "UsageReporter",
    "api_url",
    "default_cache_path",
    "offline_mode",
    "offline_plan",
    "report_once",
    "reporter_from_env",
    "run_idempotency_key",
]
