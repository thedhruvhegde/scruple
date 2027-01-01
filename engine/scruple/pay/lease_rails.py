"""The same bound outside the agent's process: a lease as settings for a payment rail.

Each function returns plain values to pass to that rail's own client. Nothing here calls a
rail. Modelled on the public documents named in each docstring."""

from __future__ import annotations

from typing import Any

from .lease import Lease


def x402_deposit(lease: Lease, *, token_decimals: int = 6) -> dict[str, Any]:
    raise NotImplementedError


def mpp_session(lease: Lease, *, token_decimals: int = 6) -> dict[str, Any]:
    raise NotImplementedError


def card_limit(lease: Lease) -> dict[str, Any]:
    raise NotImplementedError
