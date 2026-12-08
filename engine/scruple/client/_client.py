"""`scruple.Client`: a typed, synchronous client for the scruple HTTP API.

    from scruple import Client

    with Client("http://127.0.0.1:8000", api_key=os.environ["SCRUPLE_API_KEY"]) as c:
        print(c.whoami()["subject"])
        for rule in c.iter_rules():
            print(rule.ref, rule.status)

Authentication: `api_key` (a key from `scruple keys create`) goes out as `X-API-Key`
on every request, and the server takes the caller's identity from it. `actor` is
for a server in the development-only mode that trusts `X-Actor`
(`SCRUPLE_AUTH_DEV_ACTOR_HEADER=true`): sent on every request (a per-call `actor`
overrides it on calls that change state); with an API key it is not sent.

Responses are parsed into the server's own Pydantic models (`RuleVersion`,
`Decision`, `BuildInfo`, ...), so a field the server adds or renames shows up as a
type error here, not as a silent `KeyError` later.

Retries: idempotent requests (GET) are retried on connection errors, timeouts and
429/502/503/504, with exponential backoff (honouring `Retry-After`). Non-idempotent
requests (POST) are retried only when the connection failed before anything was
sent, so an evaluation or approval never runs twice because of a retry. Backoff has
no jitter, so behaviour is reproducible; pass `sleep` to control waiting in tests.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self, TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, TypeAdapter

from scruple.client.errors import APIError, TransportError, error_for
from scruple.client.models import (
    ACCOUNT_KEY_HEADER,
    MAX_PAGE,
    TOTAL_COUNT,
    AccountBilling,
    AccountKey,
    AlertConfig,
    AlertConfigIn,
    BatchResult,
    BuildInfo,
    Decision,
    DecisionOut,
    DesignPartnerIn,
    IngestResult,
    IntegrityReport,
    KeyCreated,
    KeyCreateIn,
    LiveDecision,
    LiveDecisionBatch,
    PlanName,
    Provenance,
    RegisterIn,
    RollbackIn,
    RuleSpec,
    RuleVersion,
    ShadowSummary,
    SigningKeysOut,
    UsageBatch,
    UsageIn,
    UsageReport,
    UsageStatement,
    VerifyIn,
    VerifyOut,
)
from scruple.logging import REQUEST_ID_HEADER

M = TypeVar("M", bound=BaseModel)
T = TypeVar("T")

DEFAULT_TIMEOUT = 30.0
IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try a request and how long to wait between tries."""

    attempts: int = 3  # total tries, including the first
    backoff: float = 0.25  # seconds before the first retry; doubles each time
    max_backoff: float = 8.0
    statuses: frozenset[int] = frozenset({429, 502, 503, 504})

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.backoff < 0 or self.max_backoff < 0:
            raise ValueError("backoff must be non-negative")

    def delay(self, attempt: int, retry_after: str | None = None) -> float:
        """Seconds to wait after failed try number `attempt` (1-based)."""
        if retry_after is not None:
            try:
                return min(max(float(retry_after), 0.0), self.max_backoff)
            except ValueError:
                pass  # an HTTP date or junk: fall back to the schedule
        return float(min(self.backoff * 2 ** (attempt - 1), self.max_backoff))


NO_RETRY = RetryPolicy(attempts=1)


class Client:
    """Client for one scruple server. Thread-safe as far as `httpx.Client` is."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        api_key: str | None = None,
        actor: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        retry: RetryPolicy | None = None,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """`api_key` is sent as `X-API-Key` on every request; it is the caller's
        identity. Without one, `actor` is sent as `X-Actor` on every request
        (development-only servers).

        Pass `http_client` to reuse a configured `httpx.Client` (or a Starlette
        `TestClient` for an in-process app); its base URL is then used as is and the
        client is not closed by `close()`.
        """
        self.actor = actor
        self._api_key = api_key  # never in repr, logs or errors
        self.retry = retry or RetryPolicy()
        self._sleep = sleep
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(base_url=base_url, timeout=timeout)

    # --- lifecycle --------------------------------------------------------------------

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # --- transport --------------------------------------------------------------------

    def _headers(self, actor: str | None, needs_actor: bool) -> dict[str, str]:
        if self._api_key is not None:
            return {}  # the key is the identity (sent by `request`)
        who = actor or self.actor
        if needs_actor and not who:
            raise ValueError("this call needs an actor: pass actor= here or to Client()")
        return {"X-Actor": who} if who and needs_actor else {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Send one request with the retry policy; raise `APIError` on non-2xx."""
        method = method.upper()
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        if self._api_key is not None:
            headers = {**(headers or {}), "X-API-Key": self._api_key}
        elif self.actor is not None and not any(k.lower() == "x-actor" for k in headers or {}):
            # A development-only server authenticates every request by X-Actor.
            headers = {**(headers or {}), "X-Actor": self.actor}
        attempt = 0
        while True:
            attempt += 1
            last = attempt >= self.retry.attempts
            try:
                resp = self._http.request(
                    method, path, json=json, params=clean or None, headers=headers
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Nothing reached the server: safe to retry any method.
                if last:
                    raise TransportError(f"{method} {path}: {exc}") from exc
                self._sleep(self.retry.delay(attempt))
                continue
            except httpx.TransportError as exc:
                if last or method not in IDEMPOTENT:
                    raise TransportError(f"{method} {path}: {exc}") from exc
                self._sleep(self.retry.delay(attempt))
                continue
            if resp.status_code in self.retry.statuses and method in IDEMPOTENT and not last:
                self._sleep(self.retry.delay(attempt, resp.headers.get("Retry-After")))
                continue
            if resp.is_success:
                return resp
            raise _api_error(resp, method, path)

    def _get(self, path: str, model: type[M], **params: Any) -> M:
        return model.model_validate(self.request("GET", path, params=params).json())

    def _list(self, path: str, adapter: TypeAdapter[list[T]], **params: Any) -> list[T]:
        return adapter.validate_python(self.request("GET", path, params=params).json())

    def _pages(
        self, path: str, adapter: TypeAdapter[list[T]], page_size: int, **params: Any
    ) -> Iterator[T]:
        if not 1 <= page_size <= MAX_PAGE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE}")
        offset = 0
        while True:
            resp = self.request(
                "GET", path, params={**params, "limit": page_size, "offset": offset}
            )
            page = adapter.validate_python(resp.json())
            yield from page
            offset += len(page)
            total = resp.headers.get(TOTAL_COUNT)
            done = offset >= int(total) if total is not None else len(page) < page_size
            if done or not page:
                return

    # --- meta -------------------------------------------------------------------------

    def health(self) -> bool:
        return bool(self.request("GET", "/health").json().get("status") == "ok")

    def version(self) -> BuildInfo:
        return self._get("/version", BuildInfo)

    def whoami(self) -> dict[str, Any]:
        """Who the server says the caller is: subject, tenant, method, permissions."""
        who: dict[str, Any] = self.request("GET", "/auth/whoami").json()
        return who

    def openapi(self) -> dict[str, Any]:
        schema: dict[str, Any] = self.request("GET", "/openapi.json").json()
        return schema

    # --- rules ------------------------------------------------------------------------

    def propose(
        self,
        rule_id: str,
        spec: RuleSpec,
        provenance: Provenance,
        *,
        owner: str | None = None,
        actor: str | None = None,
    ) -> RuleVersion:
        """Register a candidate rule version. The caller (the API key's subject, or the
        actor) must be `provenance.agent_id`."""
        body = RegisterIn(
            rule_id=rule_id, spec=spec, owner=owner or provenance.agent_id, provenance=provenance
        )
        resp = self.request(
            "POST",
            "/rules",
            json=body.model_dump(mode="json"),
            headers=self._headers(actor or provenance.agent_id, True),
        )
        return RuleVersion.model_validate(resp.json())

    def rules(self, *, limit: int | None = None, offset: int = 0) -> list[RuleVersion]:
        return self._list("/rules", _RULES, limit=limit, offset=offset or None)

    def iter_rules(self, *, page_size: int = 100) -> Iterator[RuleVersion]:
        """Every rule version, fetched `page_size` at a time."""
        return self._pages("/rules", _RULES, page_size)

    def rule_versions(self, rule_id: str) -> list[RuleVersion]:
        return self._list(f"/rules/{_seg(rule_id)}", _RULES)

    def evaluate(
        self, rule_id: str, version: int, *, actor: str | None = None
    ) -> list[DecisionOut]:
        resp = self.request(
            "POST",
            f"/rules/{_seg(rule_id)}/versions/{int(version)}/evaluate",
            headers=self._headers(actor, True),
        )
        return _DECISIONS.validate_python(resp.json())

    def approve(self, rule_id: str, version: int, *, actor: str | None = None) -> DecisionOut:
        resp = self.request(
            "POST",
            f"/rules/{_seg(rule_id)}/versions/{int(version)}/approve",
            headers=self._headers(actor, True),
        )
        return DecisionOut.model_validate(resp.json())

    def rollback(self, rule_id: str, reason: str, *, actor: str | None = None) -> DecisionOut:
        resp = self.request(
            "POST",
            f"/rules/{_seg(rule_id)}/rollback",
            json=RollbackIn(reason=reason).model_dump(mode="json"),
            headers=self._headers(actor, True),
        )
        return DecisionOut.model_validate(resp.json())

    # --- decisions --------------------------------------------------------------------

    def decisions(
        self, rule_id: str | None = None, *, limit: int | None = None, offset: int = 0
    ) -> list[DecisionOut]:
        return self._list(
            "/decisions", _DECISIONS, rule_id=rule_id, limit=limit, offset=offset or None
        )

    def iter_decisions(
        self, rule_id: str | None = None, *, page_size: int = 100
    ) -> Iterator[DecisionOut]:
        return self._pages("/decisions", _DECISIONS, page_size, rule_id=rule_id)

    def decision(self, decision_id: str) -> Decision:
        return self._get(f"/decisions/{_seg(decision_id)}", Decision)

    def report(self, decision_id: str) -> str:
        """The evidence report for a decision, as Markdown."""
        return self.request("GET", f"/decisions/{_seg(decision_id)}/report").text

    # --- shadow mode ------------------------------------------------------------------

    def shadow_record(
        self,
        rule_id: str,
        version: int,
        decisions: list[LiveDecision],
        *,
        actor: str | None = None,
    ) -> BatchResult:
        body = LiveDecisionBatch(decisions=tuple(decisions))
        resp = self.request(
            "POST",
            f"/shadow/rules/{_seg(rule_id)}/versions/{int(version)}/decisions",
            json=body.model_dump(mode="json"),
            headers=self._headers(actor, True),
        )
        return BatchResult.model_validate(resp.json())

    def shadow_summary(self, rule_id: str, version: int) -> ShadowSummary:
        return self._get(f"/shadow/rules/{_seg(rule_id)}/versions/{int(version)}", ShadowSummary)

    # --- audit ------------------------------------------------------------------------

    def verify_integrity(self, expected_head: str | None = None) -> IntegrityReport:
        return self._get("/audit/verify", IntegrityReport, expected_head=expected_head)

    # --- accounts (account keys and metered usage) -------------------------------------

    def verify_account_key(self, key: str) -> VerifyOut:
        """`POST /v1/keys/verify`: the key's plan, limits and this month's usage.
        An invalid key raises `UnauthorizedError`."""
        resp = self.request(
            "POST", "/v1/keys/verify", json=VerifyIn(key=key).model_dump(mode="json")
        )
        return VerifyOut.model_validate(resp.json())

    def report_usage(self, key: str, events: Sequence[UsageIn]) -> IngestResult:
        """`POST /v1/usage` for the account of `key` (idempotent per event key)."""
        body = UsageBatch(events=tuple(events))
        resp = self.request(
            "POST",
            "/v1/usage",
            json=body.model_dump(mode="json"),
            headers={ACCOUNT_KEY_HEADER: key},
        )
        return IngestResult.model_validate(resp.json())

    def account_usage(self, key: str, month: str | None = None) -> UsageReport:
        """`GET /v1/usage`: usage of the account of `key` in `month` (YYYY-MM, UTC)."""
        resp = self.request(
            "GET", "/v1/usage", params={"month": month}, headers={ACCOUNT_KEY_HEADER: key}
        )
        return UsageReport.model_validate(resp.json())

    def usage_statement(self, key: str, month: str | None = None) -> UsageStatement:
        """`GET /v1/usage/statement`: `month`'s usage priced from the billing catalogue."""
        resp = self.request(
            "GET",
            "/v1/usage/statement",
            params={"month": month},
            headers={ACCOUNT_KEY_HEADER: key},
        )
        return UsageStatement.model_validate(resp.json())

    def signing_keys(self) -> SigningKeysOut:
        """`GET /v1/keys/jwks`: the public key key verifications are signed with."""
        return SigningKeysOut.model_validate(self.request("GET", "/v1/keys/jwks").json())

    def create_account_key(
        self,
        account: str,
        *,
        plan: PlanName | str | None = None,
        name: str = "",
        description: str = "",
    ) -> KeyCreated:
        """`POST /v1/keys` (admin). The result's `secret` is shown this once."""
        body = KeyCreateIn(
            account=account,
            plan=PlanName(plan) if plan is not None else None,
            name=name,
            description=description,
        )
        resp = self.request("POST", "/v1/keys", json=body.model_dump(mode="json"))
        return KeyCreated.model_validate(resp.json())

    def account_keys(self, account: str | None = None) -> list[AccountKey]:
        """`GET /v1/keys` (admin): the caller's tenant's account keys."""
        return self._list("/v1/keys", _ACCOUNT_KEYS, account=account)

    def revoke_account_key(self, key_id: str) -> AccountKey:
        """`DELETE /v1/keys/{key_id}` (admin)."""
        resp = self.request("DELETE", f"/v1/keys/{_seg(key_id)}")
        return AccountKey.model_validate(resp.json())

    def account_billing(self, account: str) -> AccountBilling:
        """`GET /v1/accounts/{account}/billing` (admin): plan, Stripe link, partner flag."""
        resp = self.request("GET", f"/v1/accounts/{_seg(account)}/billing")
        return AccountBilling.model_validate(resp.json())

    def set_design_partner(self, account: str, on: bool = True) -> AccountBilling:
        """`POST /v1/accounts/{account}/billing` (admin): allow the design-partner coupon."""
        body = DesignPartnerIn(design_partner=on).model_dump(mode="json")
        resp = self.request("POST", f"/v1/accounts/{_seg(account)}/billing", json=body)
        return AccountBilling.model_validate(resp.json())

    def account_alerts(self, account: str) -> AlertConfig:
        """`GET /v1/accounts/{account}/alerts` (admin): the usage-alert webhook."""
        resp = self.request("GET", f"/v1/accounts/{_seg(account)}/alerts")
        return AlertConfig.model_validate(resp.json())

    def set_account_alerts(
        self, account: str, webhook_url: str | None, *, rotate_secret: bool = False
    ) -> AlertConfig:
        """`POST /v1/accounts/{account}/alerts` (admin). The answer's `secret` is shown
        only when it was generated (the first URL, or `rotate_secret`)."""
        body = AlertConfigIn(webhook_url=webhook_url, rotate_secret=rotate_secret)
        resp = self.request(
            "POST", f"/v1/accounts/{_seg(account)}/alerts", json=body.model_dump(mode="json")
        )
        return AlertConfig.model_validate(resp.json())


_ACCOUNT_KEYS: TypeAdapter[list[AccountKey]] = TypeAdapter(list[AccountKey])
_RULES: TypeAdapter[list[RuleVersion]] = TypeAdapter(list[RuleVersion])
_DECISIONS: TypeAdapter[list[DecisionOut]] = TypeAdapter(list[DecisionOut])


def _seg(value: str) -> str:
    """One URL path segment; refuses values that would change the path."""
    if not value or "/" in value or value in {".", ".."}:
        raise ValueError(f"not a valid path segment: {value!r}")
    return quote(value, safe="")


def _api_error(resp: httpx.Response, method: str, path: str) -> APIError:
    try:
        body = resp.json()
        detail = body.get("detail", body) if isinstance(body, dict) else body
    except ValueError:
        detail = resp.text
    return error_for(resp.status_code)(
        resp.status_code,
        detail,
        method=method,
        path=path,
        request_id=resp.headers.get(REQUEST_ID_HEADER),
    )
