"""Re-run one (environment, regime) futures job and replace its rows (stopping rule:
an infrastructure crash is fixed, recorded as a deviation, and the job re-run once).

    uv run python results/lens_r2/futures_rerun.py ENV REGIME [--n 12]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from futures_run import ROOT, _job  # type: ignore[import-not-found]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("env")
    ap.add_argument("regime")
    ap.add_argument("--n", type=int, default=12)
    a = ap.parse_args()
    path: Path = ROOT / "rows.jsonl"
    keep = [
        x
        for x in path.read_text().splitlines()
        if x.strip() and not (json.loads(x)["env"] == a.env and json.loads(x)["regime"] == a.regime)
    ]
    new = _job((a.env, a.regime, a.n))
    path.write_text("\n".join(keep + [json.dumps(r, sort_keys=True) for r in new]) + "\n")
    print(json.dumps({"replaced": len(new), "errors": sum("error" in r for r in new)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
