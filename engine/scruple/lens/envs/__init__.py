"""Environment adapters for Lens. R1 shipped disputes, payables and aml; R2 adds ach, recon and commerce."""

from __future__ import annotations

from functools import cache

from scruple.lens.facts import Adapter

ENVS: tuple[str, ...] = ("disputes", "payables", "aml", "ach", "recon", "commerce")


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
    if env == "ach":
        from scruple.lens.envs.ach import AchAdapter

        return AchAdapter()
    if env == "recon":
        from scruple.lens.envs.recon import ReconAdapter

        return ReconAdapter()
    if env == "commerce":
        from scruple.lens.envs.commerce import CommerceAdapter

        return CommerceAdapter()
    raise ValueError(f"no Lens adapter for {env!r}; Lens has {', '.join(ENVS)}")


__all__ = ["ENVS", "adapter"]
