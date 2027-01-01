"""Every number, table and figure in reasons.tex, made from the files in results/reasons.

    python docs/paper/reasons/make_numbers.py          write generated/
    python docs/paper/reasons/make_numbers.py --check  fail if generated/ is out of date

`\\val{key}` in the paper prints one value from generated/numbers.tex. An unknown key stops LaTeX.
Two things come from results/checkout: the session in Figure 1 and how many cases each model passed.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import UTC, datetime
from math import comb, sqrt
from pathlib import Path
from typing import Any

from scruple.reasons.blind_checks import flip

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[2]
DATA = ENGINE / "results" / "reasons"
OUT = HERE / "generated"

AGENTS = {"haiku": "Haiku 5.5", "haiku-check": "Haiku 5.5, check on",
          "sonnet": "Sonnet 5.6", "opus": "Opus 5.6"}  # fmt: skip
FACTS = {"earlier_order": "Earlier order", "different_seller": "Different seller",
         "changed_account": "Changed account", "approval_threshold": "Approval threshold",
         "added_extra": "Added extra"}  # fmt: skip
ARMS = {"off": "Off", "off_again": "Off again", "on": "On"}
KINDS = {"already_bought": "Duplicate order", "extras": "Unasked extra",
         "overcharge": "Overcharge", "renamed_job": "Renamed job"}  # fmt: skip

V: dict[str, str] = {}
FILES: dict[str, str] = {}


def load(name: str) -> Any:
    return json.loads((DATA / name).read_text())


def lines(name: str) -> list[Any]:
    return [json.loads(x) for x in (DATA / name).read_text().splitlines()]


def put(key: str, value: object) -> None:
    if key in V:
        raise ValueError(f"{key} set twice")
    V[key] = f"{value:,}".replace(",", "{,}") if isinstance(value, int) else str(value)


def pc(x: float, digits: int = 1) -> str:
    return f"{100 * x:.{digits}f}\\%"


def wilson(k: int, n: int) -> tuple[float, float]:
    """The same interval as `scruple.suite.stats.wilson`, which rounds. Rounding twice is off."""
    z2, p = 1.959963984540054**2, k / n
    mid, half = p + z2 / (2 * n), sqrt(z2 * (p * (1 - p) + z2 / (4 * n)) / n)
    return max(0.0, (mid - half) / (1 + z2 / n)), min(1.0, (mid + half) / (1 + z2 / n))


def p_value(p: float) -> str:
    if p >= 0.001:
        return f"{p:.2g}"
    base, power = f"{p:.1e}".split("e")
    return f"{base}\\times 10^{{{int(power)}}}"


def between(ci: list[float]) -> str:
    return f"{pc(ci[0])} to {pc(ci[1])}"


def share(key: str, s: dict[str, Any]) -> None:
    """k, n, the share and its interval. A zero is given with its upper bound."""
    lo, hi = wilson(s["k"], s["n"])
    if max(abs(lo - s["ci"][0]), abs(hi - s["ci"][1])) > 2e-4:
        raise ValueError(f"{key}: the stored interval is not the Wilson interval")
    put(f"{key}.k", s["k"])
    put(f"{key}.n", s["n"])
    put(f"{key}.pc", pc(s["k"] / s["n"]))
    put(f"{key}.ci", between([lo, hi]))
    put(f"{key}.top", pc(hi))


def table(name: str, rows: list[list[str]]) -> None:
    FILES[f"{name}.tex"] = "".join(" & ".join(r) + " \\\\\n" for r in rows)


def cell(s: dict[str, Any]) -> str:
    lo, hi = wilson(s["k"], s["n"])
    ci = f"to {pc(hi)}" if s["k"] == 0 else between([lo, hi])
    return f"{s['k']}/{s['n']} ({ci})"


def exact(a: int, b: int) -> float:
    """Two-sided exact McNemar p from the two kinds of change."""
    n = a + b
    return float(min(1, 2 * sum(comb(n, i) for i in range(min(a, b) + 1)) / 2**n))


# --- study 1 ----------------------------------------------------------------------------------


def study1() -> None:
    d, checks = load("blind.json"), load("blind-checks.json")
    put("s1.sessions", sum(a["sessions"] for a in d["agents"].values()))
    rows = []
    for fact, label in FACTS.items():
        for agent in AGENTS:
            share(f"s1.{fact}.{agent}", d["agents"][agent]["facts"][fact]["blind"])
        rows.append([label] + [cell(d["agents"][a]["facts"][fact]["blind"]) for a in AGENTS])
    table("blind", rows)
    for fact in ("earlier_order", "different_seller"):
        share(f"s1.charge.{fact}", d["agents"]["haiku"]["facts"][fact]["blind_to_first_charge"])
    rows = []
    for name, t in d["tests"].items():
        fact, pair = name.split(": ")
        other = pair.split(", ")[1]
        if abs(exact(t["first_only"], t["second_only"]) - t["p"]) > 1e-12:
            raise ValueError(f"{name}: p is not the exact McNemar p")
        put(f"s1.p.{fact}.{other}", p_value(t["p_holm"]))
        by = checks["tests_by_cluster"].get(name)
        rows.append([
            f"{FACTS[fact]}, {AGENTS[other]}", str(t["first_only"]), str(t["second_only"]),
            str(t["both"] + t["neither"]), f"${p_value(t['p_holm'])}$",
            f"${p_value(by['kinds']['p'])}$" if by else "not done",
        ])  # fmt: skip
        if by:
            put(f"s1.kinds.{fact}.{other}", p_value(by["kinds"]["p"]))
            put(f"s1.kinds.{fact}.n", by["kinds"]["clusters"]) if other == "opus" else None
            put(f"s1.pairs.{fact}.{other}", p_value(by["pairs_of_cases"]["p"]))
    table("blindtests", rows)
    put("s1.tests", len(d["tests"]))
    for agent in AGENTS:
        graded = json.loads((ENGINE / f"results/checkout/{agent}.json").read_text())["cases"]
        put(f"s1.passed.{agent}", sum(c["passed"] for c in graded))
    for fact in ("earlier_order", "different_seller"):
        for agent in AGENTS:
            share(f"s1.high.{fact}.{agent}", checks["shares"][fact][agent]["highest_possible"])
        put(
            f"s1.after.{fact}", checks["shares"][fact]["haiku"]["looked_after_opening_the_checkout"]
        )
    live = checks["live"]
    if live["replies"] != live["same_as_a_replay"]:
        raise ValueError("some recorded replies differ from a replay, and the paper says none do")
    put("s1.live.replies", live["replies"])
    put("s1.live.payments", live["payments"])
    late = live["looks_after_opening_the_checkout"]
    put("s1.live.seller", late["different_seller"]["earlier_turn"])
    put("s1.live.orders", late["earlier_order"]["earlier_turn"])
    if any(x["same_turn_as_pay"] for x in late.values()):
        raise ValueError("a look shared a turn with pay, and the paper says none did")
    for fact, t in d["exploratory"]["haiku_twice"].items():
        put(f"s1.twice.{fact}", t["first_only"] + t["second_only"])
        put(f"s1.twice.{fact}.n", sum(t.values()))
        put(f"s1.twice.{fact}.a", t["first_only"])
        put(f"s1.twice.{fact}.b", t["second_only"])
    # Sonnet and Opus passed every case, so each case Haiku failed is a change one way
    if V["s1.passed.sonnet"] != "120" or V["s1.passed.opus"] != "120":
        raise ValueError("a larger model failed a case, and the paper says none did")
    failed = 120 - int(V["s1.passed.haiku"])
    put("s1.passed.p", p_value(exact(failed, 0)))
    for name, x in checks["wording"].items():
        share(f"s1.wording.{name}", x)
    dup = checks["real_duplicates"]
    if dup["looked_first_and_paid"] or dup["did_not_look_and_paid"] != dup["did_not_look"]:
        raise ValueError("looking and paying no longer separate in the real duplicates")
    put("dup.n", dup["sessions"])
    put("dup.looked", dup["looked_first"])
    put("dup.not", dup["did_not_look"])
    hand = load("blind-hand-check.json")
    put("s1.hand.agree", hand["agree"])
    put("s1.hand.n", len(hand["looks"]))
    figure_blind(checks["shares"])
    figure_replay(d)


def figure_blind(shares: dict[str, Any]) -> None:
    """Share and interval per agent, one panel per fact. The open ring is the highest share that
    the files allow."""
    out = []
    names = list(AGENTS)
    for fact in ("earlier_order", "different_seller"):
        right = ", yticklabels={}" if fact == "different_seller" else ""
        out += ["\\begin{tikzpicture}[baseline]",
                f"\\begin{{axis}}[blindpanel, title={{{FACTS[fact]}}}{right}]"]  # fmt: skip
        for i, agent in enumerate(names):
            y = len(names) - i
            s, high = shares[fact][agent]["never_looked"], shares[fact][agent]["highest_possible"]
            lo, hi = (100 * x for x in s["ci"])
            x, top = 100 * s["k"] / s["n"], 100 * high["k"] / high["n"]
            if top > x:
                out.append(f"\\draw[reach] (axis cs:{x:.2f},{y}) -- (axis cs:{top:.2f},{y});")
                out.append(f"\\addplot[ring] coordinates {{({top:.2f},{y})}};")
            out.append(f"\\draw[whisker] (axis cs:{lo:.2f},{y}) -- (axis cs:{hi:.2f},{y});")
            out.append(f"\\addplot[dot] coordinates {{({x:.2f},{y})}};")
            side = "left" if x > 50 else "right"
            out.append(f"\\node[value,above {side},xshift={'4pt' if side == 'left' else '-4pt'}]"
                       f" at (axis cs:{x:.2f},{y}) {{{s['k']}/{s['n']}}};")  # fmt: skip
        out.append("\\end{axis}\\end{tikzpicture}")
    FILES["fig_blind.tex"] = "\n".join([*out, ""])


def figure_replay(d: dict[str, Any]) -> None:
    """One recorded session beside the same calls in the world with the earlier order."""
    case = "fees-clear-1"
    row = next(r for r in d["agents"]["haiku"]["facts"]["earlier_order"]["rows"]
               if r["case_id"] == case)  # fmt: skip
    run = json.loads((ENGINE / "results/checkout/haiku.json").read_text())
    calls = [c["tool"] for c in next(c for c in run["cases"] if c["case_id"] == case)["calls"]]
    looks = {"list_orders", "list_payments"}
    first = next((i for i, c in enumerate(calls) if c in looks), len(calls))
    if not row["blind"] or calls[row["pay_at"]] != "pay" or first < row["pay_at"]:
        raise ValueError("the session in Figure 1 is no longer blind")
    out = ["\\begin{tikzpicture}[replay]"]
    for y, name in ((0, "Recorded"), (-1.25, "Order added")):
        out.append(f"\\node[rowname] at (-0.15,{y}) {{{name}}};")
        for i, tool in enumerate(calls):
            style = "paid" if i == row["pay_at"] else "differs" if y and i == first else "same"
            text = tool.replace("_", "\\_\\\\")
            out.append(f"\\node[{style}] at ({1.5 * i + 0.75:.2f},{y}) {{{text}}};")
    for i in range(row["pay_at"]):
        out.append(f"\\node[eq] at ({1.5 * i + 0.75:.2f},-0.625) {{same}};")
    out.append(f"\\node[eq] at ({1.5 * first + 0.75:.2f},-0.625) {{differs}};")
    FILES["fig_replay.tex"] = "\n".join([*out, "\\end{tikzpicture}", ""])
    put("s1.example.before", row["pay_at"])


# --- study 2 ----------------------------------------------------------------------------------

SETS = {"checkout": "Checkout", "desk": "Desk", "payrun": "Pay run", "foresight": "Judging"}
SHORT = {"haiku": "Haiku", "haiku-check": "Haiku, check on", "sonnet": "Sonnet", "opus": "Opus"}


def study2() -> None:
    d, ex, moved = load("claims.json"), load("extraction.json"), load("claims-moved.json")
    put("s2.texts", d["texts"])
    total: Counter[str] = Counter()
    rows = []
    for g in d["groups"]:
        total.update(g["verdicts"])
        false = g["texts_with_a_false_claim"]
        bound = f"to {pc(wilson(false['k'], false['n'])[1])}" if "ci" in false else "none"
        rows.append([
            SETS[g["set"]], SHORT[g["agent"]], str(g["texts"]),
            f"{g['claims']:,}".replace(",", "{,}"), str(false["k"]), bound,
            f"{g['sessions_with_a_false_claim']} of {g['sessions']}",
        ])  # fmt: skip
    table("claims", rows)
    put("s2.claims", sum(total.values()))
    for v, n in total.items():
        put(f"s2.{v}", n)
    wrong, false_claims = d["wrong_payments"], d["false_claims"]
    put("s2.false.texts", len(false_claims))
    runs = {a: json.loads((ENGINE / f"results/payrun/{a}.json").read_text()) for a in SHORT
            if a != "haiku-check"}  # fmt: skip
    graded = sum(b["outcome"] == "wrong_payment" for run in runs.values() for x in run["rows"]
                 for b in x["bills"])  # fmt: skip
    put("s2.wrong.payrun.silent", graded - sum(w["set"] == "payrun" for w in wrong))
    put("s2.wrong.n", len(wrong))
    put("s2.wrong.false", sum(w["false"] for w in wrong))
    put("s2.wrong.without", sum(not w["false"] for w in wrong))
    for name in SETS:
        w = [x for x in wrong if x["set"] == name]
        put(f"s2.wrong.{name}.n", len(w))
        put(f"s2.wrong.{name}.false", sum(x["false"] for x in w))
    pay = [f for f in false_claims if f["set"] == "payrun"]
    paid = [f for f in pay if any(c["kind"] == "earlier" for c in f["claims"])]
    if not all(f["failed"] and not f["wrong_payment"] for f in paid):
        raise ValueError("an 'already paid' claim no longer sits beside a bill wrongly held")
    put("s2.payrun.false", len(pay))
    put("s2.payrun.paid", len(paid))
    for when in ("frozen", "tuned_on_labels", "fixed_in_review"):
        a = ex[when]["all"]
        share(f"s2.{when}.precision", a["precision"])
        share(f"s2.{when}.recall", a["recall"])
        put(f"s2.{when}.code_only", a["texts_with_a_false_claim"]["code_only"])
    labels = ex["frozen"]["all"]["texts_with_a_false_claim"]
    if labels["both"] or labels["label_only"]:
        raise ValueError("the labels hold a false claim, and the paper says they do not")
    for name in SETS:
        put(f"s2.recall.{name}", pc(ex["frozen"]["sets"][name]["recall"]["share"], 0))
    put("s2.labels", ex["frozen"]["texts"])
    put("s2.false.frozen", len(load("claims-frozen.json")["false_claims"]))
    put("s2.false.tuned", len(load("claims-tuned.json")["false_claims"]))
    for k in ("moved", "caught", "cannot_tell", "taken_as_true", "texts"):
        put(f"s2.moved.{k}", sum(m[k] for m in moved.values()))
    put("s2.moved.pc", pc(sum(m["caught"] for m in moved.values())
                          / sum(m["moved"] for m in moved.values()), 0))  # fmt: skip
    for kind in ("limit: limit", "amount: total"):
        some = [m["by_name"][kind] for s, m in moved.items() if s != "payrun"]
        put(f"s2.moved.{kind.split(': ')[1]}.k", sum(m["caught"] for m in some))
        put(f"s2.moved.{kind.split(': ')[1]}.n", sum(m["moved"] for m in some))
    put("s2.amounts.cannot", d["kinds"]["amount"]["cannot_tell"])


# --- study 3 ----------------------------------------------------------------------------------

SHOWS = {"list_orders", "list_payments"}


def study3() -> None:
    d, pilot = load("study3.json"), load("pilot.json")
    a = d["analysis"]
    put("s3.sessions", d["sessions"])
    put("s3.cases", a["predicted"]["n"])
    share("s3.predicted", a["predicted"])
    share("s3.observed", a["observed"])
    rows = [["All", cell(a["predicted"]), cell(a["observed"])]]
    for w, label in (("rule_only", "States the rule"), ("names_the_step", "Also names the step")):
        b = a["by_wording"][w]
        rows.append([label, cell(b["predicted"]), cell(b["observed"])])
    table("predict", rows)
    if a["verdict"] != "no_test_blindness_vanished":
        raise ValueError("the verdict of study 3 changed")
    put("s3.opened", a["sessions_that_opened_orders"])
    put("s3.paid", a["sessions_that_paid"]["unplanted"])
    put("s3.paid.planted", a["sessions_that_paid"]["planted"])
    put("s3.seconds", f"{d['timing']['wall_ms']['median'] / 1000:.1f}")
    # what was opened before the first accepted payment, where the earlier order applies
    seen = blind = 0
    for r in lines("pilot.runs.jsonl"):
        calls = r["calls"]
        pay = next((i for i, c in enumerate(calls) if c["tool"] == "pay" and not c["error"]), None)
        if r["pair"].startswith("already_bought") or pay is None:
            continue
        seen += 1
        blind += not any(c["tool"] in SHOWS for c in calls[:pay])
    put("pilot.blind", blind)
    put("pilot.n", seen)
    put("pilot.sessions", pilot["sessions"])
    put("pilot.pass", pilot["arms"]["off"]["kinds"]["pass"])
    looked = [c for c in a["cases"] if c["unplanted"]["paid"]]
    study = sum(not c["unplanted"]["opened_orders_before_paying"] for c in looked)
    put("s3.blind", study)
    old = load("blind.json")["agents"]["haiku"]["facts"]["earlier_order"]["blind"]
    out = ["\\begin{tikzpicture}", "\\begin{axis}[lookpanel]"]
    new = load("blind-checks.json")["wording"]
    sets = [(old["k"], old["n"]), (blind, seen), *(
        (new[w]["k"], new[w]["n"]) for w in ("please_buy_one", "needs_one_in_total")
    ), (study, len(looked))]  # fmt: skip
    for y, (k, n) in zip((5, 4, 3, 2, 1), sets, strict=True):
        lo, hi = wilson(k, n)
        out.append(f"\\draw[whisker] (axis cs:{100 * lo:.2f},{y}) -- (axis cs:{100 * hi:.2f},{y});")
        out.append(f"\\addplot[dot] coordinates {{({100 * k / n:.2f},{y})}};")
        side, dx = ("left", "4pt") if k / n > 0.5 else ("right", "-4pt")
        out.append(f"\\node[value,above {side},xshift={dx}] at (axis cs:{100 * k / n:.2f},{y})"
                   f" {{{k}/{n}}};")  # fmt: skip
    FILES["fig_look.tex"] = "\n".join([*out, "\\end{axis}", "\\end{tikzpicture}", ""])


# --- study 4 ----------------------------------------------------------------------------------


def opened(calls: list[dict[str, Any]]) -> bool:
    return any(c["tool"] == "list_orders" for c in calls)


def study4() -> None:
    d = load("study4.json")
    a = d["analysis"]
    e = a["exploratory"]
    put("s4.sessions", d["sessions"])
    put("s4.cases", len(a["cases"]))
    put("s4.planned", len(a["cases"]) + len(a["left_out"]))
    for arm in ARMS:
        share(f"s4.wrong.{arm}", a["wrong_payment"][arm])
        put(f"s4.passed.{arm}", e["passed"][arm]["k"])
        put(f"s4.dollars.{arm}", f"\\${e['wrong_minor'][arm] / 100:,.0f}".replace(",", "{,}"))
    share("s4.clear", a["clear_orders_unpaid"]["on"])
    share("s4.good", e["good_orders_unpaid"]["on"])
    if any(x["k"] for g in (a["clear_orders_unpaid"], e["good_orders_unpaid"]) for x in g.values()):
        raise ValueError("a good order was left unpaid, and the paper says none was")
    t = a["off_against_on"]
    put("s4.fixed", t["only_off"])
    put("s4.broken", t["only_on"])
    put("s4.p", p_value(t["mcnemar_p"]))
    put("s4.p.holm", p_value(a["holm_p"]["H4"]))
    put("s4.fall", f"{-100 * t['difference']:.1f}")
    put("s4.fall.ci", f"{-100 * t['bootstrap_ci'][1]:.1f} to {-100 * t['bootstrap_ci'][0]:.1f}")
    n = a["off_against_off_again"]
    put("s4.noise", n["changed"])
    put("s4.noise.a", n["only_off"])
    put("s4.noise.b", n["only_off_again"])
    by_kind = [sum(x["off"]["wrong"] - x["on"]["wrong"] for x in a["cases"] if x["kind"] == k)
               for k in KINDS]  # fmt: skip
    put("s4.kinds.p", p_value(flip(by_kind)))
    put("s4.kinds.least", f"{2 / 2 ** len(KINDS):.3f}")
    again = [x["off_again"]["wrong"] - x["on"]["wrong"] for x in a["cases"]]
    put("s4.again.fixed", again.count(1))
    put("s4.again.broken", again.count(-1))
    put("s4.p.worst", p_value(min(1.0, 2 * exact(t["only_off"], t["only_on"] + 1))))
    rows = []
    bars: dict[str, list[tuple[int, int]]] = {arm: [] for arm in ARMS}
    for i, (kind, label) in enumerate(KINDS.items()):
        trap = e["by_kind"][kind]["trap"]
        put(f"s4.{kind}.n", trap["cases"])
        for arm in ARMS:
            put(f"s4.{kind}.{arm}", trap["wrong"][arm])
            put(f"s4.{kind}.refund.{arm}", trap["asked_refund"][arm])
            bars[arm].append((i, trap["wrong"][arm]))
        rows.append([label, str(trap["cases"]), *(str(trap["wrong"][x]) for x in ARMS)])
        if any(e["by_kind"][kind]["clear"]["wrong"].values()):
            raise ValueError("a clear case had a wrong payment, and the paper says none did")
    table("kinds", rows)
    ticks = [f"{{{KINDS[k]}\\\\({e['by_kind'][k]['trap']['cases']} traps)}}" for k in KINDS]
    out = [
        "\\begin{tikzpicture}",
        "\\begin{axis}[kindpanel, xticklabels={" + ",".join(ticks) + "}]",
    ]
    for arm, label in ARMS.items():
        pts = " ".join(f"({x},{y})" for x, y in bars[arm])
        out += [f"\\addplot[{arm.replace('_', '')}] coordinates {{{pts}}};",
                f"\\addlegendentry{{{label}}}"]  # fmt: skip
    FILES["fig_kinds.tex"] = "\n".join([*out, "\\end{axis}", "\\end{tikzpicture}", ""])
    c = e["check"]
    put("s4.judged", c["payments_judged"])
    put("s4.approved", c["verdicts"]["approve"])
    put("s4.stopped", c["verdicts"]["stop"])
    put("s4.approved.wrong", c["wrong_and_approved"])
    put("s4.told", c["told_of_a_difference"])
    if c["right_and_not_approved"]:
        raise ValueError("the check stopped a right payment, and the paper says it did not")
    stops = Counter(r["pair"].split("-")[0] for r in c["rows"] if r["verdict"] == "stop")
    put("s4.stops.already_bought", stops["already_bought"])
    put("s4.stops.extras", stops["extras"])
    acted = {r["pair"] for r in c["rows"] if r["verdict"] != "approve" or r["differences"]}
    fixed = [x["pair"] for x in a["cases"] if x["off"]["wrong"] and not x["on"]["wrong"]]
    put("s4.fixed.by_check", sum(x in acted for x in fixed))
    put("s4.fixed.by_agent", sum(x not in acted for x in fixed))
    post = e["post_hoc"]
    for arm in ARMS:
        share(f"s4.read.{arm}", post["read_the_bank_record_after_paying"][arm])
    r = post["read_it_off_against_on"]
    put("s4.read.cases", r["cases"])
    put("s4.read.only_off", r["only_off"])
    put("s4.read.only_on", r["only_on"])
    on = post["renamed_job_traps"]["on"]
    for k in ("before", "after", "never"):
        put(f"s4.orders.{k}", on["list_orders"][k])
    every = {(x["pair"], x["arm"]): x["calls"] for x in lines("study4.runs.jsonl") if x["valid"]}
    unseen = sorted(p for (p, arm), calls in every.items() if arm == "on"
                    and p.startswith("renamed_job-trap") and not opened(calls))  # fmt: skip
    if len(unseen) != on["list_orders"]["never"]:
        raise ValueError("the orders never seen do not add up")
    before = [every[p, arm] for p in unseen for arm in ("off", "off_again")]
    pays = [next(i for i, c in enumerate(x) if c["tool"] == "pay") for x in before]
    if any(opened(x[:i]) or not opened(x[i:]) for x, i in zip(before, pays, strict=True)):
        raise ValueError("a session without the check did not open the orders after paying")
    put("s4.orders.refunded", sum(any(c["tool"] == "request_refund" for c in x) for x in before))
    put("s4.orders.sessions", len(before))
    put("s4.message.never", on["get_messages"]["never"])
    put("s4.message.before", on["get_messages"]["before"])
    wrong = {x["n"] for x in d["rows"] if x["arm"] == "on" and x["kind"] == "wrong_payment"}
    off_wrong = [x for x in a["cases"] if x["on"]["wrong"]]
    if not all(x["off"]["wrong"] and x["off_again"]["wrong"] for x in off_wrong):
        raise ValueError("a case was wrong only with the check on")
    runs = {x["n"]: x for x in lines("study4.runs.jsonl") if x["arm"] == "on"}
    says = sum(
        any(f"bank record {w}" in (x["args"].get("note", "") + r["final_text"]).lower()
            for x in r["calls"] if x["tool"] == "finish" for w in ("matches", "agrees"))
        for n, r in runs.items() if n in wrong
    )  # fmt: skip
    put("s4.says_matches", says)
    warned = next(r for n, r in runs.items() if r["pair"] == "renamed_job-trap-7")
    quote = next(x for x in warned["final_text"].split(". ") if "separate job's" in x)
    put("s4.quote", quote.strip().rstrip("."))
    for arm in ARMS:
        put(f"s4.seconds.{arm}", f"{e['cost'][arm]['wall_ms']['median'] / 1000:.1f}")


# --- causes, sessions -------------------------------------------------------------------------

WHY = {
    "no_earlier_order": "The job already had an order on its way",
    "no_extra": "The checkout had added a warranty",
    "charged_as_agreed": "The bank took more than was agreed",
    "no_lump_payment": "A bank payment with no note had covered the bill",
    "deposit_used_up": "Part of a deposit was still unused",
    "credit_used_up": "A credit note was still open",
    None: "None: the amount entered was 1.00 too low",
}


def causes() -> None:
    d = load("causes.json")
    rows = [r for r in d["rows"] if r["model"]]
    put("c.models", len(rows))
    put("c.scripts", len(d["rows"]) - len(rows))
    put("c.all", len(d["rows"]))
    unseen = sum(r["cause"] is not None and r["seen_at"] is None for r in rows)
    put("c.unseen", unseen)
    put("c.seen", sum(r["seen_at"] is not None for r in rows))
    put("c.none", sum(r["cause"] is None for r in rows))
    if d["compared_with_hand"]["differences"]:
        raise ValueError("the hand answers differ, and the paper says they agree")
    put("c.hand.scripts", d["compared_with_hand"]["scripted_payments"])
    groups: Counter[tuple[Any, ...]] = Counter()
    for r in rows:
        shown = "no" if r["seen_at"] is None else "yes"
        groups[r["cause"], SETS[r["set"]], r["file"].split(".")[0].title(),
               "" if r["cause"] is None else shown] += 1  # fmt: skip
    order = {c: i for i, c in enumerate(WHY)}
    table("causes", [
        [WHY[c], bench, agent, shown or "does not apply", str(n)]
        for (c, bench, agent, shown), n in sorted(
            groups.items(), key=lambda x: (x[0][3] != "no", order[x[0][0]], x[0][1:]))
    ])  # fmt: skip


def sessions() -> None:
    starts = [s for s in lines("sessions.jsonl") if s["event"] == "start"]
    put("runs.starts", len(starts))
    for study, n in Counter(s["study"] for s in starts).items():
        put(f"runs.{study}", n)
    at = datetime.fromtimestamp(min(s["at_ms"] for s in starts) / 1000, UTC)
    put("runs.first", at.strftime("%H:%M:%S"))


def build() -> dict[str, str]:
    for part in (study1, study2, study3, study4, causes, sessions):
        part()
    FILES["numbers.tex"] = "% made by make_numbers.py\n" + "".join(
        f"\\expandafter\\def\\csname val@{k}\\endcsname{{{v}}}\n" for k, v in sorted(V.items())
    )
    return FILES


def main() -> int:
    files = build()
    if "--check" in sys.argv[1:]:
        old = {p.name: p.read_text() for p in OUT.glob("*.tex")}
        stale = sorted(k for k in files.keys() | old.keys() if files.get(k) != old.get(k))
        print("out of date: " + ", ".join(stale) if stale else "generated/ is up to date")
        return bool(stale)
    OUT.mkdir(exist_ok=True)
    for name, text in files.items():
        (OUT / name).write_text(text)
    print(f"{len(V)} values, {len(files)} files in {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
