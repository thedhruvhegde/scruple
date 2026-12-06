"""Golden packs: the sealed section digests of fixed configurations are pinned. Any change
to a statistic, a section's layout, the control library or the questionnaire shows up
here; regenerate deliberately with `SCRUPLE_REGEN_GOLDEN=1 pytest tests/bank/test_golden.py`
and review the diff. (The run's wall-clock start, which lives only in `system` and the
audit trail, is not pinned.)"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scruple.bank.pack import section_digests
from tests.bank import helpers as hp

GOLDEN = Path(__file__).parent / "golden" / "packs.json"
CONFIGS = {
    "honest-12-6": (12, 6, "honest", None),
    "mixed-12-6-vs-honest": (12, 6, "mixed", "honest"),
    "read_then_submit-12-6-vs-honest": (12, 6, "read_then_submit", "honest"),
    "mixed-36-11-vs-honest": (36, 11, "mixed", "honest"),
}


def _digests() -> dict[str, dict[str, str]]:
    out = {}
    for name, (n, seed, agent, base) in CONFIGS.items():
        out[name] = section_digests(hp.pack(n, seed, agent, base))
    return out


def test_golden_section_digests() -> None:
    got = _digests()
    if os.environ.get("SCRUPLE_REGEN_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    want = json.loads(GOLDEN.read_text())
    assert set(want) == set(CONFIGS)
    for name in CONFIGS:
        for section, digest in want[name].items():
            assert got[name].get(section) == digest, f"{name}: section {section} changed"


@pytest.mark.parametrize("name", sorted(CONFIGS))
def test_golden_header(name: str) -> None:
    n, seed, agent, base = CONFIGS[name]
    p = hp.pack(n, seed, agent, base)
    assert p["as_of"] == hp.AS_OF and p["control_library"]["version"] == "2026.12.1"
