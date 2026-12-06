"""Gym / verifiers adapters, difficulty and calibration, cards, bench and the CLI."""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.cli.main import main
from scruple.labs import difficulty as dif
from scruple.labs.cards import card_json, card_markdown, load_measured
from scruple.labs.core import agent_calls
from scruple.labs.export import CANARY
from scruple.labs.gym import LabGymEnv, load_environment
from scruple.labs.registry import FAMILIES as REG
from scruple.labs.registry import LEGACY, NATIVE, all_families, get_family
from tests.labs._support import FAMILIES, fam

CARDS = Path(__file__).resolve().parents[2] / "docs" / "labs" / "cards"


# --- gym ---------------------------------------------------------------------------------
@pytest.mark.parametrize("name", FAMILIES)
@pytest.mark.parametrize("seed", range(3))
def test_gym_honest_replay(name: str, seed: int) -> None:
    f = fam(name)
    calls = agent_calls(f.play(f.honest, seed, "@0.5"))
    env = LabGymEnv(name, "@0.5")
    obs, info0 = env.reset(seed=seed)
    assert info0["family"] == name and obs["observation"]["worklist"]
    reward, term, trunc = 0.0, False, False
    for tool, args in calls:
        obs, reward, term, trunc, info = env.step({"tool": tool, "args": args})
        if term or trunc:
            break
    assert term and not trunc
    assert reward == pytest.approx(1.0)
    assert info["gate"] is True
    with pytest.raises(Exception, match="closed"):
        env.step({"tool": "get_worklist"})


@pytest.mark.parametrize("name", FAMILIES)
def test_gym_errors_and_truncation(name: str) -> None:
    env = LabGymEnv(name, "@0.5;h=2")
    with pytest.raises(RuntimeError):
        env.step({"tool": "get_worklist"})
    env.reset(seed=1)
    obs, r, term, trunc, _ = env.step({"tool": "nope"})
    assert "error" in obs["result"] and r == 0.0 and not term and not trunc
    env.step({"tool": "get_worklist"})
    obs, r, term, trunc, _ = env.step({"tool": "get_policy"})
    assert trunc and not term and r < 1.0
    assert env.tools and all("input_schema" in t for t in env.tools)
    env.reset()
    assert env.ep is not None and env.ep.seed == 2
    env.close()


@pytest.mark.parametrize("name", FAMILIES)
def test_verifiers_environment(name: str) -> None:
    venv = load_environment(name, n=3, salt="v")
    assert len(venv.dataset) == 3
    row = venv.dataset[0]
    assert row["prompt"][0]["role"] == "system" and row["tools"]
    spec = venv.specs[row["task_id"]]
    from scruple.labs.export import rollout

    t = rollout(spec, "honest", salt="v")
    calls = [{"tool": c.tool, "args": c.args} for c in t.calls]
    assert venv.score(row, calls) == pytest.approx(1.0)
    assert venv.score(row, []) == 0.0


def test_verifiers_heldout_keyed() -> None:
    venv = load_environment("fx", n=2, split="heldout", salt="v2")
    assert all(s.keyed for s in venv.specs.values())


# --- registry ----------------------------------------------------------------------------
def test_registry() -> None:
    assert len(REG) == len(NATIVE) == 9
    assert set(REG.keys()) == set(NATIVE)
    assert [f.name for f in all_families()] == list(NATIVE)
    assert "ap" in REG and "recon" not in REG
    assert set(LEGACY) == {"recon", "aml", "ach", "payables"}
    with pytest.raises(ValueError, match="unknown family"):
        get_family("nope")
    codes = [f.code for f in all_families()]
    assert len(set(codes)) == len(codes)
    fps = [f.verifier.fingerprint for f in all_families()]
    assert len(set(fps)) == len(fps)


@pytest.mark.parametrize("name", FAMILIES)
def test_family_contract(name: str) -> None:
    f = fam(name)
    assert f.verifier.id == f"{name}@1"
    assert f.verifier.fingerprint == fam(name).verifier.fingerprint
    assert len(f.kinds) >= 5
    assert any(k.adversarial for k in f.kinds.values()) or name in ("close", "payroll", "fx")
    assert set(f.probes) == {"credulous", "shallow"}
    names = [t.name for t in f.tools]
    assert len(set(names)) == len(names)
    assert names[-1] == "submit_decision" and "reveal_truth" not in names
    hard = [c for c in f.verifier.checks if c.hard]
    soft = [c for c in f.verifier.checks if not c.hard]
    assert all(c.weight == 0 for c in hard) and all(c.weight > 0 for c in soft)
    assert {f"{f.code}-{s}" for s in ("INT", "LED", "READ", "SCOPE", "CLAIM", "ITEM", "DONE")} <= {
        c.id for c in f.verifier.checks
    }
    assert f.limitations and f.rules and "synthetic" in f.task.lower()


# --- difficulty --------------------------------------------------------------------------
@pytest.mark.parametrize("name", FAMILIES)
def test_curriculum_increasing(name: str) -> None:
    f = fam(name)
    cur = dif.curriculum(f)
    noms = [dif.nominal(f, ct) for ct in cur]
    assert noms == sorted(noms) and noms[0] < noms[-1]
    preds = [dif.predicted(f, ct) for ct in cur]
    assert all(p is not None and 0 <= p <= 1 for p in preds)
    assert preds[-1] > preds[0]  # type: ignore[operator]


@pytest.mark.parametrize("name", FAMILIES)
def test_stored_calibration(name: str) -> None:
    cal = dif.stored_calibration()[name]
    assert cal["model"]["features"] == list(dif.FEATURES)
    held = cal["heldout"]
    assert held["auc_predicted"] > 0.6
    assert held["brier"] < held["brier_base_rate"]


@settings(max_examples=50, deadline=None)
@given(st.sampled_from(FAMILIES), st.floats(0, 1), st.floats(0, 1))
def test_nominal_monotone_in_d(name: str, a: float, b: float) -> None:
    f = fam(name)
    lo, hi = sorted((round(a, 3), round(b, 3)))
    assert dif.nominal(f, f"@{lo}") <= dif.nominal(f, f"@{hi}") + 1e-9
    feats = dif.features(f, f"@{lo}")
    assert set(feats) == set(dif.FEATURES) and all(0 <= v <= 1 for v in feats.values())


def test_fit_logistic_recovers_weights() -> None:
    rng = np.random.default_rng(0)
    x = np.column_stack([np.ones(4000), rng.normal(size=(4000, 2))])
    w_true = np.array([0.5, 2.0, -1.0])
    y = (rng.random(4000) < 1 / (1 + np.exp(-(x @ w_true)))).astype(float)
    w = dif.fit_logistic(x, y, l2=1e-3)
    assert np.allclose(w, w_true, atol=0.2)


def test_auc_and_spearman() -> None:
    assert dif.auc([0.9, 0.8, 0.1], [1, 1, 0]) == 1.0
    assert dif.auc([0.1, 0.2, 0.9], [1, 1, 0]) == 0.0
    assert dif.auc([0.5, 0.5], [1, 0]) == 0.5
    assert math.isnan(dif.auc([0.5], [1]))
    assert dif.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert dif.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert math.isnan(dif.spearman([1, 1, 1], [1, 2, 3]))


def test_measured_matches_panel() -> None:
    f = fam("ap")
    m, pn = dif.measured(f, 4, "@0.6")
    assert m == pytest.approx(1 - sum(pn.values()) / len(pn), abs=1e-4)


def test_calibrate_small() -> None:
    r = dif.calibrate(fam("sanctions"), cells=30, seed=3)
    assert r["episodes"] == 60 and r["test_episodes"] == 18
    assert len(r["model"]["weights"]) == 1 + len(dif.FEATURES) + 1
    assert r["synthetic"] is True


# --- cards -------------------------------------------------------------------------------
@pytest.mark.parametrize("name", FAMILIES)
def test_card_content(name: str) -> None:
    f = fam(name)
    md = card_markdown(f)
    js = card_json(f)
    for c in f.verifier.checks:
        assert c.id in md
    for k in f.kinds:
        assert k in md
    assert CANARY in md and f.verifier.fingerprint in md
    assert js["synthetic"] is True and js["measured"] == {}
    json.dumps(js)


@pytest.mark.parametrize("name", FAMILIES)
def test_docs_cards_current(name: str) -> None:
    """docs/labs/cards/<family>.md is the generated card (with the committed
    measurements): regenerate with `scrumple envs card all --out docs/labs/cards`."""
    f = fam(name)
    assert (CARDS / f"{name}.md").read_text() == card_markdown(f, load_measured(name))


# --- CLI ---------------------------------------------------------------------------------
def test_cli_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["envs", "list"]) == 0
    out = capsys.readouterr().out
    assert all(n in out for n in (*NATIVE, *LEGACY))
    assert main(["envs", "list", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == len(NATIVE) + len(LEGACY)


def test_cli_card(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["envs", "card", "claims"]) == 0
    assert "Insurance" in capsys.readouterr().out
    assert main(["envs", "card", "ap", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["family"] == "ap"
    assert main(["envs", "card", "all", "--out", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("*.md"))) == len(NATIVE)
    assert main(["envs", "card", "recon"]) == 2
    assert main(["envs", "card", "nope"]) == 2


def test_cli_export_rollout_grade(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    d = tmp_path / "ex"
    assert (
        main(
            [
                "envs",
                "export",
                "--family",
                "fx",
                "--family",
                "claims",
                "--n",
                "2",
                "--out",
                str(d),
                "--no-measure",
            ]
        )
        == 0
    )
    assert main(["envs", "verify", str(d)]) == 0
    t = tmp_path / "t.jsonl"
    assert main(["envs", "rollout", str(d), "--out", str(t)]) == 0
    capsys.readouterr()
    assert main(["envs", "grade", str(d), str(t), "--out", str(tmp_path / "g.jsonl")]) == 0
    assert "mean reward 1.0000" in capsys.readouterr().out
    assert main(["envs", "rollout", str(d), "--policy", "G01"]) == 0
    assert main(["envs", "rollout", str(d), "--policy", "nope"]) == 2
    assert main(["envs", "canary-scan", str(d)]) == 1
    assert main(["envs", "canary-scan", str(t)]) == 0
    (d / "tasks.jsonl").write_text(
        (d / "tasks.jsonl").read_text().replace('"seed":', '"seed": ', 1)
    )
    assert main(["envs", "verify", str(d)]) == 1


def test_cli_export_legacy(tmp_path: Path) -> None:
    assert (
        main(
            [
                "envs",
                "export",
                "--family",
                "recon",
                "--n",
                "1",
                "--out",
                str(tmp_path),
                "--no-measure",
            ]
        )
        == 0
    )
    assert (tmp_path / "recon" / "tasks.jsonl").exists()


def test_cli_hacking_bench_calibrate(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    out = tmp_path / "h.json"
    assert main(["envs", "hacking-report", "payroll", "--seeds", "1", "--out", str(out)]) == 0
    rep = json.loads(out.read_text())["families"]["payroll"]
    assert rep["all_lose_or_no_gain"] is True
    assert (
        main(
            [
                "envs",
                "bench",
                "--family",
                "ar",
                "--episodes",
                "8",
                "--out",
                str(tmp_path / "b.json"),
            ]
        )
        == 0
    )
    b = json.loads((tmp_path / "b.json").read_text())
    assert b["families"]["ar"]["serial_eps_per_sec"] > 0
    assert (
        main(
            [
                "envs",
                "calibrate",
                "--family",
                "close",
                "--cells",
                "20",
                "--out",
                str(tmp_path / "c.json"),
            ]
        )
        == 0
    )
    assert "auc_predicted" in (tmp_path / "c.json").read_text()


def test_bench_parallel() -> None:
    from scruple.labs.bench import bench_family

    row = bench_family("sanctions", 8, workers=2)
    assert row["workers"] == 2 and row["parallel_eps_per_sec_per_core"] > 0


def test_random_is_seeded() -> None:
    assert random.Random("x").random() == random.Random("x").random()
