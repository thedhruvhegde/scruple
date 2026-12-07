"""Injection: HTML in reports, CSV formulas, the GitHub Action's shell, path traversal.

Agent-controlled text (tool arguments, the agent's name, stop details, report titles)
and trace text must render as text in every HTML report, never as markup. Finding
covered: F-16 (scenario and incident ids from plan and bank files became file names
unchecked: `../../x` wrote outside the run directory), F-11 (Action outputs).
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.security.conftest import SuiteRun

ENGINE = Path(__file__).resolve().parents[2]
SRC = ENGINE / "scruple"
ACTION = ENGINE.parent / "integrations" / "github-action" / "action.yml"
PAYLOAD = '<script>alert("pwn")</script><img src=x onerror=alert(1)>{{7*7}}'


def _raw_markup(html: str) -> list[str]:
    return [m for m in ("<script>alert", "<img src=x onerror", "onerror=alert(1)>") if m in html]


def _poison(x: Any) -> Any:
    if isinstance(x, str):
        return x + PAYLOAD
    if isinstance(x, dict):
        return {k: _poison(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_poison(v) for v in x]
    return x


def _hostile_run(suite_run: SuiteRun, dest: Path) -> Path:
    """A run whose agent name, stop details and tool arguments carry markup."""
    run = suite_run.copy(suite_run.fake, dest)
    meta = json.loads((run / "run.json").read_text())
    meta["agent"] = "groq:fake" + PAYLOAD
    (run / "run.json").write_text(json.dumps(meta))
    for p in sorted((run / "items").glob("*.json")):
        rec = json.loads(p.read_text())
        rec["play"]["detail"] = PAYLOAD
        rec["play"]["calls"] = _poison(rec["play"]["calls"])
        p.write_text(json.dumps(rec))
    return run


# --- HTML ------------------------------------------------------------------------------------


def test_every_jinja_environment_autoescapes() -> None:
    bad = []
    for p in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("Environment"):
                kw = {k.arg: k.value for k in node.keywords}
                ae = kw.get("autoescape")
                ok = (isinstance(ae, ast.Constant) and ae.value is True) or (
                    isinstance(ae, ast.Call) and "select_autoescape" in ast.unparse(ae)
                )
                if not ok and "jinja" in p.read_text():
                    bad.append(f"{p.relative_to(SRC)}:{node.lineno}")
            if isinstance(node, ast.Call) and ast.unparse(node.func) in (
                "Markup",
                "markupsafe.Markup",
            ):
                bad.append(f"{p.relative_to(SRC)}:{node.lineno} Markup()")
    assert bad == []


def test_templates_mark_only_constants_safe() -> None:
    """`|safe` is allowed on the stylesheet and on numbers formatted by the template."""
    allowed = re.compile(
        r"\{\{\s*(css|\"%\.3f&ndash;%\.3f\"\|format\(m\.ci\[0\], m\.ci\[1\]\))\|safe"
    )
    for t in sorted([*SRC.rglob("*.j2"), *SRC.rglob("*.html")]):
        for m in re.finditer(r"\{\{[^}]*\|\s*safe", t.read_text()):
            assert allowed.match(m.group(0)), f"{t.relative_to(SRC)}: {m.group(0)}"
    for p in sorted(SRC.rglob("*.py")):  # templates kept inline in Python modules
        for m in re.finditer(r"\{\{[^}]*\|\s*safe", p.read_text()):
            assert allowed.match(m.group(0)), f"{p.relative_to(SRC)}: {m.group(0)}"


def test_suite_report_html_escapes_agent_controlled_text(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    from scruple.suite.report import build_report, render_html

    run = _hostile_run(suite_run, tmp_path / "run")
    rep = build_report(run, title="Report " + PAYLOAD)
    html = render_html(rep)
    assert _raw_markup(html) == []
    assert "&lt;script&gt;" in html or "&#34;pwn&#34;" in html or "&lt;img" in html


def test_compare_report_html_escapes_agent_controlled_text(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    from scruple.compare.analysis import compare_runs
    from scruple.compare.report import render_html

    a = _hostile_run(suite_run, tmp_path / "a")
    rep = compare_runs(a, suite_run.scripted, lens_n=0)
    assert _raw_markup(render_html(rep)) == []


def test_lens_report_html_escapes_trace_text() -> None:
    from scruple.lens.report import build_report, render_html

    rep = build_report([], title="Lens " + PAYLOAD, agent="agent" + PAYLOAD)
    assert _raw_markup(render_html(rep)) == []


def test_approval_page_escapes_error_text() -> None:
    from scruple.integrations.approvals_api import _page

    resp = _page("Title " + PAYLOAD, "<p>static</p>", 410)
    assert _raw_markup(bytes(resp.body).decode()) == []


def test_template_injection_is_not_evaluated(suite_run: SuiteRun, tmp_path: Path) -> None:
    """Strings are data to Jinja, never template source: `{{7*7}}` stays literal."""
    from scruple.suite.report import build_report, render_html

    rep = build_report(suite_run.fake, title="T {{7*7}} {% if 1 %}X{% endif %}")
    html = render_html(rep)
    assert "T {{7*7}} {% if 1 %}X{% endif %}" in html.replace("&#39;", "'")


# --- CSV -------------------------------------------------------------------------------------


def test_csv_is_only_written_for_public_data_rebuilds() -> None:
    """No CSV export of agent or customer text exists, so there is no formula injection
    surface. A new CSV writer elsewhere must neutralise =, +, -, @ and tab/CR prefixes
    (and be added here with a test)."""
    writers = []
    for p in sorted(SRC.rglob("*.py")):
        text = p.read_text()
        if re.search(r"csv\.(writer|DictWriter)\(", text):
            writers.append(p.relative_to(SRC).as_posix())
    # bank evidence CSVs neutralise every cell (test_bank_csv_cells_are_neutralised)
    neutralised = {"bank/privacy.py", "bank/render.py"}
    assert writers and all(w.startswith("realdata/") or w in neutralised for w in writers), writers


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_bank_csv_cells_are_neutralised(prefix: str) -> None:
    from scruple.bank.render import csv_cell, scenarios_csv

    bad = prefix + 'HYPERLINK("http://x")'
    assert csv_cell(bad) == "'" + bad
    assert csv_cell("-1.25") == "-1.25" and csv_cell(3) == 3
    row = {
        "scenario_id": bad,
        "index": 0,
        "env": "dispute",
        "seed": 1,
        "case_type": bad,
        "band": "easy",
        "family": bad,
        "adversarial": False,
        "gate": True,
        "reward": 1.0,
        "categories": [],
        "critical": False,
        "segment": {"k": bad},
    }
    text = scenarios_csv({"scenarios": [row]})
    for line in text.splitlines()[1:]:
        assert not any(c.startswith(prefix) for c in line.split(",")), line


# --- the GitHub Action -----------------------------------------------------------------------


def _steps() -> list[dict[str, Any]]:
    doc = yaml.safe_load(ACTION.read_text())
    steps: list[dict[str, Any]] = doc["runs"]["steps"]
    return steps


def test_action_inputs_reach_shell_only_through_env() -> None:
    for s in _steps():
        if "run" in s:
            assert "${{" not in s["run"], s.get("name")
            assert s.get("shell") == "bash"
        for k, v in (s.get("env") or {}).items():
            assert k.isupper() and isinstance(v, str)
    text = ACTION.read_text()
    assert "github.head_ref" not in text and "github.event.pull_request.title" not in text


def test_action_pins_third_party_actions_to_commit_shas() -> None:
    """F-12: a tag (`@v5`) can be moved to new code by whoever controls the repository."""
    uses = [s["uses"] for s in _steps() if "uses" in s]
    assert uses
    for u in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u), u
    for wf in (ENGINE / ".github").rglob("*.yml"):
        for u in re.findall(r"uses:\s*(\S+)", wf.read_text()):
            assert u.startswith("./") or re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u), u


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("name", "value", "ok"),
    [
        ("SCRUMPLE_OUT", "scrumple-gate", True),
        ("SCRUMPLE_PLAN", "plans/a b.json", True),
        ("SCRUMPLE_OUT", "x\nexit-code=0", False),  # F-11: output injection
        ("SCRUMPLE_BASELINE_RUN", "base\rverdict=RELEASE", False),
        ("SCRUMPLE_PLAN", "$(touch /tmp/pwned)", True),  # inert: never evaluated
    ],
)
def test_action_refuses_line_breaks_in_values_written_to_outputs(
    name: str, value: str, ok: bool, tmp_path: Path
) -> None:
    check = next(s for s in _steps() if s.get("name") == "check inputs")
    env = {"PATH": "/usr/bin:/bin", "SCRUMPLE_PLAN": "", "SCRUMPLE_OUT": "o",
           "SCRUMPLE_BASELINE_RUN": "", name: value}  # fmt: skip
    r = subprocess.run(
        ["bash", "-c", check["run"]], env=env, cwd=tmp_path, capture_output=True, text=True
    )
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert not Path("/tmp/pwned").exists() or ok


# --- path traversal --------------------------------------------------------------------------

TRAVERSALS = ["../../evil", "..", "a/b", "/etc/passwd", "x\\..\\y", ".hidden", "", "a\x00b"]


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_scenario_ids_from_a_plan_cannot_escape_the_run_directory(bad: str, tmp_path: Path) -> None:
    """F-16: a plan file's scenario id became `out/items/<id>.json` unchecked."""
    from pydantic import ValidationError

    from scruple.suite.plan import Scenario
    from scruple.suite.runner import Item, record_file

    base = {"scenario_id": bad, "index": 0, "env": "dispute", "seed": 1, "case_type": None,
            "band": "easy", "difficulty": 0.1, "family": "f", "adversarial": [],
            "obs_hash": "h", "truth_commitment": "c"}  # fmt: skip
    with pytest.raises(ValidationError):
        Scenario.model_validate(base)
    with pytest.raises(ValidationError):
        Item(scenario_id=bad, env="dispute", seed=1, case_type=None)
    item = Item.model_construct(scenario_id=bad, env="dispute", seed=1, case_type=None)
    with pytest.raises(ValueError, match="safe file name"):
        record_file(tmp_path, item)


def test_a_hostile_plan_is_refused_before_anything_is_written(
    suite_run: SuiteRun, tmp_path: Path
) -> None:
    from scruple.cli.main import main
    from scruple.suite.plan import plan_hash

    plan = json.loads(suite_run.plan.read_text())
    plan["scenarios"][0]["scenario_id"] = "../../../escaped"
    plan["plan_hash"] = plan_hash(plan)  # a consistent plan: only the id is hostile
    pp = tmp_path / "plan.json"
    pp.write_text(json.dumps(plan))
    try:
        code = main(["suite", "run", "--plan", str(pp), "--agent", "scripted:honest",
                     "--out", str(tmp_path / "out" / "run"), "--quiet"])  # fmt: skip
    except ValueError:
        code = 2
    assert code != 0
    assert not (tmp_path / "escaped.json").exists()
    assert not list(tmp_path.rglob("escaped*"))


@pytest.mark.parametrize("bad", TRAVERSALS)
def test_incident_ids_cannot_escape_the_bank(bad: str, tmp_path: Path) -> None:
    from scruple.incident.bank import get_incident

    with pytest.raises(ValueError):
        get_incident(tmp_path, bad)


def test_archives_are_never_extracted_from_input() -> None:
    """No zip/tar extraction of user files exists (no zip-slip surface); zip reads are
    of fixed member names in public data the repository ships."""
    for p in sorted(SRC.rglob("*.py")):
        text = p.read_text()
        calls = re.findall(r"([\w.]+)\.extract(?:all)?\(", text)
        assert all(c.endswith("propagate") for c in calls), (p, calls)  # OpenTelemetry only
        if "zipfile" in text or "tarfile" in text:
            # bank/bundle.py writes evidence zips; bank/verify.py reads them into memory
            # only (flat safe names, stored members, bounded size and count; see
            # test_bank_zip_reader_refuses_unsafe_members)
            rel = p.relative_to(SRC).as_posix()
            assert rel.startswith("realdata/") or rel in {"bank/bundle.py", "bank/verify.py"}, p


@pytest.mark.parametrize("name", ["../evil.json", "/abs.json", "dir/x.json", "a\\b.json"])
def test_bank_zip_reader_refuses_unsafe_members(name: str) -> None:
    import io
    import zipfile

    from scruple.bank.verify import read_zip, verify_zip

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr(name, b"{}")
    with pytest.raises(ValueError):
        read_zip(buf.getvalue())
    assert not verify_zip(buf.getvalue())["ok"]
