#!/usr/bin/env python3
"""Outline the wordmark "scrumple" into tools/wordmark.json, which tools/logos.py reads.

    python3 tools/wordmark.py

Set in Martian Mono (assets/fonts, OFL) at the header's settings: wght 600, wdth 87.5.
The path is in font units with y pointing down and the baseline at y = asc, so
logos.py can place it with a translate and a scale.
"""
import json, os
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEXT, WGHT, WDTH = "scrumple", 600, 87.5

font = instantiateVariableFont(TTFont(os.path.join(ROOT, "assets/fonts/martianmono-v6-latin-var.woff2")), {"wght": WGHT, "wdth": WDTH})
upm, asc = font["head"].unitsPerEm, font["hhea"].ascent
cmap, gs, hmtx = font.getBestCmap(), font.getGlyphSet(), font["hmtx"]
pen = SVGPathPen(gs, ntos=lambda v: ("%.1f" % v).rstrip("0").rstrip("."))
x = 0
for ch in TEXT:
    name = cmap[ord(ch)]
    gs[name].draw(TransformPen(pen, (1, 0, 0, -1, x, asc)))
    x += hmtx[name][0]
out = {"text": TEXT, "font": f"Martian Mono wght {WGHT} wdth {WDTH}", "d": pen.getCommands(), "w": float(x),
       "upm": upm, "asc": asc, "desc": font["hhea"].descent, "xh": font["OS/2"].sxHeight, "cap": font["OS/2"].sCapHeight}
json.dump(out, open(os.path.join(ROOT, "tools", "wordmark.json"), "w"))
print(TEXT, "width", x, "units")
