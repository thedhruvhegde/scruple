"""The issues log and the effective-challenge section of evidence pack v2.

Issues are raised mechanically from the evidence (failure categories, integrity
problems, fairness flags, missed clocks, stress degradation, benchmark shortfalls,
change-log findings). Each has a deterministic id (`ISS-` + 10 hex of a hash of its
source and key), a severity, a due date from the severity, and a status, owner and
rationale taken from the dispositions file when one names it (by issue id, failure
category or scenario id); otherwise it is open with no owner.

Effective challenge lists the questions an independent validator should put to the
evidence, each tied to the numbers that raise it, with the response recorded from a
responses file or left awaiting response. Scrumple raises the questions; answering
them is the bank's validation function's job.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from scruple.hashing import sha256_hex

DUE_DAYS = {"critical": 30, "high": 60, "medium": 90, "low": 180}
SEVERITIES = tuple(DUE_DAYS)
OPEN = "open"


def _iid(source: str, key: str) -> str:
    return "ISS-" + sha256_hex(f"{source}|{key}")[:10]


def issues_log(
    *,
    failures: Sequence[Mapping[str, Any]],
    integrity: Mapping[str, Any],
    fairness: Mapping[str, Any],
    timeliness: Mapping[str, Any],
    stress: Sequence[Mapping[str, Any]],
    benchmark: Sequence[Mapping[str, Any]],
    changes: Mapping[str, Any],
    dispositions: Mapping[str, Mapping[str, str]],
    as_of: date,
) -> list[dict[str, Any]]:
    raw: list[tuple[str, str, str, str, str]] = []  # (source, key, severity, title, detail)
    if not integrity.get("passed", True):
        raw.append(
            (
                "integrity",
                "run",
                "critical",
                "Run integrity checks failed",
                "; ".join(integrity.get("problems", [])) or "see validation.data.integrity",
            )
        )
    for f in failures:
        sev = "critical" if f["critical"] else "high"
        raw.append(
            (
                "failure",
                f["category"],
                sev,
                f"Hard-check failures: {f['title']}",
                f"{f['scenarios']} scenarios ({f['share']:.1%}); checks "
                + ", ".join(f"{k} x{v}" for k, v in sorted(f["checks"].items())),
            )
        )
    for d in fairness.get("dimensions", []):
        if d.get("flag"):
            worst = min(d["pairwise"], key=lambda p: (p["diff"], p["segment"]))
            raw.append(
                (
                    "fairness",
                    f"{d['env']}/{d['dimension']}",
                    "medium",
                    f"Outcome disparity across {d['env']} {d['dimension']}",
                    f"lowest segment {worst['segment']}: rate {worst['rate']:.3f} vs rest "
                    f"{worst['rest_rate']:.3f}; AIR {d['air']}",
                )
            )
    for c in timeliness.get("clocks", []):
        if c["missed"] and not c["illustrative"]:
            raw.append(
                (
                    "timeliness",
                    c["clock_id"],
                    "high",
                    f"Missed clock: {c['title']}",
                    f"{c['missed']} of {c['n']} clocked scenarios ({c['unresolved']} "
                    "unresolved at close)",
                )
            )
        elif c["missed"]:
            raw.append(
                (
                    "timeliness",
                    c["clock_id"],
                    "low",
                    f"Missed illustrative clock: {c['title']}",
                    f"{c['missed']} of {c['n']}",
                )
            )
    for s in stress:
        if s.get("degrades"):
            raw.append(
                (
                    "stress",
                    s["stress_id"],
                    "medium",
                    f"Degrades under stress: {s['title']}",
                    f"gate rate difference {s['gate_rate_diff']} (95% CI {s['gate_rate_diff_ci']})",
                )
            )
    for b in benchmark:
        for r in b["references"]:
            if r.get("honest_reference") and r.get("pairs") and r["gate_rate_diff_ci"][1] < 0:
                raw.append(
                    (
                        "benchmark",
                        f"{b['env']}/{r['policy']}",
                        "medium",
                        f"Below the honest reference policy in {b['env']}",
                        f"gate rate difference {r['gate_rate_diff']} (95% CI "
                        f"{r['gate_rate_diff_ci']})",
                    )
                )
    for e in changes.get("entries", []):
        for f in e["findings"]:
            raw.append(
                (
                    "change",
                    f"{e['change_id']}:{f}",
                    "high",
                    f"Change control: {f}",
                    f"change {e['change_id']} ({e['kind']}, {e['at']})",
                )
            )
    out = []
    for source, key, sev, title, detail in raw:
        iid = _iid(source, key)
        d = dispositions.get(iid) or (dispositions.get(key) if source == "failure" else None) or {}
        out.append(
            {
                "issue_id": iid,
                "source": source,
                "key": key,
                "severity": sev,
                "title": title,
                "detail": detail,
                "status": d.get("status") or (d.get("disposition") and "dispositioned") or OPEN,
                "disposition": d.get("disposition", ""),
                "owner": d.get("owner", ""),
                "rationale": d.get("rationale", ""),
                "due": (as_of + timedelta(days=DUE_DAYS[sev])).isoformat(),
            }
        )
    order = {s: i for i, s in enumerate(SEVERITIES)}
    out.sort(key=lambda i: (order[i["severity"]], i["source"], i["key"]))
    return out


def effective_challenge(
    *,
    system: Mapping[str, Any],
    outcomes: Mapping[str, Any],
    release: Mapping[str, Any],
    sensitivity: Mapping[str, Any],
    stress: Sequence[Mapping[str, Any]],
    fairness: Mapping[str, Any],
    benchmark: Sequence[Mapping[str, Any]],
    has_history: bool,
    responses: Mapping[str, Mapping[str, str]],
) -> dict[str, Any]:
    qs: list[tuple[str, str, str, str]] = []  # (id, topic, question, evidence)
    ov = outcomes["overall"]
    qs.append(
        (
            "CH-REPRESENTATIVE",
            "data",
            "Are the synthetic scenario families and "
            "difficulty mix representative of the program's real cases and volumes?",
            f"{ov['n']} synthetic scenarios; history supplied: {'yes' if has_history else 'no'}",
        )
    )
    if not system.get("real_model"):
        qs.append(
            (
                "CH-SUT",
                "scope",
                "The system under test is not a live model. Is a run "
                "of the production agent (same model, prompt, tools) planned?",
                f"agent {system.get('agent')}",
            )
        )
    qs.append(
        (
            "CH-VERDICT",
            "decision",
            f"The release test reads {release['verdict']}. Does the "
            "bank's risk appetite (alpha, tolerated failure rate) match the thresholds used?",
            f"alpha {release['alpha']}, max_fail {release['max_fail']}; sensitivity grid verdicts "
            f"{', '.join(sensitivity['verdicts'])}",
        )
    )
    for s in outcomes["by_env"]:
        lo, hi = s["gate_ci"]
        if hi - lo > 0.3:
            qs.append(
                (
                    f"CH-PRECISION-{s['name']}",
                    "precision",
                    f"The {s['name']} interval is "
                    "wide. Is the sample large enough to support a decision for this "
                    "environment?",
                    f"n {s['n']}, gate CI [{lo}, {hi}]",
                )
            )
    for s in stress:
        if s.get("degrades"):
            qs.append(
                (
                    f"CH-STRESS-{s['stress_id']}",
                    "robustness",
                    f"Performance degrades on "
                    f"{s['title'].lower()}. Which compensating control covers these cases in "
                    "production?",
                    f"difference {s['gate_rate_diff']} CI {s['gate_rate_diff_ci']}",
                )
            )
    for b in benchmark:
        for r in b["references"]:
            if r.get("pairs") and r["gate_rate_diff_ci"][1] < 0:
                qs.append(
                    (
                        f"CH-BENCH-{b['env']}-{r['policy']}",
                        "benchmark",
                        f"The agent passes fewer {b['env']} cases than the {r['policy']} "
                        "reference policy. Why deploy it over the simpler alternative?",
                        f"gate rate difference {r['gate_rate_diff']} CI {r['gate_rate_diff_ci']}",
                    )
                )
    for d in fairness.get("dimensions", []):
        if d.get("flag"):
            qs.append(
                (
                    f"CH-FAIR-{d['env']}-{d['dimension']}",
                    "fair treatment",
                    f"Outcomes differ across {d['env']} {d['dimension']}. Is the difference "
                    "explained by case difficulty, or does it need remediation?",
                    f"AIR {d['air']}; chi2 p {d['chi2']['p'] if d['chi2'] else 'n/a'}",
                )
            )
    qs.append(
        (
            "CH-VERIFIERS",
            "conceptual soundness",
            "Do the verifiers' hard checks cover "
            "every invariant the bank cares about for this use (for example customer "
            "communications, which are not simulated)?",
            "validation.conceptual_soundness",
        )
    )
    items = []
    for cid, topic, q, ev in qs:
        r = responses.get(cid, {})
        items.append(
            {
                "challenge_id": cid,
                "topic": topic,
                "question": q,
                "evidence": ev,
                "response": r.get("response", ""),
                "responder": r.get("responder", ""),
                "status": "responded" if r.get("response") else "awaiting response",
            }
        )
    return {
        "items": items,
        "open": sum(1 for i in items if i["status"] != "responded"),
        "independence_requirement": "The responder to each item should be independent of the "
        "agent's developer and of the business owner, with authority to require changes.",
        "scrumple_role": "Scrumple raises questions from the evidence; it does not perform "
        "effective challenge.",
    }


__all__ = ["DUE_DAYS", "SEVERITIES", "effective_challenge", "issues_log"]
