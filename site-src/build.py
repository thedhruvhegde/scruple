"""Build the static site into the repository root.

    python3 site-src/build.py

Writes every page as <path>/index.html, plus redirects for moved pages, the sitemap,
robots.txt and the web manifest. Pages not listed here (docs, leaderboard, paper,
changelog, deck, tools, integrations) are left as they are.
"""

from __future__ import annotations

import json
import re
import sys
from html import escape, unescape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import case  # noqa: E402
import home  # noqa: E402
import lab  # noqa: E402
import wallet  # noqa: E402
import journal  # noqa: E402
import pages  # noqa: E402
import products  # noqa: E402
import network  # noqa: E402
import research  # noqa: E402
import sandbox  # noqa: E402
import start  # noqa: E402
import legacy  # noqa: E402
import lint_css  # noqa: E402
from layout import SITE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TODAY = "2027-01-01"
LASTMOD = {f"/journal/{m['slug']}/": m["date"] for m in home.POSTS}
LASTMOD.update({"/research/how-long-does-a-clean-audit-last/": "2026-12-26", "/research/verifiers-that-do-not-trust-the-agent/": "2026-12-26"})

PAGES = {
    "/": (home.home, 1.0),
    "/demo/": (home.demo, 0.9),
    "/drills/": (products.drills, 0.9),
    "/replicas/": (products.replicas, 0.9),
    "/audit/": (products.audit, 0.9),
    "/gate/": (products.gate, 0.9),
    "/pricing/": (pages.pricing, 0.9),
    "/company/": (pages.company, 0.8),
    "/journal/": (journal.index, 0.7),
    "/journal/gpt-oss-bank-change/": (journal.gptoss, 0.7),
    "/journal/135-exploits/": (journal.exploits, 0.7),
    "/journal/grading-from-the-ledger/": (journal.ledger, 0.7),
    "/security/": (pages.security, 0.6),
    "/privacy/": (pages.privacy, 0.3),
    "/terms/": (pages.terms, 0.3),
}
PAGES["/lab/"] = (lab.lab, 0.9)
PAGES["/sandbox/"] = (sandbox.sandbox, 0.9)
PAGES["/network/"] = (network.network, 0.9)
PAGES["/start/"] = (start.start, 0.9)
PAGES["/tests/"] = (wallet.index, 0.9)
PAGES["/models/"] = (wallet.models, 0.9)
for _m in wallet.MODELS:
    PAGES[f"/models/{_m}/"] = (lambda m=_m: wallet.model_page(m), 0.8)
for _t in wallet.TESTS:
    PAGES[_t["url"]] = (lambda t=_t: wallet.test_page(t), 0.7)
PAGES["/research/"] = (research.index, 0.9)
for _p in research.PAPERS:
    PAGES[f"/research/{_p['slug']}/"] = (research.paper_page(_p), 0.9)
PAGES["/people/dhruv-hegde/"] = (research.person, 0.8)
PAGES["/docs/"] = (legacy.docs, 0.7)
PAGES["/leaderboard/"] = (legacy.leaderboard, 0.6)
PAGES["/changelog/"] = (legacy.changelog, 0.4)
PAGES["/results/"] = (legacy.results, 0.7)
PAGES["/deck/"] = (legacy.deck, 0.5)
for _m in home.POSTS:
    PAGES[f"/journal/{_m['slug']}/"] = (journal.post(_m), 0.7)
INDEXNOW = "7c1e0b5f4a9d4c0e8b6a2f3d915e47ca"  # public by design: Bing and others read it from the site to confirm a ping came from us
KEPT: dict[str, float] = {}
REDIRECTS = {"/paper/": "/research/verifiers-that-do-not-trust-the-agent/", "/products/": "/#serve", "/solutions/": "/", "/environments/": "/drills/", "/pilot/": "/pricing/"}

BANNED = ["seamless", "unlock", "elevate", "empower", "revolutioni", "cutting-edge", "next-generation",
          "supercharge", "effortless", "game-changing", "built for", "reimagined", "the future of", "delve", "tapestry"]


def write(path: str, html: str) -> None:
    out = ROOT / ("404.html" if path == "/404.html" else path.strip("/") + "/index.html" if path != "/" else "index.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)


def feed() -> str:
    """Atom feed of the papers and every journal post, newest first."""
    items = [(f"/research/{p['slug']}/", p["title"], research.plain(p["abstract"]), p["date"]) for p in research.PAPERS]
    items += [(j[0], j[3], j[4], j[5]) for j in home.JOURNAL]
    items.sort(key=lambda i: i[3], reverse=True)
    rows = "".join(f'<entry><title>{escape(t)}</title><link href="{SITE}{u}"/><id>{SITE}{u}</id><updated>{d}T12:00:00Z</updated>'
                   f"<published>{d}T12:00:00Z</published><summary>{escape(s)}</summary></entry>\n" for u, t, s, d in items)
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><title>Scrumple research and journal</title>'
            f'<link href="{SITE}/"/><link rel="self" href="{SITE}/feed.xml"/><id>{SITE}/</id><updated>{items[0][3]}T12:00:00Z</updated>'
            f"<author><name>Dhruv Hegde</name></author>\n{rows}</feed>\n")


def llms(built: dict[str, str]) -> str:
    """A plain index of the site for language models and other text readers: each page's own title and description."""
    def row(u: str) -> str:
        t, d = (unescape(re.search(p, built[u], re.S)[1]) for p in (r"<title>(.*?)</title>", r'name="description" content="(.*?)"'))
        return f"- [{t.removesuffix(' – Scrumple')}]({SITE}{u}): {d}"
    groups = [("Sandbox and network", ["/sandbox/", "/network/", "/start/"]), ("Tests and payment lab", ["/tests/", "/models/", "/lab/"] + [f"/models/{m}/" for m in wallet.MODELS] + [t["url"] for t in wallet.TESTS]), ("Research papers", [u for u in built if u.startswith("/research/") and u != "/research/"]),
              ("Products", ["/drills/", "/replicas/", "/audit/", "/gate/", "/pricing/", "/demo/"]),
              ("Journal", [j[0] for j in home.JOURNAL]),
              ("Results and docs", ["/results/", "/leaderboard/", "/docs/", "/changelog/"]),
              ("Company", ["/company/", "/people/dhruv-hegde/", "/security/", "/deck/"])]
    d = unescape(re.search(r'name="description" content="(.*?)"', built["/"])[1])
    return f"# Scrumple\n\n> {d}\n" + "".join(f"\n## {g}\n\n" + "\n".join(map(row, us)) + "\n" for g, us in groups)


def main() -> None:
    problems, built = [f"css: {p}" for p in lint_css.problems()], {}
    (case.DATA / "case_1000.json").write_text(json.dumps(case.fixture(), indent=1) + "\n")
    for path, (fn, _) in PAGES.items():
        html = fn()
        low = re.sub(r'<div id="refs".*?<(?:h2|section)|<meta name="citation_reference"[^>]*>|<script type="application/ld.json">.*?</script>', "", html.lower(), flags=re.S)  # not other people's titles
        problems += [f"{path}: '{w}'" for w in BANNED if w in low]
        if path not in ("/leaderboard/", "/changelog/") and re.search(r"free[ -](tier|gate|agent report|release)|no key", low):
            problems.append(f"{path}: only the Scan is free")
        ids = re.findall(r'\sid="([^"]+)"', html)
        problems += [f"{path}: id {i} twice" for i in {i for i in ids if ids.count(i) > 1}]
        write(path, html)
        built[path] = html
    write("/404.html", pages.not_found())
    for src, dst in REDIRECTS.items():
        write(src, pages.redirect(dst))
    urls = [(p, pr) for p, (_, pr) in PAGES.items()] + list(KEPT.items())
    for path, text in {**research.files(), "/feed.xml": feed(), "/llms.txt": llms(built), f"/{INDEXNOW}.txt": INDEXNOW}.items():
        (ROOT / path.strip("/")).write_text(text)
    urls += [(p["pdf"], 0.9) for p in research.PAPERS]
    LASTMOD.update({p["pdf"]: p["date"] for p in research.PAPERS})
    (ROOT / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"  <url><loc>{SITE}{p}</loc><lastmod>{LASTMOD.get(p, TODAY)}</lastmod><priority>{pr}</priority></url>\n" for p, pr in urls)
        + "</urlset>\n"
    )
    (ROOT / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n")
    (ROOT / "site.webmanifest").write_text(json.dumps({
        "name": "Scrumple", "short_name": "Scrumple", "start_url": "/", "display": "standalone",
        "background_color": "#F8FAF8", "theme_color": "#F8FAF8",
        "icons": [{"src": "/assets/v2/img/favicon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/assets/v2/img/logo-512.png", "sizes": "512x512", "type": "image/png"}],
    }, indent=1) + "\n")
    print(f"built {len(PAGES)} pages, {len(REDIRECTS)} redirects")
    if problems:
        print("problems:\n  " + "\n  ".join(problems))
        sys.exit(1)


if __name__ == "__main__":
    main()
