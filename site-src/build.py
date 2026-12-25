"""Build the static site into the repository root.

    python3 site-src/build.py

Writes every page as <path>/index.html, plus redirects for moved pages, the sitemap,
robots.txt and the web manifest. Pages not listed here (docs, leaderboard, paper,
changelog, deck, tools, integrations) are left as they are.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import home  # noqa: E402
import journal  # noqa: E402
import pages  # noqa: E402
import products  # noqa: E402
import research  # noqa: E402
import legacy  # noqa: E402
from layout import SITE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TODAY = "2026-12-24"
LASTMOD = {f"/journal/{m['slug']}/": m["date"] for m in home.POSTS}
LASTMOD.update({"/research/how-long-does-a-clean-audit-last/": "2026-12-25", "/research/verifiers-that-do-not-trust-the-agent/": "2026-12-25"})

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
KEPT: dict[str, float] = {}
REDIRECTS = {"/paper/": "/research/verifiers-that-do-not-trust-the-agent/", "/products/": "/#products", "/solutions/": "/", "/environments/": "/drills/", "/pilot/": "/pricing/"}

BANNED = ["seamless", "unlock", "elevate", "empower", "revolutioni", "cutting-edge", "next-generation",
          "supercharge", "effortless", "game-changing", "built for", "reimagined", "the future of", "delve", "tapestry"]


def write(path: str, html: str) -> None:
    out = ROOT / ("404.html" if path == "/404.html" else path.strip("/") + "/index.html" if path != "/" else "index.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)


def main() -> None:
    problems = []
    for path, (fn, _) in PAGES.items():
        html = fn()
        low = html.lower()
        problems += [f"{path}: '{w}'" for w in BANNED if w in low]
        write(path, html)
    write("/404.html", pages.not_found())
    for src, dst in REDIRECTS.items():
        write(src, pages.redirect(dst))
    urls = [(p, pr) for p, (_, pr) in PAGES.items()] + list(KEPT.items())
    (ROOT / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"  <url><loc>{SITE}{p}</loc><lastmod>{LASTMOD.get(p, TODAY)}</lastmod><priority>{pr}</priority></url>\n" for p, pr in urls)
        + "</urlset>\n"
    )
    (ROOT / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n")
    (ROOT / "site.webmanifest").write_text(json.dumps({
        "name": "Scrumple", "short_name": "Scrumple", "start_url": "/", "display": "standalone",
        "background_color": "#040706", "theme_color": "#040706",
        "icons": [{"src": "/assets/v2/img/favicon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/assets/v2/img/logo-512.png", "sizes": "512x512", "type": "image/png"}],
    }, indent=1) + "\n")
    if problems:
        print("BANNED WORDS:", problems)
    print(f"built {len(PAGES)} pages, {len(REDIRECTS)} redirects")
    if problems:
        print("banned words:\n  " + "\n  ".join(problems))
        sys.exit(1)


if __name__ == "__main__":
    main()
