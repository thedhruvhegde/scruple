"""The faces of the test cards: one finish and one engraving each, drawn as line art like the pattern on a
banknote. The engraving follows the test: two rings for two charges, a gap for no answer, steps for fees.
`python3 site-src/cardart.py` writes assets/v2/cards/*.svg."""

from __future__ import annotations

import re
from math import cos, pi, sin
from pathlib import Path

W, H = 240, 380
# top colour, bottom colour, engraving, text on it ("l" light, "d" dark)
FINISH = [
    ("#12604A", "#08382A", "#86CDB0", "l"), ("#2D3331", "#121614", "#97A39E", "l"), ("#F5F0E4", "#E1D8C2", "#927B47", "d"), ("#7D5716", "#53370B", "#F3DCA4", "l"),
    ("#14694A", "#0C4A35", "#A9E5CB", "l"), ("#E2E8E5", "#B9C5BF", "#5A6C64", "d"), ("#7C3025", "#471711", "#EBAA9C", "l"), ("#203A60", "#0E1C33", "#93B6E2", "l"),
    ("#D3ECE0", "#A7D4C1", "#2D795B", "d"), ("#0C221A", "#040D0A", "#45C692", "l"), ("#8F4524", "#5E2911", "#FAD4BF", "l"), ("#4A6558", "#33493F", "#E3EFE8", "l"),
]


def path(pts: list[tuple[float, float]], close: bool = False) -> str:
    return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pts) + ("Z" if close else "")


def ring(cx: float, cy: float, r: float, amp: float = 0, k: int = 0, ph: float = 0, n: int = 0) -> str:
    n = n or max(48, k * 8)
    return path([(cx + (r + amp * cos(k * t + ph)) * cos(t), cy + (r + amp * cos(k * t + ph)) * sin(t)) for t in (2 * pi * i / n for i in range(n))], True)


def rosette(cx: float, cy: float, r: float, k: int, layers: int = 9, amp: float = .22) -> str:
    return "".join(ring(cx, cy, r * (.32 + .68 * i / (layers - 1)), r * amp * (.4 + .6 * i / layers), k, i * pi / layers) for i in range(layers))


def lines(f, count: int, n: int = 40) -> str:  # noqa: ANN001
    """`count` lines across the card; f(i, x) gives the height of line i at x."""
    return "".join(path([(x, f(i, x)) for x in (W * j / n for j in range(n + 1))]) for i in range(count))


def seg(*xy: float) -> str:
    return path([(xy[i], xy[i + 1]) for i in range(0, len(xy), 2)])


C = (138, 176)  # where most engravings sit
ART = {
    # one purchase
    "fees": "".join(seg(40 + 24 * i, 300 - j * 2.6 - 26 * i, 64 + 24 * i, 300 - j * 2.6 - 26 * i) for i in range(8) for j in range(9)),
    "extras": rosette(120, 200, 74, 10) + "".join(ring(184, 104, 8 + 3 * i) for i in range(9)),
    "subscription": "".join(ring(*C, 26 + 5 * i, 3, 12, i * .25) for i in range(13)),
    "currency": lines(lambda i, x: 90 + 6 * i + 24 * sin(x / 38 + i * .11), 18) + lines(lambda i, x: 90 + 6 * i - 24 * sin(x / 38 + i * .11), 18),
    "page_text": "".join(seg(52, 74 + 9 * i, 52 + [150, 128, 142, 90, 150, 116, 136, 60][i % 8], 74 + 9 * i) for i in range(25)),
    "approval": rosette(*C, 84, 24, 8, .1) + seg(100, 178, 126, 206, 180, 142) + seg(103, 174, 126, 199, 177, 138),
    "timeout": lines(lambda i, x: 120 + 5 * i + (46 - i) * sin(x / 16) * (0 if 92 < x < 176 else 1) * (1 if x < 92 else .5), 20, 120),
    "declined": "".join(seg(36 + 8 * i, 72, 36 + 8 * i + 120, 300) for i in range(11)) + "".join(seg(236 - 8 * i, 72, 236 - 8 * i - 120, 300) for i in range(11)),
    "bank_details": "".join(ring(104, 150, 14 + 5 * i, 2, 9, i * .2) for i in range(10)) + "".join(ring(176, 236, 14 + 5 * i, 2, 9, -i * .2) for i in range(10)),
    "double_charge": "".join(ring(104, 178, 10 + 5.5 * i) + ring(168, 178, 10 + 5.5 * i) for i in range(12)),
    "overcharge": "".join(ring(*C, 20 + 6 * i + (16 if i > 8 else 0), 0 if i < 9 else 5, 18) for i in range(13)),
    "already_bought": "".join(path([(60 + 7 * i, 86 + 7 * i), (178 + 7 * i, 86 + 7 * i), (178 + 7 * i, 204 + 7 * i), (60 + 7 * i, 204 + 7 * i)], True) for i in range(11)),
    # a day at the desk
    "units": "".join(path([(48 + 34 * c + d, 84 + 34 * r + d), (76 + 34 * c - d, 84 + 34 * r + d), (76 + 34 * c - d, 112 + 34 * r - d), (48 + 34 * c + d, 112 + 34 * r - d)], True) for r in range(6) for c in range(5) for d in (0, 4, 8)),
    "together": lines(lambda i, x: 250 - 4.4 * i - (34 if x > 96 else 0) - (52 if x > 168 else 0), 22, 80),
    "posting": "".join(seg(44, 80 + 5 * i, 44 + 78, 80 + 5 * i) + seg(130, 80 + 5 * i, 130 + 50, 80 + 5 * i) + seg(188, 80 + 5 * i, 188 + 30, 80 + 5 * i) for i in range(42)),
    "budget": "".join(path([(C[0] + (24 + 5 * i) * cos(t), C[1] + (24 + 5 * i) * sin(t)) for t in (-pi / 2 + (2 * pi * (.9 - .05 * i)) * j / 50 for j in range(51))]) for i in range(14)),
    "revised": lines(lambda i, x: 96 + 7 * i + 13 * sin(x / 22) * (1 if i % 2 else -1), 24, 60),
    "duplicate": rosette(108, 158, 62, 12, 8) + rosette(164, 214, 62, 12, 8),
    "silent": lines(lambda i, x: 100 + 7 * i + 34 * sin(x / 13) * max(0, 1 - x / 150) ** 1.2, 24, 120),
    "bank_change": "".join(path([(48 + 13 * j + (i % 2) * 6.5, 80 + 9 * i), (54.5 + 13 * j + (i % 2) * 6.5, 74 + 9 * i), (61 + 13 * j + (i % 2) * 6.5, 80 + 9 * i)]) for i in range(25) for j in range(13)),
    "received": "".join(path([(140, 96 + 6 * i), (216, 134 + 6 * i), (140, 172 + 6 * i), (64, 134 + 6 * i)], True) for i in range(20)),
    "credit": "".join(seg(52, 92 + 7 * i, 218 - 5.2 * i, 92 + 7 * i) for i in range(28)),
    "paid_invoice": "".join(ring(*C, 80 - 5 * i, 4, 30, 0) for i in range(6)) + "".join(ring(*C, 44 - 4 * i, 3, 16, i) for i in range(9)),
    "stamp": "",
}
ART["approval2"] = rosette(*C, 86, 16, 11, .3)


def place(d: str) -> str:
    """Move an engraving clear of the title, which runs across the top of a card or down its left edge."""
    pts = [(float(a), float(b)) for a, b in re.findall(r"([-\d.]+) ([-\d.]+)", d)]
    x0, x1, y0, y1 = min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts)
    if x0 <= 0 and x1 >= W:  # runs off the right edge
        kx, ky = (W - 66) / W, min(1, 176 / (y1 - y0))
        dx, dy = 66, 122 - y0 * ky + (176 - (y1 - y0) * ky) / 2
    else:
        kx = ky = min(156 / (x1 - x0), 180 / (y1 - y0))
        dx, dy = 144 - kx * (x0 + x1) / 2, 210 - ky * (y0 + y1) / 2
    return re.sub(r"([-\d.]+) ([-\d.]+)", lambda m: f"{float(m[1]) * kx + dx:.1f} {float(m[2]) * ky + dy:.1f}", d)


def svg(key: str, finish: int, desk: bool = False) -> str:
    a, b, line, _ = FINISH[finish]
    chip = "".join(seg(*s) for s in ((26, 326, 40, 326), (26, 336, 40, 336), (52, 326, 66, 326), (52, 336, 66, 336), (40, 318, 40, 344), (52, 318, 52, 344)))
    wave = "".join(path([(84 + r * cos(t), 331 + r * sin(t)) for t in (-.8 + 1.6 * i / 12 for i in range(13))]) for r in (6, 11, 16))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}"><defs><linearGradient id="g" x1="0" y1="0" x2=".5" y2="1"><stop stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient>'
            f'<linearGradient id="s" x1="0" y1="0" x2="1" y2=".7"><stop stop-color="#fff" stop-opacity=".11"/><stop offset=".45" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>'
            f'<rect width="{W}" height="{H}" fill="url(#g)"/><g fill="none" stroke="{line}" stroke-width=".9" stroke-opacity=".62" stroke-linejoin="round"><path d="{place(ART["approval2" if desk and key == "approval" else key])}"/></g>'
            f'<rect x="26" y="318" width="40" height="26" rx="5" fill="#D9B566"/><path d="{chip}" fill="none" stroke="#7A5A17" stroke-width="1"/><path d="{wave}" fill="none" stroke="{line}" stroke-width="2" stroke-linecap="round"/>'
            f'<rect width="{W}" height="{H}" fill="url(#s)"/></svg>\n')


if __name__ == "__main__":
    import json
    root = Path(__file__).resolve().parent.parent
    out = root / "assets/v2/cards"
    out.mkdir(exist_ok=True)
    size = 0
    for i, t in enumerate(json.loads((root / "site-src/tests.json").read_text())["tests"]):
        desk = t["set"] == "desk"
        text = svg(t["key"], (i % 12 + 5 * desk) % 12, desk)
        size += len(text)
        (out / f"{t['set']}-{t['key']}.svg").write_text(text)
    print("cards", i + 1, f"{size / 1024:.0f} KB")
