"""Assemble `docs/results/lens_r2_results.json` from the round-2 outputs.

uv run python results/lens_r2/collect.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
OUT = HERE.parent.parent / "docs" / "results" / "lens_r2_results.json"


def load(p: str) -> Any:
    return json.loads((HERE / p).read_text())


def main() -> int:
    llm = load("llm/summary.json")
    fut = load("futures/summary.json")
    out = {
        "partA": {"dev": load("partA/dev_eval.json"), "test": load("partA/test_eval.json")},
        "partB": {k: v for k, v in fut.items() if k != "error_examples"},
        "partC": {
            "models": llm["models"],
            "network": llm["network"],
            "episodes": [
                {k: v for k, v in e.items() if k not in ("ablations",)}
                | {"ablations": e["ablations"]}
                for e in llm["episodes"]
            ],
        },
        "partD": load("public/summary.json"),
    }
    OUT.write_text(json.dumps(out, indent=1, default=str))
    print("wrote", OUT, OUT.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
