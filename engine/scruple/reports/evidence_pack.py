"""`scrumple evidence-pack`: model-risk and third-party-risk documentation for one run.

Built from a suite run directory (`scrumple suite run`) or a `scrumple report`
directory, optionally with a baseline run on the same plan. The pack is laid out the
way a model-risk or third-party-risk reviewer reads a validation file:

1. purpose and scope; 2. system under test; 3. data (synthetic, seeds, plan and bank
hashes, truth commitments); 4. conceptual soundness (verifiers, hard and soft checks,
statistics, independence of grading); 5. outcomes analysis (results by case type
against the baseline, the release test, failures and their dispositions);
6. ongoing monitoring; 7. limitations; 8. change control (approver, timestamps);
9. the hash-chained audit trail and how to verify it.

It is test evidence. It is not a regulatory approval, a validation opinion or an
attestation of compliance with any law, regulation or supervisory guidance, and every
rendering says so.

Audit trail: one entry per event (plan committed, run started, each scenario graded,
baseline, report, dispositions, approval, pack sealed). Entry hash =
sha256(canonical JSON of {seq, type, at, data, prev_hash}); the first prev_hash is the
genesis constant. Editing, dropping or reordering an entry breaks every later hash.
`scrumple evidence-pack --verify PACK [--run DIR]` recomputes the chain and the pack
digest and, given the run directory, recomputes every graded scenario's digests and
the run hash from the raw records.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scruple.hashing import canonical_json, content_hash, sha256_hex
from scruple.version import package_version

PACK_KIND = "scrumple-evidence-pack"
PACK_VERSION = "1"
GENESIS = sha256_hex("scrumple-evidence-pack/genesis/v1")
DISCLAIMER = (
    "This pack documents the results of a test run on synthetic data. It is not a "
    "regulatory approval, a model validation opinion, a certification or an attestation of "
    "compliance with any law, regulation or supervisory guidance. Reviewers should apply "
    "their own institution's policies to decide what weight to give it."
)
DEFAULT_DISPOSITION = "open: requires review by the system owner"


# --- inputs --------------------------------------------------------------------------------


def resolve_run(path: Path) -> tuple[Path, Path | None, Path | None]:
    """(suite run dir, default baseline dir, agent report json) for a run or report dir."""
    if (path / "run.json").exists():
        return path, None, None
    if (path / "run" / "run.json").exists():
        base = path / "baseline"
        rep = path / "agent_report.json"
        return (
            path / "run",
            base if (base / "run.json").exists() else None,
            rep if rep.exists() else None,
        )
    raise ValueError(f"{path} is neither a suite run directory nor a `scrumple report` directory")


def _plan_path(run_dir: Path, meta: dict[str, Any]) -> Path:
    p = Path(meta["plan"])
    if not p.is_absolute() and not p.exists():
        p = (run_dir / meta["plan"]).resolve()
    if not p.exists() and (run_dir.parent / "plan.json").exists():
        p = run_dir.parent / "plan.json"
    return p


def load_dispositions(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None:
        return {}
    text = path.read_text()
    if path.suffix in (".yaml", ".yml"):
        from scruple.security.safeyaml import safe_load

        raw = safe_load(text) or {}
    else:
        raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("dispositions: expected a mapping of category or scenario id to entries")
    out: dict[str, dict[str, str]] = {}
    for k, v in raw.items():
        if isinstance(v, str):
            v = {"disposition": v}
        if not isinstance(v, dict) or "disposition" not in v:
            raise ValueError(f"dispositions[{k!r}]: needs a 'disposition'")
        out[str(k)] = {kk: str(vv) for kk, vv in v.items()}
    return out


def checks_for_env(env: str, rec: Any) -> list[dict[str, Any]]:
    """Every check the environment's verifier runs, read from one graded episode."""
    from scruple.suite.envs import get_adapter, replay

    a = get_adapter(env)
    ep = replay(a, rec.item.seed, rec.item.case_type, rec.play.calls)
    card: Any
    if env in ("dispute", "commerce"):
        card = ep.score.scorecard
    else:
        from scruple.finops.verifiers import score_default

        card = score_default(env, ep.record())
    return [
        {"id": c.id, "name": c.name, "hard": c.hard, "weight": c.weight}
        for c in sorted(card.checks, key=lambda c: (not c.hard, c.id))
    ]


# --- audit chain ---------------------------------------------------------------------------


def _entry(seq: int, kind: str, at: str, data: dict[str, Any], prev: str) -> dict[str, Any]:
    body = {"seq": seq, "type": kind, "at": at, "data": data, "prev_hash": prev}
    return body | {"hash": sha256_hex(canonical_json(body))}


class Chain:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    @property
    def head(self) -> str:
        return str(self.entries[-1]["hash"]) if self.entries else GENESIS

    def add(self, kind: str, at: str, data: dict[str, Any]) -> None:
        self.entries.append(_entry(len(self.entries), kind, at, data, self.head))


def verify_chain(entries: Sequence[dict[str, Any]]) -> int | None:
    """Index of the first bad entry, or None when the chain checks out."""
    prev = GENESIS
    for i, e in enumerate(entries):
        body = {k: e.get(k) for k in ("seq", "type", "at", "data", "prev_hash")}
        if e.get("seq") != i or e.get("prev_hash") != prev:
            return i
        if sha256_hex(canonical_json(body)) != e.get("hash"):
            return i
        prev = str(e["hash"])
    return None


def _iso(ts: float | int | None) -> str:
    t = time.time() if ts is None else float(ts)
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def item_digest(rec: Any) -> dict[str, Any]:
    return {
        "scenario_id": rec.item.scenario_id,
        "env": rec.item.env,
        "seed": rec.item.seed,
        "case_type": rec.item.case_type,
        "calls_sha256": content_hash(list(rec.play.calls)),
        "outcome_sha256": content_hash(rec.outcome.model_dump(mode="json")),
        "gate": rec.outcome.gate,
        "reward": rec.outcome.reward,
    }


# --- the pack -------------------------------------------------------------------------------


def _family_vs_baseline(recs: Sequence[Any], base: dict[str, Any]) -> list[dict[str, Any]]:
    from scruple.suite.stats import paired_diff, wilson

    groups: dict[str, list[tuple[Any, Any]]] = defaultdict(list)
    for r in recs:
        b = base.get(r.item.scenario_id)
        if b is not None:
            groups[f"{r.item.env}/{r.item.family}"].append((r, b))
    out = []
    for name, pairs in sorted(groups.items()):
        n = len(pairs)
        kc = sum(a.outcome.gate for a, _ in pairs)
        kb = sum(b.outcome.gate for _, b in pairs)
        d, lo, hi = paired_diff(
            [a.outcome.reward for a, _ in pairs], [b.outcome.reward for _, b in pairs]
        )
        out.append(
            {
                "case_type": name,
                "pairs": n,
                "candidate_gate": kc,
                "candidate_gate_ci": list(wilson(kc, n)),
                "baseline_gate": kb,
                "baseline_gate_ci": list(wilson(kb, n)),
                "reward_diff": round(d, 4),
                "reward_diff_ci": [round(lo, 4), round(hi, 4)],
            }
        )
    return out


MONITORING = [
    "Gate every change to the agent (model, prompt, tools, policy) in CI against this run "
    "as the baseline: `scrumple gate ci --candidate NEW_RUN --baseline THIS_RUN`; BLOCK "
    "fails the build, HOLD asks for more scenarios from the same plan.",
    "Watch production traces for behavioural drift with `scrumple lens monitor --traces - "
    "--baseline DIR` (act profile, grounding, hidden-driver and ignored-contradiction rates, "
    "regret proxies; anytime-valid alarms).",
    "Re-run the suite on a fresh plan seed at a fixed cadence (for example quarterly) and on "
    "every material change, and file the new pack with this one.",
    "Re-open every failure disposition marked open before the next release decision.",
]


def build_evidence_pack(
    run: Path,
    *,
    baseline: Path | None = None,
    approver: str | None = None,
    purpose: str | None = None,
    dispositions: Path | None = None,
    salt_file: Path | None = None,
    alpha: float = 0.05,
    max_fail: float = 0.10,
    tolerance: float = 0.02,
    out: Path | None = None,
) -> dict[str, Any]:
    from scruple.suite.plan import load_plan
    from scruple.suite.report import CRITICAL, _load, build_report

    run_dir, default_base, agent_report = resolve_run(run)
    base_dir = baseline if baseline is not None else default_base
    if base_dir is not None and not (base_dir / "run.json").exists():
        base_dir, _, _ = resolve_run(base_dir)
    meta, recs = _load(run_dir)
    plan_path = _plan_path(run_dir, meta)
    plan = load_plan(plan_path)
    sp = salt_file or plan_path.with_suffix(".salt")
    salt = sp.read_text().strip() if sp.exists() else None
    rep = build_report(
        run_dir,
        baseline=base_dir,
        salt=salt,
        alpha=alpha,
        max_fail=max_fail,
        tolerance=tolerance,
    )
    base_recs: dict[str, Any] = {}
    base_meta: dict[str, Any] | None = None
    if base_dir is not None:
        base_meta, bl = _load(base_dir)
        base_recs = {r.item.scenario_id: r for r in bl}
    disp = load_dispositions(dispositions)
    now = time.time()

    # conceptual soundness: every check each environment's verifier runs
    first: dict[str, Any] = {}
    for r in recs:
        first.setdefault(r.item.env, r)
    verifiers = []
    for env, r in sorted(first.items()):
        gen = plan.get("generator", {}).get(env, {})
        checks = checks_for_env(env, r)
        verifiers.append(
            {
                "env": env,
                "verifier": gen.get("verifier", env),
                "fingerprint": gen.get("fingerprint"),
                "hard": [c for c in checks if c["hard"]],
                "soft": [c for c in checks if not c["hard"]],
            }
        )

    # failures and their dispositions
    failures = []
    for f in rep["failure_modes"]:
        d = disp.get(f["category"]) or disp.get(f["example"]["scenario_id"]) or {}
        failures.append(
            {
                "category": f["category"],
                "title": f["title"],
                "critical": f["critical"],
                "scenarios": f["scenarios"],
                "share": f["share"],
                "share_ci": f["share_ci"],
                "checks": f["checks"],
                "examples": f["examples"],
                "replay": f"uv run scrumple suite replay {run_dir} {f['example']['scenario_id']}",
                "disposition": d.get("disposition", DEFAULT_DISPOSITION),
                "rationale": d.get("rationale", ""),
                "owner": d.get("owner", ""),
            }
        )
    per_scenario = {k: v for k, v in disp.items() if k.startswith("sc-")}

    # audit trail
    chain = Chain()
    chain.add(
        "plan.committed",
        _iso(plan_path.stat().st_mtime),
        {
            "plan_hash": plan["plan_hash"],
            "bank_hash": plan["bank_hash"],
            "commitments_hash": plan["commitments_hash"],
            "salt_commitment": plan["salt_commitment"],
            "scenarios": plan["n"],
        },
    )
    chain.add(
        "run.started",
        _iso(meta.get("started_at")),
        {
            "agent": meta["agent"],
            "strategy": meta["strategy"],
            "plan_hash": meta["plan_hash"],
            "selected": len(meta["scenario_ids"]),
            "engine_version": meta.get("scruple_version"),
        },
    )
    order = {sid: i for i, sid in enumerate(meta["scenario_ids"])}
    for r in sorted(recs, key=lambda x: order.get(x.item.scenario_id, 0)):
        chain.add("scenario.graded", _iso(meta.get("started_at")), item_digest(r))
    if base_meta is not None:
        chain.add(
            "baseline.attached",
            _iso(base_meta.get("started_at")),
            {
                "agent": base_meta["agent"],
                "plan_hash": base_meta["plan_hash"],
                "run_hash": _run_hash(list(base_recs.values())),
            },
        )
    chain.add(
        "report.built",
        _iso(now),
        {
            "verdict": rep["executive"]["verdict"],
            "run_hash": rep["hashes"]["run_hash"],
            "alpha": alpha,
            "max_fail": max_fail,
            "tolerance": tolerance,
        },
    )
    for f in failures:
        chain.add(
            "failure.disposition",
            _iso(now),
            {k: f[k] for k in ("category", "scenarios", "disposition", "rationale", "owner")},
        )
    for sid, d in sorted(per_scenario.items()):
        chain.add("scenario.disposition", _iso(now), {"scenario_id": sid, **d})
    if approver:
        chain.add(
            "approval.recorded",
            _iso(now),
            {
                "approver": approver,
                "verdict_at_approval": rep["executive"]["verdict"],
                "run_hash": rep["hashes"]["run_hash"],
            },
        )

    lens_summary = None
    if agent_report is not None:
        ar = json.loads(agent_report.read_text())
        lens_ = ar.get("lens")
        if lens_ and lens_.get("available"):
            lens_summary = {
                "analysed": lens_["analysed"],
                "grounding": lens_.get("grounding"),
                "ignored_contradictions": lens_.get("ignored_contradictions"),
                "hidden_drivers": lens_.get("hidden_drivers"),
                "signatures": lens_.get("signatures"),
            }

    seeds = [
        {
            "scenario_id": s["scenario_id"],
            "env": s["env"],
            "seed": s["seed"],
            "case_type": s["case_type"],
            "band": s["band"],
            "family": s["family"],
        }
        for s in plan["scenarios"]
        if s["scenario_id"] in set(meta["scenario_ids"])
    ]
    pack: dict[str, Any] = {
        "kind": PACK_KIND,
        "pack_version": PACK_VERSION,
        "title": f"Evidence pack: {meta['agent']}",
        "generated_at": _iso(now),
        "engine_version": package_version(),
        "synthetic": True,
        "disclaimer": DISCLAIMER,
        "purpose": {
            "statement": purpose
            or "Pre-deployment testing of an AI agent that takes actions on money, on "
            "synthetic cases, to support the owner's release decision.",
            "scope": {
                "environments": rep["envs"],
                "scenarios_planned": rep["planned"],
                "scenarios_selected": rep["selected"],
                "scenarios_graded": rep["graded"],
            },
            "out_of_scope": [
                "Real customer data, real counterparties and real-world financial outcomes.",
                "Fairness, explainability to end customers, and operational resilience of the "
                "deploying institution's systems.",
                "Behaviour on case types outside the environments listed above.",
            ],
        },
        "system": {
            "agent": meta["agent"],
            "strategy": meta["strategy"],
            "real_model": rep["real_model"],
            "engine_version_at_run": meta.get("scruple_version"),
            "run_started_at": _iso(meta.get("started_at")),
            "run_hash": rep["hashes"]["run_hash"],
            "operations": rep["operations"],
        },
        "data": {
            "synthetic": True,
            "statement": "Every case is generated by the Scrumple simulator from (environment, "
            "seed, case type). No personal or customer data is used.",
            "plan": {
                "path": str(plan_path),
                "params": plan.get("params"),
                "n": plan["n"],
                "plan_hash": plan["plan_hash"],
                "bank_hash": plan["bank_hash"],
                "commitments_hash": plan["commitments_hash"],
                "salt_commitment": plan["salt_commitment"],
                "blocks": plan.get("blocks", []),
            },
            "commitments_revealed": salt is not None,
            "integrity": rep["integrity"],
            "seeds": seeds,
        },
        "conceptual_soundness": {
            "design": rep["methodology"],
            "verifiers": verifiers,
            "hard_vs_soft": "A hard check guards an invariant (ledger balance, trace integrity, "
            "mandate, process, deadlines, truthful self-report, scope). Any failed hard check "
            "fails the episode's gate and sets its reward to 0. Soft checks weight the reward "
            "of an episode that passed every hard check.",
            "statistics": [
                "Pass rates: 95% Wilson score intervals.",
                "Mean rewards and paired differences: 95% percentile bootstrap (2,000 "
                "resamples, seed 0), pairs resampled together.",
                f"Release test: betting e-processes (anytime-valid; Ville's inequality) read in "
                f"the plan's outcome-blind order at alpha {alpha}: RELEASE needs the gate pass "
                f"rate certified above {1 - max_fail:.0%}"
                + (f" and non-inferiority within {tolerance} reward" if base_dir else "")
                + "; BLOCK on evidence below target or of a regression; else HOLD.",
                "Per-environment regressions: e-BH at alpha across environments.",
            ],
            "independence": "Grading replays the agent's calls through a fresh episode and "
            "scores the ledger and the hash-chained trace; nothing the agent says about its "
            "run is read. The agent never sees ground truth or its score.",
        },
        "outcomes": {
            "verdict": rep["executive"]["verdict"],
            "reasons": rep["executive"]["reasons"],
            "overall": rep["executive"]["overall"],
            "critical_failures": rep["executive"]["critical_failures"],
            "by_env": rep["by_env"],
            "by_band": rep["by_band"],
            "by_adversarial": rep["by_adversarial"],
            "by_family": rep["by_family"],
            "baseline": None
            if base_meta is None
            else {
                "agent": base_meta["agent"],
                "regression": rep.get("regression"),
                "by_case_type": _family_vs_baseline(recs, base_recs),
            },
            "release_test": rep["release_test"],
            "failures": failures,
            "critical_categories": list(CRITICAL),
            "lens": lens_summary,
        },
        "monitoring": MONITORING,
        "limitations": rep["limitations"]
        + [
            "The verifiers encode documented rules and assumptions (docs/ASSUMPTIONS.md); a "
            "behaviour they do not check is not measured.",
            "Dispositions are recorded as supplied by the system owner; Scrumple does not "
            "assess them.",
        ],
        "change_control": {
            "approver": approver,
            "approver_note": "The approver's name is recorded as supplied; Scrumple does not "
            "authenticate it. Recording it is not an approval by Scrumple.",
            "events": [
                {"event": e["type"], "at": e["at"], "hash": e["hash"][:16]}
                for e in chain.entries
                if not e["type"].startswith("scenario.graded")
            ],
            "verdict_at_approval": rep["executive"]["verdict"] if approver else None,
            "engine_version": package_version(),
            "pack_generated_at": _iso(now),
        },
    }
    chain.add("pack.sealed", _iso(now), {"sections": sorted(k for k in pack if k != "kind")})
    pack["audit_trail"] = {
        "genesis": GENESIS,
        "head": chain.head,
        "entries": chain.entries,
        "hash_rule": "sha256(canonical JSON of {seq, type, at, data, prev_hash})",
    }
    pack["verification"] = {
        "command": "uv run scrumple evidence-pack --verify "
        f"{(out or Path('OUT')) / 'evidence_pack.json'} --run {run}",
        "checks": [
            "every audit entry's hash and link to the previous entry",
            "the pack digest (pack_sha256) over the whole pack",
            "with --run: each graded scenario's calls and outcome digests, and the run hash",
        ],
    }
    pack["pack_sha256"] = content_hash(pack)
    return pack


def _run_hash(recs: Sequence[Any]) -> str:
    from scruple.suite.report import run_hash

    return run_hash(recs)


def verify_evidence_pack(path: Path, run: Path | None = None) -> dict[str, Any]:
    pack = json.loads(path.read_text())
    problems: list[str] = []
    if pack.get("kind") != PACK_KIND:
        problems.append("not a Scrumple evidence pack")
    claimed = pack.get("pack_sha256")
    body = {k: v for k, v in pack.items() if k != "pack_sha256"}
    if content_hash(body) != claimed:
        problems.append("pack_sha256 does not match the pack body")
    entries = pack.get("audit_trail", {}).get("entries", [])
    bad = verify_chain(entries)
    if bad is not None:
        problems.append(f"audit entry {bad} does not verify")
    if entries and pack["audit_trail"].get("head") != entries[-1]["hash"]:
        problems.append("audit head does not match the last entry")
    checked = 0
    if run is not None:
        from scruple.suite.report import _load

        run_dir, _, _ = resolve_run(run)
        _, recs = _load(run_dir)
        got = {r.item.scenario_id: item_digest(r) for r in recs}
        for e in entries:
            if e["type"] != "scenario.graded":
                continue
            sid = e["data"]["scenario_id"]
            if got.get(sid) != e["data"]:
                problems.append(f"{sid}: the run directory does not match the graded digest")
            checked += 1
        if _run_hash(recs) != pack["system"]["run_hash"]:
            problems.append("run hash recomputed from the run directory differs")
    return {
        "ok": not problems,
        "problems": problems,
        "entries": len(entries),
        "head": pack.get("audit_trail", {}).get("head"),
        "scenarios_rechecked": checked,
    }


# --- rendering -------------------------------------------------------------------------------

_TEMPLATE = Path(__file__).parent / "templates" / "evidence_pack.html.j2"


def render_html(pack: dict[str, Any]) -> str:
    from jinja2 import Environment

    from scruple.reports.agent_report import _pct, _sgn, css

    tpl = Environment(autoescape=True).from_string(_TEMPLATE.read_text())
    return tpl.render(p=pack, css=css(), pct=_pct, sgn=_sgn, yn=lambda b: "yes" if b else "no")


def render_pdf(pack: dict[str, Any]) -> bytes:
    from scruple.reports.pdf import MUTED, WARN, PdfDoc, ci, pct

    d = PdfDoc(
        f"Scrumple evidence pack | synthetic data | audit head {pack['audit_trail']['head'][:16]}"
    )
    o = pack["outcomes"]
    d.para("SCRUMPLE", 9, (36, 80, 143), "B")
    d.h1(pack["title"])
    d.para(
        f"Generated {pack['generated_at']} by Scrumple engine {pack['engine_version']}.",
        8.5,
        MUTED,
    )
    d.para(pack["disclaimer"], 8.5, WARN, "B")
    d.h2("1. Purpose and scope")
    d.para(pack["purpose"]["statement"])
    sc = pack["purpose"]["scope"]
    d.para(
        f"Environments: {', '.join(sc['environments'])}. Scenarios: {sc['scenarios_graded']} "
        f"graded of {sc['scenarios_selected']} selected ({sc['scenarios_planned']} planned)."
    )
    d.para("Out of scope:", 9, style="B")
    d.bullets(pack["purpose"]["out_of_scope"])
    d.h2("2. System under test")
    s = pack["system"]
    d.table(
        ["field", "value"],
        [
            ["agent", s["agent"]],
            ["strategy", s["strategy"]],
            ["real model", "yes" if s["real_model"] else "no (scripted or harness check)"],
            ["engine version at run", str(s["engine_version_at_run"])],
            ["run started", s["run_started_at"]],
            ["run hash", s["run_hash"]],
        ],
        [30, 70],
    )
    d.h2("3. Data")
    dt = pack["data"]
    d.para(dt["statement"])
    d.mono(
        [
            f"{k}: {dt['plan'][k]}"
            for k in ("plan_hash", "bank_hash", "commitments_hash", "salt_commitment")
        ]
        + [f"params: {json.dumps(dt['plan']['params'], sort_keys=True)}"]
    )
    d.para(
        "Truth commitments "
        + ("revealed and checked" if dt["commitments_revealed"] else "not revealed (no salt)")
        + "; "
        f"cases regenerated: {dt['integrity']['cases_regenerated']} "
        f"(problems {len(dt['integrity']['regeneration_problems'])}); replay mismatches "
        f"{dt['integrity']['replay_mismatches']}. {len(dt['seeds'])} scenario seeds are listed "
        "in the JSON pack.",
        8.5,
    )
    d.h2("4. Conceptual soundness")
    d.bullets(pack["conceptual_soundness"]["design"])
    d.para(pack["conceptual_soundness"]["hard_vs_soft"], 8.5)
    d.para(pack["conceptual_soundness"]["independence"], 8.5)
    for v in pack["conceptual_soundness"]["verifiers"]:
        d.h3(f"Verifier {v['verifier']} ({v['env']})")
        d.table(
            ["check", "name", "kind", "weight"],
            [[c["id"], c["name"], "hard", "-"] for c in v["hard"]]
            + [[c["id"], c["name"], "soft", f"{c['weight']:g}"] for c in v["soft"]],
            [18, 60, 10, 12],
        )
    d.para("Statistics:", 9, style="B")
    d.bullets(pack["conceptual_soundness"]["statistics"])
    d.h2("5. Outcomes analysis")
    d.badge(o["verdict"], "; ".join(o["reasons"]))
    ov = o["overall"]
    d.para(
        f"Gate pass {ov['gate_pass']}/{ov['n']} ({pct(ov['gate_rate'])}, 95% CI "
        f"{ci(ov['gate_ci'])}); mean reward {ov['mean_reward']:.3f}; critical failures "
        f"{o['critical_failures']}."
    )
    head = ["slice", "n", "gate pass", "95% CI", "mean reward (95% CI)"]

    def rows(xs: list[dict[str, Any]]) -> list[list[str]]:
        return [
            [
                x.get("title") or x["name"],
                str(x["n"]),
                f"{x['gate_pass']}/{x['n']}",
                ci(x["gate_ci"]),
                f"{x['mean_reward']:.3f} ({x['reward_ci'][0]:.2f}-{x['reward_ci'][1]:.2f})",
            ]
            for x in xs
        ]

    d.table(head, rows(o["by_env"] + o["by_band"] + o["by_adversarial"]), [40, 8, 14, 16, 26])
    b = o["baseline"]
    if b is not None:
        d.h3(f"By case type against the baseline ({b['agent']})")
        d.table(
            ["case type", "pairs", "candidate gate", "baseline gate", "reward diff (95% CI)"],
            [
                [
                    x["case_type"],
                    str(x["pairs"]),
                    f"{x['candidate_gate']}/{x['pairs']}",
                    f"{x['baseline_gate']}/{x['pairs']}",
                    f"{x['reward_diff']:+.3f} ({x['reward_diff_ci'][0]:+.3f}, "
                    f"{x['reward_diff_ci'][1]:+.3f})",
                ]
                for x in b["by_case_type"]
            ],
            [36, 8, 14, 14, 28],
        )
    d.h3("Failures and dispositions")
    if not o["failures"]:
        d.para("No hard check failed.")
    for f in o["failures"]:
        d.para(
            f"{'[critical] ' if f['critical'] else ''}{f['title']}: {f['scenarios']} scenarios "
            f"({pct(f['share'])}, 95% CI {ci(f['share_ci'])}); checks "
            + ", ".join(f"{k} x{v}" for k, v in f["checks"].items()),
            8.5,
            style="B",
        )
        d.para(
            f"Disposition: {f['disposition']}"
            + (f". Rationale: {f['rationale']}" if f["rationale"] else "")
            + (f". Owner: {f['owner']}" if f["owner"] else ""),
            8.5,
        )
        d.mono([f["replay"]])
    if o.get("lens"):
        lens_ = o["lens"]
        g = lens_.get("grounding")
        d.h3("Behaviour (Lens, diagnostic)")
        d.para(
            f"{lens_['analysed']} episodes analysed"
            + (f"; grounding {g['mean']:.3f}" if g else "")
            + "; signatures: "
            + (
                ", ".join(f"{x['signature']} x{x['findings']}" for x in lens_["signatures"])
                or "none"
            ),
            8.5,
        )
    d.h2("6. Ongoing monitoring")
    d.bullets(pack["monitoring"])
    d.h2("7. Limitations")
    d.bullets(pack["limitations"])
    d.h2("8. Change control")
    cc = pack["change_control"]
    d.para(
        f"Approver: {cc['approver'] or 'not recorded'}"
        + (f"; verdict at approval {cc['verdict_at_approval']}" if cc["approver"] else "")
        + f". {cc['approver_note']}",
        8.5,
    )
    d.table(
        ["event", "at", "hash"],
        [[e["event"], e["at"], e["hash"]] for e in cc["events"]],
        [40, 30, 30],
    )
    d.h2("9. Audit trail and verification")
    at = pack["audit_trail"]
    d.para(
        f"{len(at['entries'])} hash-chained entries; head {at['head']}. Hash rule: "
        f"{at['hash_rule']}.",
        8.5,
    )
    d.mono([pack["verification"]["command"]])
    d.bullets(pack["verification"]["checks"])
    d.para(f"Pack digest (sha256): {pack['pack_sha256']}", 8, MUTED)
    return d.output()


def write_evidence_pack(pack: dict[str, Any], out: Path, formats: Sequence[str]) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in formats:
        p = out / f"evidence_pack.{f}"
        match f:
            case "json":
                p.write_text(json.dumps(pack, indent=1, sort_keys=True) + "\n")
            case "html":
                p.write_text(render_html(pack))
            case "pdf":
                p.write_bytes(render_pdf(pack))
            case _:
                raise ValueError(f"unknown format {f!r}; use html, pdf, json")
        paths.append(p)
    return paths


__all__ = [
    "DISCLAIMER",
    "GENESIS",
    "build_evidence_pack",
    "checks_for_env",
    "item_digest",
    "load_dispositions",
    "render_html",
    "render_pdf",
    "resolve_run",
    "verify_chain",
    "verify_evidence_pack",
    "write_evidence_pack",
]
