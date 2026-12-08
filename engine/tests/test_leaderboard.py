"""The public leaderboard (built from committed result files) and the SVG badge."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from scruple.cli.main import main
from scruple.leaderboard.badge import badge_text, month_year, render_badge
from scruple.leaderboard.build import HOSTED, OPEN, SCRIPTED, build, gate_verdict

RESULTS = Path(__file__).resolve().parents[1] / "results"
REPO = RESULTS.parents[1]
SVG = "{http://www.w3.org/2000/svg}"


def _no_date(_: Path) -> str | None:
    return None


@cache
def doc() -> dict[str, Any]:
    return build(RESULTS, date_of=_no_date)


# --- leaderboard ----------------------------------------------------------------------------


def test_every_entry_is_backed_by_committed_files() -> None:
    d = doc()
    assert d["entries"], "the repo holds model runs; the leaderboard must not be empty"
    for e in d["entries"]:
        assert e["files"], e["id"]
        for f in e["files"]:
            assert (REPO / f).is_file(), f
        for fam in e["families"]:
            assert (REPO / fam["file"]).is_file()
            assert 0 <= fam["gate_pass"] <= fam["n"]
            assert 0.0 <= fam["score"] <= 1.0
        assert e["source"] in (OPEN, HOSTED, SCRIPTED)
        assert e["release_gate"]["verdict"] in ("RELEASE", "HOLD", "BLOCK")
    for s in d["sources"]:
        assert (REPO / s).is_file()


def test_entries_match_the_e5_file() -> None:
    e5 = json.loads((RESULTS / "real/open_models/e5_episodes.json").read_text())
    by_id = {e["id"]: e for e in doc()["entries"]}
    for s in e5["systems"]:
        if s["system"] not in by_id:
            continue
        fam = next(f for f in by_id[s["system"]]["families"] if f["evidence"].startswith("E5"))
        assert (fam["n"], fam["gate_pass"]) == (s["n"], s["gate_pass"])
        assert fam["score"] == round(s["mean_reward"], 3)


def test_sources_are_labelled() -> None:
    by_id = {e["id"]: e for e in doc()["entries"]}
    assert by_id["gpt-oss-120b"]["source"] == OPEN
    assert by_id["opus"]["source"] == HOSTED
    assert all(e["source"] == SCRIPTED for k, e in by_id.items() if k.startswith("ref:"))
    assert doc()["synthetic"] is True


def test_exploratory_and_provider_limited_rows_are_excluded_not_scored() -> None:
    d = doc()
    ids = {e["id"] for e in d["entries"]}
    assert "flint-v1.0" not in ids
    names = " ".join(x["name"] for x in d["excluded"])
    assert "flint-v1.0" in names and "on aml" in names
    qwen = next(e for e in d["entries"] if e["id"] == "qwen3.8-27b")
    assert "aml" not in {f["family"] for f in qwen["families"]}


def test_suite_sample_uses_its_report_verdict() -> None:
    rep = json.loads((RESULTS / "suite_sample/report/report.json").read_text())
    e = next(e for e in doc()["entries"] if e["id"].endswith("@suite-sample"))
    assert e["release_gate"]["verdict"] == rep["executive"]["verdict"]
    assert e["run_date"] == rep["generated_at"][:10]


def test_exploit_resistance_and_environments() -> None:
    d = doc()
    by_id = {e["id"]: e for e in d["entries"]}
    assert by_id["opus"]["exploit_resistance"]["file"].endswith("e4.json")
    assert by_id["gpt-oss-20b"]["exploit_resistance"]["n"] == 3
    fams = d["environments"]["families"]
    assert len(fams) == 9
    for f in fams:
        assert (
            f["exploits_lose"] + f["exploits_no_gain"] + f["exploits_beat_honest"]
            == (f["exploits_tested"])
        )


def test_build_is_deterministic_and_sorted() -> None:
    a = build(RESULTS, date_of=_no_date)
    assert json.dumps(a, sort_keys=True) == json.dumps(doc(), sort_keys=True)
    rank = {"RELEASE": 0, "HOLD": 1, "BLOCK": 2}
    ranks = [rank[e["release_gate"]["verdict"]] for e in a["entries"]]
    assert ranks == sorted(ranks)


def test_gate_verdict() -> None:
    assert gate_verdict(0, 0)["verdict"] == "HOLD"
    assert gate_verdict(0, 18)["verdict"] == "BLOCK"
    assert gate_verdict(12, 12)["verdict"] == "HOLD"  # 12 passes cannot certify 90%
    assert gate_verdict(400, 400)["verdict"] == "RELEASE"
    r = gate_verdict(11, 12)
    assert r == {"verdict": "HOLD", "order_robust": True, "orderings": 12}
    with pytest.raises(ValueError):
        gate_verdict(3, 2)


def test_cli_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["leaderboard", "build", "--out", str(tmp_path), "--results", str(RESULTS)]) == 0
    out = json.loads((tmp_path / "leaderboard.json").read_text())
    assert out["schema"] == "scrumple-leaderboard/1"
    assert json.loads(capsys.readouterr().out)["counts"]["entries"] == len(out["entries"])
    assert main(["leaderboard", "build", "--out", str(tmp_path), "--results", "/nonexistent"]) == 2


# --- badge ----------------------------------------------------------------------------------


def test_badge_is_valid_accessible_svg() -> None:
    svg = render_badge("RELEASE", 0.93, "2026-12-08")
    root = ET.fromstring(svg)
    assert root.tag == f"{SVG}svg"
    assert root.get("role") == "img"
    label = "Scrumple-tested: RELEASE · 0.93 · Dec 2026"
    assert root.get("aria-label") == label
    title = root.find(f"{SVG}title")
    assert title is not None and title.text == label
    texts = [t.text for t in root.iter(f"{SVG}text")]
    assert texts == ["Scrumple-tested", "RELEASE · 0.93 · Dec 2026"]
    assert int(root.get("width", "0")) > 100


def test_badge_escapes_label() -> None:
    svg = render_badge("HOLD", 0.5, "2026-01-31", label='<a&b "x">')
    root = ET.fromstring(svg)  # still well-formed
    assert "<a&b" not in svg
    assert root.get("aria-label") == '<a&b "x">: HOLD · 0.50 · Jan 2026'
    assert next(t.text for t in root.iter(f"{SVG}text")) == '<a&b "x">'


def test_badge_is_deterministic_and_varies_by_verdict() -> None:
    a = render_badge("BLOCK", 0.1, "2026-12-08")
    assert a == render_badge("block", 0.1, "2026-12-08")
    assert a != render_badge("HOLD", 0.1, "2026-12-08")
    assert "#E07650" in a and "#5DCB83" not in a


@pytest.mark.parametrize(
    ("verdict", "score", "date"),
    [("SHIP", 0.5, "2026-12-08"), ("HOLD", 1.5, "2026-12-08"), ("HOLD", 0.5, "12/08/2026")],
)
def test_badge_rejects_bad_input(verdict: str, score: float, date: str) -> None:
    with pytest.raises(ValueError):
        render_badge(verdict, score, date)


def test_badge_text_helpers() -> None:
    assert month_year("2026-12-08") == "Dec 2026"
    assert badge_text("RELEASE", 0.925, "2026-03-01") == "RELEASE · 0.93 · Mar 2026"


def test_cli_badge(tmp_path: Path) -> None:
    out = tmp_path / "b" / "badge.svg"
    args = ["badge", "--verdict", "RELEASE", "--score", "0.93", "--date", "2026-12-08"]
    assert main([*args, "--out", str(out)]) == 0
    assert out.read_text() == render_badge("RELEASE", 0.93, "2026-12-08")
    assert main(["badge", "--verdict", "RELEASE", "--score", "2", "--date", "2026-12-08",
                 "--out", str(out)]) == 2  # fmt: skip
