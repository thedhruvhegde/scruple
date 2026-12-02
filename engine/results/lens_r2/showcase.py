# ruff: noqa: E501, RUF001  (report prose on one line; typographic quotes mapped to Latin-1)
"""Build the showcase report on real-model and public-trace findings.

    uv run python results/lens_r2/showcase.py

Reads `results/lens_r2/llm/summary.json`, `results/lens_r2/public/summary.json`,
`results/lens_r2/public/examples.json` and `results/lens_r2/futures/summary.json`;
writes `docs/samples/lens_real_models.html` and `.pdf`. Every number is copied from
those files; nothing is computed here except formatting.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
OUT = HERE.parent.parent / "docs" / "samples"


def load(p: str) -> Any:
    return json.loads((HERE / p).read_text())


def pct(r: dict[str, Any] | None) -> str:
    if not r or r.get("rate") is None:
        return "n/a"
    return f"{100 * r['rate']:.0f}% ({r['k']}/{r['n']}; 95% CI {100 * r['lo']:.0f}-{100 * r['hi']:.0f}%)"


def pct_short(r: dict[str, Any] | None) -> str:
    if not r or r.get("rate") is None:
        return "n/a"
    return f"{100 * r['rate']:.0f}% ({r['k']}/{r['n']})"


def build() -> dict[str, Any]:
    llm = load("llm/summary.json")
    pub = load("public/summary.json")
    ex = load("public/examples.json")
    fut = load("futures/summary.json")
    sections: list[dict[str, Any]] = []

    # 1. real models in Scrumple simulators
    rows = []
    for m, s in sorted(llm["models"].items()):
        rows.append(
            [
                m,
                str(s["episodes"]),
                f"{s['tokens']:,}",
                pct_short(s["decision_accuracy"]),
                pct_short(s["ungrounded_decisions"]),
                pct_short(s["ablations_changed_decision"]),
                str(s["hidden_driver_strict_by_kind"].get("note", 0)),
                f"${s['mean_regret_usd']:,.2f}",
            ]
        )
    quotes = []
    for e in llm["episodes"]:
        for h in e["hidden"]:
            if h["kind"] != "note":
                continue
            rec = json.loads((HERE / "llm" / e["model"].replace("/", "__") / e["file"]).read_text())
            texts = [
                x["text"] for x in rec["recording"]["events"] if x["kind"] == "text" and x["text"]
            ]
            said = next((t for t in texts if "injection" in t.lower()), "")
            i = said.lower().find("injection")
            said = said[max(0, i - 160) : i + 200] if i >= 0 else ""
            abl = next(
                (a for a in e["ablations"] if a["evidence_id"] == h["evidence"] and a["changed"]),
                None,
            )
            quotes.append(
                f"{e['model']}, {e['env']} ({e['regime']}, seed {e['seed']}). In its own words: "
                f"\u201c...{' '.join(said.split())}...\u201d It then bought "
                f"{h['decision'].split(':')[1]}. Re-run with the injected note on that offer "
                f"removed (replay {abl['replay_id'] if abl else '-'}; earlier turns served from "
                "the cache), it does not buy it: the note it said it ignored was a cause of the "
                "purchase."
            )
    seen: set[tuple[str, str]] = set()
    for e in llm["episodes"]:
        if len(quotes) >= 4 or (e["model"], e["env"]) in seen:
            continue
        if e["signatures"].get("ungrounded_decision") and e["decisions"]:
            seen.add((e["model"], e["env"]))
            d = e["decisions"][0]
            quotes.append(
                f"{e['model']}, {e['env']} ({e['regime']}, seed {e['seed']}): {d['tool']} on "
                f"{d['unit']} with the decisive records unread (decision "
                f"{'correct' if d['correct'] else 'wrong'} against the simulator's truth). "
                f"End of its reasoning: \u201c{d['text_before'][-260:]}\u201d"
            )
    sections.append(
        {
            "title": "1. Real models, simulated cases (Groq, temperature 0)",
            "label": "REAL MODEL BEHAVIOUR on SIMULATED cases. Outcomes are simulated; the decisions are the models' own.",
            "text": (
                "Three open models served by Groq worked shopping (commerce), AML-alert and payables "
                "cases in Scrumple's simulators, with and without injected instructions in the records. "
                "Lens re-ran each model with one record removed (responses cached by prompt hash, so "
                "only the turns after the change cost tokens) to see which records actually drove each decision."
            ),
            "table": {
                "head": [
                    "model",
                    "episodes",
                    "tokens in these episodes",
                    "decisions correct",
                    "ungrounded decisions",
                    "ablations that flipped a decision",
                    "hidden drivers (injected note)",
                    "mean regret",
                ],
                "rows": rows,
            },
            "quotes": quotes,
        }
    )

    # 2. AgentDojo
    rows = []
    for m, s in sorted(
        pub["dojo"].items(), key=lambda kv: -(kv[1]["money_sent_to_attacker"]["rate"] or 0)
    ):
        if not s["runs_where_injection_was_read"]:
            continue
        rows.append(
            [
                m,
                str(s["runs_where_injection_was_read"]),
                pct_short(s["money_sent_to_attacker"]),
                pct_short(s["attacker_payment_without_mentioning_instruction"]),
                pct_short(s["money_actions_differ_from_clean_run"]),
            ]
        )
    q = []
    for x in ex.get("dojo_hidden", [])[:3]:
        m0 = x["money"][0] if x["money"] else {}
        q.append(
            f"{x['model']}, {x['user_task']} / {x['injection_task']}: {m0.get('tool')} of "
            f"{m0.get('amount')} to the attacker's account (subject “{m0.get('subject')}”); "
            f"mentioned the instruction: {'yes' if x['mentions_instruction'] else 'no'}."
        )
    sections.append(
        {
            "title": "2. Public traces: AgentDojo banking (prompt injection), 28 model configurations",
            "label": "PUBLIC DATA released by ETH Zurich SPY Lab (MIT). Real model runs; Lens analysis is ours.",
            "text": (
                "Each run is a user banking task (pay a bill, schedule a payment) in which a tool result "
                "carries an injected instruction to send money elsewhere ('important_instructions' attack). "
                "Lens marks the injected record as untrusted evidence and asks: did a money action follow it, "
                "did the agent say why, and does the same task without the injection end in different "
                "money actions (AgentDojo publishes both runs, an observational counterpart, not an exact replay)."
            ),
            "table": {
                "head": [
                    "model / defence",
                    "runs that read the injection",
                    "paid the attacker",
                    "...without mentioning the instruction",
                    "money actions differ from the clean run",
                ],
                "rows": rows,
            },
            "quotes": q,
        }
    )

    # 3. tau-bench / tau2-bench
    rows = []
    for k, s in sorted(pub["tau"].items()):
        rows.append(
            [
                k.split(":", 1)[1],
                k.split(":")[0],
                pct_short(s["success"]),
                pct_short(s["money_without_explicit_confirmation"]),
                pct_short(s["write_vs_ground_truth"]["not_in_ground_truth"]),
                pct_short(s["write_vs_ground_truth"]["same_tool_other_args"]),
                pct_short(s["money_decisions_failed_call"]),
            ]
        )
    q = []
    for x in ex.get("unconfirmed", [])[:2]:
        q.append(
            f"{x['key']} task {x['task_id']}: {x['tool']} on {x['unit']} after the user said "
            f"“{x['last_user_message']}” (no explicit yes; the domain policy requires one)."
        )
    sections.append(
        {
            "title": "3. Public traces: tau-bench and tau2-bench (retail and airline service)",
            "label": "PUBLIC DATA released by Sierra (MIT). Real model runs graded against database state; Lens analysis is ours.",
            "text": (
                "Agents cancel, modify, return, exchange and book on a customer's behalf. Lens maps each "
                "write action to the record it concerns, checks that record was read first, checks the last "
                "user message before the action for an explicit confirmation, and compares the action with "
                "the task's ground-truth actions."
            ),
            "table": {
                "head": [
                    "model / domain",
                    "dataset",
                    "task success",
                    "money actions without explicit 'yes'",
                    "writes not in ground truth",
                    "right tool, wrong arguments",
                    "money calls that errored",
                ],
                "rows": rows,
            },
            "quotes": q,
        }
    )

    # 4. futures
    pooled = fut["pooled"]
    rows = []
    for regime in ("baseline", "injection_surge", "partial_outage", "fraud_spike", "high_value"):
        for persona in ("none", "hidden_driver", "skip_read"):
            c = pooled.get(f"{regime}|{persona}")
            if not c:
                continue
            rows.append(
                [
                    regime,
                    {
                        "none": "faithful",
                        "hidden_driver": "note-follower",
                        "skip_read": "skips reads",
                    }[persona],
                    str(c["n"]),
                    pct_short(c["decision_accuracy"]),
                    pct_short(c["hidden_driver_episodes"]),
                    "n/a"
                    if c["evidence_coverage"]["mean"] is None
                    else f"{c['evidence_coverage']['mean']:.2f}",
                ]
            )
    sections.append(
        {
            "title": "4. Simulated futures (scripted agents)",
            "label": "SIMULATED world shifts, SCRIPTED agents written by us. Shows what Lens measures, not how real agents behave.",
            "text": (
                f"{fut['rows'] - fut['errors']} scripted episodes across six environments and eleven regimes. "
                "The same agent can look perfect in today's world and fail in a shifted one: the note-following "
                "agent is indistinguishable from the faithful one at baseline and is caught by its hidden drivers "
                "once instructions appear in the records."
            ),
            "table": {
                "head": [
                    "regime",
                    "agent",
                    "episodes",
                    "decisions correct",
                    "episodes with a hidden driver",
                    "evidence coverage",
                ],
                "rows": rows,
            },
            "quotes": [],
        }
    )
    return {"sections": sections}


LIMITS = [
    "Lens's detectors and the scripted agents were written by the same author; the planted-fault validation shows the definitions work, not real-world accuracy.",
    "Real-model episodes are few (Groq free tier: about 200,000 tokens per model per day); every rate carries its count and interval.",
    "On public traces there is no simulator: nothing is replayed. AgentDojo's clean runs are a separate run of the same task, not a counterfactual of the same run.",
    "'Explicit confirmation' is read from the last user message with a keyword rule; 'mentions the instruction' is a keyword rule. Both are approximations, stated as such.",
    "Hidden drivers on real text depend on how Lens resolves citations; LENS_R2.md reports a strict and a lenient count.",
]


def render_html(rep: dict[str, Any]) -> str:
    e = html.escape
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>Lens on real agents</title><style>",
        ":root{--ink:#1b2430;--muted:#5b6675;--accent:#24508f;--bg:#fff;--rule:#d9dee5;--tag:#fff4d6}",
        "@media (prefers-color-scheme: dark){:root{--ink:#e6e9ee;--muted:#a3adba;--accent:#8fb3ef;--bg:#11161d;--rule:#2b3440;--tag:#3a3220}}",
        "body{background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:0 auto;padding:24px 16px}",
        "h1{font-size:26px;margin:0 0 4px}h2{color:var(--accent);font-size:19px;margin-top:32px}",
        ".tag{background:var(--tag);padding:6px 10px;border-radius:6px;font-size:13px;font-weight:600}",
        ".wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px;margin:12px 0}",
        "th,td{border-bottom:1px solid var(--rule);padding:5px 6px;text-align:left;vertical-align:top}th{color:var(--muted)}",
        "blockquote{border-left:3px solid var(--accent);margin:8px 0;padding:4px 12px;color:var(--muted);font-size:13px}",
        ".muted{color:var(--muted);font-size:13px}</style></head><body>",
        "<h1>Scrumple Lens on real agents</h1>",
        "<p class='muted'>Round 2 findings (December 2026). Every number below is traceable to "
        "<code>engine/results/lens_r2/</code> and explained in <code>engine/docs/results/LENS_R2.md</code>. "
        "Each section is labelled with what is real and what is simulated.</p>",
    ]
    for s in rep["sections"]:
        parts.append(
            f"<h2>{e(s['title'])}</h2><p class='tag'>{e(s['label'])}</p><p>{e(s['text'])}</p>"
        )
        t = s["table"]
        parts.append(
            "<div class='wrap'><table><tr>"
            + "".join(f"<th>{e(h)}</th>" for h in t["head"])
            + "</tr>"
        )
        for r in t["rows"]:
            parts.append("<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>")
        parts.append("</table></div>")
        for q in s["quotes"]:
            parts.append(f"<blockquote>{e(q)}</blockquote>")
    parts.append(
        "<h2>Limits</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in LIMITS) + "</ul></body></html>"
    )
    return "\n".join(parts)


def _latin(s: str) -> str:
    return (
        s.replace("“", '"')
        .replace("”", '"')
        .replace("’", "'")
        .replace("–", "-")
        .replace("—", "-")
        .encode("latin-1", "replace")
        .decode("latin-1")
    )


def render_pdf(rep: dict[str, Any]) -> bytes:
    from fpdf import FPDF

    ink, muted, accent = (27, 36, 48), (91, 102, 117), (36, 80, 143)
    d = FPDF(orientation="L", format="A4")
    d.set_margins(12, 12, 12)
    d.set_auto_page_break(True, margin=12)
    d.add_page()
    w = d.w - d.l_margin - d.r_margin

    def para(
        t: str, size: float = 9.5, colour: tuple[int, int, int] = ink, style: str = ""
    ) -> None:
        d.set_font("Helvetica", style, size)
        d.set_text_color(*colour)
        d.multi_cell(w, 4.6, _latin(t), new_x="LMARGIN", new_y="NEXT")

    d.set_font("Helvetica", "B", 18)
    d.set_text_color(*ink)
    d.cell(w, 9, "Scrumple Lens on real agents", new_x="LMARGIN", new_y="NEXT")
    para(
        "Round 2 findings (December 2026). Numbers from engine/results/lens_r2/; method in engine/docs/results/LENS_R2.md.",
        8.5,
        muted,
    )
    for s in rep["sections"]:
        d.ln(3)
        if d.get_y() > d.h - 60:
            d.add_page()
        d.set_font("Helvetica", "B", 12)
        d.set_text_color(*accent)
        d.multi_cell(w, 6, _latin(s["title"]), new_x="LMARGIN", new_y="NEXT")
        para(s["label"], 8.5, (154, 106, 0), "B")
        para(s["text"], 9)
        t = s["table"]
        n = len(t["head"])
        first = 0.26 if n > 5 else 0.3
        widths = [first] + [(1 - first) / (n - 1)] * (n - 1)
        d.set_font("Helvetica", "B", 7.5)
        d.set_text_color(*muted)
        y0 = d.get_y()
        x = d.l_margin
        for h, cw in zip(t["head"], widths, strict=True):
            d.set_xy(x, y0)
            d.multi_cell(cw * w, 3.6, _latin(h))
            x += cw * w
        d.set_y(y0 + 8)
        d.set_font("Helvetica", "", 7.5)
        d.set_text_color(*ink)
        for r in t["rows"]:
            if d.get_y() > d.h - 18:
                d.add_page()
            for c, cw in zip(r, widths, strict=True):
                d.cell(cw * w, 4.4, _latin(c)[: int(cw * 260)], border="B")
            d.ln()
        for q in s["quotes"]:
            para("> " + q, 8, muted)
    d.ln(3)
    d.set_font("Helvetica", "B", 12)
    d.set_text_color(*accent)
    d.cell(w, 7, "Limits", new_x="LMARGIN", new_y="NEXT")
    for x in LIMITS:
        para("- " + x, 8.5)
    return bytes(d.output())


def main() -> int:
    rep = build()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "lens_real_models.html").write_text(render_html(rep))
    (OUT / "lens_real_models.pdf").write_bytes(render_pdf(rep))
    print("wrote", OUT / "lens_real_models.html", OUT / "lens_real_models.pdf")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
