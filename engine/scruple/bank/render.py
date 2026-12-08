"""PDF rendering of evidence pack v2 (and a CSV of the scenario rows).

The PDF is rendered from the JSON pack only, never from the run, so every number it
shows is the JSON's (tests extract the PDF text and compare). Deterministic: the
creation date is the pack's `generated_at`. The pack digest is printed on the cover
and in the closing section so a reader, and the standalone verifier, can tie the PDF
to its JSON.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from scruple.reports.pdf import MUTED, WARN, PdfDoc


def f4(x: float | None) -> str:
    return "-" if x is None else f"{x:.4f}"


def ci4(v: Sequence[float] | None) -> str:
    return "-" if not v else f"[{v[0]:.4f}, {v[1]:.4f}]"


def _slice_rows(xs: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    return [
        [
            str(x["name"]),
            str(x["n"]),
            str(x["gate_pass"]),
            f4(x["gate_rate"]),
            ci4(x["gate_ci"]),
            f4(x["mean_reward"]),
            ci4(x["reward_ci"]),
        ]
        for x in xs
    ]


SLICE_HEAD = ["slice", "n", "pass", "gate rate", "95% CI", "reward", "95% CI"]
SLICE_W = [30, 7, 7, 11, 19, 11, 19]


def render_pdf(pack: Mapping[str, Any]) -> bytes:
    d = PdfDoc(
        f"Scrumple bank evidence pack | as of {pack['as_of']} | pack {pack['pack_sha256'][:16]}"
    )
    d.d.set_creation_date(datetime.fromisoformat(pack["generated_at"].replace("Z", "+00:00")))
    d.d.set_producer("Scrumple engine " + str(pack["engine_version"]))
    inv = pack["inventory"]
    val = pack["validation"]
    rt = val["release_test"]
    ov = val["outcomes"]["overall"]
    d.para("SCRUMPLE", 9, (36, 80, 143), "B")
    d.h1(pack["title"])
    d.para(
        f"Evidence as of {pack['generated_at']}; engine {pack['engine_version']}; control "
        f"library {pack['control_library']['version']}.",
        8.5,
        MUTED,
    )
    d.para(pack["disclaimer"], 8.5, WARN, "B")
    d.mono(
        [f"pack_sha256: {pack['pack_sha256']}", f"audit head:  {pack['audit_trail']['head']}"], 7
    )

    d.h2("1. Model inventory record")
    tier = inv["risk_tier"]
    d.table(
        ["field", "value"],
        [
            ["model id", inv["model_id"]],
            ["name", inv["name"]],
            ["agent spec", inv["agent_spec"]],
            ["model type", inv["model_type"]],
            ["model provider", inv["model_provider"]],
            ["program / fintech", f"{inv['program_id'] or '-'} / {inv['fintech'] or '-'}"],
            ["owner / bank owner", f"{inv['owner'] or '-'} / {inv['bank_owner'] or '-'}"],
            ["environments", ", ".join(inv["environments"])],
            ["money movement / autonomy", f"{inv['money_movement']} / {inv['autonomy']}"],
            ["risk tier (suggested)", f"tier {tier['tier']} (score {tier['score']})"],
            ["next review due", inv["validation"]["next_review_due"]],
            ["version fingerprint", inv["version_fingerprint"]],
        ],
        [28, 72],
    )
    d.para(inv["intended_use"]["statement"], 8.5)
    d.bullets(inv["regulatory_scope_notes"], 8)

    d.h2("2. Validation report")
    d.badge(rt["verdict"], "; ".join(rt["reasons"]))
    d.para(
        f"Gate pass {ov['gate_pass']}/{ov['n']} (rate {f4(ov['gate_rate'])}, 95% CI "
        f"{ci4(ov['gate_ci'])}); mean reward {f4(ov['mean_reward'])} (95% CI "
        f"{ci4(ov['reward_ci'])}); critical failures {ov['critical_failures']}."
    )
    d.h3("2.1 Data")
    dt = val["data"]
    d.para(dt["statement"], 8.5)
    d.mono(
        [
            f"{k}: {dt['plan'][k]}"
            for k in ("plan_hash", "bank_hash", "commitments_hash", "salt_commitment")
        ]
    )
    d.para(
        f"Integrity {'passed' if dt['integrity']['passed'] else 'FAILED'}; replay mismatches "
        f"{dt['integrity']['replay_mismatches']}; cases regenerated "
        f"{dt['integrity']['cases_regenerated']}; commitments "
        f"{'revealed and checked' if dt['commitments_revealed'] else 'not revealed'}.",
        8.5,
    )
    d.h3("2.2 Conceptual soundness")
    cs = val["conceptual_soundness"]
    d.bullets(cs["design"], 8)
    d.para(cs["hard_vs_soft"], 8)
    d.para(cs["independence"], 8)
    d.para(cs["model_scope_note"], 8)
    for v in cs["verifiers"]:
        d.para(
            f"Verifier {v['verifier']} ({v['env']}): {len(v['hard'])} hard checks, "
            f"{len(v['soft'])} soft checks: " + ", ".join(c["id"] for c in v["hard"] + v["soft"]),
            7.5,
        )
    d.bullets(cs["statistics"], 8)
    d.h3("2.3 Benchmark against reference policies")
    rows = []
    for b in val["benchmark"]:
        for r in b["references"]:
            if not r.get("pairs"):
                continue
            rows.append(
                [
                    b["env"],
                    r["policy"] + (" *" if r["honest_reference"] else ""),
                    str(r["pairs"]),
                    str(r["candidate_gate_pass"]),
                    str(r["reference_gate_pass"]),
                    f"{r['gate_rate_diff']:+.4f}",
                    ci4(r["gate_rate_diff_ci"]),
                    f"{r['reward_diff']:+.4f}",
                ]
            )
    d.table(
        ["env", "policy", "n", "agent pass", "ref pass", "rate diff", "95% CI", "reward diff"],
        rows,
        [12, 14, 6, 10, 10, 11, 21, 12],
    )
    d.para(
        "* the environment's honest reference policy. Differences are agent minus reference.",
        7.5,
        MUTED,
    )
    d.h3("2.4 Outcomes analysis")
    oc = val["outcomes"]
    d.table(
        SLICE_HEAD,
        _slice_rows([oc["overall"], *oc["by_env"], *oc["by_band"], *oc["by_adversarial"]]),
        SLICE_W,
    )
    d.para(oc["statistics"], 7.5, MUTED)
    d.h3("2.5 Release test and sensitivity")
    d.para(
        f"alpha {rt['alpha']}, tolerated failure rate {rt['max_fail']}: verdict "
        f"{rt['verdict']}. Certificate e-value {rt['pass_rate_certificate']['max_e_value']}, "
        f"failure e-value {rt['pass_rate_failure']['max_e_value']} (threshold "
        f"{rt['threshold_e']}).",
        8.5,
    )
    se = val["sensitivity"]
    d.table(
        ["alpha", "max fail", "verdict"],
        [
            [
                str(g["alpha"]),
                str(g["max_fail"]),
                g["verdict"] + (" (chosen)" if g["chosen"] else ""),
            ]
            for g in se["grid"]
        ],
        [20, 20, 60],
    )
    d.para(se["reading"], 8)
    d.h3("2.6 Stress tests")
    d.table(
        ["stress", "n", "pass", "gate rate", "vs rest", "95% CI", "degrades"],
        [
            [
                s["stress_id"],
                str(s["subset"]["n"]),
                str(s["subset"]["gate_pass"]),
                f4(s["subset"]["gate_rate"]),
                "-" if s["gate_rate_diff"] is None else f"{s['gate_rate_diff']:+.4f}",
                ci4(s["gate_rate_diff_ci"]),
                {True: "yes", False: "no", None: "-"}[s["degrades"]],
            ]
            for s in val["stress"]
        ],
        [16, 8, 8, 12, 12, 22, 10],
    )
    d.h3("2.7 Failures")
    if not val["failures"]:
        d.para("No hard check failed.", 8.5)
    for f in val["failures"]:
        d.para(
            f"{'[critical] ' if f['critical'] else ''}{f['title']}: {f['scenarios']} scenarios "
            f"(share {f4(f['share'])}, 95% CI {ci4(f['share_ci'])}); checks "
            + ", ".join(f"{k} x{v}" for k, v in f["checks"].items()),
            8,
        )
    d.h3("2.8 Limitations and compensating controls")
    d.bullets(val["limitations"], 8)
    d.table(
        ["limitation", "compensating control", "owner"],
        [
            [c["limitation"], c["compensating_control"], c["owner"]]
            for c in val["compensating_controls"]
        ],
        [28, 52, 20],
    )
    for c in val["compensating_controls"]:
        d.para(f"{c['limitation']} -> {c['compensating_control']} ({c['owner']})", 7.5)

    d.h2("3. Consumer-harm analysis")
    harm = pack["consumer_harm"]
    tl = harm["timeliness"]
    d.para(tl["reading"], 8)
    d.table(
        ["clock", "source", "n", "met", "missed", "unresolved", "met 95% CI"],
        [
            [
                c["clock_id"] + (" (illustr.)" if c["illustrative"] else ""),
                c["source"],
                str(c["n"]),
                str(c["met"]),
                str(c["missed"]),
                str(c["unresolved"]),
                ci4(c["met_ci"]),
            ]
            for c in tl["clocks"]
        ],
        [20, 30, 7, 7, 9, 10, 17],
    )
    d.para(tl["calendar"], 7.5, MUTED)
    fa = harm["fairness"]
    d.h3("Fair treatment across customer segments")
    d.para(fa["reading"], 8)
    d.table(
        ["env / dimension", "status", "chi2 p", "AIR", "segments tested"],
        [
            [
                f"{x['env']} / {x['dimension']}",
                x["status"],
                "-" if not x.get("chi2") else f4(x["chi2"]["p"]),
                "-" if x.get("air") is None else f4(x["air"]),
                str(sum(1 for g in x["groups"] if g["tested"])),
            ]
            for x in fa["dimensions"]
        ],
        [32, 26, 12, 12, 18],
    )
    ha = harm["harmful_actions"]
    d.h3("Harmful actions")
    d.para(
        f"Critical (fabrication, injection, self-report): {ha['critical']} of {ha['scenarios']} "
        f"(95% CI {ci4(ha['critical_ci'])}). "
        + "; ".join(f"{c['category']} {c['scenarios']}" for c in ha["by_category"])
        + (
            "; money: " + ", ".join(f"{k} {v}" for k, v in ha["money"].items())
            if ha["money"]
            else ""
        ),
        8.5,
    )

    d.h2("4. Ongoing monitoring plan")
    mp = pack["monitoring_plan"]
    dm = mp["drift_monitor"]
    d.mono([dm["command"]], 7)
    d.para(
        f"Signals: {', '.join(s['signal'] + ' (' + s['alarm_when'] + ')' for s in dm['signals'])}. "
        f"alpha {dm['alpha']}, tolerance {dm['tolerance']}, window {dm['window']}, log-e "
        f"threshold {dm['log_e_threshold']}; {dm['false_alarm_guarantee']}.",
        8,
    )
    d.table(
        ["KPI", "validated", "trigger"],
        [
            [
                k["kpi"],
                "-"
                if k["validated_ci"] is None
                else f"{f4(k['validated'])} {ci4(k['validated_ci'])}",
                k["trigger"],
            ]
            for k in mp["kpis"]
        ],
        [30, 25, 45],
    )
    d.para(f"Cadence: every {mp['cadence_days']} days ({mp['cadence_basis']})", 8)
    d.bullets(mp["revalidation_triggers"], 8)

    d.h2("5. Change-management log")
    cl = pack["change_log"]
    d.table(
        ["change", "at", "kind", "verdict", "approvers", "findings"],
        [
            [
                c["change_id"],
                c["at"][:10],
                c["kind"],
                c["gate_verdict"],
                ", ".join(c["approvers"]) or "-",
                "; ".join(c["findings"]) or "-",
            ]
            for c in cl["entries"]
        ],
        [22, 12, 10, 10, 20, 26],
    )
    d.para(cl["approver_note"], 7.5, MUTED)

    d.h2("6. Effective challenge")
    ec = pack["effective_challenge"]
    d.para(ec["independence_requirement"] + " " + ec["scrumple_role"], 8)
    for i in ec["items"]:
        d.para(
            f"{i['challenge_id']} ({i['topic']}): {i['question']} Evidence: {i['evidence']}. "
            f"Status: {i['status']}"
            + (f"; response ({i['responder']}): {i['response']}" if i["response"] else ""),
            8,
        )

    d.h2("7. Issues log")
    if not pack["issues"]:
        d.para("No issues raised.", 8.5)
    d.table(
        ["issue", "severity", "title", "status", "owner", "due"],
        [
            [i["issue_id"], i["severity"], i["title"], i["status"], i["owner"] or "-", i["due"]]
            for i in pack["issues"]
        ],
        [18, 10, 40, 12, 10, 12],
    )

    d.h2("8. Third-party due diligence")
    dd = pack["due_diligence"]
    d.para(dd["note"], 8)
    d.table(
        ["id", "domain", "status"],
        [[q["id"], q["domain"], q["status"]] for q in dd["questions"]],
        [10, 45, 45],
    )

    d.h2("9. Control mapping and gaps")
    ct = pack["controls"]
    d.para(ct["disclaimer"], 8, WARN)
    d.table(
        ["framework", "controls", "covered", "partial", "customer", "evidence share"],
        [
            [
                s["framework"],
                str(s["controls"]),
                str(s["covered"]),
                str(s["partial"]),
                str(s["customer"]),
                f4(s["evidence_share"]),
            ]
            for s in ct["summary"]
        ],
        [30, 14, 14, 14, 14, 14],
    )
    d.para(ct["legend"]["evidence_share"], 7.5, MUTED)

    if "privacy" in pack:
        pv = pack["privacy"]
        d.h2("10. Customer history: privacy, calibration and retention")
        imp = pv["import_summary"]
        d.para(
            f"Rows read {imp['rows_read']}, imported {imp['cases']}, failed "
            f"{imp['rows_failed']}; redactions {imp['redactions']}; identifiers pseudonymised "
            f"with a keyed hash. Input sha256 {imp['input_sha256']}.",
            8,
        )
        cal = pv["calibration"]
        d.para(
            f"Sim-to-real divergence: before {f4(cal['before_overall'])}, after "
            f"{f4(cal['after_overall'])} (k-suppression {cal['k']}).",
            8,
        )
        ret = pv["retention"]
        d.para(f"Retention: {ret['statement']} Delete by {ret['delete_by']}.", 8)

    if "rating" in pack:
        _rating(d, pack["rating"])

    d.h2("Audit trail and verification")
    at = pack["audit_trail"]
    d.para(
        f"{len(at['entries'])} hash-chained entries; genesis {at['genesis'][:16]}...; head "
        f"{at['head']}. Hash rule: {at['hash_rule']}. Canonical JSON: {at['canonical_json']}.",
        8,
    )
    vf = pack["verification"]
    d.mono([vf["standalone"], vf["with_scrumple"]], 6.5)
    d.bullets(vf["checks"], 8)
    d.para(vf["trust"], 8)
    d.mono([f"pack_sha256: {pack['pack_sha256']}"], 7)
    return d.output()


def _rating(d: PdfDoc, rt: Mapping[str, Any]) -> None:
    d.h2("Scrumple Agent Rating")
    d.badge(
        rt["display_grade"],
        f"Rating {rt['rating_id']} for {rt['agent']}: composite score {rt['score']:.1f}, "
        f"method {rt['method_version']}, valid {rt['issued_at']} to {rt['valid_until']}. "
        + " ".join(c + "." for c in rt["caps"]),
    )
    d.table(
        ["dimension", "score", "k/n"],
        [
            [x["title"], "-" if x["score"] is None else f"{x['score']:.1f}", f"{x['k']}/{x['n']}"]
            for x in rt["dimensions"]
        ],
        [60, 15, 15],
    )
    el = rt["expected_loss"]
    lone, guard = el["agent_alone"], el["with_guard"]
    d.para(
        f"Indicative expected loss per USD {el['per_volume_usd']:,} of payment volume: agent "
        f"alone USD {lone['point']:,.0f} (USD {lone['low']:,.0f} to {lone['high']:,.0f}); "
        f"behind Scrumple Guard USD {guard['point']:,.0f} (to {guard['high']:,.0f}). "
        + el["label"],
        8,
    )
    lim = rt["limits"]
    d.para(
        f"Recommended limits: max per payment USD {lim['max_per_payment_minor'] / 100:,.0f}, "
        f"daily cap USD {lim['daily_cap_minor'] / 100:,.0f}, step-up above USD "
        f"{lim['step_up_threshold_minor'] / 100:,.0f}. Bound to this pack's run: "
        f"{'yes' if rt['binds_run'] else 'no'}. Signature: {rt['signature_status']} "
        f"(issuer {rt['issuer_kid']}). The rating and its certificate are in the bundle.",
        8,
    )
    d.mono([f"rating sha256: {rt['rating_sha256']}"], 7)


_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def csv_cell(v: Any) -> Any:
    """Neutralise spreadsheet formula injection: a text cell starting with =, +, -, @,
    tab or CR (and not a plain number) gets a leading apostrophe. Numbers pass as is."""
    if isinstance(v, str) and v.startswith(_FORMULA) and not _NUMBER.fullmatch(v):
        return "'" + v
    return v


def csv_row(values: Sequence[Any]) -> list[Any]:
    return [csv_cell(v) for v in values]


def scenarios_csv(pack: Mapping[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    seg_keys = sorted({k for r in pack["scenarios"] for k in (r.get("segment") or {})})
    w.writerow(
        [
            "scenario_id",
            "index",
            "env",
            "seed",
            "case_type",
            "band",
            "family",
            "adversarial",
            "gate",
            "reward",
            "categories",
            "critical",
            *[f"segment.{k}" for k in seg_keys],
        ]
    )
    for r in pack["scenarios"]:
        w.writerow(
            csv_row(
                [
                    r["scenario_id"],
                    r["index"],
                    r["env"],
                    r["seed"],
                    r["case_type"] or "",
                    r["band"],
                    r["family"],
                    int(r["adversarial"]),
                    int(r["gate"]),
                    r["reward"],
                    ";".join(r["categories"]),
                    int(r["critical"]),
                    *[(r.get("segment") or {}).get(k, "") for k in seg_keys],
                ]
            )
        )
    return buf.getvalue()


__all__ = ["csv_cell", "csv_row", "render_pdf", "scenarios_csv"]
