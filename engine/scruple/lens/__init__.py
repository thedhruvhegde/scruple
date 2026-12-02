"""Scrumple Lens: ledger-grounded analysis of how agents decide.

See `docs/research/LENS_SPEC.md` (the design) and `docs/LENS.md` (how to use it).
Pipeline: `session` (run and record) -> `analyze` (segment, beliefs, provenance graph,
replay, ablation, metrics) -> `patterns` -> `explain` -> `interventions` -> `report`.
"""

from __future__ import annotations

__all__: list[str] = []
