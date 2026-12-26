"""Account, key and usage models: the service's records and the HTTP wire models.

Nothing here holds a secret. `AccountKeyRecord.secret_hash` is a salted scrypt hash;
the key itself is returned once, by `POST /v1/keys`, and never stored or logged.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from scruple.accounts.plans import Meter, PlanName, PlanSpec
from scruple.registry.models import ACTOR_PATTERN

ACCOUNT_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{1,62}$"
ACCOUNT_KEY_ID_PATTERN = r"^scr_(free|startup|growth|enterprise)_[0-9a-f]{16}$"
IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9._:@-]{1,200}$"
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
MAX_BATCH = 1_000
# Per event. Exactly representable as a float, so JSON Schema bounds checks agree.
MAX_QUANTITY = 10**12


def month_of(t: datetime) -> str:
    """The calendar month (UTC) of an aware datetime, as `YYYY-MM`."""
    if t.tzinfo is None:
        raise ValueError("usage times must be timezone-aware")
    return t.astimezone(UTC).strftime("%Y-%m")


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """[start, end) of a `YYYY-MM` month, in UTC."""
    if not re.fullmatch(MONTH_PATTERN, month):
        raise ValueError("expected a month as YYYY-MM")
    y, m = int(month[:4]), int(month[5:])
    start = datetime(y, m, 1, tzinfo=UTC)
    end = datetime(y + m // 12, m % 12 + 1, 1, tzinfo=UTC)
    return start, end


class Account(BaseModel):
    """An organisation that holds keys and a plan, managed from one tenant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account_id: str = Field(pattern=ACCOUNT_ID_PATTERN)
    tenant: str
    name: str = Field(default="", max_length=200)
    plan: PlanName
    created_at: datetime
    created_by: str = Field(pattern=ACTOR_PATTERN)
    updated_at: datetime


class AccountKey(BaseModel):
    """An issued key, as listed: never the secret or its hash."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key_id: str = Field(pattern=ACCOUNT_KEY_ID_PATTERN)
    account_id: str = Field(pattern=ACCOUNT_ID_PATTERN)
    tenant: str
    description: str = Field(default="", max_length=200)
    created_at: datetime
    created_by: str = Field(pattern=ACTOR_PATTERN)
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


class AccountKeyRecord(AccountKey):
    """A stored key: the listing plus the scrypt hash of its secret."""

    secret_hash: str = Field(repr=False)

    def public(self) -> AccountKey:
        return AccountKey.model_validate(self.model_dump(exclude={"secret_hash"}))


class UsageEvent(BaseModel):
    """One metered event. `idempotency_key` is unique per account: a resend is a no-op."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account_id: str = Field(pattern=ACCOUNT_ID_PATTERN)
    meter: Meter
    quantity: int = Field(ge=0, le=MAX_QUANTITY)
    occurred_at: datetime
    idempotency_key: str = Field(pattern=IDEMPOTENCY_KEY_PATTERN)

    @field_validator("occurred_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("occurred_at must carry a timezone")
        return v.astimezone(UTC)


# --- wire models ------------------------------------------------------------------------


class UsageIn(BaseModel):
    """One event in a `POST /v1/usage` batch (the account comes from the key)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    meter: Meter
    quantity: int = Field(ge=0, le=MAX_QUANTITY)
    occurred_at: datetime
    idempotency_key: str = Field(pattern=IDEMPOTENCY_KEY_PATTERN)

    @field_validator("occurred_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("occurred_at must carry a timezone")
        return v.astimezone(UTC)


class UsageBatch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    events: tuple[UsageIn, ...] = Field(min_length=1, max_length=MAX_BATCH)


class IngestResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    accepted: int  # new events recorded
    duplicates: int  # idempotency keys already recorded (nothing changed)


class MeterUsage(BaseModel):
    """One meter in one month: used, the plan's allowance and what is left of it."""

    model_config = ConfigDict(frozen=True)

    meter: Meter
    used: int
    included: int | None  # None: unlimited
    remaining: int | None  # None: unlimited; never below 0
    over: int  # usage past the allowance (metered); 0 when unlimited


class UsageReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_id: str
    plan: PlanName
    month: str
    meters: tuple[MeterUsage, ...]

    def meter(self, meter: Meter | str) -> MeterUsage:
        m = Meter(meter)
        return next(u for u in self.meters if u.meter is m)


class PlanLimitsOut(BaseModel):
    model_config = ConfigDict(frozen=True)

    plan: PlanName
    price: str
    ci_max_cases_per_run: int
    ci_custom_profiles: bool
    ci_partner_history: bool
    ci_evidence_pack: bool
    monthly: dict[Meter, int | None]

    @classmethod
    def of(cls, spec: PlanSpec) -> PlanLimitsOut:
        return cls(
            plan=spec.name,
            price=spec.price,
            ci_max_cases_per_run=spec.ci_max_cases_per_run,
            ci_custom_profiles=spec.ci_custom_profiles,
            ci_partner_history=spec.ci_partner_history,
            ci_evidence_pack=spec.ci_evidence_pack,
            monthly=dict(spec.monthly),
        )


class LimitCheck(BaseModel):
    """Whether `quantity` more fits the month's allowance. Informational: metering
    never blocks; past the allowance usage is metered."""

    model_config = ConfigDict(frozen=True)

    meter: Meter
    month: str
    used: int
    requested: int
    included: int | None
    remaining: int | None  # after the requested quantity; None: unlimited
    within: bool


class VerifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=256, repr=False)


class VerifyOut(BaseModel):
    """`POST /v1/keys/verify`: the key's account, plan, limits and this month's usage."""

    model_config = ConfigDict(frozen=True)

    valid: bool
    account_id: str
    key_id: str
    plan: PlanName
    limits: PlanLimitsOut
    usage: UsageReport
    checked_at: datetime
    # A compact JWS (EdDSA) over the account, key id, plan, remaining allowances, issue
    # and expiry times (`scruple.accounts.signing`). Clients act on the signed payload,
    # not on the fields above, and cache the token itself.
    signature: str | None = None


class SigningKeysOut(BaseModel):
    """`GET /v1/keys/jwks`: the public keys verification answers are signed with."""

    model_config = ConfigDict(frozen=True)

    keys: tuple[dict[str, str], ...]


class StatementLine(BaseModel):
    """One meter in a monthly statement: quantity, allowance, overage, price estimate."""

    model_config = ConfigDict(frozen=True)

    meter: Meter
    quantity: int
    included: int | None  # None: unlimited
    overage: int  # quantity past the allowance; 0 when unlimited
    priced: bool  # a list price applies (else `pricing` says why not)
    estimate_usd: Decimal | None  # list-price estimate for the month's quantity
    pricing: str


class UsageStatement(BaseModel):
    """`GET /v1/usage/statement`: a month's usage priced from the billing catalogue.
    An estimate at list prices; the Stripe invoice (or the customer agreement) is the bill."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    plan: PlanName
    month: str
    currency: str
    base_fee_usd: Decimal | None  # the plan's monthly fee; None: by agreement
    lines: tuple[StatementLine, ...]
    total_estimate_usd: Decimal | None  # None when the plan is priced by agreement
    note: str

    def line(self, meter: Meter | str) -> StatementLine:
        m = Meter(meter)
        return next(x for x in self.lines if x.meter is m)


class KeyCreateIn(BaseModel):
    """`POST /v1/keys`. A new `account` is created on the given `plan` (default: no subscription);
    for an existing account, `plan` (if given) changes its plan."""

    model_config = ConfigDict(extra="forbid")

    account: str = Field(pattern=ACCOUNT_ID_PATTERN)
    plan: PlanName | None = None
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=200)


class KeyCreated(BaseModel):
    """The new key. `secret` is the whole key, returned this once and never again."""

    model_config = ConfigDict(frozen=True)

    key: AccountKey
    account: Account
    secret: str


__all__ = [
    "ACCOUNT_ID_PATTERN",
    "ACCOUNT_KEY_ID_PATTERN",
    "IDEMPOTENCY_KEY_PATTERN",
    "MAX_BATCH",
    "MONTH_PATTERN",
    "Account",
    "AccountKey",
    "AccountKeyRecord",
    "IngestResult",
    "KeyCreateIn",
    "KeyCreated",
    "LimitCheck",
    "MeterUsage",
    "PlanLimitsOut",
    "SigningKeysOut",
    "StatementLine",
    "UsageBatch",
    "UsageEvent",
    "UsageIn",
    "UsageReport",
    "UsageStatement",
    "VerifyIn",
    "VerifyOut",
    "month_bounds",
    "month_of",
]
