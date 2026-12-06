"""The Scrumple mark, in one place, and the pass that writes it into every page.

The mark is a balance on a 24 x 24 grid: a beam tipped 6 degrees by one brass weight, resting on a
flat-topped fulcrum, over a ground rule drawn as four dashes (the ledger's ==== in a line). The
weight carries a thin lit facet along its top. Every page inlines it as <symbol id="mark">, so the
header and footer can <use> it; this script keeps those symbols identical.

  python3 tools/mark.py           # rewrite the symbol in every page
  python3 tools/logos.py          # the logo files in assets/logos (imports MARK_PATHS from here)
"""
import pathlib, re

ROOT = pathlib.Path(__file__).resolve().parent.parent

BEAM = "M1.5 10.1h21v2.2h-21z"
WEIGHT = "M2.8 5.3h4.8v4.8H2.8z"
FACET = "M2.8 5.3h4.8v1.05H2.8z"
FULCRUM = "M11.25 13.5h1.5l4.75 6.8h-11z"
GROUND = "M4.5 21.4h3.3v1.1H4.5zM8.4 21.4h3.3v1.1H8.4zM12.3 21.4h3.3v1.1h-3.3zM16.2 21.4h3.3v1.1h-3.3z"


def mark(ink, weight, facet=True):
    f = f'<path fill="#fff" opacity=".3" d="{FACET}"/>' if facet else ""
    return (f'<g transform="rotate(-6 12 11.2)"><path fill="{ink}" d="{BEAM}"/><path fill="{weight}" d="{WEIGHT}"/>{f}</g>'
            f'<path fill="{ink}" d="{FULCRUM}"/><path fill="{ink}" d="{GROUND}"/>')


# the favicon: bolder, no ground rule or facet, on a rounded night tile, so it holds at 16 px
FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">'
           '<rect width="24" height="24" rx="5" fill="#0E1626"/>'
           '<g transform="rotate(-6 12 11)"><path fill="#ECE9DD" d="M2 10.4h20v2.8H2z"/><path fill="#EAC76E" d="M3.2 4.6h5.8v5.8H3.2z"/></g>'
           '<path fill="#ECE9DD" d="M12 14.4l5.4 6.6H6.6z"/></svg>\n')

SYMBOL = ('<symbol id="mark" viewBox="0 0 24 24">'
          + mark("currentColor", "var(--brass)") + '</symbol>')

PAGES = ["index.html", "404.html"] + [str(p.relative_to(ROOT)) for p in sorted(ROOT.glob("*/index.html")) if not str(p).startswith(str(ROOT / "engine"))] + ["pilot/leave-behind.html"]


def main():
    pat = re.compile(r'<symbol id="mark" viewBox="0 0 24 24">.*?</symbol>', re.S)
    done = []
    for rel in PAGES:
        f = ROOT / rel
        if not f.exists():
            continue
        s = f.read_text()
        t = pat.sub(SYMBOL, s, count=1)
        if t != s:
            f.write_text(t)
            done.append(rel)
    (ROOT / "assets" / "logos" / "favicon.svg").write_text(FAVICON)
    print("mark written to:", ", ".join(done) or "none")


if __name__ == "__main__":
    main()
