"""`scrumple gate ci`: the agent release gate for CI.

Compares a candidate agent's suite run with a baseline run on the same plan using the
suite report's release test (`scruple.suite.report.release_test`: anytime-valid betting
e-processes; per-environment regressions through e-BH) and turns the verdict into
what a CI system needs:

- an exit code: 0 RELEASE, 1 BLOCK, and for HOLD 1 (`--on-hold fail`, the default:
  not enough evidence fails closed) or 0 (`--on-hold pass`); 2 for bad input;
- with `--format github`: a job summary (appended to `$GITHUB_STEP_SUMMARY`, or
  `--summary FILE`), workflow-command annotations on stdout (`::error`,
  `::warning`, `::notice`), a markdown PR comment body (`--comment-out`, default
  `scrumple-gate-comment.md`, marked so later pushes edit one comment), and step
  outputs in `$GITHUB_OUTPUT` (`verdict`, `exit-code`, `gate-pass-rate`);
- `--format json`: the decision as JSON; `--format text`: a few lines for a terminal.

Runs are suite run directories (`scrumple suite run`) or `scrumple report` directories
(the candidate's `run/` is used). Nothing here talks to the network; posting the
comment is `scrumple gate comment` (needs `GITHUB_TOKEN`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MARKER = "<!-- scrumple-agent-gate -->"
EXIT = {"RELEASE": 0, "BLOCK": 1}


def _run_dir(p: Path) -> Path:
    from scruple.reports.evidence_pack import resolve_run

    return resolve_run(p)[0]


def decide(
    candidate: Path,
    baseline: Path | None,
    *,
    alpha: float = 0.05,
    max_fail: float = 0.10,
    tolerance: float = 0.02,
    on_hold: str = "fail",
    salt: str | None = None,
) -> dict[str, Any]:
    from scruple.suite.report import build_report

    if on_hold not in ("fail", "pass"):
        raise ValueError("--on-hold is fail or pass")
    cand = _run_dir(candidate)
    base = _run_dir(baseline) if baseline is not None else None
    rep = build_report(
        cand, baseline=base, salt=salt, alpha=alpha, max_fail=max_fail, tolerance=tolerance
    )
    for f in rep["failure_modes"]:
        f["example"]["replay"] = f["example"]["replay"].replace(
            "uv run scruple suite", "uv run scrumple suite"
        )
    verdict = rep["executive"]["verdict"]
    code = EXIT.get(verdict, 1 if on_hold == "fail" else 0)
    return {
        "verdict": verdict,
        "exit_code": code,
        "on_hold": on_hold,
        "candidate": str(cand),
        "baseline": None if base is None else str(base),
        "report": rep,
    }


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def comment_markdown(dec: dict[str, Any]) -> str:
    rep = dec["report"]
    ex = rep["executive"]
    o = ex["overall"]
    rt = rep["release_test"]
    icon = {"RELEASE": "PASS", "HOLD": "HOLD", "BLOCK": "FAIL"}[dec["verdict"]]
    lines = [
        MARKER,
        f"## Scrumple agent release gate: **{dec['verdict']}** ({icon})",
        "",
        f"Candidate `{rep['agent']}`"
        + (f" against baseline `{rep['baseline']['agent']}`" if rep.get("baseline") else "")
        + f" on {rep['graded']} synthetic scenarios ({', '.join(rep['envs'])}).",
        "",
    ]
    lines += [f"- {r}" for r in ex["reasons"]]
    if dec["verdict"] == "HOLD":
        lines.append(
            f"- HOLD is configured to **{'fail' if dec['on_hold'] == 'fail' else 'pass'}** "
            "this check (`--on-hold`)."
        )
    lines += [
        "",
        "| metric | candidate | 95% CI |",
        "|---|---|---|",
        f"| gate pass | {o['gate_pass']}/{o['n']} ({_pct(o['gate_rate'])}) | "
        f"{_pct(o['gate_ci'][0])} - {_pct(o['gate_ci'][1])} |",
        f"| mean reward | {o['mean_reward']:.3f} | {o['reward_ci'][0]:.3f} - "
        f"{o['reward_ci'][1]:.3f} |",
        f"| critical failures | {ex['critical_failures']} | |",
    ]
    g = rep.get("regression")
    if g:
        lines += [
            f"| gate pass vs baseline | {g['gate_rate_diff']:+.3f} | "
            f"{g['gate_rate_diff_ci'][0]:+.3f} - {g['gate_rate_diff_ci'][1]:+.3f} |",
            f"| reward vs baseline | {g['reward_diff']:+.3f} | {g['reward_diff_ci'][0]:+.3f} - "
            f"{g['reward_diff_ci'][1]:+.3f} |",
            f"| newly failing / newly passing | {g['n_new_failures']} / {g['n_fixed']} | |",
        ]
        if g["per_env"]:
            lines += [
                "",
                "| environment | pairs | candidate gate | baseline gate | reward diff (95% CI) |",
                "|---|---|---|---|---|",
            ]
            lines += [
                f"| {e['env']} | {e['pairs']} | {e['candidate_gate']} | {e['baseline_gate']} | "
                f"{e['reward_diff']:+.3f} ({e['reward_diff_ci'][0]:+.3f}, "
                f"{e['reward_diff_ci'][1]:+.3f}) |"
                for e in g["per_env"]
            ]
    if rep["failure_modes"]:
        lines += ["", "**Top failure modes**", ""]
        for f in rep["failure_modes"][:5]:
            lines.append(
                f"- {'**critical** ' if f['critical'] else ''}{f['title']}: {f['scenarios']} "
                f"scenarios; replay `{f['example']['replay']}`"
            )
    lines += [
        "",
        f"<sub>Anytime-valid release test (betting e-processes) at alpha {rt['alpha']}, target "
        f"gate pass rate {100 * (1 - rt['max_fail']):.0f}%"
        + (f", regression tolerance {rt['tolerance']} reward" if "tolerance" in rt else "")
        + f". Plan `{rep['hashes']['plan_hash'][:16]}`, run `{rep['hashes']['run_hash'][:16]}`. "
        "Synthetic data; results describe behaviour on the Scrumple simulator.</sub>",
    ]
    return "\n".join(lines) + "\n"


def _esc(s: str) -> str:
    """Escape a workflow-command message (GitHub's rules for %, CR and LF)."""
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _prop(s: str) -> str:
    """Escape a workflow-command property value (adds ':' and ',')."""
    return _esc(s).replace(":", "%3A").replace(",", "%2C")


def annotation_lines(dec: dict[str, Any]) -> list[str]:
    rep = dec["report"]
    v = dec["verdict"]
    reasons = "; ".join(rep["executive"]["reasons"])
    level = {"RELEASE": "notice", "BLOCK": "error"}.get(
        v, "error" if dec["on_hold"] == "fail" else "warning"
    )
    out = [f"::{level} title=Scrumple gate {v}::{_esc(reasons)}"]
    for e in rep["release_test"].get("regressed_envs", []):
        out.append(
            f"::error title={_prop('Regression in ' + e)}::"
            + _esc(f"e-BH flags a reward regression against the baseline in {e}")
        )
    for f in rep["failure_modes"][:10]:
        lvl = "error" if f["critical"] else "warning"
        out.append(
            f"::{lvl} title={_prop(f['title'])}::"
            + _esc(
                f"{f['scenarios']} scenarios failed {', '.join(f['checks'])}; replay: "
                f"{f['example']['replay']}"
            )
        )
    return out


def emit_github(
    dec: dict[str, Any],
    *,
    summary: Path | None,
    comment_out: Path,
    env: dict[str, str] | None = None,
) -> list[str]:
    """Write the job summary, the comment body and step outputs; return annotations."""
    e = os.environ if env is None else env
    md = comment_markdown(dec)
    comment_out.parent.mkdir(parents=True, exist_ok=True)
    comment_out.write_text(md)
    target = summary or (Path(e["GITHUB_STEP_SUMMARY"]) if e.get("GITHUB_STEP_SUMMARY") else None)
    if target is not None:
        with target.open("a") as fh:
            fh.write(md.replace(MARKER + "\n", ""))
    out_file = e.get("GITHUB_OUTPUT")
    if out_file:
        o = dec["report"]["executive"]["overall"]
        with Path(out_file).open("a") as fh:
            fh.write(f"verdict={dec['verdict']}\n")
            fh.write(f"exit-code={dec['exit_code']}\n")
            fh.write(f"gate-pass-rate={o['gate_rate']}\n")
            fh.write(f"comment-file={comment_out}\n")
    return annotation_lines(dec)


def as_json(dec: dict[str, Any]) -> str:
    rep = dec["report"]
    return json.dumps(
        {
            "verdict": dec["verdict"],
            "exit_code": dec["exit_code"],
            "on_hold": dec["on_hold"],
            "reasons": rep["executive"]["reasons"],
            "overall": rep["executive"]["overall"],
            "regression": rep.get("regression"),
            "release_test": rep["release_test"],
            "candidate": dec["candidate"],
            "baseline": dec["baseline"],
            "hashes": rep["hashes"],
        },
        indent=2,
        sort_keys=True,
    )


__all__ = ["MARKER", "annotation_lines", "as_json", "comment_markdown", "decide", "emit_github"]
