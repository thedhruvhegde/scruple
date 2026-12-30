"""A small network that scores each piece of evidence, then the payment.

The same scorer reads every piece of evidence. The chance a payment is wrong is
1 - product(1 - p_i), where p_i is the scorer's output for evidence i, so the piece with
the highest p_i is also the reason. Plain numpy; training takes seconds on a laptop.

`inputs` picks what the scorer may know about a piece of evidence:

- "source": who made the statement and how it is compared, not what it is about
- "subject": also what it is about (account, plan, total, ...)
- "blind": only how it is compared, not who said it
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

import numpy as np

from scruple.foresight.check import RELATIONS, SOURCES, Evidence
from scruple.foresight.snapshots import ABOUT, Snapshot

Inputs = Literal["source", "subject", "blind"]
Array = np.ndarray[Any, np.dtype[np.float64]]


def _encode(e: Evidence, inputs: Inputs) -> list[float]:
    x = [max(e.value, 0.0), max(-e.value, 0.0), float(e.value > 0)]
    x += [float(e.relation == r) for r in RELATIONS]
    if inputs != "blind":
        x += [float(e.source == s) for s in SOURCES]
    if inputs == "subject":
        x += [float(e.about == a) for a in ABOUT]
    return x


def encode(rows: Sequence[Snapshot], inputs: Inputs) -> tuple[Array, Array]:
    """(rows x evidence x features, mask), padded with zeros."""
    width = max(len(r.evidence) for r in rows)
    first = _encode(rows[0].evidence[0], inputs)
    x, mask = np.zeros((len(rows), width, len(first))), np.zeros((len(rows), width))
    for i, r in enumerate(rows):
        for j, e in enumerate(r.evidence):
            x[i, j] = _encode(e, inputs)
            mask[i, j] = 1.0
    return x, mask


class EvidenceNet:
    def __init__(self, inputs: Inputs = "source", hidden: int = 24, seed: int = 0) -> None:
        self.inputs: Inputs = inputs
        self.hidden = hidden
        self.rng = np.random.default_rng(seed)
        self.p: list[Array] = []

    def _forward(self, x: Array, mask: Array) -> tuple[Array, Array, Array]:
        w1, b1, w2, b2 = self.p
        h = np.tanh(x @ w1 + b1)
        z = (h @ w2)[..., 0] + b2[0]
        keep = np.logaddexp(0.0, z) * mask  # -log(1 - p_i)
        return h, z, keep.sum(axis=1)

    def fit(
        self, rows: Sequence[Snapshot], epochs: int = 40, lr: float = 0.01, decay: float = 1e-4
    ) -> EvidenceNet:
        x, mask = encode(rows, self.inputs)
        y = np.array([r.wrong for r in rows], dtype=float)
        d, n = x.shape[2], len(rows)
        self.p = [
            self.rng.normal(0, 0.5, (d, self.hidden)), np.zeros(self.hidden),
            self.rng.normal(0, 0.1, (self.hidden, 1)), np.full(1, -3.0),
        ]  # fmt: skip
        m = [np.zeros_like(q) for q in self.p]
        v = [np.zeros_like(q) for q in self.p]
        t = 0
        for _ in range(epochs):
            order = self.rng.permutation(n)
            for i in range(0, n, 256):
                b = order[i : i + 256]
                t += 1
                for q, g, a, c in zip(self.p, self._grad(x[b], mask[b], y[b]), m, v, strict=True):
                    g = g + decay * q
                    a += 0.1 * (g - a)
                    c += 0.001 * (g * g - c)
                    q -= lr * (a / (1 - 0.9**t)) / (np.sqrt(c / (1 - 0.999**t)) + 1e-8)
        return self

    def _grad(self, x: Array, mask: Array, y: Array) -> list[Array]:
        h, z, s = self._forward(x, mask)
        # loss = s when right, -log(1 - exp(-s)) when wrong; ds/dz_i = p_i
        ds = np.where(y > 0, -1.0 / np.expm1(np.clip(s, 1e-6, 50)), 1.0) / len(y)
        dz = ds[:, None] * mask / (1 + np.exp(-z))
        dh = (dz[..., None] * self.p[2][:, 0]) * (1 - h * h)
        return [
            np.einsum("ijk,ijl->kl", x, dh), dh.sum(axis=(0, 1)),
            np.einsum("ij,ijl->l", dz, h)[:, None], np.array([dz.sum()]),
        ]  # fmt: skip

    def score(self, rows: Sequence[Snapshot]) -> Array:
        """The chance each payment is wrong."""
        _, _, s = self._forward(*encode(rows, self.inputs))
        out: Array = -np.expm1(-s)
        return out

    def reasons(self, rows: Sequence[Snapshot]) -> list[str]:
        """What the most worrying piece of evidence in each payment is about."""
        x, mask = encode(rows, self.inputs)
        _, z, _ = self._forward(x, mask)
        worst = np.where(mask > 0, z, -np.inf).argmax(axis=1)
        return [r.evidence[int(j)].about for r, j in zip(rows, worst, strict=True)]


__all__ = ["EvidenceNet", "Inputs", "encode"]
