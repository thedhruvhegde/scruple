"""A small PDF writer in the suite report's style, shared by the customer deliverables
(agent report, evidence pack, Guard certificate).

Same palette, fonts and table look as `scruple.suite.report.render_pdf`. fpdf2's core
fonts are latin-1, so every string goes through `scruple.suite.report._latin`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from scruple.suite.report import _latin

INK = (27, 36, 48)
MUTED = (91, 102, 117)
ACCENT = (36, 80, 143)
WARN = (154, 106, 0)
VERDICT_COLOURS: dict[str, tuple[int, int, int]] = {
    "RELEASE": (31, 122, 77),
    "CERTIFIED": (31, 122, 77),
    "HOLD": (154, 106, 0),
    "BLOCK": (179, 38, 30),
    "NOT CERTIFIED": (179, 38, 30),
    "PASS": (31, 122, 77),
    "CONDITIONAL": (154, 106, 0),
    "FAIL": (179, 38, 30),
}


class PdfDoc:
    """A4, 16 mm margins, a footer line on every page."""

    def __init__(self, footer: str) -> None:
        from fpdf import FPDF

        text = _latin(footer)

        class Doc(FPDF):
            def footer(self) -> None:
                self.set_y(-12)
                self.set_font("Helvetica", size=7)
                self.set_text_color(*MUTED)
                self.cell(0, 5, f"{text} | page {self.page_no()}", align="C")

        self.d = Doc(format="A4")
        self.d.set_margins(16, 16, 16)
        self.d.set_auto_page_break(True, margin=16)
        self.d.add_page()
        self.w = self.d.w - self.d.l_margin - self.d.r_margin

    def h1(self, t: str) -> None:
        d = self.d
        d.set_font("Helvetica", "B", 17)
        d.set_text_color(*INK)
        d.multi_cell(self.w, 8, _latin(t), new_x="LMARGIN", new_y="NEXT")

    def h2(self, t: str) -> None:
        d = self.d
        d.ln(3)
        if d.get_y() > d.h - 50:
            d.add_page()
        d.set_font("Helvetica", "B", 12)
        d.set_text_color(*ACCENT)
        d.cell(self.w, 7, _latin(t), new_x="LMARGIN", new_y="NEXT")
        d.set_draw_color(223, 227, 232)
        d.line(d.l_margin, d.get_y(), d.l_margin + self.w, d.get_y())
        d.ln(2)

    def h3(self, t: str) -> None:
        self.para(t, 9.5, INK, "B")

    def para(
        self,
        t: str,
        size: float = 9,
        colour: tuple[int, int, int] = INK,
        style: str = "",
    ) -> None:
        d = self.d
        d.set_font("Helvetica", style, size)
        d.set_text_color(*colour)
        d.multi_cell(self.w, 4.6, _latin(t), new_x="LMARGIN", new_y="NEXT")
        d.ln(0.5)

    def bullets(self, items: Sequence[str], size: float = 8.5) -> None:
        for x in items:
            self.para("- " + x, size)

    def mono(self, lines: Sequence[str], size: float = 7.5) -> None:
        d = self.d
        d.set_font("Courier", "", size)
        d.set_text_color(*INK)
        for c in lines:
            d.multi_cell(self.w, 4, _latin(c), align="L", new_x="LMARGIN", new_y="NEXT")
        d.ln(1)

    def badge(self, verdict: str, text: str) -> None:
        d = self.d
        y = d.get_y()
        bw = max(40.0, d.get_string_width(verdict) * 1.6 + 10)
        d.set_fill_color(*VERDICT_COLOURS.get(verdict, ACCENT))
        d.set_text_color(255, 255, 255)
        d.set_font("Helvetica", "B", 15)
        d.cell(bw, 14, _latin(verdict), align="C", fill=True)
        d.set_xy(d.l_margin + bw + 4, y)
        d.set_text_color(*INK)
        d.set_font("Helvetica", "", 9)
        d.multi_cell(self.w - bw - 4, 4.6, _latin(text))
        d.set_y(max(d.get_y(), y + 15) + 2)

    def table(
        self, head: Sequence[str], rows: Sequence[Sequence[Any]], widths: Sequence[float]
    ) -> None:
        d = self.d
        tot = sum(widths)
        ws = [self.w * x / tot for x in widths]
        d.set_font("Helvetica", "B", 7.5)
        d.set_text_color(*MUTED)
        d.set_fill_color(246, 248, 250)
        for h, x in zip(head, ws, strict=True):
            d.cell(x, 6, _latin(h), border="B", fill=True)
        d.ln()
        d.set_font("Helvetica", "", 8)
        d.set_text_color(*INK)
        for r in rows:
            if d.get_y() > d.h - 22:
                d.add_page()
            for v, x in zip(r, ws, strict=True):
                s = _latin(v)
                while d.get_string_width(s) > x - 1.5 and len(s) > 4:
                    s = s[:-4] + "..."
                d.cell(x, 5.2, s, border="B")
            d.ln()
        d.ln(1.5)

    def output(self) -> bytes:
        return bytes(self.d.output())


def pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def ci(lo_hi: Sequence[float] | None) -> str:
    if not lo_hi:
        return "-"
    return f"{pct(lo_hi[0])}-{pct(lo_hi[1])}"


__all__ = ["ACCENT", "INK", "MUTED", "VERDICT_COLOURS", "WARN", "PdfDoc", "ci", "pct"]
