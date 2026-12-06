"""The bank-side verifier runs without trusting Scrumple: it imports only the standard
library, runs from a bare copy in an isolated interpreter, and its verdict matches the
in-process one. With Scrumple (`--run`), every scenario is regraded from the run."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scruple.bank import verify as vfy
from scruple.bank.bundle import write_bundle
from scruple.bank.cli import regrade
from tests.bank import helpers as hp

SRC = Path(vfy.__file__)


def test_verifier_imports_only_the_standard_library() -> None:
    tree = ast.parse(SRC.read_text())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__"}, mods


def test_verifier_has_no_network_or_subprocess_use() -> None:
    text = SRC.read_text()
    for bad in ("socket", "urllib", "http.client", "subprocess", "os.system", "eval(", "exec("):
        assert bad not in text, bad


@pytest.fixture(scope="module")
def bundle_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("bundle")
    write_bundle(hp.pack(), out)
    return out


def _isolated(tmp: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the bundled verify.py from a bare directory with an isolated interpreter (-I:
    no site-packages, no PYTHONPATH, no current directory on sys.path)."""
    return subprocess.run(
        [sys.executable, "-I", "-S", str(tmp / "verify.py"), *args],
        cwd=tmp,
        capture_output=True,
        text=True,
        timeout=120,
        env={"PATH": "/usr/bin:/bin"},
    )


def test_standalone_verifier_accepts_the_bundle(bundle_dir: Path, tmp_path: Path) -> None:
    import zipfile

    with zipfile.ZipFile(bundle_dir / "evidence_bundle.zip") as z:
        z.extract("verify.py", tmp_path)
    shutil.copy(bundle_dir / "evidence_bundle.zip", tmp_path / "evidence_bundle.zip")
    r = _isolated(tmp_path, "--json", "evidence_bundle.zip")
    assert r.returncode == 0, r.stdout + r.stderr
    out = json.loads(r.stdout)
    assert out["ok"] and out["pack_sha256"] == hp.pack()["pack_sha256"]
    assert out == json.loads(json.dumps(vfy.verify_path(bundle_dir / "evidence_bundle.zip")))


def test_standalone_verifier_rejects_a_tampered_bundle(bundle_dir: Path, tmp_path: Path) -> None:
    shutil.copy(SRC, tmp_path / "verify.py")
    raw = bytearray((bundle_dir / "evidence_bundle.zip").read_bytes())
    raw[len(raw) // 2] ^= 1
    (tmp_path / "b.zip").write_bytes(bytes(raw))
    r = _isolated(tmp_path, "b.zip")
    assert r.returncode == 1 and "NOT VERIFIED" in r.stdout


def test_standalone_usage_errors(tmp_path: Path) -> None:
    shutil.copy(SRC, tmp_path / "verify.py")
    assert _isolated(tmp_path).returncode == 2
    assert _isolated(tmp_path, "-x").returncode == 2
    r = _isolated(tmp_path, "missing.zip")
    assert r.returncode == 1


@pytest.mark.parametrize("what", ["zip", "dir", "json"])
def test_verify_path_forms(bundle_dir: Path, tmp_path: Path, what: str) -> None:
    if what == "zip":
        path = bundle_dir / "evidence_bundle.zip"
    elif what == "json":
        path = bundle_dir / "evidence_pack.json"
    else:
        path = tmp_path / "b"
        path.mkdir()
        for name, data in vfy.read_zip((bundle_dir / "evidence_bundle.zip").read_bytes()).items():
            (path / name).write_bytes(data)
    res = vfy.verify_path(path)
    assert res["ok"], res["problems"]


def test_bundle_dir_with_a_subdirectory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    assert not vfy.verify_path(tmp_path)["ok"]


@pytest.mark.parametrize(
    "junk",
    [b"", b"PK", b"not a zip", b"PK\x05\x06" + b"\0" * 18, json.dumps({"x": 1}).encode()],
)
def test_garbage_is_rejected_not_raised(junk: bytes) -> None:
    assert not vfy.verify_zip(junk)["ok"]
    assert not vfy.verify_files({"MANIFEST.json": junk, "SHA256SUMS": junk})["ok"]


@pytest.mark.parametrize(
    "pack",
    [
        None,
        [],
        "x",
        1,
        {},
        {"kind": "scrumple-bank-evidence-pack"},
        {"kind": "scrumple-bank-evidence-pack", "pack_version": "2"},
    ],
)
def test_malformed_packs_are_rejected(pack: Any) -> None:
    assert not vfy.verify_pack(pack)["ok"]


def test_main_exit_codes(bundle_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert vfy.main([str(bundle_dir / "evidence_bundle.zip")]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    assert vfy.main([]) == 2


def test_regrade_from_the_run_directory() -> None:
    p = hp.pack()
    res = regrade(p, hp.run_dir(12, 6, "mixed"), hp.run_dir(12, 6, "honest"))
    assert res["ok"], res["problems"]
    assert res["release_test_recomputed"]
    assert res["scenarios"] == 12


def test_regrade_without_baseline_notes_it() -> None:
    res = regrade(hp.pack(), hp.run_dir(12, 6, "mixed"))
    assert res["ok"] and not res["release_test_recomputed"] and res["notes"]


def test_regrade_python_agent_replays_calls() -> None:
    p = hp.pack(12, 6, "read_then_submit")
    res = regrade(p, hp.run_dir(12, 6, "read_then_submit"), hp.run_dir(12, 6, "honest"))
    assert res["ok"], res["problems"]
    assert res["replayed"] == 12


def test_regrade_detects_a_consistently_forged_pack() -> None:
    """A forger who flips a scenario's result and rewrites every digest, the chain entry
    included, passes the standalone verifier only if they also fix every statistic; the
    regrade against the raw run catches it regardless."""
    p = hp.pack()
    r = p["scenarios"][0]
    r["reward"] = 0.123
    for e in p["audit_trail"]["entries"]:
        if e["type"] == "scenario.graded" and e["data"]["scenario_id"] == r["scenario_id"]:
            e["data"]["reward"] = 0.123
    forged = hp.reseal(p)
    res = regrade(forged, hp.run_dir(12, 6, "mixed"), hp.run_dir(12, 6, "honest"))
    assert not res["ok"]


def test_regrade_detects_another_run() -> None:
    res = regrade(hp.pack(), hp.run_dir(12, 6, "honest"))
    assert not res["ok"]
