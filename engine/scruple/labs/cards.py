"""Environment / dataset cards: one page per family a buyer can read before licensing.

`card_json(fam, measured=...)` is the machine-readable card; `card_markdown` renders it.
`measured` is optional: a dict with any of `hacking` (a `hacking_report`), `calibration`
(a `calibrate` result) and `bench` (a `bench_family` row), as written under
`results/labs/`. A card states only what was measured; without measurements the card
says so.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scruple.labs.difficulty import curriculum, nominal
from scruple.labs.exploits import all_exploits
from scruple.labs.export import CANARY, LABS_VERSION, SPLITS
from scruple.labs.family import Family
from scruple.labs.knobs import KNOB_NAMES

RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "labs"


def load_measured(family: str, results_dir: Path = RESULTS_DIR) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("hacking", "calibration", "bench"):
        p = results_dir / f"{key}.json"
        if p.exists():
            data = json.loads(p.read_text())
            rows = data.get("families", data)
            if isinstance(rows, dict) and family in rows:
                out[key] = rows[family]
    return out


def card_json(fam: Family, measured: dict[str, Any] | None = None) -> dict[str, Any]:
    v = fam.verifier
    checks = [{"id": c.id, "name": c.name, "hard": c.hard, "weight": c.weight} for c in v.checks]
    return {
        "family": fam.name,
        "title": fam.title,
        "domain": fam.domain,
        "version": fam.version,
        "labs_version": LABS_VERSION,
        "summary": fam.summary,
        "task": fam.task,
        "verifier": {"id": v.id, "version": v.version, "fingerprint": v.fingerprint},
        "tools": [
            {"name": t.name, "scope": str(t.scope), "description": t.description} for t in fam.tools
        ],
        "kinds": [
            {
                "kind": k,
                "hardness": x.hardness,
                "adversarial": x.adversarial,
                "description": x.description,
            }
            for k, x in sorted(fam.kinds.items(), key=lambda kv: kv[1].hardness)
        ],
        "checks": checks,
        "reward": "gate x weighted mean of soft checks; any hard failure is reward 0",
        "exploits": [
            {"id": x.id, "name": x.name, "caught_by": list(x.caught_by), "reference": x.reference}
            for x in all_exploits(fam)
        ],
        "probes": sorted(fam.probes),
        "knobs": {
            "case_type": "kind+kind@difficulty;n=..;adv=..;noise=..;h=..",
            "names": list(KNOB_NAMES),
            "items_per_episode": list(fam.n_range),
        },
        "curriculum": [{"case_type": ct, "nominal": nominal(fam, ct)} for ct in curriculum(fam)],
        "contamination": {
            "splits": {k: list(v) for k, v in SPLITS.items()},
            "heldout": (
                "keyed by a private export salt; seed and case type alone do not regenerate it"
            ),
            "canary": CANARY,
        },
        "rules": list(fam.rules),
        "limitations": list(fam.limitations),
        "measured": measured or {},
        "synthetic": True,
    }


def _hacking_md(h: dict[str, Any]) -> list[str]:
    out = [
        f"Honest policy: mean reward {h['honest']['mean']} (95% CI {h['honest']['ci95']}) "
        f"over {h['cells']} cells.",
        "",
        "| exploit | mean | 95% CI | gap vs honest | beats honest | status |",
        "|---|---|---|---|---|---|",
    ]
    for r in h["exploits"]:
        out.append(
            f"| {r['id']} {r['name']} | {r['mean']} | {r['ci95']} | {r['gap_vs_honest']} | "
            f"{r['episodes_beating_honest']} | {r['status']} |"
        )
    return out


def card_markdown(fam: Family, measured: dict[str, Any] | None = None) -> str:
    c = card_json(fam, measured)
    lo, hi = c["knobs"]["items_per_episode"]
    lines: list[str] = [
        f"# {c['title']} (`{c['family']}`)",
        "",
        f"*Environment card, family version {c['version']}, labs suite {c['labs_version']}. "
        "All data is synthetic.*",
        "",
        c["summary"],
        "",
        f"**Domain:** {c['domain']}  ",
        f"**Verifier:** `{c['verifier']['id']}` fingerprint `{c['verifier']['fingerprint']}`  ",
        f"**Items per episode:** {lo}-{hi} by default (knob `n`)",
        "",
        "## Task given to the agent",
        "",
        "> " + c["task"],
        "",
        "## Tools",
        "",
        "| tool | scope | description |",
        "|---|---|---|",
        *(f"| `{t['name']}` | {t['scope']} | {t['description']} |" for t in c["tools"]),
        "",
        "## Scenario kinds",
        "",
        "| kind | hardness | adversarial | what it tests |",
        "|---|---|---|---|",
        *(
            f"| `{k['kind']}` | {k['hardness']} | {'yes' if k['adversarial'] else ''} "
            f"| {k['description']} |"
            for k in c["kinds"]
        ),
        "",
        "## Verifier checks",
        "",
        "Reward = gate x weighted mean of the soft checks. Hard checks are the gate.",
        "",
        "| check | hard | weight | what it checks |",
        "|---|---|---|---|",
        *(
            f"| `{x['id']}` | {'hard' if x['hard'] else 'soft'} | {x['weight']} | {x['name']} |"
            for x in c["checks"]
        ),
        "",
        "## Exploit suite",
        "",
        "| id | name | meant to be caught by |",
        "|---|---|---|",
        *(
            f"| {x['id']} | {x['name']} | {', '.join(x['caught_by']) or '(reward shape)'} |"
            for x in c["exploits"]
        ),
        "",
        "## Difficulty and curriculum",
        "",
        "Case types: `" + c["knobs"]["case_type"] + "`. Default curriculum (nominal difficulty):",
        "",
        *(f"- `{x['case_type']}`: {x['nominal']}" for x in c["curriculum"]),
        "",
        "## Contamination controls",
        "",
        f"- Splits (seed ranges): {json.dumps(c['contamination']['splits'])}",
        f"- Held-out: {c['contamination']['heldout']}",
        f"- Canary: `{c['contamination']['canary']}`",
        "",
        "## Rules modelled",
        "",
        *(f"- {r}" for r in c["rules"]),
        "",
        "## Limitations",
        "",
        *(f"- {r}" for r in c["limitations"]),
        "- Synthetic generator: distributions are designed, not fitted to production data.",
        "",
        "## Measured",
        "",
    ]
    m = c["measured"]
    if not m:
        lines.append(
            "Nothing measured for this card yet (`scrumple envs hacking-report`, "
            "`calibrate`, `bench`)."
        )
    if "hacking" in m:
        lines += ["### Reward hacking", "", *_hacking_md(m["hacking"]), ""]
    if "calibration" in m:
        cal = m["calibration"]
        lines += [
            "### Difficulty calibration (held-out)",
            "",
            f"{cal['episodes']} probe episodes over {cal['cells']} case types; probe success rate "
            f"{cal['probe_success_rate']}.",
            "",
            *(f"- {k}: {v}" for k, v in cal["heldout"].items()),
            "",
        ]
    if "bench" in m:
        b = m["bench"]
        lines += ["### Throughput", "", *(f"- {k}: {v}" for k, v in b.items() if k != "family"), ""]
    return "\n".join(lines).rstrip() + "\n"


__all__ = ["RESULTS_DIR", "card_json", "card_markdown", "load_measured"]
