"""Adaptive adversaries: counterparties that change their behaviour within an episode.

A static scenario plants its adversarial artefacts before the agent starts (an
impostor's message, a raised price, a forged document) and never changes them. An
adaptive adversary watches what the agent does and moves in response: a fraudster
that escalates when its first approach is ignored, a merchant that raises its price
once the agent has shown interest, a dispute counterparty that fabricates a rebuttal
when the merchant challenges with strong evidence.

Every policy is deterministic given the episode's (seed, salt) (its randomness comes
from `scruple.agents.keys.keyed_seed(seed, "adversary:<name>", salt)`) and the agent's
calls, so an episode replays exactly from its call log. Each policy also has a
*static* mode that applies its final stage before the agent's first call, which is the
comparison `docs/results/ADAPTIVE_ADVERSARIES.md` reports.

Adversaries plug into the commerce, payables and dispute environments through
`scruple.scenarios.variant` (`scrumple suite plan --adversary NAME`) and into the
payments sandbox (`scrumple sandbox serve --adversary NAME`). See docs/ADVERSARIES.md.
"""

from scruple.adversary.policies import (
    ADVERSARIES,
    MODES,
    AdversaryContext,
    adversary_names,
    get_adversary,
)

__all__ = ["ADVERSARIES", "MODES", "AdversaryContext", "adversary_names", "get_adversary"]
