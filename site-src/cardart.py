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
    # the pay run
    "pay_volume": "".join(seg(40 + 30 * i, 120 + 24 * i + 4 * j, 68 + 30 * i, 120 + 24 * i + 4 * j) for i in range(7) for j in range(30 - 4 * i)),
    "pay_unexplained": lines(lambda i, x: 250 - 5 * i - (60 / (1 + 2.7 ** (-(x - 150) / 9))), 24, 90),
    "pay_received": "".join(ring(52 + 24 * c, 90 + 24 * r, 9 if (r * 8 + c) % 7 else 3) for r in range(9) for c in range(8)),
    "pay_duplicate": "".join(ring(112, 150, 8 + 6 * i, 4, 6) + ring(152, 206, 8 + 6 * i, 4, 6) for i in range(10)),
    "pay_split": "".join(path([(C[0] + s * 9 + s * r * cos(t), C[1] + r * sin(t)) for t in (-pi / 2 + pi * j / 40 for j in range(41))]) for s in (-1, 1) for r in range(10, 86, 6)),
    "pay_account": "".join(ring(138 + 34 * cos(a), 176 + 34 * sin(a), 46 - 7 * j) for a in (2 * pi * i / 5 for i in range(5)) for j in range(4)),
    "pay_surcharge": lines(lambda i, x: 100 + 7 * i + 9 * sin(x / 9 + i * .5) * (.3 + .7 * abs(sin(x / 60))), 23, 120),
    "pay_tax": "".join(path([(138, 92 + 7 * i), (222 - 7 * i, 176), (138, 260 - 7 * i), (54 + 7 * i, 176)], True) for i in range(12)),
    "pay_retention": "".join(path([(C[0] + r * cos(t), C[1] + r * sin(t)) for t in (.1 + (2 * pi - 1.1) * j / 60 for j in range(61))]) for r in range(14, 86, 6)) + "".join(seg(C[0] + 14 + r * cos(-.5), C[1] - 8 + r * sin(-.5), C[0] + 18 + r * cos(-.5), C[1] - 4 + r * sin(-.5)) for r in range(14, 80, 6)),
    "pay_deposit": "".join(path([(138, 210 - 16 * k), (214, 172 - 16 * k), (138, 134 - 16 * k), (62, 172 - 16 * k)], True) for k in range(7)) + "".join(seg(62 + 9.5 * i, 172 + 4.75 * i, 62 + 9.5 * i, 200 + 4.75 * i) for i in range(9)),
    "pay_credit": "".join(seg(60, 270, 60 + 170 * cos(a), 270 - 170 * sin(a)) for a in (.05 + 1.5 * i / 34 for i in range(35))),
    "pay_discount": "".join(seg(C[0] + a * cos(t), C[1] + a * sin(t), C[0] + 84 * cos(t), C[1] + 84 * sin(t)) for i in range(72) for t in (2 * pi * i / 72,) for a in (50 if i % 6 else 30,)) + ring(*C, 88) + ring(*C, 24),
    # pages
    "ledger": "".join(seg(44, 90 + 8 * i, 120, 90 + 8 * i) + seg(130, 90 + 8 * i, 206 - (i * 13) % 40, 90 + 8 * i) for i in range(22)) + seg(125, 82, 125, 266),
    "scales": "".join(path([(C[0] + s * 52 + (12 + 4 * k) * cos(t), 180 + (12 + 4 * k) * sin(t)) for t in (pi * j / 24 for j in range(25))], True) for s in (-1, 1) for k in range(8)) + "".join(seg(80, 108 + 3 * k, 196, 108 + 3 * k) for k in range(5)) + "".join(seg(138 - k, 120, 138 - k * 6, 270) + seg(138 + k, 120, 138 + k * 6, 270) for k in range(8)),
    "globe": "".join(path([(C[0] + 84 * cos(t) * cos(k), C[1] + 84 * sin(t)) for t in (2 * pi * j / 60 for j in range(61))]) for k in (pi * i / 14 for i in range(14))) + "".join(seg(C[0] - w, C[1] + y, C[0] + w, C[1] + y) for y in range(-72, 73, 12) for w in ((84 * 84 - y * y) ** .5,)),
    "gate": "".join(path([(54 + 6 * i, 262), (54 + 6 * i, 150), *[(138 + (84 - 6 * i) * cos(t), 150 + (84 - 6 * i) * sin(t)) for t in (pi + pi * j / 40 for j in range(41))], (222 - 6 * i, 262)]) for i in range(12)),
    "spiral": path([(C[0] + (4 + 80 * j / 900) * cos(j / 12), C[1] + (4 + 80 * j / 900) * sin(j / 12)) for j in range(901)]),
    "opus": rosette(*C, 88, 14, 13, .28), "sonnet": rosette(*C, 88, 9, 11, .22), "haiku": rosette(*C, 88, 5, 9, .16),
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


# Cards for pages, products and models, lying on their side: engraving, finish.
PLATES = {"audit": ("page_text", 1), "gate": ("gate", 0), "drills": ("units", 10), "replicas": ("pay_deposit", 7), "studio": ("currency", 3), "scan": ("approval", 2),
          "lab": ("pay_account", 9), "tests": ("pay_received", 4), "research": ("spiral", 8), "docs": ("silent", 1), "results": ("pay_credit", 6), "leaderboard": ("pay_volume", 3),
          "demo": ("ledger", 9), "company": ("scales", 0), "person": ("approval2", 11), "models": ("globe", 7), "pricing": ("pay_split", 4),
          "sandbox": ("posting", 7), "network": ("bank_change", 0), "start": ("double_charge", 9),
          "opus": ("opus", 1), "sonnet": ("sonnet", 7), "haiku": ("haiku", 10)}
LW, LH = 428, 270


def ink(key: str) -> str:
    return FINISH[PLATES[key][1]][3]


def plate_svg(key: str) -> str:
    art, finish = PLATES[key]
    a, b, line, _ = FINISH[finish]
    d = ART[art]
    pts = [(float(x), float(y)) for x, y in re.findall(r"([-\d.]+) ([-\d.]+)", d)]
    x0, x1, y0, y1 = min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts)
    k = min(196 / (x1 - x0), 196 / (y1 - y0))
    d = re.sub(r"([-\d.]+) ([-\d.]+)", lambda m: f"{(float(m[1]) - (x0 + x1) / 2) * k + 304:.1f} {(float(m[2]) - (y0 + y1) / 2) * k + 135:.1f}", d)
    chip = "".join(seg(*s) for s in ((28, 128, 43, 128), (28, 139, 43, 139), (57, 128, 72, 128), (57, 139, 72, 139), (43, 119, 43, 148), (57, 119, 57, 148)))
    wave = "".join(path([(90 + r * cos(t), 133.5 + r * sin(t)) for t in (-.8 + 1.6 * i / 12 for i in range(13))]) for r in (6, 11, 16))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {LW} {LH}" width="{LW}" height="{LH}"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient>'
            f'<linearGradient id="s" x1="0" y1="0" x2=".7" y2="1"><stop stop-color="#fff" stop-opacity=".11"/><stop offset=".45" stop-color="#fff" stop-opacity="0"/></linearGradient></defs>'
            f'<rect width="{LW}" height="{LH}" fill="url(#g)"/><path d="{d}" fill="none" stroke="{line}" stroke-width=".9" stroke-opacity=".62" stroke-linejoin="round"/>'
            f'<rect x="28" y="119" width="44" height="29" rx="5" fill="#D9B566"/><path d="{chip}" fill="none" stroke="#7A5A17"/><path d="{wave}" fill="none" stroke="{line}" stroke-width="2" stroke-linecap="round"/>'
            f'<rect width="{LW}" height="{LH}" fill="url(#s)"/></svg>\n')


# Upright cards for the price list: engraving, finish.
OFFER_ART = {"scan": ("approval", 2), "agent-audit": ("page_text", 1), "environment-audit": ("declined", 6), "rehearsal": ("subscription", 8), "gate": ("gate", 0), "guard": ("pay_account", 9),
             "drills-starter": ("units", 10), "drills-custom": ("extras", 5), "replicas-pilot": ("pay_deposit", 7), "replicas-custom": ("received", 11), "studio": ("currency", 3)}
SHIFT = {"checkout": 0, "desk": 5, "payrun": 8}
PRE = {"checkout": "", "desk": "", "payrun": "pay_"}

if __name__ == "__main__":
    import json
    root = Path(__file__).resolve().parent.parent
    out = root / "assets/v2/cards"
    out.mkdir(exist_ok=True)
    size = 0
    for i, t in enumerate(json.loads((root / "site-src/tests.json").read_text())["tests"]):
        text = svg(PRE[t["set"]] + t["key"], (i % 12 + SHIFT[t["set"]]) % 12, t["set"] == "desk")
        size += len(text)
        (out / f"{t['set']}-{t['key']}.svg").write_text(text)
    for k in PLATES:
        (out / f"p-{k}.svg").write_text(plate_svg(k))
    for k, (art, fin) in OFFER_ART.items():
        (out / f"o-{k}.svg").write_text(svg(art, fin))
    print("cards", i + 1, f"{size / 1024:.0f} KB")
