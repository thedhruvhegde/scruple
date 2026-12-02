"""Environment adapters for Lens. R1 ships disputes, payables and aml."""

from __future__ import annotations

from functools import cache

from scruple.lens.facts import Adapter

ENVS: tuple[str, ...] = ("disputes", "payables", "aml")


@cache
def adapter(env: str) -> Adapter:
    if env == "payables":
        from scruple.lens.envs.payables import PayablesAdapter

        return PayablesAdapter()
    if env == "aml":
        from scruple.lens.envs.aml import AmlAdapter

        return AmlAdapter()
    if env in ("disputes", "dispute"):
        from scruple.lens.envs.disputes import DisputesAdapter

        return DisputesAdapter()
    raise ValueError(f"no Lens adapter for {env!r}; R1 has {', '.join(ENVS)}")


__all__ = ["ENVS", "adapter"]
