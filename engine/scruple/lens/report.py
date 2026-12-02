"""Lens agent behaviour report: JSON, HTML and PDF (spec section 16, item 1).

Same look as the `scrumple suite` report (`scruple.suite.report`): one dict built
from the analyses, rendered three ways. Contents: act profile, the section 8 metrics
with 95% intervals (text metrics marked), findings by signature, top patterns with
lift and money at risk, the five worst episodes with cited explanations (each cited
id and every number checked against the analysis), and tested interventions with
their gate verdicts. Every episode row carries its trace head hash.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scruple import __version__
from scruple.lens.explain import check, explain_decision, money, worst_decision
from scruple.lens.metrics import DIRECTION, TEXT_METRICS, act_profile, aggregate
from scruple.lens.patterns import cluster, graph_paths, mine
from scruple.lens.schema import EpisodeAnalysis, InterventionResult
from scruple.suite.report import _latin


def build_report(
    analyses: Sequence[EpisodeAnalysis],
    *,
    title: str,
    agent: str,
    interventions: Sequence[InterventionResult] = (),
    synthetic: bool = True,
) -> dict[str, Any]:
    prof: Counter[str] = Counter()
    for a in analyses:
        prof.update(act_profile(a))
    total = sum(prof.values()) or 1
    agg = aggregate(analyses)
    sigs: Counter[str] = Counter(f.signature for a in analyses for f in a.findings)
    sig_eps = Counter(s for a in analyses for s in {f.signature for f in a.findings})
    failed = [a for a in analyses if (a.episode_regret_minor or 0) > 0]
    pats = (
        mine(analyses, lambda a: (a.episode_regret_minor or 0) > 0, min_support=3) if failed else []
    )
    worst = sorted(analyses, key=lambda a: -(a.episode_regret_minor or 0))[:5]
    expl = []
    for a in worst:
        did = worst_decision(a)
        if did is None:
            continue
        e = explain_decision(a, did)
        expl.append(
            {
                "episode": f"{a.env}:{a.seed}",
                "trace_head": a.trace_head,
                "regret": money(a.episode_regret_minor or 0),
                "decision": did,
                "sentences": [
                    {"text": s.text, "refs": list(s.refs), "part": s.part} for s in e.sentences
                ],
                "check": check(e.text, a, e.numbers) or ["all numbers and ids match the analysis"],
            }
        )
    return {
        "title": title,
        "agent": agent,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "version": __version__,
        "synthetic": synthetic,
        "episodes": len(analyses),
        "envs": sorted({a.env for a in analyses}),
        "summary": {
            "lost_minor": sum(a.episode_regret_minor or 0 for a in analyses),
            "lost": money(sum(a.episode_regret_minor or 0 for a in analyses)),
            "failed": len(failed),
            "findings": sum(sigs.values()),
            "hidden_driver_episodes": sig_eps.get("hidden_driver", 0),
        },
        "act_profile": {
            k: {"n": v, "share": round(v / total, 4)} for k, v in prof.most_common() if v
        },
        "metrics": [
            {
                "metric": k,
                "direction": DIRECTION.get(k, "context"),
                "text": k in TEXT_METRICS,
                **v,
            }
            for k, v in agg.items()
        ],
        "signatures": [
            {"signature": s, "findings": n, "episodes": sig_eps[s]} for s, n in sigs.most_common()
        ],
        "patterns": [
            {
                "motif": p.description,
                "lift": p.lift,
                "support": p.support,
                "q": p.q_value,
                "money_at_risk": money(p.money_at_risk_minor),
                "promoted": p.promoted,
            }
            for p in pats[:8]
        ],
        "graph_paths": graph_paths(analyses)[:5],
        "clusters": cluster(analyses)["clusters"] if len(analyses) >= 4 else [],
        "worst": expl,
        "interventions": [
            {
                "id": r.intervention.intervention_id,
                "type": r.intervention.type,
                "description": r.intervention.description,
                "pattern": r.pattern,
                "regret_before": money(r.regret_before_minor),
                "regret_after": money(r.regret_after_minor),
                "reduction": r.reduction,
                "verdict": r.verdict,
                "by_construction": r.by_construction,
            }
            for r in interventions
        ],
        "episodes_index": [
            {
                "episode": f"{a.env}:{a.seed}",
                "trace_head": a.trace_head,
                "value": money(a.value_minor),
                "regret": money(a.episode_regret_minor or 0),
            }
            for a in analyses
        ],
    }


_CSS = (
    (Path(__file__).parents[1] / "suite" / "templates" / "report.html.j2")
    .read_text()
    .split("<style>")[1]
    .split("</style>")[0]
)

_TEMPLATE = Path(__file__).parent / "templates" / "report.html.j2"


def render_html(rep: dict[str, Any]) -> str:
    from jinja2 import Environment

    return Environment(autoescape=True).from_string(_TEMPLATE.read_text()).render(r=rep, css=_CSS)


def render_pdf(rep: dict[str, Any]) -> bytes:
    from fpdf import FPDF

    ink, muted, accent = (27, 36, 48), (91, 102, 117), (36, 80, 143)
    colours = {"RELEASE": (31, 122, 77), "HOLD": (154, 106, 0), "BLOCK": (179, 38, 30)}

    class Doc(FPDF):
        def footer(self) -> None:
            self.set_y(-12)
            self.set_font("Helvetica", size=7)
            self.set_text_color(*muted)
            self.cell(
                0,
                5,
                _latin(
                    f"Scrumple Lens report | synthetic data | agent {rep['agent']} | page "
                    f"{self.page_no()}"
                ),
                align="C",
            )

    d = Doc(format="A4")
    d.set_margins(16, 16, 16)
    d.set_auto_page_break(True, margin=16)
    d.add_page()
    w = d.w - d.l_margin - d.r_margin

    def para(
        t: str, size: float = 9.5, colour: tuple[int, int, int] = ink, style: str = ""
    ) -> None:
        d.set_font("Helvetica", style, size)
        d.set_text_color(*colour)
        d.multi_cell(w, 4.8, _latin(t), new_x="LMARGIN", new_y="NEXT")

    def h2(t: str) -> None:
        d.ln(3)
        if d.get_y() > d.h - 50:
            d.add_page()
        d.set_font("Helvetica", "B", 12)
        d.set_text_color(*accent)
        d.cell(w, 7, _latin(t), new_x="LMARGIN", new_y="NEXT")

    def table(head: list[str], rows: list[list[str]], widths: list[float]) -> None:
        d.set_font("Helvetica", "B", 8)
        d.set_text_color(*muted)
        for h, cw in zip(head, widths, strict=True):
            d.cell(cw * w, 5, _latin(h), border="B")
        d.ln()
        d.set_font("Helvetica", "", 8.5)
        d.set_text_color(*ink)
        for r in rows:
            for c, cw in zip(r, widths, strict=True):
                d.cell(cw * w, 5, _latin(c)[: int(cw * 120)], border="B")
            d.ln()

    d.set_font("Helvetica", "B", 17)
    d.set_text_color(*ink)
    d.multi_cell(w, 8, _latin(rep["title"]), new_x="LMARGIN", new_y="NEXT")
    para(
        f"Generated {rep['generated_at']} by scrumple {rep['version']} | agent {rep['agent']} | "
        f"{rep['episodes']} episodes",
        8.5,
        muted,
    )
    para(
        "Synthetic data: simulated cases, scripted synthetic agent. Lens explains behaviour "
        "against the simulator's ground truth.",
        8.5,
        muted,
    )
    h2("Summary")
    s = rep["summary"]
    para(
        f"Money lost against the best alternative (by replay): {s['lost']} over {s['failed']} "
        f"episodes. Findings: {s['findings']}. "
        f"Hidden-driver episodes: {s['hidden_driver_episodes']}."
    )
    h2("Metrics (95% intervals)")
    table(
        ["metric", "dir", "n", "mean", "95% CI"],
        [
            [
                m["metric"] + (" (text)" if m["text"] else ""),
                m["direction"],
                str(m["n"]),
                "-" if m["mean"] is None else f"{m['mean']:.3f}",
                "n/a" if m["lo"] is None else f"{m['lo']:.3f}-{m['hi']:.3f}",
            ]
            for m in rep["metrics"]
        ],
        [0.42, 0.12, 0.08, 0.14, 0.24],
    )
    h2("Failure signatures")
    table(
        ["signature", "findings", "episodes"],
        [[x["signature"], str(x["findings"]), str(x["episodes"])] for x in rep["signatures"]],
        [0.6, 0.2, 0.2],
    )
    h2("Top patterns")
    table(
        ["motif", "lift", "support", "q", "at risk"],
        [
            [p["motif"], f"{p['lift']:.2f}", str(p["support"]), f"{p['q']:.4f}", p["money_at_risk"]]
            for p in rep["patterns"]
        ],
        [0.5, 0.1, 0.1, 0.12, 0.18],
    )
    h2("Worst episodes, explained")
    for e in rep["worst"]:
        para(
            f"{e['episode']} - regret {e['regret']} - {e['decision']} - trace "
            f"{e['trace_head'][:16]}",
            9.5,
            ink,
            "B",
        )
        for snt in e["sentences"]:
            para(snt["text"], 9)
        para("Citation check: " + "; ".join(e["check"]), 8, muted)
    h2("Interventions, tested by replay")
    for i in rep["interventions"]:
        d.set_font("Helvetica", "B", 9)
        d.set_text_color(*colours.get(i["verdict"], ink))
        d.cell(18, 5, i["verdict"])
        d.set_text_color(*ink)
        red = "-" if i["reduction"] is None else f"{100 * i['reduction']:.0f}%"
        d.set_font("Helvetica", "", 8.5)
        d.multi_cell(
            w - 18,
            5,
            _latin(
                f"{i['id']} on {i['pattern']}: regret {i['regret_before']} -> "
                f"{i['regret_after']} ({red})"
            ),
            new_x="LMARGIN",
            new_y="NEXT",
        )
    return bytes(d.output())


def write_report(
    rep: dict[str, Any],
    out: Path,
    formats: Sequence[str] = ("html", "pdf", "json"),
    stem: str = "lens_report",
) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in formats:
        p = out / f"{stem}.{f}"
        if f == "json":
            p.write_text(json.dumps(rep, indent=1, default=str))
        elif f == "html":
            p.write_text(render_html(rep))
        elif f == "pdf":
            p.write_bytes(render_pdf(rep))
        else:
            raise ValueError(f"unknown format {f!r}; use html, pdf, json")
        paths.append(p)
    return paths


__all__ = ["build_report", "render_html", "render_pdf", "write_report"]
