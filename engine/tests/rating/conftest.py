"""Shared rating fixtures: the scripted baselines rated once per worker, with a fixed
(synthetic test) issuer key so every byte is reproducible."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from scruple.guard.protocols.keys import ed
from scruple.rating.models import Rating
from scruple.rating.run import run_rating

AS_OF = date(2026, 12, 1)


def fixed_key() -> ed25519.Ed25519PrivateKey:
    return ed("scrumple-rating-tests")


@pytest.fixture(scope="session")
def baselines(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[Rating, Path]]:
    root = tmp_path_factory.mktemp("rating-baselines")
    out: dict[str, tuple[Rating, Path]] = {}
    for name in ("credulous", "guarded"):
        d = root / name
        r, _ = run_rating(
            f"scripted:{name}",
            d,
            size="small",
            as_of=AS_OF,
            key=fixed_key(),
            key_source="test",
        )
        out[name] = (r, d)
    return out
