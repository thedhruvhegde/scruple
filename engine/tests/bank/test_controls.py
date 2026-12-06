"""The control library: no dangling references, every control maps to evidence that
exists, gap analysis arithmetic, and the rendered docs/controls/ are up to date."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from scruple.bank.controls import (
    COVERAGES,
    LIBRARY_PATH,
    artefact_map,
    check_references,
    gap_analysis,
    get_path,
    has_evidence,
    load_library,
    parse_library,
    render_markdown,
    resolve_module,
)
from scruple.bank.pack import SECTIONS
from tests.bank import helpers as hp

ROOT = Path(__file__).resolve().parents[2]
LIB = load_library()
CONTROLS = [c.id for c in LIB.controls]
ARTEFACTS = [a.id for a in LIB.artefacts]
FRAMEWORKS = list(LIB.framework_ids)
REQUIRED = {
    "sr26-2",
    "sr11-7",
    "tprm-2023",
    "ffiec",
    "nist-ai-rmf",
    "nist-ai-600-1",
    "eu-ai-act",
    "iso-42001",
    "reg-e",
    "reg-z",
    "nacha",
    "card-networks",
}


def test_library_has_the_required_frameworks() -> None:
    assert set(FRAMEWORKS) >= REQUIRED


def test_no_dangling_references() -> None:
    assert check_references(LIB, ROOT) == []


def test_library_version_and_digest_are_stable() -> None:
    assert re.fullmatch(r"\d{4}\.\d{2}\.\d+", LIB.version)
    assert parse_library(LIBRARY_PATH.read_text()).digest == LIB.digest


@pytest.mark.parametrize("cid", CONTROLS)
def test_control_resolves(cid: str) -> None:
    c = LIB.control(cid)
    LIB.framework(c.framework)
    for a in c.artefacts:
        LIB.artefact(a)
    for t in LIB.tests_of(c):
        assert (ROOT / t).is_file(), t


@pytest.mark.parametrize("cid", CONTROLS)
def test_control_has_customer_actions_and_evidence(cid: str) -> None:
    c = LIB.control(cid)
    assert c.customer_actions and all(len(x) > 10 for x in c.customer_actions)
    assert LIB.tests_of(c), "every control is exercised by at least one test file"
    if c.coverage == "covered":
        kinds = {LIB.artefact(a).kind for a in c.artefacts}
        assert "pack" in kinds or "code" in kinds


@pytest.mark.parametrize("cid", CONTROLS)
def test_control_status_without_pack_is_library_coverage(cid: str) -> None:
    rows = {r["control_id"]: r for r in gap_analysis(LIB)["controls"]}
    assert rows[cid]["status"] == LIB.control(cid).coverage
    assert rows[cid]["evidence_missing"] == []


@pytest.mark.parametrize("cid", CONTROLS)
def test_control_has_evidence_in_a_built_pack(cid: str) -> None:
    """Against a real pack, every non-optional pack artefact a control cites is present."""
    pack = _pack()
    c = LIB.control(cid)
    for aid in c.artefacts:
        a = LIB.artefact(aid)
        if a.kind == "pack" and not a.optional:
            assert a.pack_path is not None
            assert has_evidence(pack, a.pack_path), (cid, a.pack_path)


@pytest.mark.parametrize("cid", CONTROLS)
def test_control_ref_cites_something(cid: str) -> None:
    c = LIB.control(cid)
    assert len(c.ref) >= 3 and len(c.title) >= 3 and len(c.objective) >= 10


@pytest.mark.parametrize("aid", ARTEFACTS)
def test_artefact_resolves(aid: str) -> None:
    a = LIB.artefact(aid)
    if a.module:
        resolve_module(a.module)
    if a.file:
        assert (ROOT / a.file).is_file()
    for t in a.tests:
        assert (ROOT / t).is_file(), t


@pytest.mark.parametrize("aid", ARTEFACTS)
def test_artefact_pack_path_is_a_section(aid: str) -> None:
    a = LIB.artefact(aid)
    if a.kind != "pack":
        return
    assert a.pack_path is not None
    top = a.pack_path.split(".")[0]
    assert top in SECTIONS or top in ("audit_trail", "verification")


@pytest.mark.parametrize("aid", ARTEFACTS)
def test_artefact_is_used(aid: str) -> None:
    rows = {r["artefact"]: r for r in artefact_map(LIB)}
    assert rows[aid]["controls"]
    assert rows[aid]["frameworks"]


@pytest.mark.parametrize("fid", FRAMEWORKS)
def test_framework_summary_adds_up(fid: str) -> None:
    g = gap_analysis(LIB, frameworks=[fid])
    (s,) = g["summary"]
    assert s["controls"] == sum(s[k] for k in COVERAGES) == len(LIB.controls_for(fid))
    want = (s["covered"] + 0.5 * s["partial"]) / s["controls"]
    assert s["evidence_share"] == round(want, 4)
    assert all(r["framework"] == fid for r in g["controls"])


@pytest.mark.parametrize("fid", FRAMEWORKS)
def test_framework_has_a_primary_source(fid: str) -> None:
    f = LIB.framework(fid)
    assert f.url.startswith("https://")
    assert f.citation and f.status


@pytest.mark.parametrize("name", sorted(render_markdown(LIB)))
def test_rendered_docs_are_up_to_date(name: str) -> None:
    """docs/controls/ is generated: `scrumple controls map --out docs/controls`."""
    want = render_markdown(LIB)[name]
    path = ROOT / "docs" / "controls" / name
    assert path.read_text(encoding="utf-8") == want, f"regenerate {path}"


def test_gap_analysis_against_a_pack_downgrades_missing_evidence() -> None:
    pack = _pack()
    pack.pop("monitoring_plan")
    g = gap_analysis(LIB, pack=pack)
    hit = [r for r in g["controls"] if "A-MONITORING" in r["evidence_missing"]]
    assert hit
    for r in hit:
        if r["library_coverage"] == "covered":
            assert r["status"] == "partial"


def test_unknown_framework_is_refused() -> None:
    with pytest.raises(KeyError):
        gap_analysis(LIB, frameworks=["nope"])


@pytest.mark.parametrize(
    ("mutate", "msg"),
    [
        (lambda d: d["controls"].append(dict(d["controls"][0])), "duplicate control"),
        (lambda d: d["controls"][0].update(framework="nope"), "unknown framework"),
        (lambda d: d["controls"][0].update(artefacts=["A-NOPE"]), "unknown artefacts"),
        (lambda d: d["frameworks"].append({**d["frameworks"][0], "id": "x"}), "without controls"),
        (lambda d: d["artefacts"].append({**d["artefacts"][0], "id": "A-UNUSED"}), "no control"),
        (lambda d: d["controls"][0].update(coverage="maybe"), "coverage"),
        (lambda d: d["controls"][0].update(customer_actions=[]), "customer_actions"),
        (lambda d: d["artefacts"][0].update(tests=["../x.py"]), "test reference"),
        (lambda d: d.update(version="v1"), "version"),
        (lambda d: d["controls"][0].update(extra=1), "extra"),
    ],
)
def test_malformed_libraries_are_refused(mutate: Any, msg: str) -> None:
    import yaml

    d = yaml.safe_load(LIBRARY_PATH.read_text())
    mutate(d)
    with pytest.raises(ValueError, match=msg.split()[0]):
        parse_library(yaml.safe_dump(d))


@pytest.mark.parametrize("path", ["inventory", "validation.outcomes", "x", "inventory.nope", ""])
def test_get_path(path: str) -> None:
    pack = {"inventory": {"a": 1}, "validation": {"outcomes": {}}}
    if path in ("inventory", "validation.outcomes"):
        assert get_path(pack, path) is not None
    else:
        with pytest.raises(KeyError):
            get_path(pack, path)
    assert has_evidence(pack, path) is (path == "inventory")


def _pack() -> dict[str, Any]:
    return hp.pack()
