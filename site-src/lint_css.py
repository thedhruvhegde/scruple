"""Checks on the stylesheets: colours and typefaces only in the tokens layer, no "transition: all"."""

import re
from pathlib import Path

V = Path(__file__).resolve().parent.parent / "assets/v2"


def problems() -> list[str]:
    out = []
    for f in sorted(V.glob("*.css")):
        css = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), f.read_text(), flags=re.S)
        css = re.sub(r"@layer tokens\{.*?\n\}\n", lambda m: "\n" * m[0].count("\n"), css, flags=re.S)
        for i, line in enumerate(css.splitlines(), 1):
            if line.startswith("@font-face"):
                continue
            if re.search(r"[:\s,(]#[0-9A-Fa-f]{3,8}\b(?![^{]*\{)|\brgba?\(|\bhsla?\(", line):
                out.append(f"{f.name}:{i}: literal colour")
            if re.search(r"transition:\s*all", line):
                out.append(f"{f.name}:{i}: transition: all")
            for fam in re.findall(r"font-family:([^;}]+)", line) + re.findall(r"font:[^;}]*?/[\d.a-z]+ ([^;}]+)", line):
                if not re.match(r"\s*(var\(--[\w-]+\)|inherit)", fam):
                    out.append(f"{f.name}:{i}: undeclared font {fam.strip()[:30]}")
    return out
