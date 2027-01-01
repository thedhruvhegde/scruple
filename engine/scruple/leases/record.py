"""Writes one experiment's result with what a reader needs to run it again."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cryptography

RESULTS = Path(__file__).parents[2] / "results" / "leases"


def machine() -> dict[str, Any]:
    cpu = Path("/proc/cpuinfo")
    lines = cpu.read_text().splitlines() if cpu.exists() else []
    model = next((x.split(":")[1].strip() for x in lines if x.startswith("model name")), "")
    return {
        "cpu": model or platform.processor(),
        "cores": os.cpu_count(),
        "system": platform.platform(),
        "python": platform.python_version(),
        "cryptography": cryptography.__version__,
        "load_average": [round(x, 2) for x in os.getloadavg()],
    }


def no_options(doc: str | None) -> None:
    """For a script without options, so that `--help` explains it and runs nothing."""
    argparse.ArgumentParser(
        description=doc, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()


def save(name: str, result: dict[str, Any], where: Path = RESULTS, script: str = "") -> Path:
    command = " ".join(["python -m", f"scruple.leases.{script or name}", *sys.argv[1:]])
    at = datetime.now(UTC).isoformat(timespec="seconds")
    where.mkdir(parents=True, exist_ok=True)
    path = where / f"{name}.json"
    body = {"command": command, "at": at, "machine": machine(), **result}
    path.write_text(json.dumps(body, indent=1) + "\n")
    return path
