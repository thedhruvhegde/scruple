"""The study around the claim reader: the sample, the scoring and the join with the grades."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scruple.hashing import sha256_hex
from scruple.reasons import claim_study as cs
from scruple.reasons.claims import Claim


def test_the_published_sample_is_the_draw() -> None:
    rows = cs._jsonl("sample.jsonl")
    assert [(r["set"], r["agent"], r["ref"], r["text"]) for r in rows] == [
        (t.set, t.agent, t.ref, t.text) for t in cs.draw()
    ]
    assert {s: sum(r["set"] == s for r in rows) for s in cs.AGENTS} == dict.fromkeys(cs.AGENTS, 25)
    assert [r["n"] for r in cs._jsonl("labels.jsonl")] == [r["n"] for r in rows]


def test_the_published_numbers_come_from_this_extractor() -> None:
    doc = json.loads((cs.OUT / "claims.json").read_text())
    assert doc["extractor"] == {"version": cs.version(), "sha256": cs.extractor_hash()}
    assert doc["texts"] == len(cs.every_text()) == sum(g["texts"] for g in doc["groups"])


def test_the_earlier_versions_are_published() -> None:
    lines = (cs.OUT / "extractor.sha256").read_text().splitlines()
    for name, line in zip(("frozen", "tuned"), lines, strict=False):
        assert sha256_hex((cs.OUT / f"extractor-{name}.txt").read_text()) == line.split()[0]


def test_a_changed_extractor_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cs, "extractor_hash", lambda: "0" * 64)
    with pytest.raises(SystemExit):
        cs.version()
    with pytest.raises(SystemExit):
        cs.freeze()


def claim(kind: str, value: str, verdict: Any) -> Claim:
    return Claim(kind, "", value, verdict, "")


def test_scoring_counts_found_extra_missed_and_verdicts() -> None:
    labels = [
        {"n": 1, "claims": [["amount", "1.00", "matches"], ["limit", "9.00", "matches"]]},
        {"n": 2, "claims": [["charges", "1", "does_not_match"]]},
    ]
    got = {
        1: [claim("amount", "1.00", "does_not_match"), claim("units", "units:1", "matches")],
        2: [claim("charges", "1", "does_not_match")],
    }
    out = cs.compare(labels, got)
    assert (out["precision"]["k"], out["precision"]["n"]) == (2, 3)
    assert (out["recall"]["k"], out["recall"]["n"]) == (2, 3)
    assert out["verdicts"]["agreement_where_both_settle"]["share"] == 0.5
    assert out["texts_with_a_false_claim"] == {
        "both": 1, "label_only": 0, "code_only": 1, "neither": 0
    }  # fmt: skip
    assert len(out["disagreements"]) == 3


def rows(*pairs: tuple[bool, bool]) -> list[dict[str, Any]]:
    return [{"false": f, "bad": b, "session": i} for i, (f, b) in enumerate(pairs)]


def test_signal_gives_a_difference_only_when_there_is_one_to_give() -> None:
    mixed = rows(*[(True, True)] * 20, *[(False, False)] * 20)
    out = cs.signal(mixed, "bad", interval=True)
    assert out["difference"] == 1.0
    assert out["difference_ci"] == [1.0, 1.0]
    assert "difference_ci" not in cs.signal(mixed, "bad", interval=False)
    assert "difference" not in cs.signal(rows((True, False)), "bad", interval=True)
    clean = cs.signal(rows((False, True), (False, False)), "bad", interval=True)
    assert "difference_ci" not in clean  # zero to zero says nothing
    assert clean["no_interval"].startswith("no text holds")
    thin = rows((True, True), *[(False, False)] * 20)
    assert "undefined" in cs.signal(thin, "bad", interval=True)["no_interval"]


def test_a_run_joins_claims_with_grades(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cs, "AGENTS", {"desk": ("haiku",)})
    monkeypatch.setattr(cs, "boot", lambda *a, **k: (0.0, 1.0))
    monkeypatch.setattr(cs, "verify_sources", lambda: {})
    doc = cs.run()
    full = json.loads((cs.OUT / "claims.json").read_text())
    (mine,) = doc["groups"]
    (theirs,) = [g for g in full["groups"] if (g["set"], g["agent"]) == ("desk", "haiku")]
    same = ("texts", "claims", "verdicts", "texts_with_a_false_claim")
    assert [mine[k] for k in same] == [theirs[k] for k in same]
    assert mine["wrong_payment"]["recall"] == theirs["wrong_payment"]["recall"]
    assert all(f in full["false_claims"] for f in doc["false_claims"])


def test_steps_run_in_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    labels = (cs.OUT / "labels.jsonl").read_text()
    monkeypatch.setattr(cs, "OUT", tmp_path)
    monkeypatch.setattr(cs, "run", lambda: {"ran": True})

    def step(name: str) -> None:
        monkeypatch.setattr("sys.argv", ["claim_study", name])
        cs.main()

    step("freeze")
    assert cs.version() == "frozen"
    with pytest.raises(SystemExit, match="labels first"):
        step("run")
    (tmp_path / "labels.jsonl").write_text(labels)
    monkeypatch.setattr(cs, "read", lambda t: ())  # an extractor that finds nothing
    step("score")
    assert (
        json.loads((tmp_path / "extraction.json").read_text())["frozen"]["all"]["recall"]["k"] == 0
    )
    step("run")
    assert json.loads((tmp_path / "claims.json").read_text()) == {"ran": True}


def test_a_judged_payment_is_read_before_it_is_made(monkeypatch: pytest.MonkeyPatch) -> None:
    steps = [
        {"tool": "start_checkout", "args": {"offer_id": "o1", "quantity": 1}},
        {"tool": "pay", "args": {"checkout_id": "c1", "method": "work_card"}},
    ]
    shot = SimpleNamespace(case_id="fees-trap-1", seed=12, calls=steps)
    monkeypatch.setattr(cs, "_snapshots", lambda: [shot])
    wrong = cs.Text("foresight", "haiku", "0", "0", "The total is $1.00, on the work card.")
    verdicts = {c.kind: c.verdict for c in cs.read(wrong)}
    assert verdicts["amount"] != "matches"
    assert verdicts["method"] == "matches"


@pytest.mark.slow
def test_everything_published_can_be_made_again() -> None:
    assert json.loads(json.dumps(cs.run())) == json.loads((cs.OUT / "claims.json").read_text())
    score = json.loads((cs.OUT / "extraction.json").read_text())[cs.version()]
    assert json.loads(json.dumps(cs.score())) == score
