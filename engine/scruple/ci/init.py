"""`scrumple ci init`: add the release gate to a repository.

Writes three files under the target directory: `scruple.toml`, a starter candidate
rule (`rules/candidate.json`, the synthetic library's example rule, to replace with
your agent's), and `.github/workflows/scrumple-gate.yml`, which runs the release-gate
action on every pull request. Existing files are left alone unless `force`; with
`dry_run` nothing is written and the plan is returned.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from scruple.ci.config import CandidateFile
from scruple.registry import Provenance
from scruple.sim.library import GOOD_RULE

ACTION_REPO = "thedhruvhegde/scruple"
DEFAULT_REF = "main"
CONFIG_PATH = "scruple.toml"
CANDIDATE_PATH = "rules/candidate.json"
WORKFLOW_PATH = ".github/workflows/scrumple-gate.yml"
STARTER_CASES = 200  # a small, quick first run

STARTER_TOML = f"""\
# Scrumple release gate. Docs: engine/docs/QUICKSTART_CI.md in the Scrumple repository.
# Every number the gate reports comes from synthetic held-out cases.

[candidate]
file = "{CANDIDATE_PATH}"   # the rule your agent proposes: rule_id, spec, owner, provenance

[gate]
# A small, quick first run. Raise both (3000 is a good start) for enough evidence to RELEASE.
# Needs SCRUMPLE_API_KEY on a paid plan; the plan sets the most cases a run may use.
n_cases = {STARTER_CASES}
canary_n_cases = {STARTER_CASES}

[ci]
# HOLD means "not enough evidence". On {STARTER_CASES} cases many real improvements
# HOLD, so the starter fails the check on BLOCK only. Set true to fail on HOLD too.
fail_on_hold = false
scorecard = "scrumple-scorecard.json"
"""


def starter_workflow(ref: str = DEFAULT_REF) -> str:
    return f"""\
# Scrumple release gate: replays the candidate rule on synthetic held-out cases and
# reports RELEASE, HOLD or BLOCK on every pull request.
name: scrumple gate
on:
  pull_request:
  workflow_dispatch:
permissions:
  contents: read
  pull-requests: write   # the PR comment
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - id: scrumple
        uses: {ACTION_REPO}@{ref}   # pin to a commit SHA for production
        with:
          config: {CONFIG_PATH}
          mode: gate               # fails the job on BLOCK; "report" never fails it
          api-key: ${{{{ secrets.SCRUMPLE_API_KEY }}}}   # required
      - if: always()
        uses: actions/upload-artifact@v4
        with:
          name: scrumple-scorecard
          path: ${{{{ steps.scrumple.outputs.scorecard }}}}
"""


def starter_candidate() -> str:
    cand = CandidateFile(
        rule_id="example-inr-contest",
        spec=GOOD_RULE,
        owner="your-team",
        provenance=Provenance(agent_id="your-agent", notes="starter example; replace"),
    )
    return json.dumps(cand.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


@dataclass(frozen=True)
class Planned:
    path: Path
    content: str
    action: str  # "create", "overwrite" or "skip (exists)"


def plan_init(target: Path, ref: str = DEFAULT_REF, force: bool = False) -> list[Planned]:
    files = (
        (CONFIG_PATH, STARTER_TOML),
        (CANDIDATE_PATH, starter_candidate()),
        (WORKFLOW_PATH, starter_workflow(ref)),
    )
    out: list[Planned] = []
    for rel, content in files:
        p = target / rel
        exists = "overwrite" if force else "skip (exists)"
        action = exists if p.exists() else "create"
        out.append(Planned(p, content, action))
    return out


def init_repo(
    target: Path, ref: str = DEFAULT_REF, force: bool = False, dry_run: bool = False
) -> list[Planned]:
    if not target.is_dir():
        raise ValueError(f"{target} is not a directory")
    if not ref or any(c.isspace() for c in ref):
        raise ValueError("--ref must be a branch, tag or commit SHA")
    planned = plan_init(target, ref, force)
    if not dry_run:
        for f in planned:
            if f.action != "skip (exists)":
                f.path.parent.mkdir(parents=True, exist_ok=True)
                f.path.write_text(f.content)
    return planned


__all__ = [
    "ACTION_REPO",
    "CANDIDATE_PATH",
    "CONFIG_PATH",
    "STARTER_CASES",
    "STARTER_TOML",
    "WORKFLOW_PATH",
    "Planned",
    "init_repo",
    "plan_init",
    "starter_candidate",
    "starter_workflow",
]
