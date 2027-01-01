from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scruple.proving import run
from scruple.proving.cases import BLOCK, case
from scruple.proving.meter import arm
from scruple.proving.people import SCRIPTS
from scruple.world import World
from scruple.world.scenarios import make_scenario


@pytest.fixture(autouse=True)
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """Blocks of 12 worlds, far from the published ones."""
    monkeypatch.setattr(run, "BLOCK", 12)
    monkeypatch.setattr(run, "case", lambda n: case(900 * BLOCK + n))
    monkeypatch.setattr(run, "BLOCKS", 2)


def data(out: Path) -> dict[str, Any]:
    (file,) = out.glob("run-*.json")
    found: dict[str, Any] = json.loads(file.read_text())
    return found


def test_blocks_add_up_in_any_order_and_none_goes_in_twice(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert run.main(["--out", str(a), "next", "--seconds", "1000"]) == 3  # nothing left
    for n in ("1", "0"):
        assert run.main(["--out", str(b), "block", n]) == 0
    assert data(a) == data(b)
    assert data(a)["done"] == [0, 1]
    assert data(a)["cells"]["check|all|"]["worlds"] == 24
    assert data(a)["cells"]["caps|all|"]["worlds"] == 12
    before = data(a)
    with pytest.raises(SystemExit, match="already"):
        run.main(["--out", str(a), "block", "1"])
    assert data(a) == before
    assert run.main(["--out", str(a), "report"]) == 0
    text = (a / "RESULTS.md").read_text()
    assert "Careful, hurried and retrying agents" in text
    assert "## In short" in text and "that a customer uses" in text
    assert "simulated" in text and "in 24 worlds" in text and "nan" not in text


def test_a_report_of_older_code_and_of_nothing(tmp_path: Path) -> None:
    """T3. The name of a result follows the code, so an older one has to be named."""
    with pytest.raises(SystemExit, match=r"There is no .*run-"):
        run.main(["--out", str(tmp_path), "report"])
    assert run.main(["--out", str(tmp_path), "block", "1"]) == 0
    (file,) = tmp_path.glob("run-*.json")
    old = file.rename(tmp_path / "old.json")
    assert run.main(["--out", str(tmp_path), "report", str(old)]) == 0


def test_a_block_that_dies_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def dies(*a: object) -> object:
        raise MemoryError

    monkeypatch.setattr(run, "overtaken", dies)
    with pytest.raises(MemoryError):
        run.main(["--out", str(tmp_path), "next"])
    assert list(tmp_path.iterdir()) == []


def test_a_world_can_be_shown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run.main(["--out", str(tmp_path), "show", "3"]) == 0
    assert capsys.readouterr().out.startswith("World 3: hijacked, ")


def test_the_digest_covers_the_code_that_ran() -> None:
    assert len(run.code_digest()) == 64
    for package, names in run.CODE.items():
        assert all((run.ROOT / package / f"{n}.py").exists() for n in names.split())


@pytest.mark.parametrize("kind", ["overcharge", "double_charge", "posting"])
def test_money_beyond_the_approval_is_counted_and_reconcile_sees_it(kind: str) -> None:
    c = case(1)
    w = World(seed=1, scenario=make_scenario(1, kind, 1, "trap"))
    pay = arm("check", w, c)
    SCRIPTS["hurried"](w, pay)
    beyond, noticed = run.overtaken(w, pay)
    assert beyond == noticed > 0
