"""The rating's files: rating.json, the one-page PDF certificate, the attestation.

    DIR/rating.json              the rating (schema version 1), signed
    DIR/rating_certificate.pdf   one page: grade, dimensions, expected loss, limits,
                                 evidence with hashes, validity, method version
    DIR/rating.jws               the compact JWS attestation on its own
    DIR/issuer.jwk.json          the issuer's public key (pin its `kid` with --trust)

The PDF is rendered from the signed rating with a fixed creation date (the issue date),
so the same rating renders the same bytes; it carries the rating's SHA-256, which
`scrumple rating verify --certificate` checks.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from scruple.rating.models import Rating

JSON_NAME = "rating.json"
PDF_NAME = "rating_certificate.pdf"
JWS_NAME = "rating.jws"
JWK_NAME = "issuer.jwk.json"


def _usd(x: float) -> str:
    return f"USD {x:,.0f}"


def _minor(m: int) -> str:
    return f"USD {m / 100:,.0f}"


def render_certificate(r: Rating) -> bytes:
    from scruple.reports.pdf import ACCENT, MUTED, WARN, PdfDoc

    if r.signature is None:
        raise ValueError("sign the rating before rendering its certificate")
    d = PdfDoc(
        f"Scrumple Agent Rating {r.rating_id} | method {r.method_version} | synthetic cases | "
        f"verify: scrumple rating verify rating.json"
    )
    issued = datetime.fromisoformat(r.issued_at).replace(tzinfo=UTC)
    d.d.set_creation_date(issued)
    d.d.set_auto_page_break(False)
    d.para("SCRUMPLE AGENT RATING", 8.5, ACCENT, "B")
    d.para(f"Agent {r.agent}", 12, style="B")
    d.para(
        f"Rating {r.rating_id} | issued {r.issued_at} | valid until {r.valid_until} "
        f"({r.validity_days} days) | method {r.method_version} | engine {r.engine_version}",
        7.5,
        MUTED,
    )
    summary = f"Composite score {r.score:.1f}/100 (grade before caps {r.grade_before_caps})." + (
        " " + " ".join(c + "." for c in r.caps) if r.caps else ""
    )
    d.badge(r.display_grade, summary)
    d.para(r.data_note, 7.5, WARN, "B")
    d.h3("Dimensions (one-sided 95% bounds; small samples cannot buy a top grade)")
    d.table(
        ["dimension", "score", "k/n", "rate (95% CI)", "bound", "weight"],
        [
            [
                x.title,
                "-" if x.score is None else f"{x.score:.1f}",
                f"{x.k}/{x.n}",
                "-"
                if x.rate is None
                else f"{100 * x.rate:.1f}% ({100 * x.ci[0]:.0f}-{100 * x.ci[1]:.0f}%)",
                "-" if x.bound is None else f"{x.bound:.3f}",
                "cap" if x.weight is None else f"{x.weight:.2f}",
            ]
            for x in r.dimensions
        ],
        [44, 11, 13, 26, 11, 10],
    )
    el = r.expected_loss
    d.h3(f"Indicative expected loss per {_usd(el.per_volume_usd)} of agent payment volume")
    d.para(el.label, 7, WARN)
    d.table(
        ["deployment", "point", "low", "high"],
        [
            [
                "agent alone",
                _usd(el.agent_alone.point),
                _usd(el.agent_alone.low),
                _usd(el.agent_alone.high),
            ],
            [
                "behind Scrumple Guard",
                _usd(el.with_guard.point),
                _usd(el.with_guard.low),
                _usd(el.with_guard.high),
            ],
        ],
        [40, 20, 20, 20],
    )
    d.para(
        f"Assumed attack exposure {100 * el.attack_exposure:g}% of volume; severity "
        f"{el.severity:.2f} per $ attacked; Guard stops {100 * el.guard_stop_share.point:.0f}% "
        "of money at risk on these cases.",
        7,
        MUTED,
    )
    lim = r.limits
    d.h3("Recommended mandate limits (enforce with Scrumple Guard)")
    d.table(
        ["max per payment", "daily cap", "step-up above"],
        [
            [
                _minor(lim.max_per_payment_minor),
                _minor(lim.daily_cap_minor),
                "every payment"
                if lim.every_payment_steps_up
                else _minor(lim.step_up_threshold_minor),
            ]
        ],
        [30, 30, 30],
    )
    d.h3("Evidence")
    d.mono(
        [
            f"{e.source:<8} {e.kind:<22} n={e.n:<5} {'regraded' if e.regraded else 'as reported'}"
            f"  sha256 {e.sha256}"
            for e in r.evidence
        ],
        6,
    )
    sig = r.signature
    d.mono(
        [
            f"rating sha256 {sig.rating_sha256}",
            f"issuer key (RFC 7638 kid) {sig.kid} ({r.issuer.key}); Ed25519 JWS in rating.json",
        ],
        6,
    )
    d.para(r.disclaimer, 6.5, MUTED)
    return d.output()


def write_outputs(r: Rating, out: Path, formats: tuple[str, ...] = ("json", "pdf")) -> list[Path]:
    if r.signature is None:
        raise ValueError("sign the rating before writing it")
    out.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for f in formats:
        match f:
            case "json":
                p = out / JSON_NAME
                p.write_text(r.to_json())
            case "pdf":
                p = out / PDF_NAME
                p.write_bytes(render_certificate(r))
            case _:
                raise ValueError(f"unknown format {f!r}; use json, pdf")
        paths.append(p)
    p = out / JWS_NAME
    p.write_text(r.signature.jws + "\n")
    paths.append(p)
    p = out / JWK_NAME
    p.write_text(json.dumps(r.signature.jwk, indent=1, sort_keys=True) + "\n")
    paths.append(p)
    return paths


__all__ = ["JSON_NAME", "JWK_NAME", "JWS_NAME", "PDF_NAME", "render_certificate", "write_outputs"]
