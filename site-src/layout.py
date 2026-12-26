"""Shared layout for the static site: head, header, footer, structured data."""

from __future__ import annotations

import json
from html import escape

SITE = "https://www.scrumple.org"
EMAIL = "dhegde@umich.edu"
GITHUB = "https://github.com/thedhruvhegde/scruple"
LINKEDIN = ""  # add the company page URL once it is known
SCHOLAR = ""  # Dhruv Hegde's Google Scholar profile URL, once known
PERSON_ID = SITE + "/people/dhruv-hegde/#person"
V = "/assets/v2"
BUILD = "20261226b"

MARK = (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><g transform="rotate(-7 12 11.6)">'
    '<rect x="1.6" y="10.5" width="20.8" height="2.2" rx=".5" fill="currentColor"/>'
    '<rect x="3" y="5.2" width="5.3" height="5.3" rx=".6" fill="#B8924A"/></g>'
    '<circle cx="12" cy="11.6" r="1.35" fill="var(--void,#F5F2EB)" stroke="currentColor" stroke-width=".9"/>'
    '<path d="M12 13.4 17.2 20.6H6.8Z" fill="currentColor"/><rect x="5" y="21.4" width="14" height="1.3" rx=".4" fill="currentColor"/></svg>'
)

NAV = [
    ("Research", "/research/"),
    ("Drills", "/drills/"),
    ("Replicas", "/replicas/"),
    ("Audit", "/audit/"),
    ("Gate", "/gate/"),
    ("Pricing", "/pricing/"),
    ("Journal", "/journal/"),
    ("Company", "/company/"),
]

ORG = {
    "@context": "https://schema.org",
    "@type": "Organization",
    "@id": SITE + "/#org",
    "name": "Scrumple",
    "url": SITE + "/",
    "logo": SITE + "/assets/v2/img/logo-512.png",
    "image": SITE + "/assets/v2/img/og.jpg",
    "email": EMAIL,
    "description": (
        "Scrumple builds training tasks, working copies of finance apps, audits and "
        "release checks for AI agents that handle company money."
    ),
    "founder": {"@id": PERSON_ID},
    "slogan": "Rehearsal for AI agents that move money",
    "knowsAbout": ["AI agent evaluation", "reinforcement learning environments", "reward hacking", "verifiers",
                   "anytime-valid release gates", "accounts payable automation", "payments", "AI safety"],
    "sameAs": [u for u in (GITHUB, LINKEDIN) if u],
}
PERSON = {
    "@context": "https://schema.org",
    "@type": "Person",
    "@id": PERSON_ID,
    "name": "Dhruv Hegde",
    "url": SITE + "/people/dhruv-hegde/",
    "jobTitle": "Founder",
    "worksFor": {"@id": SITE + "/#org"},
    "affiliation": {"@type": "CollegeOrUniversity", "name": "University of Michigan"},
    "email": "mailto:" + EMAIL,
    "knowsAbout": ["reinforcement learning", "reward hacking", "sequential testing", "AI agents", "verifiers"],
    "sameAs": [u for u in ("https://github.com/thedhruvhegde", SCHOLAR) if u],
}
WEBSITE = {
    "@context": "https://schema.org",
    "@type": "WebSite",
    "@id": SITE + "/#site",
    "name": "Scrumple",
    "alternateName": ["Scrumple AI", "scrumple.org"],
    "url": SITE + "/",
    "publisher": {"@id": SITE + "/#org"},
}


def ld(obj: dict) -> str:
    return '<script type="application/ld+json">' + json.dumps(obj, separators=(",", ":")) + "</script>"


def crumbs(path: str, title: str) -> dict:
    items = [{"@type": "ListItem", "position": 1, "name": "Scrumple", "item": SITE + "/"}]
    up = {"journal": ("Journal", "/journal/"), "research": ("Research", "/research/"), "people": ("Company", "/company/")}.get(path.split("/")[1])
    if up and path != up[1]:
        items.append({"@type": "ListItem", "position": 2, "name": up[0], "item": SITE + up[1]})
    if path != "/":
        items.append({"@type": "ListItem", "position": len(items) + 1, "name": title, "item": SITE + path})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}


def head(title: str, desc: str, path: str, *, og: str = "og.jpg", extra_ld: list[dict] | None = None,
         og_type: str = "website", preload: list[str] | None = None, meta: str = "") -> str:
    url = SITE + path
    if len(title) > 62:  # search results cut long titles, and show the site name on their own line
        title = title.removesuffix(" · Scrumple")
    blocks = [ORG, WEBSITE, PERSON] if path == "/" else [ORG]
    blocks = [*blocks, crumbs(path, title.split(":")[0].split(" · ")[0]), *(extra_ld or [])]
    pre = "".join(f'<link rel="preload" as="image" href="{p}" fetchpriority="high">' for p in (preload or []))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(desc)}">
<link rel="canonical" href="{url}">
{meta}
<meta name="theme-color" content="#FBFBF9">
<meta name="color-scheme" content="light">
<meta name="robots" content="max-snippet:-1, max-image-preview:large">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="Scrumple">
<meta property="og:title" content="{escape(title)}">
<meta property="og:description" content="{escape(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{SITE}{V}/img/{og}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{escape(title)}">
<meta name="twitter:description" content="{escape(desc)}">
<meta name="twitter:image" content="{SITE}{V}/img/{og}">
<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" href="{V}/img/mark.svg" type="image/svg+xml">
<link rel="icon" href="{V}/img/favicon-96.png" type="image/png" sizes="96x96">
<link rel="icon" href="{V}/img/favicon-192.png" type="image/png" sizes="192x192">
<link rel="apple-touch-icon" href="{V}/img/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
<link rel="alternate" type="application/atom+xml" title="Scrumple research and journal" href="/feed.xml">
<link rel="preload" href="{V}/fonts/poppins-latin-500-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="{V}/fonts/poppins-latin-400-normal.woff2" as="font" type="font/woff2" crossorigin>
{pre}<link rel="stylesheet" href="{V}/kit.css?v={BUILD}">
<link rel="stylesheet" href="{V}/site.css?v={BUILD}">
{"".join(ld(b) for b in blocks)}
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
"""


def header(active: str = "", over: bool = False) -> str:
    links = "".join(
        f'<a href="{href}"{" aria-current=page" if href == active else ""}>{name}</a>' for name, href in NAV
    )
    return f"""<header class="hdr{" over" if over else ""}">
<div class="wrap">
<a class="brand" href="/" aria-label="Scrumple home">{MARK}Scrumple</a>
<nav class="navl" aria-label="Main">{links}</nav>
<div class="hdr-r"><a class="btn metal sm" href="/company/#contact">Partner with us</a>
<button class="menu-b" aria-label="Menu" aria-expanded="false" aria-controls="drawer"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path fill="currentColor" d="M0 3h18v2H0zM0 8h18v2H0zM0 13h18v2H0z"/></svg></button></div>
</div>
<nav class="drawer" id="drawer" aria-label="Menu">{links}<a href="/company/#contact">Partner with us</a></nav>
</header>
"""


def subnav(name: str, links: list[tuple[str, str]], cta: tuple[str, str]) -> str:
    ls = "".join(f'<a class="fog" href="{h}">{t}</a>' for t, h in links)
    return f"""<div class="subnav"><div class="wrap"><p>{name}</p><div class="row">{ls}<a class="btn metal sm" href="{cta[1]}">{cta[0]}</a></div></div></div>
"""


def footer(scripts: str = "") -> str:
    return f"""<footer class="ftr">
<div class="wrap cols">
<div><p>Products</p><a href="/drills/">Drills</a><a href="/replicas/">Replicas</a><a href="/audit/">Audit</a><a href="/gate/">Gate</a><a href="/pricing/#studio">Studio</a></div>
<div><p>Research</p><a href="/research/">Papers</a><a href="/research/verifiers-that-do-not-trust-the-agent/">Verifiers that do not trust the agent</a><a href="/research/how-long-does-a-clean-audit-last/">How long does a clean audit last?</a><a href="/leaderboard/">Leaderboard</a><a href="/demo/">Demo</a><a href="/docs/">Docs</a></div>
<div><p>Company</p><a href="/company/">About</a><a href="/people/dhruv-hegde/">Dhruv Hegde</a><a href="/journal/">Journal</a><a href="/pricing/">Pricing</a><a href="/company/#contact">Contact</a></div>
<div><p>Trust</p><a href="/security/">Security</a><a href="/privacy/">Privacy</a><a href="/terms/">Terms</a><a href="/changelog/">Changelog</a></div>
</div>
<div class="wrap big" aria-hidden="true">{MARK}<span>Scrumple</span></div>
<div class="wrap base"><span>© 2026 Scrumple</span><span><a class="fog" href="mailto:{EMAIL}">{EMAIL}</a> · <a class="fog" href="{GITHUB}">GitHub</a>{f' · <a class="fog" href="{LINKEDIN}">LinkedIn</a>' if LINKEDIN else ""}</span></div>
</footer>
<script src="{V}/kit.js?v={BUILD}" defer></script>
<script src="{V}/dots.js?v={BUILD}" defer></script>
{scripts}
</body>
</html>
"""


def page(title: str, desc: str, path: str, body: str, *, active: str = "", scripts: str = "", over: bool = False, **kw) -> str:
    return head(title, desc, path, **kw) + header(active, over) + '<main id="main">\n' + body + "\n</main>\n" + footer(scripts)


def rs(src: str, alt: str, *, cols: int = 112, rows: int = 70, cls: str = "", style: str = "",
       start: str = "", eager: bool = False) -> str:
    """A square-dot picture that resolves into `src` under the pointer."""
    st = f' data-start="{start}"' if start else ""
    load = 'fetchpriority="high"' if eager else 'loading="lazy"'
    return (
        f'<div class="rs {cls}" data-cols="{cols}" data-rows="{rows}"{st} style="aspect-ratio:{cols}/{rows};{style}">'
        f'<img src="{src}" alt="{escape(alt)}" {load} decoding="async"><canvas aria-hidden="true"></canvas></div>'
    )


# Studio photographs (assets/v2/img/photo). Each has a full-size and an 800px "-s" version.
PHOTO = {
    "desk": "A dark pine office at dusk: a walnut desk with two monitors showing a pay run, a brass lamp and a pen",
    "drills": "Twelve cream case packets pinned in a grid on linen, each holding an invoice and a checklist",
    "replicas": "Two identical laptops side by side on a pine surface, showing the same accounts payable screen",
    "audit": "A brass loupe over a printed ledger, magnifying one amount that has been checked in green",
    "gate": "A pine metal panel with a green RELEASE lamp, an amber HOLD lamp and a brass toggle switch",
    "grader": "A black aluminium box on an oak shelf with a display reading 1.00",
    "infra": "A long data-centre aisle between dark server racks with small green lights",
    "wall": "A wall of numbered index cards pinned in rows on a cork board",
    "bank": "A letter announcing a change of bank account, with old and new account fields, beside a desk phone",
    "ledger": "An open bound ledger with handwritten entries, a ribbon and a fountain pen",
    "studio": "A bright studio with people working at a long table and one drawing a flow diagram on a whiteboard",
    "report": "A printed rehearsal report comparing version 2 against version 1 on a café table with coffee",
    "paper": "A research paper, index cards and a notebook of charts laid out on a dark pine surface",
    "money": "Three banded stacks of hundred-dollar bills and a row of coins on dark pine felt",
    "metal": "Brushed dark pine metal",
}


def photo(key: str, *, cls: str = "pic", ratio: str = "3/2", eager: bool = False, alt: str | None = None) -> str:
    load = 'fetchpriority="high"' if eager else 'loading="lazy"'
    base = f"{V}/img/photo/{key}"
    return (f'<img class="{cls}" src="{base}.webp" srcset="{base}-s.webp 800w, {base}.webp 1536w" '
            f'sizes="(max-width:800px) 100vw, 60vw" alt="{escape(PHOTO[key] if alt is None else alt)}" {load} decoding="async" '
            f'style="width:100%;aspect-ratio:{ratio};object-fit:cover">')


def dotart(key: str, label: str = "", *, rows: int = 50, cls: str = "") -> str:
    """The product's photograph, at the shape the old dot drawings had."""
    return photo(key, cls=f"pic {cls}".strip(), ratio=f"80/{rows}")


ART_ALT = {
    "drills": "Three task cards drawn in green squares; the front card's checks tick off and its grade bar fills",
    "replicas": "Two app windows drawn in green squares, the real app and its working copy, with the same row lit in both",
    "audit": "A ledger drawn in green squares under a moving lens that shows the planted exploits in red",
    "gate": "Versions stream as squares through a gate; most pass, one is stopped in red",
}


def video(name: str, label: str, *, cls: str = "vid auto", poster: str | None = None, loop: bool = True,
          uhd: bool = False) -> str:
    """A muted looping video. With uhd, wide screens get the 3840×2160 file."""
    p = poster or f"{V}/video/{name}.jpg"
    big = f'<source data-src="{V}/video/{name}-4k.mp4" type="video/mp4" media="(min-width: 1800px)">' if uhd else ""
    return (
        f'<video class="{cls}" data-lazy muted playsinline{" loop" if loop else ""} preload="none" poster="{p}" aria-label="{escape(label)}">'
        f'{big}<source data-src="{V}/video/{name}.webm" type="video/webm"><source data-src="{V}/video/{name}.mp4" type="video/mp4"></video>'
    )


FILMS = {
    "drills": ("circuit", "A slow pass over a circuit board, graded green"),
    "replicas": ("smoke", "Ink drifting through dark water, graded green"),
    "audit": ("board", "Close on the components of a circuit board, graded green"),
    "gate": ("servers", "Server drive bays with status lights, graded green"),
}


def film(key: str, eyebrow: str, title: str, link: tuple[str, str] | None = None) -> str:
    name, label = FILMS[key]
    btn = f'<div class="row"><a class="btn metal" href="{link[1]}">{link[0]}</a></div>' if link else ""
    return (
        f'<section class="film" aria-label="{escape(eyebrow)}">{video(name, label, uhd=name in ("servers",))}'
        f'<div class="wrap"><p class="lab">{escape(eyebrow)}</p><h2 class="dsp t-sec" style="max-width:14em">{title}</h2>{btn}</div></section>'
    )


def faq(items: list[tuple[str, str]], *, open_first: bool = True) -> tuple[str, dict]:
    html = "".join(
        f'<details{" open" if i == 0 and open_first else ""}><summary>{escape(q)}</summary><p>{a}</p></details>'
        for i, (q, a) in enumerate(items)
    )
    import re

    data = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": re.sub(r"<[^>]+>", "", a)}}
            for q, a in items
        ],
    }
    return f'<div class="faq">{html}</div>', data


def product_ld(name: str, desc: str, path: str, price: str | None = None) -> dict:
    out: dict = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": name,
        "applicationCategory": "DeveloperApplication",
        "operatingSystem": "Linux, macOS",
        "description": desc,
        "url": SITE + path,
        "publisher": {"@id": SITE + "/#org"},
    }
    if price:
        out["offers"] = {"@type": "Offer", "price": price, "priceCurrency": "USD", "url": SITE + "/pricing/"}
    return out
