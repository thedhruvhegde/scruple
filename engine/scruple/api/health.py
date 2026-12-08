"""Liveness and readiness probes. Both are public: no credentials, no secrets out.

- `GET /health` (liveness): the process is up and serving. No I/O, so a slow or
  unreachable database never gets a healthy pod restarted.
- `GET /ready` (readiness): 200 only if every check passes, else 503 with the
  failing check named. Checks:
    database     a real read from storage (the last audit entry)
    migrations   postgres only: alembic_version equals the code's single head
                 (SQLite builds its schema in code: "not applicable")
    audit_chain  every tenant's hash chain re-verifies from that tenant's own
                 genesis (`scruple.audit.models.genesis_hash`). This re-hashes every
                 entry, so the result is cached for SCRUPLE_READY_AUDIT_TTL_SECONDS
                 (default 30; 0 = every probe). A failure is never cached past the TTL.
                 The public answer counts tenants but never names one (the log does).

- `GET /healthz` and `GET /readyz`: the names the hosted API's platform probes use
  (docs/DEPLOY_API.md). `/healthz` is `/health`. `/readyz` runs the `/ready` checks
  plus two configuration checks, so a deploy with a missing or malformed secret never
  takes traffic:
    stripe        the Stripe secret key is accepted and the webhook secret is set. Not
                  configured is ok (billing routes answer 503) unless
                  `ready_require_stripe`; set but refused is always a failure.
    signing_keys  every signing/encryption key ring that is set parses
                  (SCRUPLE_APPROVAL_LINK_KEYS, SCRUPLE_FIELD_KEYS, SCRUPLE_TOKEN_KEYS,
                  SCRUPLE_CONSOLE_SECRET). Names only, never key material or ids.

Details are short fixed phrases; driver errors are logged, never returned, so the
public probe cannot leak hostnames or SQL.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from scruple.audit.log import AuditLog, VerifyResult
from scruple.auth import public
from scruple.service import AgentGate
from scruple.settings import Settings
from scruple.storage.base import DEFAULT_TENANT

if TYPE_CHECKING:
    from scruple.billing.api import BillingService

log = logging.getLogger("scruple.api.health")

# Public, and exempt from rate limits (`AuthMiddleware(unlimited=...)`).
PROBE_PATHS = ("/health", "/ready", "/healthz", "/readyz")


class Check(BaseModel):
    ok: bool
    detail: str


class Readiness(BaseModel):
    status: str
    checks: dict[str, Check]


def check_database(gate: AgentGate) -> Check:
    try:
        gate.storage.last_audit()
    except Exception:
        log.exception("readiness: database read failed")
        return Check(ok=False, detail="database unreachable")
    return Check(ok=True, detail="reachable")


def check_migrations(gate: AgentGate) -> Check:
    from scruple.storage.postgres import PostgresStorage

    storage = gate.storage
    if not isinstance(storage, PostgresStorage):
        return Check(ok=True, detail="not applicable (sqlite)")
    from scruple.storage.migrate import head

    want = head()
    try:
        rows = storage._conn.query("SELECT version_num FROM alembic_version")
    except Exception as exc:
        log.warning("readiness: alembic_version unreadable", extra={"error": type(exc).__name__})
        return Check(ok=False, detail="not migrated (no alembic_version)")
    have = sorted(str(r["version_num"]) for r in rows)
    if have != [want]:
        return Check(ok=False, detail=f"at {','.join(have) or 'none'}, head is {want}")
    return Check(ok=True, detail=f"at head {want}")


def _tenant_chains(gate: AgentGate) -> list[tuple[str, Callable[[], VerifyResult]]]:
    """(tenant, verify) for every audit chain in the database: the gate's own first."""
    own = getattr(gate.storage, "tenant", DEFAULT_TENANT)
    chains: list[tuple[str, Callable[[], VerifyResult]]] = [(own, gate.audit.verify)]
    list_tenants = getattr(gate.storage, "audit_tenants", None)
    for_tenant = getattr(gate.storage, "for_tenant", None)
    if list_tenants is None or for_tenant is None:
        return chains
    for t in list_tenants():
        if t != own:
            chains.append((t, AuditLog(for_tenant(t), gate.clock).verify))
    return chains


class AuditChainCheck:
    """Every tenant's `audit.verify()`, cached for `ttl` seconds (thread-safe, one at a
    time)."""

    def __init__(
        self, gate: AgentGate, ttl: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.gate, self.ttl, self.clock = gate, ttl, clock
        self._lock = threading.Lock()
        self._at: float | None = None
        self._last: Check | None = None

    def __call__(self) -> Check:
        with self._lock:
            now = self.clock()
            if self._last is not None and self._at is not None and now - self._at < self.ttl:
                return self._last
            check = self._verify()
            self._at, self._last = now, check
            return check

    def _verify(self) -> Check:
        try:
            chains = _tenant_chains(self.gate)
            results = [(t, verify()) for t, verify in chains]
        except Exception:
            log.exception("readiness: audit chain could not be read")
            return Check(ok=False, detail="audit chain unreadable")
        of = f" (1 of {len(results)} tenant chains)" if len(results) > 1 else ""
        for tenant, result in results:
            if not result.ok:
                log.error(
                    "readiness: audit chain broken",
                    extra={
                        "tenant": tenant,
                        "first_bad_seq": result.first_bad_seq,
                        "problem": result.problem,
                    },
                )
                return Check(ok=False, detail=f"broken at position {result.first_bad_seq}{of}")
        n = sum(r.entries for _, r in results)
        across = f" across {len(results)} tenant chains" if len(results) > 1 else ""
        return Check(ok=True, detail=f"{n} entries verified{across}")


def check_stripe(billing: BillingService | None, required: bool) -> Check:
    """Whether self-serve billing can run: key accepted, webhook secret set."""
    from scruple.billing.api import BillingNotConfiguredError

    if billing is None:
        return Check(ok=not required, detail="not configured")
    if billing.config_error:
        return Check(ok=False, detail="webhook secret malformed")
    try:
        billing.stripe()
    except BillingNotConfiguredError as exc:
        if "refused" in str(exc):
            log.error("readiness: Stripe key refused", extra={"problem": str(exc)})
            return Check(ok=False, detail="secret key refused")
        return Check(ok=not required, detail="not configured (billing routes answer 503)")
    if billing.webhooks is None:
        return Check(ok=not required, detail="secret key set, webhook secret not set")
    return Check(ok=True, detail="configured")


def check_signing_keys(env: Mapping[str, str] | None = None) -> Check:
    """Every key ring that is set parses. Detail: the loaded rings' short names."""
    from scruple.console.security import SECRET_ENV
    from scruple.ingest.keys import (
        FIELD_KEYS_ENV,
        TOKEN_KEYS_ENV,
        cipher_from_env,
        parse_key_ring,
        tokenizer_from_env,
    )
    from scruple.integrations.runtime import LINK_KEYS_ENV
    from scruple.integrations.signing import LinkSigner

    e = os.environ if env is None else env

    def links(m: Mapping[str, str]) -> object:
        return LinkSigner(*parse_key_ring(m[LINK_KEYS_ENV], LINK_KEYS_ENV))

    def console(m: Mapping[str, str]) -> object:
        if len(m[SECRET_ENV]) < 32:
            raise ValueError("shorter than 32 characters")
        return True

    rings: tuple[tuple[str, str, Callable[[Mapping[str, str]], object]], ...] = (
        ("approval_links", LINK_KEYS_ENV, links),
        ("field_keys", FIELD_KEYS_ENV, cipher_from_env),
        ("token_keys", TOKEN_KEYS_ENV, tokenizer_from_env),
        ("console_secret", SECRET_ENV, console),
    )
    loaded, bad = [], []
    for name, var, load in rings:
        if not e.get(var, "").strip():
            continue
        try:
            load(e)
        except Exception as exc:
            log.error(
                "readiness: key ring malformed",
                extra={"variable": var, "error": type(exc).__name__},
            )
            bad.append(name)
        else:
            loaded.append(name)
    if bad:
        return Check(ok=False, detail="malformed: " + ", ".join(bad))
    return Check(ok=True, detail="loaded: " + (", ".join(loaded) or "none set"))


def health_router(
    gate: AgentGate,
    settings: Settings,
    clock: Callable[[], float] = time.monotonic,
    *,
    billing: BillingService | None = None,
    env: Mapping[str, str] | None = None,
) -> APIRouter:
    router = APIRouter(tags=["health"])
    audit_chain = AuditChainCheck(gate, settings.ready_audit_ttl_seconds, clock)
    # Configuration does not change while the process runs: checked once.
    signing_keys = check_signing_keys(env)
    if not signing_keys.ok:
        log.error("readiness: %s", signing_keys.detail)

    @router.get("/health", dependencies=[public()])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/healthz", dependencies=[public()])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    def _checks() -> dict[str, Check]:
        checks = {"database": check_database(gate)}
        if checks["database"].ok:
            checks["migrations"] = check_migrations(gate)
            checks["audit_chain"] = audit_chain()
        return checks

    def _answer(checks: dict[str, Check]) -> JSONResponse:
        ok = all(c.ok for c in checks.values())
        body = Readiness(status="ready" if ok else "not_ready", checks=checks)
        return JSONResponse(body.model_dump(), status_code=200 if ok else 503)

    @router.get(
        "/readyz",
        response_model=Readiness,
        responses={503: {"model": Readiness}},
        dependencies=[public()],
    )
    def readyz() -> JSONResponse:
        checks = _checks()
        checks["stripe"] = check_stripe(billing, settings.ready_require_stripe)
        checks["signing_keys"] = signing_keys
        return _answer(checks)

    @router.get(
        "/ready",
        response_model=Readiness,
        responses={503: {"model": Readiness}},
        dependencies=[public()],
    )
    def ready() -> JSONResponse:
        return _answer(_checks())

    return router
