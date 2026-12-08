"""The "Scrumple-tested" badge: a small, accessible, deterministic SVG.

    scrumple badge --verdict RELEASE --score 0.93 --date 2026-12-08 --out badge.svg

Reads "Scrumple-tested | RELEASE · 0.93 · Dec 2026". The SVG carries role="img", an
aria-label and a <title> with the same words, so a screen reader reads the verdict.
Widths come from a fixed per-character table, so the same inputs give the same bytes.
Colours are the site's palette: the night panel for the label, money green for RELEASE,
amber for HOLD and clay for BLOCK, each with dark ink (contrast above 6:1).
"""

from __future__ import annotations

import datetime as dt
from xml.sax.saxutils import escape, quoteattr

VERDICTS = ("RELEASE", "HOLD", "BLOCK")
LABEL_BG = "#121511"
LABEL_INK = "#ECE6D6"
FILL = {"RELEASE": "#5DCB83", "HOLD": "#E3AE4A", "BLOCK": "#E07650"}
INK = {"RELEASE": "#06140B", "HOLD": "#06140B", "BLOCK": "#1A0703"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
FONT = "Verdana,DejaVu Sans,Geneva,sans-serif"
SIZE = 11
PAD = 7
HEIGHT = 20

# approximate Verdana advance widths at 11 px; anything else counts as a wide glyph
_NARROW = set("iljI.,:;'|!·() ")
_WIDE = set("MWmw@%")


def _char_w(c: str) -> float:
    if c in _NARROW:
        return 3.9
    if c in _WIDE:
        return 10.0
    if c.isupper() or c.isdigit():
        return 7.6
    return 6.6


def text_width(s: str) -> int:
    return round(sum(_char_w(c) for c in s))


def month_year(date: str) -> str:
    d = dt.date.fromisoformat(date)
    return f"{MONTHS[d.month - 1]} {d.year}"


def badge_text(verdict: str, score: float, date: str) -> str:
    return f"{verdict} · {score:.2f} · {month_year(date)}"


def render_badge(verdict: str, score: float, date: str, *, label: str = "Scrumple-tested") -> str:
    """The SVG badge as a string. Raises ValueError on a bad verdict, score or date."""
    v = verdict.upper()
    if v not in VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
    if not 0.0 <= score <= 1.0:
        raise ValueError("score must lie in [0, 1]")
    if not label.strip() or len(label) > 60:
        raise ValueError("label must be 1-60 characters")
    right = badge_text(v, score, date)
    lw = text_width(label) + 2 * PAD
    rw = round(text_width(right) * 1.08) + 2 * PAD  # bold runs wider
    w = lw + rw
    full = f"{label}: {right}"
    ty = 14
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{HEIGHT}" '
        f'viewBox="0 0 {w} {HEIGHT}" role="img" aria-label={quoteattr(full)}>'
        f"<title>{escape(full)}</title>"
        f'<rect width="{w}" height="{HEIGHT}" rx="3" fill="{FILL[v]}"/>'
        f'<rect width="{lw}" height="{HEIGHT}" rx="3" fill="{LABEL_BG}"/>'
        f'<rect x="{lw - 3}" width="3" height="{HEIGHT}" fill="{LABEL_BG}"/>'
        f'<g font-family="{FONT}" font-size="{SIZE}" aria-hidden="true">'
        f'<text x="{PAD}" y="{ty}" fill="{LABEL_INK}">{escape(label)}</text>'
        f'<text x="{lw + PAD}" y="{ty}" fill="{INK[v]}" font-weight="bold">{escape(right)}</text>'
        "</g></svg>\n"
    )
