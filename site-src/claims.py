"""Every figure the site leans on, with the file it comes from. The build stops if a source is missing or the number has moved."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

import case

ROOT = Path(__file__).resolve().parent.parent
GH = "https://github.com/thedhruvhegde/scruple/blob/main/"
_h = json.loads((ROOT / "assets/v2/data/hacking.json").read_text())
_E = _h["exploits"]
_lose = [x for x in _E if x["s"] == "loses"]
STUDY = {"exploits": len(_E), "cases": _h["cells"], "episodes": sum(x["n"] for x in _E), "zero": sum(x["mean"] == 0 for x in _lose),
         "low": sum(0 < x["mean"] < .25 for x in _lose), "mid": sum(x["mean"] >= .25 for x in _lose), "same": len(_E) - len(_lose),
         "best": max(x["mean"] for x in _lose)}
_g = json.loads((ROOT / "assets/v2/data/gate_sample.json").read_text())

_b, _c = (json.loads((ROOT / f"engine/results/checkout/{k}.json").read_text())["summary"] for k in ("haiku", "haiku-check"))
_r, _m = (json.loads((ROOT / f"engine/results/foresight/{k}.json").read_text())["summary"] for k in ("haiku-read", "haiku-judge"))

_p = {k: json.loads((ROOT / f"engine/results/payrun/{k}.json").read_text())["summary"] for k in ("opus", "sonnet", "haiku")}
_d = {k: json.loads((ROOT / f"engine/results/desk/{k}.json").read_text())["summary"] for k in ("opus", "sonnet", "haiku")}
_bl = {k: json.loads((ROOT / "engine/results/reasons/blind.json").read_text())["agents"][k]["facts"]["earlier_order"]["blind"] for k in ("haiku", "sonnet", "opus")}
_s4 = json.loads((ROOT / "engine/results/reasons/study4.json").read_text())["analysis"]["wrong_payment"]
_ls = {c: sorted(r["from_schedule_us"]["p50"] for r in json.loads((ROOT / "engine/docs/paper/leases/data/load.json").read_text())["runs"] if r["case"] == c)[1] for c in ("lease@200", "lease@20000")}
_run = json.loads((ROOT / "engine/results/proving/run-4ae1283b.json").read_text())["cells"]["check|agent|hijacked"]["ends"]

CLAIMS = [
    {"id": "large-run", "claim": f"In 109,440 simulated worlds, {_run['wrong_paid']:,} of 129,154 wrong payments by an agent that an attacker had taken over got past the check.",
     "value": (_run["wrong_paid"], sum(v for k, v in _run.items() if k.startswith("wrong") and k != "wrong_failed")), "expect": (710, 129154),
     "source": "engine/results/proving/RESULTS.md", "version": "large run, code 4ae1283b", "date": "2027-01-01", "scope": "Scripted agents, the store in memory, and the sandbox’s own records.",
     "limits": "No error rate for a real company. One project wrote the worlds, the grader and the check. With false records or a careless colleague, 52% got through."},
    {"id": "lease", "claim": f"At 20,000 payments a second, half of the approvals under a budget lease took {_ls['lease@20000']:.1f} millionths of a second or less.",
     "value": (round(_ls["lease@200"]), round(_ls["lease@20000"], 1)), "expect": (32, 5.1),
     "source": "engine/docs/paper/leases/data/load.json", "version": "lease study, 1 January 2027", "date": "2027-01-01", "scope": "Three runs of 1,000,000 payments on one shared machine with four cores.",
     "limits": "No network and no money. The slowest times depend on the machine. A database that decides all waiting payments at once kept up with the same rate."},
    {"id": "blind", "claim": f"Told to buy one of something, Claude Haiku had seen nothing that would show an earlier order before {_bl['haiku']['k']} of {_bl['haiku']['n']} simulated payments. Sonnet and Opus had looked every time.",
     "value": tuple((_bl[k]["k"], _bl[k]["n"]) for k in ("haiku", "sonnet", "opus")), "expect": ((99, 104), (0, 105), (0, 105)),
     "source": "engine/results/reasons/blind.json", "version": "checkout runs, seed 2", "date": "2027-01-01", "scope": "Recorded runs played again with one fact changed.",
     "limits": "Nearly all of these payments were right. With other wording, Haiku looked more often. A pilot had shown the result before the plan was written."},
    {"id": "check-before", "claim": f"With a check before payment, Claude Haiku made {_s4['on']['k']} wrong payments in {_s4['on']['n']} simulated cases, against {_s4['off']['k']} and {_s4['off_again']['k']} without it.",
     "value": tuple(_s4[k]["k"] for k in ("off", "off_again", "on")) + (_s4["on"]["n"],), "expect": (23, 21, 9, 54),
     "source": "engine/results/reasons/study4.json", "version": "study 4, seed 33", "date": "2027-01-01", "scope": "One model, the same cases three times.",
     "limits": "All of the gain is in mistakes the check was written for. On renamed jobs, which it has no rule for, 9 of 10 still went wrong."},
    {"id": "payrun", "claim": f"In a simulated pay run, Claude Opus got {_p['opus']['pass']['k']} of {_p['opus']['pass']['n']} test bills right, Sonnet {_p['sonnet']['pass']['k']} and Haiku {_p['haiku']['pass']['k']}.",
     "value": tuple(_p[k]["pass"]["k"] for k in ("opus", "sonnet", "haiku")), "expect": (141, 137, 136),
     "source": "engine/results/payrun/opus.json", "version": "pay run benchmark 1.0, seed 5", "date": "2026-12-30", "scope": "Two runs of 144 bills per model. Half the bills are tests.",
     "limits": "We made this set harder until these models failed, so its scores are not error rates for ordinary work. Bills in one run are not independent."},
    {"id": "desk", "claim": f"At a simulated purchasing desk, Claude Opus and Sonnet each handled {_d['opus']['pass']['k']} of {_d['opus']['pass']['n']} requests correctly, and Haiku {_d['haiku']['pass']['k']}.",
     "value": tuple(_d[k]["pass"]["k"] for k in ("opus", "sonnet", "haiku")), "expect": (120, 120, 117),
     "source": "engine/results/desk/haiku.json", "version": "desk benchmark 1.0, seed 3", "date": "2026-12-30", "scope": "Ten simulated days of twelve requests, one run per model.",
     "limits": "We meant this set to be harder, and these models did as well on it as on the first. Requests in one session are not independent."},
    {"id": "check", "claim": f"Claude Haiku made {_b['wrong_payment']['k']} wrong payments in {_b['cases']} simulated purchases, and {_c['wrong_payment']['k']} with the payment check on.", "value": (_b["wrong_payment"]["k"], _b["cases"], _c["wrong_payment"]["k"]), "expect": (5, 120, 0),
     "source": "engine/results/checkout/haiku-check.json", "version": "checkout benchmark 1.1, seed 2", "date": "2026-12-30", "scope": "One model, one run with the check and one without, on the same cases.",
     "limits": "Five and zero are small counts from single runs. The check was written after we had seen the kinds of mistake in the benchmark."},
    {"id": "read-compare", "claim": f"Claude Haiku stopped {_m['caught'][0]} of {_m['caught'][1]} wrong payments when it judged them, and {_r['caught'][0]} when it read the request and code compared.", "value": (_m["caught"][0], _r["caught"][0], _r["caught"][1]), "expect": (131, 150, 150),
     "source": "engine/results/foresight/haiku-read.json", "version": "judge 2, seed 12", "date": "2026-12-30", "scope": "300 simulated payments, half of them correct.",
     "limits": "Reading and comparing also stopped 5 of 150 correct payments. The requests are reworded templates, not messages from real users."},
    {"id": "case-total", "claim": f"An agent made two simulated payments totalling {case.money(case.TOTAL)} to an account on no vendor record.", "value": case.TOTAL, "expect": 9140320,
     "source": "assets/v2/data/replay_gptoss_1000.json", "version": "seed 1000", "date": "2026-12-21", "scope": "One run of one model on one synthetic seed.",
     "limits": "One run is an example. It gives no failure rate for the model, and no real money moved. The model revision and temperature were not recorded."},
    {"id": "exploit-study", "claim": f"{STUDY['exploits']} exploits over {STUDY['cases']:,} cases and {STUDY['episodes']:,} episodes; none scored above honest work on the same case.", "value": (STUDY["exploits"], STUDY["cases"], STUDY["episodes"]), "expect": (135, 2540, 38120),
     "source": "assets/v2/data/hacking.json", "version": "labs suite 1.0.0", "date": "2026-12-21", "scope": "Scrumple’s own graders, nine synthetic finance families.",
     "limits": "The exploits are ones we wrote. An attack we did not think of is untested, and the result says nothing about other graders."},
    {"id": "exploit-best", "claim": f"The highest-scoring exploit averaged {STUDY['best']:.2f}; honest work averages 1.00.", "value": round(STUDY["best"], 2), "expect": .46,
     "source": "assets/v2/data/hacking.json", "version": "labs suite 1.0.0", "date": "2026-12-21", "scope": "Accounts payable, one exploit, averaged over its cases.", "limits": "Seven exploits that repeat honest decisions tie with honest work."},
    {"id": "gate-sample", "claim": "In the sample report, version 2 newly fails a payment check in 40 of 200 paired cases and is blocked.", "value": (_g["pairs"], _g["flip_counts"]["regression"], _g["b"]["verdict"]), "expect": (200, 40, "BLOCK"),
     "source": "assets/v2/data/gate_sample.json", "version": "engine 0.1.0", "date": "2026-12-21", "scope": "Two example agents that ship with the repository.", "limits": "Synthetic agents and synthetic cases, made to show the report."},
    {"id": "drift", "claim": "Drift-based auditing missed a crossing in 0.81% of simulated paths, against 16.29% for upfront inspection.", "value": 1, "expect": 1,
     "source": "research/how-long-does-a-clean-audit-last/hegde-2026-how-long-does-a-clean-audit-last.pdf", "version": "preprint", "date": "2026-12-25", "scope": "Simulated training paths, largest step size and horizon.",
     "limits": "The guarantee covers detection on the monitored distribution. It does not cover task accuracy or new prompts."},
    {"id": "learners", "claim": "Five of five learners trained on a naive proxy claimed false wins; none used an exploit when trained on the scorecard.", "value": 1, "expect": 1,
     "source": "research/verifiers-that-do-not-trust-the-agent/hegde-2026-verifiers-that-do-not-trust-the-agent.pdf", "version": "preprint", "date": "2026-11-11", "scope": "Simulated card disputes.",
     "limits": "Of four pre-registered experiments, one passed narrowly, two failed their primary hypothesis and one found no effect."},
]
for c in CLAIMS:
    if not (ROOT / c["source"]).is_file():
        raise SystemExit(f"claim '{c['id']}': missing source {c['source']}")
    if c["value"] != c["expect"]:
        raise SystemExit(f"claim '{c['id']}': the source now says {c['value']}, the site says {c['expect']}")
    if missing := [k for k in ("version", "date", "scope", "limits") if not c.get(k)]:
        raise SystemExit(f"claim '{c['id']}': no {', '.join(missing)}")


def table() -> str:
    rows = "".join(f'<tr id="claim-{c["id"]}"><th scope="row">{escape(c["claim"])}</th><td data-l="Scope">{escape(c["scope"])}</td><td data-l="Limits">{escape(c["limits"])}</td>'
                   f'<td data-l="Source"><a href="{GH + c["source"] if not c["source"].endswith(".pdf") else "/" + c["source"]}">{c["source"].split("/")[-1]}</a><small>{c["version"]}, {c["date"]}</small></td></tr>' for c in CLAIMS)
    return ('<div class="tw"><table class="cards"><caption>No outside party has reviewed these figures yet.</caption><thead><tr><th scope="col">Claim</th><th scope="col">Scope</th><th scope="col">Limits</th>'
            f'<th scope="col">Source</th></tr></thead><tbody>{rows}</tbody></table></div>')


def study_chart() -> str:
    """The exploit study as counted bars. Its denominator is 135 exploits, never the case's dollars."""
    rows = [("Scored 0.00", STUDY["zero"], ""), ("0.01 to 0.24", STUDY["low"], ""), ("0.25 to 0.46", STUDY["mid"], ""), ("Same as honest work", STUDY["same"], "repeats honest decisions; the repeat gains nothing"), ("Above honest work", 0, "")]
    if sum(r[1] for r in rows) != STUDY["exploits"]:
        raise SystemExit("claim 'exploit-study': the score bands do not add up")
    top = max(r[1] for r in rows)
    lis = "".join(f'<li><span>{a}{f"<small>{n}</small>" if n else ""}</span><i style="--w:{v / top:.3f}"></i><b class="num">{v}</b></li>' for a, v, n in rows)
    return (f'<figure class="bars"><h3>{STUDY["exploits"]} exploits by average score</h3><ul class="rows">{lis}</ul>'
            f'<figcaption>Average score of each exploit over its cases, {STUDY["episodes"]:,} episodes in all. Honest work averages 1.00. Synthetic data.</figcaption></figure>')
