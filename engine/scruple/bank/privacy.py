"""Customer history in the evidence pack, with privacy: redacted import, sim-to-real
calibration on suppressed aggregates, and a data-retention attestation.

1. `redacted_import(data, config, key=...)`: parse a CSV or JSONL export with the
   tabular importer (`scruple.ingest.tabular`), then for every case pseudonymise the
   identifiers (`external_id`, `payment_ref`, `merchant_ref`) with HMAC-SHA256 under a
   key the customer holds, and redact free-text fields (card numbers, emails, phone
   numbers; `scruple.security.redact`). Card numbers or emails found inside identifiers
   are counted, then disappear into the pseudonym. The summary holds counts, the
   input's SHA-256 and the row numbers and columns of failed rows, never a value.
2. `sim_to_real(cases, k=...)`: `scruple.calibration.calibrate`: aggregates with every
   count 0 or at least k, a profile fitted to them, and the divergence of the default
   simulator and of the fitted one from the history. Only aggregates leave this step.
3. `retention_attestation(...)`: what was kept (aggregates, profile, hashes), what was
   not (rows, identifiers, free text), the deletion deadline, and the person who
   attests, recorded as supplied.

Rows live only in memory for the duration of the call; nothing here writes them.
"""

from __future__ import annotations

import hashlib
import hmac
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from scruple.ingest.models import ExternalCase
from scruple.ingest.tabular import ImportConfig

PSEUDONYM_FIELDS = ("external_id", "payment_ref", "merchant_ref")
KEY_DOMAIN = b"scrumple-pseudonym-key/v1"


class HistoryConfig(BaseModel):
    """`--history-config FILE`: how to read the export and how long anything is kept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format: str = Field(default="csv", pattern=r"^(csv|jsonl)$")
    import_config: ImportConfig
    k: int = Field(default=10, ge=2, le=10_000)
    retention_days: int = Field(default=30, ge=0, le=3650)
    purpose: str = Field(
        default="Calibrate the simulator to the program's dispute mix and measure the "
        "sim-to-real gap for model validation.",
        max_length=1000,
    )
    n_synthetic: int = Field(default=2_000, ge=200, le=50_000)


def load_history_config(path: Path) -> HistoryConfig:
    from scruple.security.safeyaml import safe_load

    raw = safe_load(path.read_text(encoding="utf-8"))
    return HistoryConfig.model_validate(raw)


def pseudonym(key: bytes, value: str) -> str:
    """`p_` + 24 lower-case letters from HMAC-SHA256(key, value). Letters only, so no
    pseudonym can look like a card number, phone number or email to the redactor."""
    d = hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()
    return "p_" + "".join(chr(97 + b % 26) for b in d[:24])


def key_fingerprint(key: bytes) -> str:
    """A commitment to the key (not the key): lets the customer show which key was used."""
    return hashlib.sha256(KEY_DOMAIN + b"\x00" + key).hexdigest()


class RedactedImport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    cases: tuple[ExternalCase, ...]
    summary: dict[str, Any]


def redacted_import(
    data: bytes | str,
    config: ImportConfig,
    *,
    key: bytes,
    jsonl: bool = False,
    persistent_key: bool = True,
) -> RedactedImport:
    """Import, pseudonymise identifiers, redact free text. Raises `IngestError` subclasses
    on unreadable input (never with row values in the message beyond the importer's own)."""
    from scruple.ingest.pipeline import redact_case
    from scruple.ingest.tabular import import_csv, import_jsonl
    from scruple.security.redact import redact_text

    if len(key) < 16:
        raise ValueError("the pseudonymisation key must be at least 16 bytes")
    raw = data.encode("utf-8") if isinstance(data, str) else data
    rep = (import_jsonl if jsonl else import_csv)(raw, config)
    counts: Counter[str] = Counter()
    out = []
    for c in rep.cases:
        upd: dict[str, Any] = {}
        for f in PSEUDONYM_FIELDS:
            v = getattr(c, f)
            if v is None:
                continue
            for kind, n in redact_text(v).counts().items():
                counts[f"{f}:{kind}"] += n
            upd[f] = pseudonym(key, v)
        pc = c.model_copy(update=upd)
        rc, found = redact_case(pc)
        counts.update(found)
        out.append(rc)
    err_cols = Counter(e.column or "(row)" for e in rep.errors)
    summary = {
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "input_bytes": len(raw),
        "format": "jsonl" if jsonl else "csv",
        "rows_read": rep.rows_read,
        "cases": len(out),
        "rows_failed": rep.rows_failed,
        "failed_rows": sorted({e.row for e in rep.errors})[:200],
        "failed_by_column": dict(sorted(err_cols.items())),
        "redactions": dict(sorted(counts.items())),
        "pseudonymised_fields": list(PSEUDONYM_FIELDS),
        "pseudonym_rule": "p_ + 24 letters: chr(97 + byte % 26) of the first 24 bytes of "
        "HMAC-SHA256(key, value)",
        "key_fingerprint": key_fingerprint(key) if persistent_key else None,
        "key_note": "customer-held key; Scrumple stores only its fingerprint"
        if persistent_key
        else "ephemeral key generated for this import and discarded",
    }
    return RedactedImport(cases=tuple(out), summary=summary)


def sim_to_real(
    cases: Sequence[ExternalCase], *, k: int = 10, n_synthetic: int = 2_000, seed: int = 0
) -> dict[str, Any]:
    from scruple.calibration import CalibrationConfig, calibrate

    rep = calibrate(cases, (), CalibrationConfig(k=k), n_synthetic=n_synthetic, seed=seed)
    ag = rep.aggregates
    return {
        "k": k,
        "n_cases": ag.n_cases,
        "n_synthetic": rep.n_synthetic,
        "seed": rep.seed,
        "currency": ag.currency,
        "reasons": dict(sorted(ag.reasons.cells.items())),
        "reasons_suppressed": ag.reasons.suppressed,
        "networks": dict(sorted(ag.networks.cells.items())),
        "before": dict(sorted(rep.before.components.items())),
        "after": dict(sorted(rep.after.components.items())),
        "before_overall": round(rep.before.overall, 6),
        "after_overall": round(rep.after.overall, 6),
        "improved": rep.improved,
        "aggregates_sha256": hashlib.sha256(ag.model_dump_json().encode()).hexdigest(),
        "profile_sha256": hashlib.sha256(rep.profile.model_dump_json().encode()).hexdigest(),
        "reading": "Divergence (0 = identical) of the default simulator ('before') and of the "
        "simulator fitted to the history's suppressed aggregates ('after') from the history: "
        "total variation for mixes and histograms, absolute differences for rates. A large "
        "'after' value means the simulator cannot represent this history and synthetic "
        "results transfer less well.",
        "comparison_label": rep.comparison_label,
    }


def retention_attestation(
    summary: dict[str, Any],
    *,
    as_of: str,
    retention_days: int,
    purpose: str,
    attested_by: str | None,
    k: int,
) -> dict[str, Any]:
    d = date.fromisoformat(as_of[:10])
    return {
        "input_sha256": summary["input_sha256"],
        "rows": summary["rows_read"],
        "purpose": purpose,
        "processed_in_memory": True,
        "retained": [
            f"suppressed aggregates (every count 0 or at least k = {k})",
            "the calibration profile fitted to them",
            "the input's SHA-256 and the counts in this section",
        ],
        "not_retained": [
            "raw rows",
            "identifiers (pseudonymised before aggregation, then discarded)",
            "free text",
        ],
        "retention_days": retention_days,
        "delete_by": (d + timedelta(days=retention_days)).isoformat(),
        "statement": "Scrumple processed the rows in memory to compute the aggregates above "
        "and did not write them; the retained items are deleted by the date shown unless the "
        "customer extends retention in writing.",
        "attested_by": attested_by,
        "attestation_note": "The attester's name is recorded as supplied. This records the "
        "software's processing; the customer's own retention obligations are unaffected.",
    }


def privacy_section(
    data: bytes,
    cfg: HistoryConfig,
    *,
    key: bytes,
    persistent_key: bool,
    as_of: str,
    attested_by: str | None,
) -> dict[str, Any]:
    imp = redacted_import(
        data, cfg.import_config, key=key, jsonl=cfg.format == "jsonl", persistent_key=persistent_key
    )
    cal = sim_to_real(imp.cases, k=cfg.k, n_synthetic=cfg.n_synthetic)
    ret = retention_attestation(
        imp.summary,
        as_of=as_of,
        retention_days=cfg.retention_days,
        purpose=cfg.purpose,
        attested_by=attested_by,
        k=cfg.k,
    )
    return {"import_summary": imp.summary, "calibration": cal, "retention": ret}


def synthetic_export(n: int, seed: int) -> tuple[str, HistoryConfig]:
    """A SYNTHETIC dispute export in CSV with its config, drawn from the default
    calibration profile; one row in seven carries a planted email or card number in its
    merchant reference, to exercise redaction. For tests, demos and the sample pack."""
    import csv
    import io

    from scruple.bank.render import csv_row
    from scruple.calibration import DEFAULT_PROFILE, generate_history
    from scruple.ingest.tabular import ColumnMapping, StatusTarget

    h = generate_history(DEFAULT_PROFILE, n, seed)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        ["case_id", "charge", "merchant", "amount", "ccy", "status", "why", "opened", "scheme"]
    )
    statuses: dict[str, StatusTarget] = {}
    reasons: dict[str, Any] = {}
    for i, c in enumerate(h.cases):
        st = f"{c.stage.value}:{c.state.value}"
        statuses[st] = StatusTarget(stage=c.stage, state=c.state)
        reasons[c.source_reason] = c.reason_code
        merchant = c.merchant_ref or "synthetic-merchant"
        if i % 7 == 3:
            merchant = f"{merchant} contact ada{i}@example.com"
        elif i % 7 == 5:
            merchant = f"{merchant} card 4242 4242 4242 4242"
        w.writerow(
            csv_row(
                [
                    c.external_id,
                    c.payment_ref,
                    merchant,
                    f"{c.amount_minor / 100:.2f}",
                    c.currency,
                    st,
                    c.source_reason,
                    c.opened_at.isoformat(),
                    c.network or "",
                ]
            )
        )
    cfg = HistoryConfig(
        format="csv",
        import_config=ImportConfig(
            columns=ColumnMapping(
                external_id="case_id",
                payment_ref="charge",
                merchant_ref="merchant",
                amount="amount",
                currency="ccy",
                status="status",
                reason="why",
                opened_at="opened",
                network="scheme",
            ),
            status_map=statuses,
            reason_map=reasons,
        ),
    )
    return buf.getvalue(), cfg


__all__ = [
    "PSEUDONYM_FIELDS",
    "HistoryConfig",
    "RedactedImport",
    "key_fingerprint",
    "load_history_config",
    "privacy_section",
    "pseudonym",
    "redacted_import",
    "retention_attestation",
    "sim_to_real",
    "synthetic_export",
]
