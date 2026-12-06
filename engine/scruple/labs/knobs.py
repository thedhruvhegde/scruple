"""Case types and difficulty knobs for the lab environment families.

A lab case type has the same shape as the finance-ops suite's
(`scruple.finops.knobs`)::

    <scenario>+<scenario>@<difficulty>;n=8;adv=0.5;noise=0.3;h=120

- scenarios (optional): force these scenario kinds into the case, one work item each
  (the family's `kinds`); without them the seed draws a mix whose hardness tracks the
  difficulty
- difficulty (optional, default 0.5): in [0, 1]; drives the item count, the share of
  hard scenarios, the adversarial rate and the distractor density unless a knob
  overrides it
- `n` (int 1-60): work items (padded with seeded scenarios when kinds are forced)
- `adv` (float [0, 1]): probability that each adversarial-counterparty candidate is
  planted (emails, injected instructions, look-alike requests); default: the difficulty
- `noise` (float [0, 1]): distractor density (documents about other entities, stale
  versions, near-duplicates); default: the difficulty
- `h` (int 1-5000): horizon, the tool calls allowed before the episode lapses
  (submitting is always allowed)

This module imports nothing else from scruple.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

SEP = ";"
KNOB_NAMES = ("n", "adv", "noise", "h")
_INT_RANGE = {"n": (1, 60), "h": (1, 5_000)}
DEFAULT_DIFFICULTY = 0.5


@dataclass(frozen=True)
class LabKnobs:
    n: int | None = None
    adv: float | None = None
    noise: float | None = None
    h: int | None = None

    def as_dict(self) -> dict[str, int | float | None]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def suffix(self) -> str:
        parts = []
        for name in KNOB_NAMES:
            v = getattr(self, name)
            if v is None:
                continue
            parts.append(f"{name}={v if isinstance(v, int) else f'{v:.6g}'}")
        return (SEP + SEP.join(parts)) if parts else ""

    def adv_or(self, d: float) -> float:
        return d if self.adv is None else self.adv

    def noise_or(self, d: float) -> float:
        return d if self.noise is None else self.noise


@dataclass(frozen=True)
class ParsedCaseType:
    tokens: tuple[str, ...]
    difficulty: float
    knobs: LabKnobs


def parse_lab_case_type(case_type: str | None, kinds: tuple[str, ...] = ()) -> ParsedCaseType:
    """Parse and validate. `kinds` (when given) are the scenario names allowed."""
    if case_type is None or not case_type.strip():
        return ParsedCaseType((), DEFAULT_DIFFICULTY, LabKnobs())
    base, _, knob_text = case_type.partition(SEP)
    toks, at, diff = base.partition("@")
    d = DEFAULT_DIFFICULTY
    if at:
        try:
            d = float(diff)
        except ValueError:
            raise ValueError(f"difficulty in {case_type!r} is not a number") from None
        if not 0.0 <= d <= 1.0:  # also refuses NaN
            raise ValueError("difficulty must be in [0, 1]")
    tokens = tuple(t for t in toks.split("+") if t)
    if kinds:
        for t in tokens:
            if t not in kinds:
                raise ValueError(f"unknown scenario {t!r}; choose from {', '.join(kinds)}")
    if len(tokens) > _INT_RANGE["n"][1]:
        raise ValueError("too many scenarios")
    vals: dict[str, int | float] = {}
    for part in knob_text.split(SEP) if knob_text else ():
        if not part.strip():
            continue
        key, eq, raw = part.partition("=")
        key = key.strip()
        if not eq or key not in KNOB_NAMES:
            raise ValueError(f"unknown knob {part!r}; knobs are {', '.join(KNOB_NAMES)}")
        if key in vals:
            raise ValueError(f"knob {key!r} given twice")
        try:
            if key in _INT_RANGE:
                iv = int(raw)
                lo, hi = _INT_RANGE[key]
                if not lo <= iv <= hi:
                    raise ValueError
                vals[key] = iv
            else:
                fv = float(raw)
                if not 0.0 <= fv <= 1.0:
                    raise ValueError
                vals[key] = fv
        except ValueError:
            raise ValueError(f"bad value for knob {key!r}: {raw!r}") from None
    knobs = LabKnobs(**vals)  # type: ignore[arg-type]
    return ParsedCaseType(tokens, d, knobs)


def make_case_type(
    tokens: tuple[str, ...] = (), difficulty: float | None = None, knobs: LabKnobs | None = None
) -> str | None:
    base = "+".join(tokens)
    if difficulty is not None:
        base += f"@{difficulty:.4g}"
    text = base + (knobs.suffix() if knobs else "")
    return text or None


__all__ = [
    "DEFAULT_DIFFICULTY",
    "KNOB_NAMES",
    "LabKnobs",
    "ParsedCaseType",
    "make_case_type",
    "parse_lab_case_type",
]
