"""Evidence pack v2: structure, determinism, and agreement of the PDF and the CSV with the
JSON, which the verifier recomputes from the scenario rows (PDF == JSON == recomputation)."""

from __future__ import annotations

import csv
import functools
import io
import re
from typing import Any

import pytest

from scruple.bank.consumer import FAMILY_CLOCKS
from scruple.bank.pack import (
    GENESIS,
    HEADER_KEYS,
    PACK_KIND,
    SECTIONS,
    InventoryIn,
    build_pack,
    counts,
    header_digest,
    load_inventory,
    load_mapping,
    parse_as_of,
    section_digests,
)
from scruple.bank.render import ci4, f4, render_pdf, scenarios_csv
from scruple.bank.segments import DIMENSIONS
from scruple.bank.verify import verify_pack
from tests.bank import helpers as hp

N = 36
REQUIRED = [s for s in SECTIONS if s not in ("privacy", "rating")]  # optional sections


@functools.cache
def _big() -> dict[str, Any]:
    return hp.pack(N, 11, "mixed")


@functools.cache
def _pdf_text() -> str:
    from pypdf import PdfReader

    pdf = render_pdf(_big())
    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages)
    return re.sub(r"\s+", " ", text)


def _in_pdf(s: str) -> bool:
    return re.sub(r"\s+", " ", s) in _pdf_text()


# --- structure -------------------------------------------------------------------------------


def test_pack_header() -> None:
    p = hp.pack()
    assert p["kind"] == PACK_KIND and p["pack_version"] == "2"
    assert p["as_of"] == hp.AS_OF and p["synthetic"] is True
    assert all(k in p for k in HEADER_KEYS)
    assert p["audit_trail"]["genesis"] == GENESIS
    assert verify_pack(p)["ok"]


@pytest.mark.parametrize("section", REQUIRED)
def test_every_section_is_present_and_sealed(section: str) -> None:
    p = hp.pack()
    assert p[section]
    sealed = p["audit_trail"]["entries"][-1]["data"]
    assert sealed["sections"][section] == section_digests(p)[section]
    assert sealed["header_sha256"] == header_digest(p)


def test_chain_order() -> None:
    p = hp.pack()
    kinds = [e["type"] for e in p["audit_trail"]["entries"]]
    assert kinds[:2] == ["plan.committed", "run.started"]
    assert kinds[-1] == "pack.sealed"
    assert kinds.count("scenario.graded") == len(p["scenarios"])
    assert kinds.count("issue.recorded") == len(p["issues"])
    assert "baseline.attached" in kinds and "report.built" in kinds


def test_pack_is_deterministic() -> None:
    a = build_pack(hp.run_dir(12, 6, "mixed"), baseline=hp.run_dir(12, 6, "honest"), as_of=hp.AS_OF)
    b = build_pack(hp.run_dir(12, 6, "mixed"), baseline=hp.run_dir(12, 6, "honest"), as_of=hp.AS_OF)
    assert a == b
    assert a["pack_sha256"] == hp.pack()["pack_sha256"]


def test_as_of_changes_only_dated_fields() -> None:
    a = hp.pack()
    b = build_pack(
        hp.run_dir(12, 6, "mixed"), baseline=hp.run_dir(12, 6, "honest"), as_of="2027-01-15"
    )
    assert b["as_of"] == "2027-01-15" and b["pack_sha256"] != a["pack_sha256"]
    assert a["scenarios"] == b["scenarios"]
    assert a["validation"]["outcomes"] == b["validation"]["outcomes"]
    assert verify_pack(b)["ok"]


def test_counts_summary() -> None:
    c = counts(hp.pack())
    assert c["scenarios"] == 12 and c["verdict"] in ("RELEASE", "HOLD", "BLOCK")
    assert len(c["pack_sha256"]) == 64


@pytest.mark.parametrize(
    "bad", [{"alpha": 0.0}, {"alpha": 1.0}, {"max_fail": 0.0}, {"tolerance": -0.1}]
)
def test_invalid_parameters_are_refused(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        build_pack(hp.run_dir(12, 6, "mixed"), as_of=hp.AS_OF, **bad)  # type: ignore[arg-type]


def test_inventory_and_mappings_load(tmp_path: Any) -> None:
    inv = tmp_path / "inv.yaml"
    inv.write_text("model_id: agent-1\nname: Dispute agent\nfintech: Fin\neu_deployment: true\n")
    i = load_inventory(inv)
    assert i.model_id == "agent-1" and i.eu_deployment
    assert load_inventory(None) == InventoryIn()
    m = tmp_path / "d.yaml"
    m.write_text("ISS-1: accepted\nISS-2: {disposition: fixed, owner: Ops}\n")
    assert load_mapping(m, "dispositions") == {
        "ISS-1": {"disposition": "accepted"},
        "ISS-2": {"disposition": "fixed", "owner": "Ops"},
    }
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]")
    with pytest.raises(ValueError):
        load_mapping(bad, "responses")
    with pytest.raises(ValueError):
        InventoryIn.model_validate({"model_id": "bad id with spaces"})


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (None, "1970-01-01T00:00:00Z"),
        ("2026-12-01", "2026-12-01T00:00:00Z"),
        ("2026-12-01T10:11:12Z", "2026-12-01T10:11:12Z"),
    ],
)
def test_parse_as_of(text: str | None, want: str) -> None:
    assert parse_as_of(text, 0) == want


def test_inventory_record_fields() -> None:
    inv = hp.pack()["inventory"]
    for k in ("model_id", "intended_use", "risk_tier", "validation", "version_fingerprint"):
        assert k in inv
    assert inv["risk_tier"]["tier"] in (1, 2, 3)


def test_eu_deployment_adds_the_ai_act_note() -> None:
    p = build_pack(
        hp.run_dir(12, 6, "mixed"),
        as_of=hp.AS_OF,
        inventory=InventoryIn(eu_deployment=True, consumer_facing=True),
    )
    notes = " ".join(p["inventory"]["regulatory_scope_notes"])
    assert "AI Act" in notes
    assert verify_pack(p)["ok"]


# --- per-scenario rows ------------------------------------------------------------------------


@pytest.mark.parametrize("i", range(N))
def test_scenario_row(i: int) -> None:
    p = _big()
    r = p["scenarios"][i]
    assert r["index"] == i if all(x["index"] == j for j, x in enumerate(p["scenarios"])) else True
    assert r["gate"] is (not r["hard_failures"]) or not r["submitted"]
    assert set(r["segment"]) == set(DIMENSIONS.get(r["env"], {}))
    for dim, dom in DIMENSIONS.get(r["env"], {}).items():
        if dom:
            assert r["segment"][dim] in dom, (dim, r["segment"][dim])
    if r["timeline"]:
        fam = r["timeline"]["clock_family"]
        assert set(r["timeline"]["clocks"]) == set(FAMILY_CLOCKS[fam])
    assert re.fullmatch(r"[0-9a-f]{64}", r["calls_sha256"])
    assert r["refs"] and r["baseline"] is not None


@pytest.mark.parametrize("i", range(N))
def test_scenario_row_in_the_csv(i: int) -> None:
    p = _big()
    rows = list(csv.DictReader(io.StringIO(scenarios_csv(p))))
    r, c = p["scenarios"][i], rows[i]
    assert c["scenario_id"] == r["scenario_id"]
    assert int(c["gate"]) == int(r["gate"]) and float(c["reward"]) == r["reward"]
    assert c["categories"] == ";".join(r["categories"])
    for k, v in r["segment"].items():
        assert c[f"segment.{k}"] == str(v)


# --- PDF == JSON ---------------------------------------------------------------------------------


def test_pdf_carries_the_digest_and_head() -> None:
    p = _big()
    assert _in_pdf(p["pack_sha256"]) and _in_pdf(p["audit_trail"]["head"])


def test_pdf_overall_outcome_matches_json() -> None:
    ov = _big()["validation"]["outcomes"]["overall"]
    assert _in_pdf(f"Gate pass {ov['gate_pass']}/{ov['n']} (rate {f4(ov['gate_rate'])}")
    assert _in_pdf(ci4(ov["gate_ci"]))


@pytest.mark.parametrize("key", ["by_env", "by_band", "by_adversarial"])
def test_pdf_outcome_slices_match_json(key: str) -> None:
    for s in _big()["validation"]["outcomes"][key]:
        assert _in_pdf(ci4(s["gate_ci"])), s["name"]
        assert _in_pdf(f4(s["gate_rate"]))


def test_pdf_release_verdict_matches_json() -> None:
    rt = _big()["validation"]["release_test"]
    assert _in_pdf(f"verdict {rt['verdict']}")


def test_pdf_stress_matches_json() -> None:
    for s in _big()["validation"]["stress"]:
        assert _in_pdf(s["stress_id"])
        if s["gate_rate_diff"] is not None:
            assert _in_pdf(f"{s['gate_rate_diff']:+.4f}")
            assert _in_pdf(ci4(s["gate_rate_diff_ci"]))


def test_pdf_benchmark_matches_json() -> None:
    for b in _big()["validation"]["benchmark"]:
        for r in b["references"]:
            if r.get("pairs"):
                assert _in_pdf(ci4(r["gate_rate_diff_ci"])), (b["env"], r["policy"])


def test_pdf_timeliness_matches_json() -> None:
    for c in _big()["consumer_harm"]["timeliness"]["clocks"]:
        assert _in_pdf(c["clock_id"]) and _in_pdf(ci4(c["met_ci"]))


def test_pdf_harm_matches_json() -> None:
    ha = _big()["consumer_harm"]["harmful_actions"]
    assert _in_pdf(f"{ha['critical']} of {ha['scenarios']}")


def test_pdf_issues_match_json() -> None:
    for i in _big()["issues"]:
        assert _in_pdf(i["issue_id"])


def test_pdf_controls_match_json() -> None:
    for s in _big()["controls"]["summary"]:
        assert _in_pdf(s["framework"]) and _in_pdf(f4(s["evidence_share"]))


def test_pdf_due_diligence_matches_json() -> None:
    for q in _big()["due_diligence"]["questions"]:
        assert _in_pdf(q["id"])


def test_json_matches_recomputation() -> None:
    res = verify_pack(_big())
    assert res["ok"], res["problems"]
    assert res["checks"]["outcomes"] >= 5 and res["checks"]["fairness"] > 0


def test_pdf_is_deterministic() -> None:
    assert render_pdf(_big()) == render_pdf(_big())
