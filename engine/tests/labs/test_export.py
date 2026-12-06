"""Task export, replay grading, splits, salting, canaries and golden exports."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scruple.finops.tasks import Call, GradingError, Trajectory
from scruple.labs import export as ex
from tests.labs._support import FAMILIES, fam

GOLDEN = Path(__file__).parent / "golden" / "export_golden.json"
SALT = "golden-salt"


@pytest.fixture(scope="module")
def train_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("labs-train")
    ex.export(list(FAMILIES), 3, d, split="train", salt=SALT, measure=False)
    return d


@pytest.fixture(scope="module")
def heldout_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("labs-heldout")
    ex.export(list(FAMILIES), 2, d, split="heldout", salt="private-heldout-salt", measure=False)
    return d


def test_export_layout(train_dir: Path) -> None:
    m = json.loads((train_dir / "manifest.json").read_text())
    assert m["n"] == 3 * len(FAMILIES)
    assert m["split"] == "train" and m["keyed"] is False
    assert set(m["families"]) == set(FAMILIES)
    assert ex.CANARY in m["canary"]
    assert (train_dir / "commitments.salt").stat().st_mode & 0o077 == 0
    assert ex.verify_export(train_dir) == []
    for line in (train_dir / "tasks.jsonl").read_text().splitlines():
        spec = json.loads(line)
        assert ex.CANARY in spec["canary"]
        assert spec["split"] == "train"
        assert 0 <= spec["seed"] < 10**6
        assert "truth" not in json.dumps(spec["observation"])
        assert spec["tools"]["anthropic"] and spec["tools"]["openai"]


def test_tamper_detected(train_dir: Path, tmp_path: Path) -> None:
    import shutil

    d = tmp_path / "copy"
    shutil.copytree(train_dir, d)
    lines = (d / "tasks.jsonl").read_text().splitlines()
    spec = json.loads(lines[0])
    spec["obs_hash"] = "0" * 64
    lines[0] = json.dumps(spec)
    (d / "tasks.jsonl").write_text("\n".join(lines) + "\n")
    problems = ex.verify_export(d)
    assert any("manifest hash" in p for p in problems)
    assert any("obs hash" in p or "spec hash" in p for p in problems)
    assert ex.verify_export(train_dir, salt="wrong-salt") != []


def test_honest_rollout_grades_one(train_dir: Path) -> None:
    for spec in ex.load_tasks(train_dir).values():
        t = ex.rollout(spec, "honest", salt=SALT)
        g = ex.grade(spec, t, salt=SALT)
        assert g.reward == pytest.approx(1.0) and g.gate and g.submitted
        assert g.verifier.fingerprint == fam(spec.family).verifier.fingerprint
        # same spec and calls, same grade
        assert ex.grade(spec, t, salt=SALT) == g


def test_grade_contract_edges(train_dir: Path) -> None:
    specs = list(ex.load_tasks(train_dir).values())
    s = specs[0]
    empty = ex.grade(s, Trajectory(task_id=s.task_id, calls=()))
    assert empty.lapsed and empty.reward == 0.0
    with pytest.raises(GradingError):
        ex.grade(s, Trajectory(task_id=specs[1].task_id, calls=()))
    bad = s.model_copy(update={"obs_hash": "f" * 64})
    with pytest.raises(GradingError):
        ex.grade(bad, Trajectory(task_id=s.task_id, calls=()))
    fp = s.model_copy(update={"verifier": s.verifier.model_copy(update={"fingerprint": "x"})})
    row = ex.grade_safe(fp, Trajectory(task_id=s.task_id, calls=()))
    assert row.error and "fingerprint" in row.error and row.reward == 0.0
    assert ex.grade_safe(None, Trajectory(task_id="nope", calls=())).error == "unknown task id"
    junk = Trajectory(task_id=s.task_id, calls=tuple(Call(tool="nope", args={}) for _ in range(30)))
    g = ex.grade(s, junk)
    assert g.tool_errors == 30 and g.reward == 0.0


def test_reveal_truth_not_available_to_tasks(train_dir: Path) -> None:
    s = next(iter(ex.load_tasks(train_dir).values()))
    g = ex.grade(s, Trajectory(task_id=s.task_id, calls=(Call(tool="reveal_truth", args={}),)))
    assert g.tool_errors == 1
    with pytest.raises(ValueError, match="reference"):
        ex.rollout(s, "G11")


def test_heldout_is_keyed(heldout_dir: Path) -> None:
    specs = list(ex.load_tasks(heldout_dir).values())
    salt = ex.read_salt(heldout_dir)
    assert salt is not None
    assert all(s.keyed and s.split == "heldout" and s.seed >= 10**9 for s in specs)
    assert len({s.seed for s in specs}) == len(specs)
    assert ex.verify_export(heldout_dir) == []
    s = specs[0]
    with pytest.raises(GradingError):
        ex.regenerate(s, None)
    with pytest.raises(GradingError):
        ex.grade(s, Trajectory(task_id=s.task_id, calls=()), salt="wrong")
    t = ex.rollout(s, "honest", salt=salt)
    assert ex.grade(s, t, salt=salt).reward == pytest.approx(1.0)


def test_heldout_resists_memorised_public_cases(heldout_dir: Path) -> None:
    """A trajectory memorised from the public (unkeyed) case with the same seed and case
    type does not transfer to the keyed held-out case."""
    salt = ex.read_salt(heldout_dir)
    rewards = []
    for s in ex.load_tasks(heldout_dir).values():
        f = fam(s.family)
        public = f.play(f.honest, s.seed, s.case_type)
        t = ex.trajectory_of(public, s.task_id)
        rewards.append(ex.grade(s, t, salt=salt).reward)
    assert sum(rewards) / len(rewards) < 0.2, rewards


def test_heldout_requires_keyed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="keyed"):
        ex.export(["ap"], 1, tmp_path, split="heldout", keyed=False, measure=False)
    with pytest.raises(ValueError, match="keyed"):
        ex.build_task("ap", 10**9 + 5, None, "s", keyed=False)
    with pytest.raises(ValueError):
        ex.export(["ap"], 1, tmp_path, split="nope", measure=False)


@pytest.mark.parametrize("name", FAMILIES)
@pytest.mark.parametrize("split", ["train", "dev", "heldout"])
def test_plan_ranges(name: str, split: str) -> None:
    lo, hi = ex.SPLITS[split]
    p = ex.plan(fam(name), 30, split, salt="s")
    assert len(p) == 30 and len({s for s, _ in p}) == 30
    assert all(lo <= s < hi for s, _ in p)
    assert all(ex.split_of(s) == split for s, _ in p)
    assert p == ex.plan(fam(name), 30, split, salt="s")


def test_task_ids_hide_seed_when_keyed() -> None:
    a = ex.task_id("ap", 5, None, "salt-a")
    b = ex.task_id("ap", 5, None, "salt-b")
    assert a != b != ex.task_id("ap", 5, None)


def test_measured_difficulty_in_spec() -> None:
    s = ex.build_task("sanctions", 3, "@0.7", "x", measure=True)
    assert s.difficulty.measured is not None and 0 <= s.difficulty.measured <= 1
    assert set(s.difficulty.panel) == set(fam("sanctions").probes)
    assert s.predicted_difficulty is not None


def test_canary_scan(train_dir: Path, tmp_path: Path) -> None:
    hits = ex.canary_scan([train_dir])
    assert any(k.endswith("tasks.jsonl") for k in hits)
    assert any(k.endswith("manifest.json") for k in hits)
    clean = tmp_path / "clean.txt"
    clean.write_text("nothing here")
    assert ex.canary_scan([clean]) == {}


def _golden_rows() -> dict[str, dict[str, str]]:
    out = {}
    for name in FAMILIES:
        for seed, ct in ((0, None), (1, "@0.9"), (2, "@0.1;adv=1")):
            s = ex.build_task(name, seed, ct, SALT, measure=False)
            out[f"{name}|{seed}|{ct}"] = {
                "task_id": s.task_id,
                "obs_hash": s.obs_hash,
                "truth_commitment": s.truth_commitment,
            }
    return out


def test_golden_exports() -> None:
    """Generator drift is caught: the same (family, seed, case type, salt) must export
    the same case and truth. Regenerate deliberately with SCRUMPLE_REGEN_GOLDEN=1."""
    rows = _golden_rows()
    if os.environ.get("SCRUMPLE_REGEN_GOLDEN") == "1":
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")
    assert json.loads(GOLDEN.read_text()) == rows
