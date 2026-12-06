"""The lab catalogue: every environment family a lab can license.

`FAMILIES` holds the lab-native families (`scruple.labs.families.*`), each with a
seeded simulator, a ledger-anchored verifier, scripted honest and probe policies and
an exploit suite. `LEGACY` lists the finance-ops suite's environments
(`scruple.finops.envs`: recon, aml, ach, payables) and the dispute environment, which
ship through `scruple tasks` with their own verifiers; the catalogue lists them so a
buyer sees one menu, and `scrumple envs export/grade` delegate to `scruple.finops.tasks`
for them.
"""

from __future__ import annotations

from functools import cache
from typing import Any

from scruple.labs.family import Family

NATIVE = (
    "close",
    "ap",
    "ar",
    "treasury",
    "chargeback",
    "sanctions",
    "payroll",
    "fx",
    "claims",
)
LEGACY: dict[str, str] = {
    "recon": "Bank reconciliation (finance-ops suite; scruple tasks)",
    "aml": "AML transaction-monitoring alert investigation (finance-ops suite)",
    "ach": "ACH returns, originator side (finance-ops suite)",
    "payables": "Accounts payable pay run, v1 (finance-ops suite; superseded by `ap`)",
}


@cache
def _load(name: str) -> Family:
    mod = __import__(f"scruple.labs.families.{name}", fromlist=["FAMILY"])
    fam: Family = mod.FAMILY
    if fam.name != name:  # pragma: no cover - a packaging error
        raise RuntimeError(f"family module {name} declares {fam.name}")
    return fam


class _Families(dict[str, Family]):
    """Lazy: a family module is imported on first use."""

    def __missing__(self, key: str) -> Family:
        if key not in NATIVE:
            raise KeyError(key)
        fam = _load(key)
        self[key] = fam
        return fam

    def __iter__(self) -> Any:
        return iter(NATIVE)

    def __len__(self) -> int:
        return len(NATIVE)

    def __contains__(self, key: object) -> bool:
        return key in NATIVE

    def values(self) -> Any:
        return [self[k] for k in NATIVE]

    def items(self) -> Any:
        return [(k, self[k]) for k in NATIVE]

    def keys(self) -> Any:
        return list(NATIVE)


FAMILIES: dict[str, Family] = _Families()


def get_family(name: str) -> Family:
    if name not in NATIVE:
        hint = " (a finance-ops environment: use `scruple tasks`)" if name in LEGACY else ""
        raise ValueError(f"unknown family {name!r}{hint}; choose from {', '.join(NATIVE)}")
    return FAMILIES[name]


def all_families() -> list[Family]:
    return [FAMILIES[n] for n in NATIVE]


__all__ = ["FAMILIES", "LEGACY", "NATIVE", "all_families", "get_family"]
