"""The golden vectors in `sdk/vectors` are what this Python code says today."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from scruple.pay import canonical

VECTORS = Path(__file__).resolve().parents[1] / "sdk" / "vectors"


def _make() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pay_vectors_make", VECTORS / "make.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MAKE = _make()


@pytest.mark.parametrize("name", ["canonical.json", "decide.json", "receipts.json"])
def test_vectors_are_up_to_date(name: str) -> None:
    saved = (VECTORS / name).read_text(encoding="utf-8")
    assert saved == MAKE.make()[name], (
        "The payment rule or the canonical form changed. Run `python sdk/vectors/make.py`, then "
        "`npm test` in sdk/typescript, and change src/pay until it passes. When only the ids of "
        "decisions differ, a default of `Policy` changed: it is in decide.ts too."
    )


@pytest.mark.parametrize("given", MAKE.REFUSED.values(), ids=MAKE.REFUSED)
def test_what_has_no_canonical_form_is_refused(given: str) -> None:
    with pytest.raises((TypeError, ValueError)):
        canonical(json.loads(given))
