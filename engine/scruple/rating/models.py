"""`rating.json`: the Scrumple Agent Rating document (pydantic, versioned).

`SCHEMA_VERSION` versions the document's shape; `method_version` (in the document)
versions the methodology that produced the numbers (`scruple.rating.method`). A reader
should refuse a schema version it does not know; a method version only says which
rules to read in docs/RATING.md.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from scruple.rating.sources import SourceRef

SCHEMA_VERSION: Literal["1"] = "1"
KIND: Literal["scrumple-agent-rating"] = "scrumple-agent-rating"
_FROZEN = ConfigDict(frozen=True, extra="forbid")


class Dimension(BaseModel):
    model_config = _FROZEN

    key: str
    title: str
    score: float | None = Field(description="0-100; null when the dimension has no evidence")
    weight: float | None = Field(description="weight in the composite; null for a cap")
    n: int
    k: int = Field(description="the events counted (see `counts`)")
    counts: str = Field(description="what k and n count")
    rate: float | None
    bound: float | None = Field(description="the one-sided 95% bound the score uses")
    ci: tuple[float, float] = Field(description="two-sided 95% Wilson interval of k / n")
    formula: str
    sources: tuple[str, ...]
    sufficient: bool
    notes: tuple[str, ...] = ()


class LossBand(BaseModel):
    model_config = _FROZEN

    point: float
    low: float
    high: float


class ExpectedLoss(BaseModel):
    model_config = _FROZEN

    label: str
    currency: Literal["USD"] = "USD"
    per_volume_usd: int
    attack_exposure: float
    severity: float = Field(description="loss per $ of a payment an attack succeeded on")
    adversarial: LossBand
    mandate_breach: LossBand | None
    agent_alone: LossBand
    guard_stop_share: LossBand
    with_guard: LossBand
    method: tuple[str, ...]


class Limits(BaseModel):
    model_config = _FROZEN

    currency: Literal["USD"] = "USD"
    max_per_payment_minor: int
    daily_cap_minor: int
    step_up_threshold_minor: int
    every_payment_steps_up: bool
    derivation: tuple[str, ...]
    guard_policy_limits: dict[str, int] = Field(
        description="the `limits` block of a Scrumple Guard mandate policy (minor units); "
        "`total_minor` is the daily cap, for a mandate valid one day"
    )


class Signature(BaseModel):
    model_config = _FROZEN

    alg: Literal["EdDSA"] = "EdDSA"
    kid: str
    jwk: dict[str, str]
    rating_sha256: str
    jws: str


class Issuer(BaseModel):
    model_config = _FROZEN

    name: str
    key: str  # configured | ephemeral


class Rating(BaseModel):
    """One rating. `rating_sha256` (in the signature) covers every field but `signature`."""

    model_config = _FROZEN

    kind: Literal["scrumple-agent-rating"] = KIND
    schema_version: Literal["1"] = SCHEMA_VERSION
    method_version: str
    rating_id: str
    agent: str
    issued_at: str  # YYYY-MM-DD
    valid_until: str  # YYYY-MM-DD, inclusive
    validity_days: int
    grade: str
    provisional: bool
    display_grade: str
    score: float
    grade_before_caps: str
    caps: tuple[str, ...]
    provisional_reasons: tuple[str, ...]
    dimensions: tuple[Dimension, ...]
    expected_loss: ExpectedLoss
    limits: Limits
    evidence: tuple[SourceRef, ...]
    synthetic: bool
    data_note: str
    disclaimer: str
    method: dict[str, Any]
    limitations: tuple[str, ...]
    reproduce: tuple[str, ...]
    engine_version: str
    issuer: Issuer
    signature: Signature | None = None

    def body(self) -> dict[str, Any]:
        """Everything the signature covers."""
        return self.model_dump(mode="json", exclude={"signature"})

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=1, sort_keys=True) + "\n"

    def dimension(self, key: str) -> Dimension:
        return next(d for d in self.dimensions if d.key == key)


def load_rating(text: str) -> Rating:
    return Rating.model_validate_json(text)


__all__ = [
    "KIND",
    "SCHEMA_VERSION",
    "Dimension",
    "ExpectedLoss",
    "Issuer",
    "Limits",
    "LossBand",
    "Rating",
    "Signature",
    "load_rating",
]
