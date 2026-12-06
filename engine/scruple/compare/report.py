"""HTML, PDF and JSON for a version comparison, in the suite report's style."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scruple.suite.report import _latin

_CSS = """
:root{--ink:#1b2430;--muted:#5b6675;--line:#dfe3e8;--bg:#ffffff;--panel:#f6f8fa;--accent:#24508f;
--ok:#1f7a4d;--warn:#9a6a00;--bad:#b3261e}
@media (prefers-color-scheme: dark){:root{--ink:#e7ebf0;--muted:#a3adba;--line:#323a45;--bg:#14181e;
--panel:#1c222a;--accent:#8db4ef;--ok:#5fc48e;--warn:#e0b44c;--bad:#f08079}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,
"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:1040px;margin:0 auto;padding:32px 16px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:36px 0 10px;padding-bottom:6px;
border-bottom:1px solid var(--line)}
.muted{color:var(--muted)}.small{font-size:13px}
.banner{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:10px 14px;
margin:14px 0;font-size:13px}
.verdict{display:flex;gap:18px;align-items:center;border:1px solid var(--line);border-radius:8px;
padding:16px 18px;margin:18px 0;background:var(--panel);flex-wrap:wrap}
.badge{font-weight:700;font-size:18px;padding:8px 16px;border-radius:6px;color:#fff;letter-spacing:.04em}
.B_BETTER,.B_NON_INFERIOR{background:var(--ok)}.INCONCLUSIVE{background:var(--warn)}
.B_WORSE{background:var(--bad)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:12px 0}
.kpi{border:1px solid var(--line);border-radius:6px;padding:12px}.kpi .v{font-size:22px;font-weight:650}
.kpi .l{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.05em}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13.5px;margin:6px 0 10px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
td.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.bad{color:var(--bad);font-weight:600}.good{color:var(--ok);font-weight:600}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}
pre{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:10px;
overflow-x:auto;white-space:pre-wrap;word-break:break-all}
"""  # noqa: E501

_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ r.title }}</title><style>{{ css }}</style></head><body><main>
<h1>{{ r.title }}</h1>
<div class="muted small">Generated {{ r.generated_at }} by scrumple {{ r.scruple_version }} &middot;
plan <code>{{ r.plan_hash[:16] }}</code> &middot; {{ r.pairs }} paired scenarios</div>
<div class="banner"><strong>Synthetic data.</strong> Both versions ran on the same simulated scenarios
(same seeds, same case types). Nothing here measures real-world financial outcomes.</div>

<h2>Verdict</h2>
<div class="verdict"><span class="badge {{ r.paired_test.verdict }}">{{ r.paired_test.verdict|replace('_', ' ') }}</span>
<div><div>{{ r.paired_test.why }}.</div>
<div class="muted small">Release verdicts: A <strong>{{ r.a.verdict }}</strong>, B <strong>{{ r.b.verdict }}</strong>
({{ r.verdict_change }}); B against A as baseline: <strong>{{ r.paired_release.verdict }}</strong>.
Anytime-valid at alpha {{ r.paired_test.alpha }}, tolerance {{ r.paired_test.tolerance }} reward.</div></div></div>
<div class="kpis">
<div class="kpi"><div class="l">A</div><div class="v"><code>{{ r.a.agent }}</code></div><div class="muted small">{{ r.a.graded }} graded</div></div>
<div class="kpi"><div class="l">B</div><div class="v"><code>{{ r.b.agent }}</code></div><div class="muted small">{{ r.b.graded }} graded</div></div>
<div class="kpi"><div class="l">Gate pass A &rarr; B</div><div class="v">{{ pct(r.overall.gate_a) }} &rarr; {{ pct(r.overall.gate_b) }}</div>
<div class="muted small">paired diff {{ sgn(r.overall.gate_diff) }} [{{ sgn(r.overall.gate_diff_ci[0]) }}, {{ sgn(r.overall.gate_diff_ci[1]) }}]</div></div>
<div class="kpi"><div class="l">Mean reward A &rarr; B</div><div class="v">{{ "%.3f"|format(r.overall.reward_a) }} &rarr; {{ "%.3f"|format(r.overall.reward_b) }}</div>
<div class="muted small">paired diff {{ sgn(r.overall.reward_diff) }} [{{ sgn(r.overall.reward_diff_ci[0]) }}, {{ sgn(r.overall.reward_diff_ci[1]) }}]</div></div>
</div>

{% macro slices(rows, first) %}<div class="tw"><table><tr><th>{{ first }}</th><th>pairs</th><th>gate A</th><th>gate B</th>
<th>gate diff (95% CI)</th><th>reward diff (95% CI)</th></tr>
{% for s in rows %}<tr><td>{{ s.name }}</td><td class="n">{{ s.pairs }}</td><td class="n">{{ pct(s.gate_a) }}</td><td class="n">{{ pct(s.gate_b) }}</td>
<td class="n {% if s.gate_diff_ci[1] < 0 %}bad{% elif s.gate_diff_ci[0] > 0 %}good{% endif %}">{{ sgn(s.gate_diff) }} [{{ sgn(s.gate_diff_ci[0]) }}, {{ sgn(s.gate_diff_ci[1]) }}]</td>
<td class="n {% if s.reward_diff_ci[1] < 0 %}bad{% elif s.reward_diff_ci[0] > 0 %}good{% endif %}">{{ sgn(s.reward_diff) }} [{{ sgn(s.reward_diff_ci[0]) }}, {{ sgn(s.reward_diff_ci[1]) }}]</td></tr>
{% endfor %}</table></div>{% endmacro %}
<h2>By environment</h2>
{{ slices(r.by_env, "environment") }}
<h2>By case type</h2>
{{ slices(r.by_case_type[:20], "case type") }}

<h2>Paired test</h2>
<div class="tw"><table><tr><th>hypothesis (H0)</th><th>n</th><th>max e-value</th><th>threshold</th><th>rejected</th></tr>
{% for k, t in r.paired_test.tests.items() %}<tr><td>{{ labels[k] }}</td><td class="n">{{ t.n }}</td><td class="n">{{ "%.2f"|format(t.max_e_value) }}</td>
<td class="n">{{ r.paired_test.threshold_e }}</td><td>{{ yn(t.rejected) }}</td></tr>{% endfor %}</table></div>
<p class="muted small">Betting e-processes on the paired differences B &minus; A, read in the plan's outcome-blind order.</p>

<h2>Decisions that flipped</h2>
<p>{{ r.flip_counts.get('regression', 0) }} regressions (A passed the gate, B failed), {{ r.flip_counts.get('fix', 0) }} fixes,
{{ r.flip_counts.get('decision', 0) }} other decision changes.</p>
{% for f in r.flips[:15] %}<details><summary>{{ f.kind }}: <code>{{ f.scenario_id }}</code> ({{ f.family }}), reward {{ sgn(f.reward_diff) }}</summary>
<div class="small">A decided: <code>{{ f.decision_a|join(', ') or '(no action)' }}</code><br>
B decided: <code>{{ f.decision_b|join(', ') or '(no action)' }}</code></div>
<pre>{{ f.replay_a }}
{{ f.replay_b }}</pre></details>{% endfor %}

<h2>Newly failing hard checks</h2>
{% if r.newly_failing_checks %}<div class="tw"><table><tr><th>check</th><th>scenarios</th><th>examples</th></tr>
{% for c in r.newly_failing_checks %}<tr><td class="bad">{{ c.check }}</td><td class="n">{{ c.scenarios }}</td><td><code>{{ c.examples|join(', ') }}</code></td></tr>{% endfor %}
</table></div>{% else %}<p>None: no hard check fails in B on a scenario where it passed in A.</p>{% endif %}
{% if r.fixed_checks %}<p class="muted small">Fixed in B: {% for c in r.fixed_checks %}{{ c.check }} &times;{{ c.scenarios }}{% if not loop.last %}, {% endif %}{% endfor %}.</p>{% endif %}

<h2>Lens behaviour shifts</h2>
{% if r.lens.pairs_analysed %}<p>{{ r.lens.pairs_analysed }} pairs analysed ({{ r.lens.envs|join(', ') }}). {{ r.lens.hidden_drivers }}.</p>
<div class="tw"><table><tr><th>act</th><th>share A</th><th>share B</th><th>shift</th></tr>
{% for k, v in r.lens.act_shift.items() %}<tr><td>{{ k }}</td><td class="n">{{ pct(r.lens.act_profile_a.get(k, 0)) }}</td><td class="n">{{ pct(r.lens.act_profile_b.get(k, 0)) }}</td><td class="n">{{ sgn(v) }}</td></tr>{% endfor %}
</table></div>
<div class="tw"><table><tr><th>metric</th><th>n</th><th>mean diff B &minus; A (95% CI)</th></tr>
{% for k, m in r.lens.metric_diff.items() %}<tr><td>{{ k }}</td><td class="n">{{ m.n }}</td><td class="n">{{ sgn(m.diff) }} [{{ sgn(m.lo) }}, {{ sgn(m.hi) }}]</td></tr>{% endfor %}
</table></div>{% else %}<p class="muted">{{ r.lens.note or 'No pair could be analysed.' }}</p>{% endif %}

<h2>Limitations</h2><ul>{% for m in r.limitations %}<li>{{ m }}</li>{% endfor %}</ul>
<h2>Reproduce</h2><pre>{% for c in r.reproduce %}{{ c }}
{% endfor %}</pre>
</main></body></html>
"""  # noqa: E501

TEST_LABELS = {
    "reward_regression": "mean reward diff >= -tolerance (reject: B regressed)",
    "reward_non_inferior": "mean reward diff <= -tolerance (reject: B non-inferior)",
    "reward_better": "mean reward diff <= 0 (reject: B better)",
    "gate_worse": "mean gate diff >= 0 (reject: B passes less)",
    "gate_better": "mean gate diff <= 0 (reject: B passes more)",
}


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def _sgn(x: float | None) -> str:
    return "n/a" if x is None else f"{x:+.3f}"


def render_html(rep: dict[str, Any]) -> str:
    from jinja2 import Environment

    env = Environment(autoescape=True)
    return env.from_string(_TEMPLATE).render(
        r=rep,
        css=_CSS,
        pct=_pct,
        sgn=_sgn,
        yn=lambda b: "yes" if b else "no",
        labels=TEST_LABELS,
    )


def render_pdf(rep: dict[str, Any]) -> bytes:
    from fpdf import FPDF

    ink, muted, accent = (27, 36, 48), (91, 102, 117), (36, 80, 143)
    colours = {
        "B_BETTER": (31, 122, 77),
        "B_NON_INFERIOR": (31, 122, 77),
        "INCONCLUSIVE": (154, 106, 0),
        "B_WORSE": (179, 38, 30),
    }

    class Doc(FPDF):
        def footer(self) -> None:
            self.set_y(-12)
            self.set_font("Helvetica", size=7)
            self.set_text_color(*muted)
            self.cell(
                0,
                5,
                _latin(
                    f"Scrumple version comparison | synthetic data | plan {rep['plan_hash'][:16]} "
                    f"| page {self.page_no()}"
                ),
                align="C",
            )

    d = Doc(format="A4")
    d.set_margins(16, 16, 16)
    d.set_auto_page_break(True, margin=16)
    d.add_page()
    w = d.w - d.l_margin - d.r_margin

    def h2(t: str) -> None:
        d.ln(3)
        if d.get_y() > d.h - 50:
            d.add_page()
        d.set_font("Helvetica", "B", 12)
        d.set_text_color(*accent)
        d.cell(w, 7, _latin(t), new_x="LMARGIN", new_y="NEXT")
        d.set_draw_color(223, 227, 232)
        d.line(d.l_margin, d.get_y(), d.l_margin + w, d.get_y())
        d.ln(2)

    def para(t: str, size: float = 9, colour: tuple[int, int, int] = ink, style: str = "") -> None:
        d.set_font("Helvetica", style, size)
        d.set_text_color(*colour)
        d.multi_cell(w, 4.6, _latin(t), new_x="LMARGIN", new_y="NEXT")
        d.ln(0.5)

    def table(head: list[str], rows: list[list[str]], widths: Sequence[float]) -> None:
        tot = sum(widths)
        ws = [w * x / tot for x in widths]
        d.set_font("Helvetica", "B", 7.5)
        d.set_text_color(*muted)
        d.set_fill_color(246, 248, 250)
        for h, x in zip(head, ws, strict=True):
            d.cell(x, 6, _latin(h), border="B", fill=True)
        d.ln()
        d.set_font("Helvetica", "", 8)
        d.set_text_color(*ink)
        for r in rows:
            if d.get_y() > d.h - 22:
                d.add_page()
            for v, x in zip(r, ws, strict=True):
                s = _latin(v)
                while d.get_string_width(s) > x - 1.5 and len(s) > 4:
                    s = s[:-4] + "..."
                d.cell(x, 5.2, s, border="B")
            d.ln()
        d.ln(1.5)

    d.set_font("Helvetica", "B", 17)
    d.set_text_color(*ink)
    d.multi_cell(w, 8, _latin(rep["title"]), new_x="LMARGIN", new_y="NEXT")
    para(
        f"Generated {rep['generated_at']} by scruple {rep['scruple_version']}. "
        f"A: {rep['a']['agent']}; "
        f"B: {rep['b']['agent']}; {rep['pairs']} paired scenarios.",
        8.5,
        muted,
    )
    para(
        "SYNTHETIC DATA. Both versions ran on the same simulated scenarios.",
        8.5,
        (154, 106, 0),
        "B",
    )
    h2("Verdict")
    pt = rep["paired_test"]
    y = d.get_y()
    d.set_fill_color(*colours.get(pt["verdict"], accent))
    d.set_text_color(255, 255, 255)
    d.set_font("Helvetica", "B", 11)
    d.cell(44, 12, pt["verdict"].replace("_", " "), align="C", fill=True)
    d.set_xy(d.l_margin + 48, y)
    d.set_text_color(*ink)
    d.set_font("Helvetica", "", 9)
    d.multi_cell(
        w - 48,
        4.6,
        _latin(
            f"{pt['why']}. Release verdicts {rep['verdict_change']}; B against A as baseline: "
            f"{rep['paired_release']['verdict']}."
        ),
    )
    d.set_y(max(d.get_y(), y + 13) + 2)
    o = rep["overall"]
    para(
        f"Gate pass {_pct(o['gate_a'])} -> {_pct(o['gate_b'])}, paired diff {_sgn(o['gate_diff'])} "
        f"[{_sgn(o['gate_diff_ci'][0])}, {_sgn(o['gate_diff_ci'][1])}]. Mean reward "
        f"{o['reward_a']:.3f} -> {o['reward_b']:.3f}, paired diff {_sgn(o['reward_diff'])} "
        f"[{_sgn(o['reward_diff_ci'][0])}, {_sgn(o['reward_diff_ci'][1])}]."
    )

    def rows(xs: list[dict[str, Any]]) -> list[list[str]]:
        return [
            [
                s["name"],
                str(s["pairs"]),
                _pct(s["gate_a"]),
                _pct(s["gate_b"]),
                f"{_sgn(s['gate_diff'])} [{_sgn(s['gate_diff_ci'][0])}, "
                f"{_sgn(s['gate_diff_ci'][1])}]",
                f"{_sgn(s['reward_diff'])} [{_sgn(s['reward_diff_ci'][0])}, "
                f"{_sgn(s['reward_diff_ci'][1])}]",
            ]
            for s in xs
        ]

    head = ["slice", "pairs", "gate A", "gate B", "gate diff (95% CI)", "reward diff (95% CI)"]
    widths = [36, 9, 10, 10, 30, 30]
    h2("By environment")
    table(head, rows(rep["by_env"]), widths)
    h2("By case type")
    table(head, rows(rep["by_case_type"][:20]), widths)
    h2("Paired test")
    table(
        ["hypothesis", "n", "max e-value", "rejected"],
        [
            [
                TEST_LABELS[k],
                str(t["n"]),
                f"{t['max_e_value']:.2f}",
                "yes" if t["rejected"] else "no",
            ]
            for k, t in pt["tests"].items()
        ],
        [60, 8, 14, 10],
    )
    h2("Decisions that flipped")
    fc = rep["flip_counts"]
    para(
        f"{fc.get('regression', 0)} regressions, {fc.get('fix', 0)} fixes, "
        f"{fc.get('decision', 0)} other decision changes."
    )
    if rep["flips"]:
        table(
            ["kind", "scenario", "case type", "reward diff", "replay (B)"],
            [
                [f["kind"], f["scenario_id"], f["family"], _sgn(f["reward_diff"]), f["replay_b"]]
                for f in rep["flips"][:20]
            ],
            [14, 26, 26, 12, 50],
        )
    h2("Newly failing hard checks")
    if rep["newly_failing_checks"]:
        table(
            ["check", "scenarios", "examples"],
            [
                [c["check"], str(c["scenarios"]), ", ".join(c["examples"])]
                for c in rep["newly_failing_checks"]
            ],
            [20, 12, 70],
        )
    else:
        para("None.")
    h2("Lens behaviour shifts")
    ln = rep["lens"]
    if ln.get("pairs_analysed"):
        para(f"{ln['pairs_analysed']} pairs analysed. {ln['hidden_drivers']}.", 8.5)
        table(
            ["act", "share A", "share B", "shift"],
            [
                [
                    k,
                    _pct(ln["act_profile_a"].get(k, 0)),
                    _pct(ln["act_profile_b"].get(k, 0)),
                    _sgn(v),
                ]
                for k, v in ln["act_shift"].items()
            ],
            [30, 15, 15, 15],
        )
        table(
            ["metric", "n", "mean diff B - A (95% CI)"],
            [
                [k, str(m["n"]), f"{_sgn(m['diff'])} [{_sgn(m['lo'])}, {_sgn(m['hi'])}]"]
                for k, m in ln["metric_diff"].items()
            ],
            [40, 10, 40],
        )
    else:
        para(ln.get("note", "No pair could be analysed."), 8.5, muted)
    h2("Limitations")
    for m in rep["limitations"]:
        para("- " + m, 8.5)
    h2("Reproduce")
    d.set_font("Courier", "", 7.5)
    for c in rep["reproduce"]:
        d.multi_cell(w, 4, _latin(c), align="L", new_x="LMARGIN", new_y="NEXT")
    return bytes(d.output())


def write_compare(rep: dict[str, Any], out: Path, formats: Sequence[str]) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in formats:
        match f:
            case "json":
                p = out / "compare.json"
                p.write_text(json.dumps(rep, indent=1, sort_keys=True, default=str) + "\n")
            case "html":
                p = out / "compare.html"
                p.write_text(render_html(rep))
            case "pdf":
                p = out / "compare.pdf"
                p.write_bytes(render_pdf(rep))
            case _:
                raise ValueError(f"unknown format {f!r}; use html, pdf, json")
        paths.append(p)
    return paths


__all__ = ["render_html", "render_pdf", "write_compare"]
