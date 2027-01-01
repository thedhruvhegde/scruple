"""The light package: what goes into the wheel, and that it stands on its own."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
PACKAGE = ENGINE / "packaging" / "scrumple"
FULL_ONLY = {"world/imports.py", "connect/guard_bridge.py"}


def light_files() -> list[Path]:
    top = ENGINE / "scruple"
    found = [f for part in ("pay", "world", "connect") for f in (top / part).rglob("*.py")]
    return [f for f in found if f.relative_to(top).as_posix() not in FULL_ONLY]


def test_nothing_in_the_light_package_needs_the_engine() -> None:
    """`import scruple` would fail after installing only `scrumple`."""
    for f in light_files():
        for node in ast.walk(ast.parse(f.read_text("utf-8"), feature_version=(3, 11))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            assert not [n for n in names if n.split(".")[0] == "scruple"], f


def test_the_light_package_imports_with_cryptography_only() -> None:
    """Every framework and server library hidden, in a new process."""
    code = (
        "import sys\n"
        "class No:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in sys.stdlib_module_names | {'scrumple', 'cryptography',\n"
        "                                                            '_cffi_backend', 'cffi'}:\n"
        "            return None\n"
        "        raise ModuleNotFoundError(name)\n"
        "sys.meta_path.insert(0, No())\n"
        "import scrumple, scrumple.world, scrumple.pay.cli\n"
        "assert scrumple.pay.__name__ == 'scrumple.pay'\n"
        "sys.exit(scrumple.pay.cli.main(['trigger', 'changed_bank_details']))\n"
    )
    env = {"PYTHONPATH": str(PACKAGE / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    got = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                         env=env)  # fmt: skip
    assert got.returncode == 0, got.stderr
    assert "receipt" in got.stdout


@pytest.mark.slow
def test_a_users_own_code_passes_the_type_checker(tmp_path: Path) -> None:
    pytest.importorskip("mypy")
    (tmp_path / "app.py").write_text(
        "import scrumple\n\n"
        "M = scrumple.Mandate('m', 'a', 'b', 'USD', 1, 1, 0, 9)\n\n\n"
        "@scrumple.guard(scrumple.Scrumple(M), scrumple.Fields('cents', 'to'))\n"
        "def pay(to: str, cents: int) -> str:\n"
        "    return scrumple.payment_id()\n\n\n"
        "print(pay('x', 1), scrumple.guard_text, scrumple.local, scrumple.NotPaid)\n"
    )
    env = {"MYPYPATH": str(PACKAGE / "src")}
    got = subprocess.run([sys.executable, "-m", "mypy", "--strict", "app.py"], cwd=tmp_path,
                         capture_output=True, text=True, check=False, env=env)  # fmt: skip
    assert got.returncode == 0, got.stdout


@pytest.mark.slow
@pytest.mark.parametrize("python", ["3.11", "3.12", "3.13"])
def test_the_wheel_installs_and_the_whole_path_runs(tmp_path: Path, python: str) -> None:
    """Needs `uv`, and its cache or a package index, so it is not in the fast set."""
    uv, exe = shutil.which("uv"), shutil.which(f"python{python}")
    if uv is None or exe is None:
        pytest.skip(f"uv or Python {python} is not on this machine")
    subprocess.run([uv, "build", "-q", "--wheel", "-o", str(tmp_path), str(PACKAGE)], check=True)
    (wheel,) = tmp_path.glob("*.whl")
    names = zipfile.ZipFile(wheel).namelist()
    assert wheel.stat().st_size < 1_000_000
    assert {"scrumple/pay/client.py", "scrumple/py.typed"} <= set(names)
    assert not [n for n in names if n.removeprefix("scrumple/") in FULL_ONLY or "pycache" in n]
    got = subprocess.run(["bash", str(PACKAGE / "time_to_first.sh"), exe],
                         capture_output=True, text=True, check=False)  # fmt: skip
    assert got.returncode == 0, got.stdout + got.stderr
    assert re.search(r"[\d.]+ s of machine time", got.stdout)
