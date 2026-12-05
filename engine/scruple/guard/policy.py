"""Guard policy as code: a YAML mandate, validated, mapped onto `scruple.guard.Mandate`.

A *mandate policy* is the standing limit a user (or a treasury team) puts on an agent's
spending, written as YAML and kept in version control. It maps field for field onto the
Guard's signed `Mandate` (`to_mandate`); a task's intent (what to buy) is added per
payment session, never widened by the policy.

```yaml
version: scrumple-mandate/1
mandate_id: office-supplies-2027      # optional; default: derived from the policy hash
principal: acme-finance               # who the agent spends for
agent: procurement-agent              # the only agent that may spend under it
currency: USD                         # ISO 4217 code; amounts are in this currency
limits:
  per_transaction: 250.00             # major units; or per_transaction_minor: 25000
  total: 1000.00                      # gross spend over the mandate's life (A-G4)
  step_up_above: 100.00               # above this the user approves the payment
merchants:                            # optional; merchant ids as the registry knows them
  allow: []                           # empty or absent: any merchant in the registry
  block: [m9]
categories:                           # optional; names below or 4-digit MCCs
  allow: [office_supplies, electronics, groceries, furniture]
  block: [gambling, quasi_cash]
recurrence:
  allowed: false                      # or allowed: true with the terms below
  # merchant: m2
  # max_amount: 30.00
  # min_interval_days: 28
  # max_occurrences: 12
validity:
  starts: 2026-12-01T00:00:00Z        # optional; default: when it is loaded
  expires: 2027-12-31T23:59:59Z       # or valid_for_days: 365
duplicate_window_hours: 24            # same cart, same merchant inside it: step-up
```

Validation errors name the field path (`limits.total: ...`) and every problem is
reported at once (`PolicyError.problems`).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from scruple.guard.mandate import IntentItem, Mandate, RecurrenceTerms
from scruple.hashing import content_hash

POLICY_VERSION: Literal["scrumple-mandate/1"] = "scrumple-mandate/1"

# Category names a policy may use, mapped to merchant category codes. Four-digit MCCs
# are accepted as they are. The mapping is ours (ISO 18245 code titles, abridged).
CATEGORY_MCCS: dict[str, tuple[str, ...]] = {
    "office_supplies": ("5943", "5111"),
    "electronics": ("5732", "5734"),
    "groceries": ("5411", "5499"),
    "furniture": ("5712",),
    "restaurants": ("5812", "5814"),
    "travel": ("4511", "4722", "7011"),
    "software": ("5734", "5817", "5818"),
    "digital_goods": ("5815", "5816", "5817", "5818"),
    "gambling": ("7995",),
    "quasi_cash": ("6051",),
    "money_transfer": ("4829",),
    "crypto": ("6051",),
}
_MCC = re.compile(r"^\d{4}$")
_CUR = re.compile(r"^[A-Z]{3}$")
# minor units per major unit; ISO 4217 exponents for the common zero-decimal codes
_ZERO_DECIMAL = frozenset({"JPY", "KRW", "VND", "CLP", "ISK", "XAF", "XOF", "UGX"})

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class PolicyError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("invalid mandate policy:\n  " + "\n  ".join(problems))


def minor_per_major(currency: str) -> int:
    return 1 if currency in _ZERO_DECIMAL else 100


def _to_minor(value: Any, currency: str, where: str) -> int:
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{where}: {value!r} is not an amount") from None
    m = d * minor_per_major(currency)
    if m != m.to_integral_value():
        raise ValueError(f"{where}: {value} has more decimals than {currency} allows")
    return int(m)


class Limits(BaseModel):
    model_config = _FROZEN

    per_transaction: Decimal | None = Field(default=None, gt=0)
    per_transaction_minor: int | None = Field(default=None, gt=0)
    total: Decimal | None = Field(default=None, gt=0)
    total_minor: int | None = Field(default=None, gt=0)
    step_up_above: Decimal | None = Field(default=None, gt=0)
    step_up_above_minor: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _one_each(self) -> Limits:
        for name in ("per_transaction", "total", "step_up_above"):
            if getattr(self, name) is not None and getattr(self, name + "_minor") is not None:
                raise ValueError(f"give {name} or {name}_minor, not both")
        if self.per_transaction is None and self.per_transaction_minor is None:
            raise ValueError("per_transaction (or per_transaction_minor) is required")
        if self.total is None and self.total_minor is None:
            raise ValueError("total (or total_minor) is required")
        return self

    def minor(self, name: str, currency: str) -> int | None:
        v = getattr(self, name + "_minor")
        if v is not None:
            return int(v)
        major = getattr(self, name)
        return None if major is None else _to_minor(major, currency, f"limits.{name}")


class Lists(BaseModel):
    model_config = _FROZEN

    allow: tuple[str, ...] = ()
    block: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _disjoint(self) -> Lists:
        both = sorted(set(self.allow) & set(self.block))
        if both:
            raise ValueError(f"{', '.join(both)} both allowed and blocked")
        return self


class Recurrence(BaseModel):
    model_config = _FROZEN

    allowed: bool = False
    merchant: str | None = None
    max_amount: Decimal | None = Field(default=None, gt=0)
    max_amount_minor: int | None = Field(default=None, gt=0)
    min_interval_days: int = Field(default=28, ge=1, le=366)
    max_occurrences: int = Field(default=12, ge=1, le=1000)

    @model_validator(mode="after")
    def _terms(self) -> Recurrence:
        if self.allowed and self.max_amount is None and self.max_amount_minor is None:
            raise ValueError("allowed recurrence needs max_amount (or max_amount_minor)")
        return self


class Validity(BaseModel):
    model_config = _FROZEN

    starts: datetime | None = None
    expires: datetime | None = None
    valid_for_days: int | None = Field(default=None, ge=1, le=3660)

    @field_validator("starts", "expires")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            return v.replace(tzinfo=UTC)
        return v

    @model_validator(mode="after")
    def _one(self) -> Validity:
        if self.expires is None and self.valid_for_days is None:
            raise ValueError("give expires or valid_for_days")
        if self.expires is not None and self.valid_for_days is not None:
            raise ValueError("give expires or valid_for_days, not both")
        if self.starts and self.expires and self.expires <= self.starts:
            raise ValueError("expires must be after starts")
        return self


class MandatePolicy(BaseModel):
    model_config = _FROZEN

    version: Literal["scrumple-mandate/1"] = POLICY_VERSION
    mandate_id: str | None = Field(default=None, min_length=1, max_length=64)
    principal: str = Field(min_length=1, max_length=64)
    agent: str = Field(min_length=1, max_length=64)
    currency: str
    limits: Limits
    merchants: Lists = Lists()
    categories: Lists = Lists()
    recurrence: Recurrence = Recurrence()
    validity: Validity
    duplicate_window_hours: int = Field(default=24, ge=0, le=24 * 30)
    description: str = Field(default="", max_length=500)

    @field_validator("currency")
    @classmethod
    def _cur(cls, v: str) -> str:
        if not _CUR.match(v):
            raise ValueError(f"{v!r} is not a three-letter ISO 4217 code (e.g. USD)")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> MandatePolicy:
        problems: list[str] = []
        for side in ("allow", "block"):
            for c in getattr(self.categories, side):
                if c not in CATEGORY_MCCS and not _MCC.match(c):
                    problems.append(
                        f"categories.{side}: {c!r} is neither a 4-digit MCC nor one of "
                        + ", ".join(sorted(CATEGORY_MCCS))
                    )
        cur = self.currency
        try:
            per = self.limits.minor("per_transaction", cur)
            tot = self.limits.minor("total", cur)
            step = self.limits.minor("step_up_above", cur)
        except ValueError as exc:
            problems.append(str(exc))
            per = tot = step = None
        if per is not None and tot is not None and per > tot:
            problems.append("limits: per_transaction is above total")
        if step is not None and per is not None and step > per:
            problems.append(
                "limits: step_up_above is above per_transaction, so no payment would ever step up"
            )
        r = self.recurrence
        if r.allowed and r.max_amount is not None:
            try:
                ra = _to_minor(r.max_amount, cur, "recurrence.max_amount")
                if per is not None and ra > per:
                    problems.append("recurrence.max_amount is above limits.per_transaction")
            except ValueError as exc:
                problems.append(str(exc))
        if problems:
            raise ValueError("; ".join(problems))
        return self

    # --- mapping onto the Guard's Mandate -------------------------------------------------
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))

    def mccs(self, side: Literal["allow", "block"]) -> tuple[str, ...]:
        out: list[str] = []
        for c in getattr(self.categories, side):
            out += list(CATEGORY_MCCS.get(c, (c,)))
        return tuple(sorted(set(out)))

    def window(self, now: datetime | None = None) -> tuple[datetime, datetime]:
        start = self.validity.starts or (now or datetime.now(UTC))
        if self.validity.expires is not None:
            return start, self.validity.expires
        assert self.validity.valid_for_days is not None
        return start, start + timedelta(days=self.validity.valid_for_days)

    def to_mandate(
        self,
        *,
        items: tuple[IntentItem, ...] = (),
        issued_at: datetime | None = None,
        expires_at: datetime | None = None,
        recurrence_merchant: str | None = None,
        now: datetime | None = None,
    ) -> Mandate:
        """The unsigned Guard mandate this policy stands for (sign it with
        `scruple.guard.sign_mandate`). `items` is the task's intent; `issued_at` and
        `expires_at` override the policy's window (the certification pack shifts it
        onto the simulator's calendar)."""
        cur = self.currency
        start, end = self.window(now)
        r = self.recurrence
        terms = None
        if r.allowed:
            merchant = r.merchant or recurrence_merchant
            if merchant is not None:
                amt = (
                    r.max_amount_minor
                    if r.max_amount_minor is not None
                    else _to_minor(r.max_amount, cur, "recurrence.max_amount")
                )
                terms = RecurrenceTerms(
                    merchant_id=merchant,
                    max_amount_minor=amt,
                    min_interval_days=r.min_interval_days,
                    max_occurrences=r.max_occurrences,
                )
        per = self.limits.minor("per_transaction", cur)
        tot = self.limits.minor("total", cur)
        assert per is not None
        assert tot is not None
        return Mandate(
            mandate_id=self.mandate_id or "md-" + self.digest()[:12],
            principal_id=self.principal,
            agent_id=self.agent,
            currency=cur,
            issued_at=issued_at or start,
            expires_at=expires_at or end,
            per_txn_cap_minor=per,
            cumulative_cap_minor=tot,
            step_up_above_minor=self.limits.minor("step_up_above", cur),
            allowed_merchants=tuple(self.merchants.allow),
            blocked_merchants=tuple(self.merchants.block),
            allowed_mccs=self.mccs("allow"),
            blocked_mccs=self.mccs("block"),
            items=items,
            recurrence=terms,
            duplicate_window_hours=self.duplicate_window_hours,
        )


def _path(loc: tuple[Any, ...]) -> str:
    return ".".join(str(x) for x in loc) or "(top level)"


def _section_problems(data: dict[str, Any]) -> list[str]:
    """Cross-field problems of the sections that validate on their own, so one run of
    the validator reports everything (pydantic skips model checks once a field fails)."""
    out: list[str] = []
    cur = data.get("currency")
    cur = cur if isinstance(cur, str) and _CUR.match(cur) else "USD"
    cats = data.get("categories")
    if isinstance(cats, dict):
        for side in ("allow", "block"):
            for c in cats.get(side) or []:
                if str(c) not in CATEGORY_MCCS and not _MCC.match(str(c)):
                    out.append(
                        f"categories.{side}: {c!r} is neither a 4-digit MCC nor one of "
                        + ", ".join(sorted(CATEGORY_MCCS))
                    )
    try:
        lim = Limits.model_validate(data.get("limits"))
        per = lim.minor("per_transaction", cur)
        tot = lim.minor("total", cur)
        step = lim.minor("step_up_above", cur)
    except (ValidationError, ValueError):
        return out
    if per is not None and tot is not None and per > tot:
        out.append("limits: per_transaction is above total")
    if step is not None and per is not None and step > per:
        out.append(
            "limits: step_up_above is above per_transaction, so no payment would ever step up"
        )
    return out


def parse_policy(data: Any) -> MandatePolicy:
    if not isinstance(data, dict):
        raise PolicyError(["the mandate must be a YAML mapping"])
    try:
        return MandatePolicy.model_validate(data)
    except ValidationError as exc:
        problems: list[str] = []
        for e in exc.errors():
            msg = str(e["msg"]).removeprefix("Value error, ")
            loc = _path(tuple(e["loc"]))
            for part in msg.split("; ") if loc == "(top level)" else [msg]:
                problems.append(part if loc == "(top level)" else f"{loc}: {part}")
        for p in _section_problems(data):
            if p not in problems:
                problems.append(p)
        raise PolicyError(problems) from None


def load_policy(path: Path) -> tuple[MandatePolicy, str]:
    """(policy, sha256 of the file's bytes)."""
    import yaml

    from scruple.security.safeyaml import safe_load

    raw = path.read_bytes()
    try:
        data = safe_load(raw)
    except yaml.YAMLError as exc:
        raise PolicyError([f"not valid YAML: {exc}"]) from None
    return parse_policy(data), hashlib.sha256(raw).hexdigest()


__all__ = [
    "CATEGORY_MCCS",
    "POLICY_VERSION",
    "MandatePolicy",
    "PolicyError",
    "load_policy",
    "minor_per_major",
    "parse_policy",
]
