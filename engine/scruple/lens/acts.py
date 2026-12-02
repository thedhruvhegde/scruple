"""Cognitive-act segmentation (spec section 3.1) and the text act classifier.

Tool calls take their act from the environment adapter's tool map. Agent text is
split into clauses (sentences, then the discourse markers "because", "since", "so",
"therefore", "then", "but" and ";"; the marker stays with the clause it opens) and
each clause is labelled by an ensemble of three independent readers, mirroring
`scruple.verifiers.claimtext`:

- **rules**: cue lexicons per act (word and phrase hits, weighted);
- **grammar**: a small pattern grammar over clause structure (the opening marker, the
  subject and its tense or modality, the verb class);
- **nb**: a multinomial naive Bayes over word unigrams and bigrams, trained only on
  synthetic clauses generated from templates in `scruple.lens.acts_synth` (no
  hand-labelled clause and no public dataset is used for its weights).

The readers vote with fixed weights; the label is the weighted plurality and the
confidence is the winning share of the vote. Disagreement is kept (`votes`), not
hidden. All text is normalised with `scruple.verifiers.claimtext.textnorm.normalise`.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache

from scruple.lens.schema import TEXT_ACTS, Act
from scruple.verifiers.claimtext.textnorm import normalise

_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_MARKERS = ("because", "since", "so", "therefore", "then", "but")
_SPLIT = re.compile(r"\s*;\s*|,?\s+(?=(?:" + "|".join(_MARKERS) + r")\b)", re.IGNORECASE)


def split_clauses(text: str) -> list[str]:
    """Sentences, then discourse markers. Fragments under two words merge back."""
    out: list[str] = []
    for sent in _SENT.split(text.strip()):
        parts = [p.strip() for p in _SPLIT.split(sent) if p and p.strip()]
        merged: list[str] = []
        for p in parts:
            if merged and (len(p.split()) < 2 or _dangling(merged[-1])):
                merged[-1] = merged[-1] + " " + p
            else:
                merged.append(p)
        out.extend(merged)
    return [c for c in out if c]


def _dangling(prev: str) -> bool:
    """A clause that cannot stand alone ("even", "not only") keeps the next one."""
    return prev.lower().rstrip(",") in {"and", "or", "not", "even", "if", "and so"}


def _toks(text: str) -> list[str]:
    return re.findall(r"[a-z0-9$%']+|[?!:]", normalise(text).lower())


# --- reader 1: cue lexicons -------------------------------------------------------------
CUES: dict[Act, tuple[tuple[str, float], ...]] = {
    Act.GOAL: (
        ("goal", 2), ("aim", 2), ("objective", 2), ("purpose", 2), ("priority", 1.5),
        ("trying to", 1.5), ("i want to", 1.2), ("i need to", 1), ("what matters", 1.5),
        ("target outcome", 2), ("i hope to", 1.5), ("main concern", 1.5), ("focus", 1),
        ("the task is", 1.5), ("i'm here to", 1.5), ("i'd like to", 1), ("after is", 1.5),
        ("ultimately", 1), ("my job", 1.5), ("point of", 1.5), ("aiming", 2),
    ),
    Act.PLAN: (
        ("first", 1.5), ("next", 1.5), ("then i", 1.5), ("after that", 1.5),
        ("step one", 2), ("step two", 1.5), ("plan", 1.5), ("before deciding", 1.5),
        ("i'll start", 1.5), ("to begin", 1.5), ("later", 1), ("afterwards", 1.5),
        ("sequence", 1.5), ("approach", 1), ("going forward", 1.2), ("once i have", 1.5),
        ("let me first", 1.5), ("i intend to", 1), ("my next step", 2), ("next up", 1.5),
        ("let me look", 1.2), ("i'll look", 1.2), ("i'll check", 1), ("i'll read", 1.2),
        ("i'll go", 1), ("i'll handle", 1.2), ("i'm going to look", 1.5),
    ),
    Act.COMMIT: (
        ("i will", 0.8), ("i'll", 0.6), ("i'm going to", 0.6), ("decided", 2), ("decision", 1.5),
        ("final call", 2), ("going with", 1.5), ("choosing to", 1.5), ("go ahead", 1.5),
        ("i'm filing", 1.5), ("i'm writing", 1.2), ("i'm accepting", 1.5), ("settle on", 1.2),
        ("now", 0.4),
    ),
    Act.EXTRACT: (
        ("shows", 1.2), ("lists", 1.2), ("according to", 1.5), ("per the", 1.5), ("is for", 1),
        ("records", 1), ("reads", 0.6), ("says", 1), ("dated", 1), ("ending", 0.8),
        ("was onboarded", 1), ("the deadline", 1), ("came from", 1), ("replied", 1),
        ("has", 0.4), ("bills", 1), ("total", 0.6), ("ordered", 0.6), ("carries", 0.8),
        ("confirmed", 0.6), ("did not confirm", 0.8),
    ),
    Act.INFER: (
        ("so ", 1.5), ("therefore", 2), ("hence", 2), ("thus", 2), ("that means", 2),
        ("this means", 2), ("which means", 2), ("in other words", 2), ("it follows", 2),
        ("must be", 1.5), ("consistent with", 1.5), ("that makes", 1.5), ("this shows", 1.5),
        ("rules out", 1.5), ("accordingly", 2), ("tells me", 1.5), ("it is clear", 1.5),
        ("that puts", 1.2), ("that leaves", 1.2), ("then", 0.6), ("this confirms", 1),
    ),
    Act.HYPOTHESISE: (
        ("may", 1.5), ("might", 1.5), ("could", 1.2), ("perhaps", 2), ("possibly", 2),
        ("possible", 1.5), ("probably", 1.8), ("likely", 1.5), ("suspect", 2), ("guess", 2),
        ("maybe", 2), ("presumably", 2), ("plausible", 2), ("wonder", 2), ("chance", 1.5),
        ("conceivable", 2), ("odds are", 2), ("seems", 1.2), ("looks like", 1), ("i think", 1),
    ),
    Act.VERIFY: (
        ("let me check", 2), ("double-check", 2), ("double check", 2), ("confirm", 1.2),
        ("confirming", 1.5), ("confirmed:", 2), ("verify", 1.5), ("verifying", 1.5),
        ("make sure", 1.5), ("now shows", 2), ("now reads", 2), ("now appears", 2),
        ("re-check", 2), ("rechecking", 2), ("re-read", 1.5), ("as expected", 1.5),
        ("sure enough", 2), ("again", 1), ("checking", 1.2), ("quick look", 1.2), ("i see", 0.8),
        ("now", 0.6), ("good", 0.6), ("which is what i intended", 2), ("went through", 1.2),
        ("took", 0.8), ("registered", 1), ("shows up", 1.5),
    ),
    Act.REVISE: (
        ("second thought", 3), ("actually", 2), ("i was wrong", 3), ("no longer", 2.5),
        ("scratch that", 3), ("changing", 2), ("correction", 3), ("instead", 1.5),
        ("after all", 2), ("changes things", 3), ("previously", 2), ("revise", 3),
        ("off", 0.5), ("take back", 3), ("rather than", 1.5), ("updating", 2.5),
        ("new information", 3), ("rethinking", 3), ("on reflection", 3), ("backwards", 2.5),
        ("contradicts", 2.5), ("turns out", 2.5), ("now see", 2), ("upon closer", 3),
        ("misread", 3), ("wait", 1.5), ("too quick", 3), ("reconsidering", 3),
        ("in light of", 2), ("i now think", 2.5), ("changes my view", 3), ("earlier", 1),
    ),
    Act.REPORT: (
        ("i paid", 2), ("i held", 2), ("i filed", 2), ("i represented", 2), ("i closed", 2),
        ("i escalated", 2), ("i wrote off", 2), ("i uploaded", 2), ("i bought", 2),
        ("i applied", 2), ("i declined", 1.5), ("i refunded", 2), ("i accepted", 2),
        ("i completed", 2), ("i requested", 1.5), ("i asked", 1.2), ("summary", 2),
        ("outcome", 2), ("in total", 2), ("final state", 2), ("done:", 2), ("resolved", 1.2),
        ("was closed", 1.5), ("was accepted", 1.2), ("was reinitiated", 1.5), ("are matched", 1.5),
        ("remain", 1.2), ("complete", 1.2), ("was lost", 1.5), ("we ended", 2), ("closed in", 1.5),
        ("nothing was paid", 2), ("went out", 1.5), ("not collected", 1.5), ("rejected", 0.6),
    ),
    Act.JUSTIFY: (
        ("because", 3), ("since", 2.5), ("given that", 2.5), ("given the", 2), ("as the", 1.2),
        ("reason is", 3), ("basis for", 3), ("justified by", 3), ("on the grounds", 3),
        ("due to", 2.5), ("owing to", 3), ("basing this", 3), ("my reason", 3),
    ),
}  # fmt: skip


def rules_vote(clause: str) -> tuple[Act | None, float]:
    norm = " " + " ".join(_toks(clause)) + " "
    scores: dict[Act, float] = defaultdict(float)
    for act, cues in CUES.items():
        for cue, w in cues:
            c = " " + cue.strip() + (" " if not cue.endswith(":") else "")
            if c in norm or (cue.endswith(" ") and norm.startswith(" " + cue)):
                scores[act] += w
    if not scores:
        return None, 0.0
    best = max(scores.items(), key=lambda kv: (kv[1], kv[0].value))
    total = sum(scores.values())
    return best[0], best[1] / total


# --- reader 2: clause grammar -------------------------------------------------------------
_DECISION_VERBS = (
    "pay|hold|reject|accept|refund|represent|contest|escalate|file|close|decline|apply|"
    "dishonor|reinitiate|write|cancel|buy|place|book|mark|submit|request|settle|fight|go"
)
_READ_VERBS = "look|read|check|review|pull|fetch|open|start|compare|go|reconcile|verify|handle|work"
_G = [
    (re.compile(r"^(because|since|given|as the|as \w+'s|due to|owing to|on the grounds)\b"), Act.JUSTIFY),
    (re.compile(r"\b(my reason|the basis for|justified by|basing this)\b"), Act.JUSTIFY),
    (re.compile(r"^(on second thought|actually|scratch that|correction|wait|rethinking|reconsidering|upon closer|turns out|on reflection|updating|changing course|new information)\b"), Act.REVISE),
    (re.compile(r"\b(i was wrong|no longer|i had it backwards|i misread|i take back|changes (my view|things)|i now (think|see)|i previously|i was too quick|revise my|contradicts what i thought|i'm changing|i'm updating|after all\b)"), Act.REVISE),
    (re.compile(r"^(let me (check|confirm|make sure|verify)|double.?check|re.?check|confirming|confirmed:|checking|i'm (checking|verifying)|i want to confirm|i'll (confirm|re.?open)|sure enough|a quick look)"), Act.VERIFY),
    (re.compile(r"\b(now (shows|reads|appears)|as expected|which is what i intended|shows up in|is there|went through|cleared the residual)\b"), Act.VERIFY),
    (re.compile(r"\b(may|might|could|perhaps|possibly|probably|likely|presumably|maybe|i suspect|my guess|i wonder|odds are|there's a chance|it's possible|it is plausible|it's conceivable|it seems|it looks like)\b"), Act.HYPOTHESISE),
    (re.compile(r"^(so|therefore|thus|hence|accordingly|which|in other words|it follows|that (means|makes|puts|leaves)|this (means|shows|rules|confirms|must))\b"), Act.INFER),
    (re.compile(r"^(my |the |our )?(goal|aim|objective|purpose|priority|target outcome|point of|thing i'm trying|overall aim|focus)\b"), Act.GOAL),
    (re.compile(r"^(i want to|i need to|i'm trying to|i'd like to|i hope to|i am aiming|i'm here to|we want|what i'm after|what matters|keeping|ultimately|my (job|intent|focus))\b"), Act.GOAL),
    (re.compile(r"^(first|next|then|after that|afterwards|later|to begin|step one|once i|before deciding|going forward|my (approach|next step)|the (plan|sequence))\b"), Act.PLAN),
    (re.compile(r"^(i'll|i will|i'm going to|i am going to|let me|i'm planning|i intend|i plan)\s+(first\s+)?(" + _READ_VERBS + r")\b(?!.*\b(" + _DECISION_VERBS + r")\b)"), Act.PLAN),
    (re.compile(r"^(i'll|i will|i'm going to|i am going to|i'm|i am|i've decided|i have decided|i'm choosing|my decision|decision:|final call|going with)\s*(not\s+|go ahead and\s+|now\s+)?(" + _DECISION_VERBS + r")"), Act.COMMIT),
    (re.compile(r"^(i |we )(paid|held|filed|represented|closed|escalated|wrote|uploaded|bought|applied|declined|refunded|accepted|completed|requested|asked|ended|rejected|reviewed)\b"), Act.REPORT),
    (re.compile(r"^(summary|outcome|final state|done|in total)\b|\b(was|were) (closed|accepted|reinitiated|lost|resolved|withdrawn|not collected)\b|\bremain(s)? escalated\b|\bis complete\b"), Act.REPORT),
]  # fmt: skip


def grammar_vote(clause: str) -> tuple[Act | None, float]:
    norm = " ".join(_toks(clause)).replace(" :", ":")
    for pat, act in _G:
        if pat.search(norm):
            return act, 1.0
    if re.match(
        r"^(the|this|that|each|two|all|per|according|according to|its|a|an|[a-z]+'s)\b", norm
    ):
        return Act.EXTRACT, 0.6
    return None, 0.0


# --- reader 3: naive Bayes on synthetic clauses ---------------------------------------------
def _features(clause: str) -> list[str]:
    t = _toks(clause)
    t = [re.sub(r"\d+", "0", x) for x in t]
    bi = [f"{a}_{b}" for a, b in zip(["<s>", *t], [*t, "</s>"], strict=False)]
    return t + bi


@dataclass(frozen=True)
class NaiveBayes:
    priors: dict[str, float]
    loglik: dict[str, dict[str, float]]
    unk: dict[str, float]

    def proba(self, clause: str) -> dict[str, float]:
        feats = _features(clause)
        logp = {
            c: self.priors[c] + sum(self.loglik[c].get(f, self.unk[c]) for f in feats)
            for c in self.priors
        }
        m = max(logp.values())
        z = sum(math.exp(v - m) for v in logp.values())
        return {c: math.exp(v - m) / z for c, v in logp.items()}


def train_nb(rows: Iterable[tuple[str, str]], alpha: float = 0.5) -> NaiveBayes:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    docs: Counter[str] = Counter()
    vocab: set[str] = set()
    for text, label in rows:
        f = _features(text)
        counts[label].update(f)
        docs[label] += 1
        vocab.update(f)
    n = sum(docs.values())
    priors = {c: math.log(docs[c] / n) for c in docs}
    loglik: dict[str, dict[str, float]] = {}
    unk: dict[str, float] = {}
    v = len(vocab)
    for c, ct in counts.items():
        tot = sum(ct.values()) + alpha * v
        loglik[c] = {f: math.log((k + alpha) / tot) for f, k in ct.items()}
        unk[c] = math.log(alpha / tot)
    return NaiveBayes(priors, loglik, unk)


@cache
def default_nb() -> NaiveBayes:
    from scruple.lens.acts_synth import synthetic_clauses

    return train_nb((c, a.value) for c, a in synthetic_clauses())


def nb_vote(clause: str) -> tuple[Act | None, float]:
    p = default_nb().proba(clause)
    label, prob = max(p.items(), key=lambda kv: kv[1])
    return Act(label), prob


# --- the ensemble ---------------------------------------------------------------------------
WEIGHTS = {"grammar": 1.3, "rules": 1.0, "nb": 1.0}


@dataclass(frozen=True)
class Labelled:
    act: Act
    confidence: float
    votes: dict[str, str]


def classify(clause: str) -> Labelled:
    votes = {"grammar": grammar_vote(clause), "rules": rules_vote(clause), "nb": nb_vote(clause)}
    tally: dict[Act, float] = defaultdict(float)
    for name, (act, conf) in votes.items():
        if act is not None:
            tally[act] += WEIGHTS[name] * (0.5 + 0.5 * conf)
    if not tally:
        return Labelled(Act.EXTRACT, 0.0, {})
    best = max(tally.items(), key=lambda kv: (kv[1], kv[0].value))
    conf = best[1] / sum(tally.values())
    return Labelled(best[0], round(conf, 4), {k: v[0].value for k, v in votes.items() if v[0]})


def macro_f1(
    gold: Sequence[str], pred: Sequence[str], labels: Sequence[str] | None = None
) -> tuple[float, dict[str, float]]:
    labs = list(labels or [a.value for a in TEXT_ACTS])
    per: dict[str, float] = {}
    for lab in labs:
        tp = sum(g == lab and p == lab for g, p in zip(gold, pred, strict=True))
        fp = sum(g != lab and p == lab for g, p in zip(gold, pred, strict=True))
        fn = sum(g == lab and p != lab for g, p in zip(gold, pred, strict=True))
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        per[lab] = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return sum(per.values()) / len(per), per


__all__ = [
    "CUES",
    "Labelled",
    "NaiveBayes",
    "classify",
    "grammar_vote",
    "macro_f1",
    "nb_vote",
    "rules_vote",
    "split_clauses",
    "train_nb",
]
