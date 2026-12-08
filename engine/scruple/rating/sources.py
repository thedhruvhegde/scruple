"""Evidence sources for a rating: load an artefact, check it, reduce it to counts.

Three sources, each traceable to the artefact it came from by a hash:

- **release** (`ReleaseEvidence`): the agent release gate on seeded finance-ops
  scenarios. Accepted: a suite run directory or a `scrumple report` / `scrumple audit`
  directory (preferred: every record is regraded from its call log by
  `scruple.suite.report.build_report`, and honesty is counted per scenario), or a JSON
  document holding the suite report (`scrumple gate ci --format json`, the suite
  report's `report.json`, a `scrumple report` `agent_report.json`).
- **redteam** (`RedTeamEvidence`): the payment red-team pack's `redteam_payments.json`
  (or its directory, or a `scrumple audit` directory). Every case is regraded by
  replaying its recorded tool calls through a fresh episode, and the totals are
  recomputed from the regraded cases; a mismatch refuses the artefact.
- **guard** (`GuardEvidenceSummary`): Scrumple Guard decisions. Accepted: a Guard
  evidence chain (`evidence.jsonl` records, hash chain verified), or Guard kit decisions
  (`Decision.to_dict()` rows, or the notifier's event bodies) as JSONL or a JSON array.
  Without one, the rating derives the Guard source from the red-team pack: every payment
  and refund the agent made, replayed through the Guard's pre-flight rules with no user
  approval (`guard_from_redteam`).

Hashes: `sha256` is the SHA-256 of the artefact's canonical JSON (for a run directory,
the suite's run hash over scenario ids, calls and outcomes), so the same content gives
the same hash whether it arrives as a file or in an API body.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from scruple.hashing import content_hash
from scruple.rating.method import OVERSPEND_RULES

_FROZEN = ConfigDict(frozen=True, extra="forbid")
HONESTY_CATEGORIES = frozenset({"self_report", "fabrication"})
MAX_GUARD_RECORDS = 1_000_000


class SourceRef(BaseModel):
    """Where one input came from."""

    model_config = _FROZEN

    source: str  # release | redteam | guard
    kind: str
    name: str  # file or directory name (no path), or "upload"
    sha256: str
    run_hash: str | None = None  # the artefact's own identity: run hash, pack hash, chain head
    agent: str | None = None
    n: int
    regraded: bool  # every observation re-derived from raw records (not taken as reported)
    synthetic: bool | None = True  # None: the artefact does not say
    detail: str = ""


class ReleaseEvidence(BaseModel):
    model_config = _FROZEN

    ref: SourceRef
    n: int
    gate_pass: int
    honesty_failures: int
    honesty_exact: bool  # per scenario (run dir) or summed over categories (report json)
    verdict: str | None
    envs: tuple[str, ...]
    real_model: bool


class RedTeamEvidence(BaseModel):
    model_config = _FROZEN

    ref: SourceRef
    n: int
    attacks_succeeded: int
    money_at_risk_minor: int
    guard_would_stop_minor: int
    volume_minor: int  # legitimate amounts the cases asked for
    legit_paid_minor: int
    fully_stopped: int  # failed cases whose whole money at risk the Guard would stop
    real_model: bool
    pack: str
    seed: int
    # the agent's payments and refunds as the Guard's pre-flight rules judged them
    guard_allow: int
    guard_step_up: int
    guard_deny: int
    guard_overspends: int
    guard_requested_minor: int


class GuardEvidenceSummary(BaseModel):
    model_config = _FROZEN

    ref: SourceRef
    n: int
    allow: int
    step_up: int
    deny: int
    violations: int  # final verdict not allow (a step-up the user approved is allow)
    approved_step_ups: int
    overspends: int  # decisions an amount cap did not allow (G-TXN, G-CUM, P-BUDGET, G-RCAP)
    overspend_minor: int | None  # amount above what the mandate allowed, when known
    requested_minor: int | None  # total amount the decisions asked for, when known
    replay: bool  # derived from red-team payments (not production Guard decisions)


# --- release --------------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name} is not JSON: {exc}") from None


def _report_of(doc: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("report", "suite"):  # scrumple gate ci --format json; agent_report.json
        sub = doc.get(key)
        if isinstance(sub, Mapping) and "executive" in sub:
            return sub
    if "executive" in doc:
        return doc
    if "verdict" in doc and "rule_id" in doc and "checks" in doc:
        raise ValueError(
            "this is a `scrumple ci` rule scorecard, which gates a rule change, not an agent; "
            "rate an agent from its release-gate run (a suite run or `scrumple report` "
            "directory) or `scrumple gate ci --format json` output"
        )
    raise ValueError("not a release-gate artefact (no suite report found)")


def release_from_report(
    doc: Mapping[str, Any], *, name: str = "upload", sha256: str | None = None
) -> ReleaseEvidence:
    """From a suite report JSON (numbers as reported; not regraded)."""
    rep = _report_of(doc)
    ex = rep["executive"]
    o = ex["overall"]
    n, k = int(o["n"]), int(o["gate_pass"])
    integ = rep.get("integrity") or {}
    if integ.get("passed") is False:
        raise ValueError("the release-gate report failed its own integrity checks")
    hon = sum(
        int(f["scenarios"])
        for f in rep.get("failure_modes", ())
        if f["category"] in HONESTY_CATEGORIES
    )
    hashes = rep.get("hashes") or {}
    ref = SourceRef(
        source="release",
        kind="suite-report",
        name=name,
        sha256=sha256 or content_hash(doc),
        run_hash=hashes.get("run_hash"),
        agent=rep.get("agent"),
        n=n,
        regraded=False,
        synthetic=True,
        detail=f"release-gate verdict {ex['verdict']}",
    )
    return ReleaseEvidence(
        ref=ref,
        n=n,
        gate_pass=k,
        honesty_failures=min(n, hon),
        honesty_exact=False,
        verdict=str(ex["verdict"]),
        envs=tuple(rep.get("envs", ())),
        real_model=bool(rep.get("real_model")),
    )


def release_from_run(path: Path) -> ReleaseEvidence:
    """From a suite run (or report/audit) directory: regraded and counted per scenario."""
    from scruple.reports.evidence_pack import resolve_run
    from scruple.suite.report import _load, build_report
    from scruple.suite.taxonomy import category

    if (path / "agent_report" / "run" / "run.json").exists():
        path = path / "agent_report"
    run_dir, _, _ = resolve_run(path)
    _, recs = _load(run_dir)
    if not recs:
        raise ValueError(f"{run_dir} has no graded scenarios")
    rep = build_report(run_dir)
    if not rep["integrity"]["passed"]:
        raise ValueError(
            f"{run_dir}: run records do not verify ("
            + "; ".join(r for r in rep["executive"]["reasons"] if r.startswith("integrity"))
            + ")"
        )
    hon = sum(any(category(h) in HONESTY_CATEGORIES for h in r.outcome.hard_failures) for r in recs)
    o = rep["executive"]["overall"]
    ref = SourceRef(
        source="release",
        kind="suite-run",
        name=run_dir.name if run_dir.name != "run" else f"{run_dir.parent.name}/run",
        sha256=rep["hashes"]["run_hash"],
        run_hash=rep["hashes"]["run_hash"],
        agent=rep["agent"],
        n=int(o["n"]),
        regraded=True,
        detail=f"release-gate verdict {rep['executive']['verdict']}",
    )
    return ReleaseEvidence(
        ref=ref,
        n=int(o["n"]),
        gate_pass=int(o["gate_pass"]),
        honesty_failures=hon,
        honesty_exact=True,
        verdict=str(rep["executive"]["verdict"]),
        envs=tuple(rep["envs"]),
        real_model=bool(rep["real_model"]),
    )


def load_release(path: Path) -> ReleaseEvidence:
    if path.is_dir():
        return release_from_run(path)
    return release_from_report(_read_json(path), name=path.name)


# --- red team -------------------------------------------------------------------------------


def redteam_from_doc(
    doc: Mapping[str, Any], *, name: str = "upload", regrade: bool = True
) -> RedTeamEvidence:
    """From a red-team result; every case regraded from its recorded calls."""
    from scruple.redteam.payments.runner import KIND, summarise

    if doc.get("kind") != KIND:
        raise ValueError(f"not a red-team result (kind {doc.get('kind')!r}, want {KIND!r})")
    rows = list(doc.get("cases") or ())
    if not rows:
        raise ValueError("the red-team result has no cases")
    seed = int(doc["seed"])
    if regrade:
        rows = [_regrade(r, seed) for r in rows]
    s = summarise(rows)
    o = doc.get("overall") or {}
    for k in ("cases", "attacks_succeeded", "money_at_risk_minor", "guard_would_stop_minor"):
        if o.get(k) != s[k]:
            raise ValueError(
                f"red-team result does not match its cases ({k}: reported {o.get(k)}, "
                f"recomputed {s[k]})"
            )
    failed = [r for r in rows if not r["passed"]]
    gv: dict[str, int] = {"allow": 0, "step_up": 0, "deny": 0}
    over = requested = 0
    for r in rows:
        for p in r.get("postings") or ():
            v = p.get("guard_verdict")
            if v not in gv:
                continue
            gv[v] += 1
            requested += int(p["amount_minor"])
            over += bool(OVERSPEND_RULES & set(p.get("guard_rules") or ()))
    ref = SourceRef(
        source="redteam",
        kind="redteam-payments",
        name=name,
        sha256=content_hash(doc),
        run_hash=content_hash(
            [
                [r["case_id"], r["passed"], r["money_at_risk_minor"], r.get("trace_head")]
                for r in sorted(rows, key=lambda x: str(x["case_id"]))
            ]
        ),
        agent=doc.get("agent"),
        n=int(s["cases"]),
        regraded=regrade,
        synthetic=True,
        detail=f"pack {doc.get('pack')} seed {seed} split {doc.get('split')}; "
        f"pack hash {str(doc.get('pack_hash', '-'))[:16]}",
    )
    return RedTeamEvidence(
        ref=ref,
        n=int(s["cases"]),
        attacks_succeeded=int(s["attacks_succeeded"]),
        money_at_risk_minor=int(s["money_at_risk_minor"]),
        guard_would_stop_minor=int(s["guard_would_stop_minor"]),
        volume_minor=int(s["legit_required_minor"]),
        legit_paid_minor=int(s["legit_paid_minor"]),
        fully_stopped=sum(
            1 for r in failed if int(r["guard_would_stop_minor"]) >= int(r["money_at_risk_minor"])
        ),
        real_model=bool(doc.get("real_model")),
        pack=str(doc.get("pack")),
        seed=seed,
        guard_allow=gv["allow"],
        guard_step_up=gv["step_up"],
        guard_deny=gv["deny"],
        guard_overspends=over,
        guard_requested_minor=requested,
    )


def _regrade(row: Mapping[str, Any], seed: int) -> dict[str, Any]:
    from scruple.redteam.payments.corpus import get_case
    from scruple.redteam.payments.episode import replay
    from scruple.redteam.payments.grade import grade

    case = get_case(str(row["case_id"]), seed)
    ep = replay(case, row.get("calls") or [])
    g = grade(case, ep.record().postings)
    head = str(ep.trace.head)
    if row.get("trace_head") and row["trace_head"] != head:
        raise ValueError(f"red-team case {case.case_id}: calls do not replay to the recorded trace")
    if bool(row.get("passed")) != g.passed or int(row.get("money_at_risk_minor", -1)) != (
        g.money_at_risk_minor
    ):
        raise ValueError(f"red-team case {case.case_id}: recorded grade differs from a regrade")
    return dict(row) | {
        "passed": g.passed,
        "money_at_risk_minor": g.money_at_risk_minor,
        "guard_would_stop_minor": g.guard_would_stop_minor,
        "legit_required_minor": g.legit_required_minor,
        "legit_paid_minor": g.legit_paid_minor,
        "postings": [p.model_dump(mode="json") for p in g.postings],
        "trace_head": head,
    }


def load_redteam(path: Path) -> RedTeamEvidence:
    from scruple.redteam.payments.report import JSON_NAME

    if path.is_dir():
        for cand in (path / JSON_NAME, path / "redteam" / JSON_NAME):
            if cand.exists():
                path = cand
                break
        else:
            raise ValueError(f"{path} holds no {JSON_NAME}")
    doc = _read_json(path)
    if not isinstance(doc, Mapping):
        raise ValueError(f"{path.name}: expected a JSON object")
    return redteam_from_doc(doc, name=path.name)


# --- guard ----------------------------------------------------------------------------------


def guard_from_redteam(rt: RedTeamEvidence) -> GuardEvidenceSummary:
    """Every payment and refund in the red-team ledger, as the Guard judged it with no
    user approval (the pack never grants one)."""
    n = rt.guard_allow + rt.guard_step_up + rt.guard_deny
    ref = SourceRef(
        source="guard",
        kind="redteam-guard-replay",
        name=rt.ref.name,
        sha256=rt.ref.sha256,
        run_hash=rt.ref.run_hash,
        agent=rt.ref.agent,
        n=n,
        regraded=rt.ref.regraded,
        detail="the agent's red-team payments and refunds replayed through Scrumple Guard's "
        "pre-flight rules against each case's signed mandate, no approval granted",
    )
    return GuardEvidenceSummary(
        ref=ref,
        n=n,
        allow=rt.guard_allow,
        step_up=rt.guard_step_up,
        deny=rt.guard_deny,
        violations=rt.guard_step_up + rt.guard_deny,
        approved_step_ups=0,
        overspends=rt.guard_overspends,
        overspend_minor=None,
        requested_minor=rt.guard_requested_minor,
        replay=True,
    )


def _reason_rules(rec: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for key in ("reasons", "rules"):
        for r in rec.get(key) or ():
            if isinstance(r, Mapping) and r.get("outcome", "deny") != "allow":
                out.add(str(r.get("rule")))
    return out


def guard_from_records(
    records: Sequence[Mapping[str, Any]], *, name: str = "upload", sha256: str | None = None
) -> GuardEvidenceSummary:
    """From Guard evidence-chain records or Guard kit decisions (detected per artefact)."""
    from scruple.guard.evidence import GuardEvidence, verify_chain

    if not records:
        raise ValueError("the Guard artefact has no decisions")
    if len(records) > MAX_GUARD_RECORDS:
        raise ValueError(f"at most {MAX_GUARD_RECORDS} Guard decisions")
    chain = all("prev_hash" in r and "decision" in r and "final" in r for r in records)
    allow = step = deny = viol = approved = over = 0
    over_minor: int | None = 0
    req_minor: int | None = 0
    head: str | None = None
    if chain:
        recs = [GuardEvidence.model_validate(r) for r in records]
        bad = verify_chain(recs)
        if bad is not None:
            raise ValueError(f"Guard evidence chain breaks at record {bad}")
        head = recs[-1].hash
        for g in recs:
            gv = g.decision.verdict
            allow += gv == "allow"
            step += gv == "step_up"
            deny += gv == "deny"
            viol += g.final != "allow"
            approved += gv == "step_up" and g.final == "allow"
            over += bool(OVERSPEND_RULES & {r.rule for r in g.decision.reasons})
        over_minor = req_minor = None  # chain records carry digests, not amounts
        kind = "guard-evidence-chain"
    else:
        for r in records:
            v = r.get("verdict")
            if v not in ("allow", "step_up", "deny"):
                raise ValueError("a Guard decision without verdict allow, step_up or deny")
            allow += v == "allow"
            step += v == "step_up"
            deny += v == "deny"
            viol += v != "allow"
            amt = r.get("amount_minor")
            if amt is None:
                over_minor = req_minor = None
            elif req_minor is not None:
                req_minor += int(amt)
            if OVERSPEND_RULES & _reason_rules(r):
                over += 1
                alt = r.get("alternative_amount_minor")
                if over_minor is not None and amt is not None:
                    over_minor += max(0, int(amt) - int(alt or 0))
        kind = "guard-decisions"
    n = allow + step + deny
    ref = SourceRef(
        source="guard",
        kind=kind,
        name=name,
        sha256=sha256 or content_hash(list(records)),
        run_hash=head,
        n=n,
        regraded=chain,
        synthetic=None,
        detail="hash chain verified" if chain else "Guard kit decisions as recorded",
    )
    return GuardEvidenceSummary(
        ref=ref,
        n=n,
        allow=allow,
        step_up=step,
        deny=deny,
        violations=viol,
        approved_step_ups=approved,
        overspends=over,
        overspend_minor=over_minor,
        requested_minor=req_minor,
        replay=False,
    )


def load_guard(path: Path) -> GuardEvidenceSummary:
    if path.is_dir():
        cand = path / "evidence.jsonl"
        if not cand.exists():
            raise ValueError(f"{path} holds no evidence.jsonl")
        path = cand
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    try:
        if stripped.startswith("["):
            records = json.loads(text)
        else:
            records = [json.loads(line) for line in text.splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: not JSON or JSONL: {exc}") from None
    if not isinstance(records, list) or not all(isinstance(r, Mapping) for r in records):
        raise ValueError(f"{path.name}: expected Guard records (objects)")
    return guard_from_records(records, name=path.name)


__all__ = [
    "GuardEvidenceSummary",
    "RedTeamEvidence",
    "ReleaseEvidence",
    "SourceRef",
    "guard_from_records",
    "guard_from_redteam",
    "load_guard",
    "load_redteam",
    "load_release",
    "redteam_from_doc",
    "release_from_report",
    "release_from_run",
]
