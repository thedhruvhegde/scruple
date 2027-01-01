"""Shared layout for the static site: head, header, footer, structured data."""

from __future__ import annotations

import json
import re
from html import escape
from typing import Any

from cardart import ink

SITE = "https://www.scrumple.org"
EMAIL = "dhegde@umich.edu"
GITHUB = "https://github.com/thedhruvhegde/scruple"
LINKEDIN = ""  # add the company page URL once it is known
SCHOLAR = ""  # Dhruv Hegde's Google Scholar profile URL, once known
PERSON_ID = SITE + "/people/dhruv-hegde/#person"
V = "/assets/v2"
BUILD = "20270101a"

MARK = (
    '<svg viewBox="0 0 24 24" style="flex:none" aria-hidden="true"><g transform="rotate(-7 12 11.6)">'
    '<rect x="1.6" y="10.5" width="20.8" height="2.2" rx=".5" fill="currentColor"/>'
    '<rect x="3" y="5.2" width="5.3" height="5.3" rx=".6" fill="#795108"/></g>'
    '<circle cx="12" cy="11.6" r="1.35" fill="var(--paper,#F8FAF8)" stroke="currentColor" stroke-width=".9"/>'
    '<path d="M12 13.4 17.2 20.6H6.8Z" fill="currentColor"/><rect x="5" y="21.4" width="14" height="1.3" rx=".4" fill="currentColor"/></svg>'
)

PRODUCTS = [("Sandbox", "/sandbox/", "A simulated company for your agent"), ("Network", "/network/", "Approve, hold or stop before it pays"),
            ("Audit", "/audit/", "One-time review of an agent or a grader"), ("Gate", "/gate/", "Release checks on every version"),
            ("Drills", "/drills/", "Training tasks, graded from the ledger"), ("Replicas", "/replicas/", "Working copies of finance apps")]
READ = [("Papers", "/research/", "Two preprints, in full"), ("Payment lab", "/lab/", "The check that runs before a payment"), ("Results", "/results/", "Public complaints and replayed models"),
        ("Leaderboard", "/leaderboard/", "Models and scripts on finance tasks"), ("Journal", "/journal/", "The Scrumple Gazette")]
NAV = [("Tests", "/tests/"), ("Models", "/models/"), ("Demo", "/demo/"), ("Pricing", "/pricing/"), ("Company", "/company/")]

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
        "Scrumple is a payment lab for AI agents. It tests whether an agent paid for the right thing, "
        "and builds the checks, audits and training tasks that make it so."
    ),
    "founder": {"@id": PERSON_ID},
    "slogan": "Rehearsal for AI agents that move money",
    "knowsAbout": ["AI agent evaluation", "agentic payments", "agentic commerce", "reinforcement learning environments", "reward hacking", "verifiers",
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


def ld(obj: dict[str, Any]) -> str:
    return '<script type="application/ld+json">' + json.dumps(obj, separators=(",", ":")) + "</script>"


UP = {"tests": ("Tests", "/tests/"), "journal": ("Journal", "/journal/"), "research": ("Research", "/research/"), "people": ("Company", "/company/"), "models": ("Models", "/models/")}


def trail(path: str, name: str) -> list[tuple[str, str]]:
    """Home, section, page. The visible breadcrumb and the structured data both come from this."""
    out = [("Home", "/")]
    up = UP.get(path.split("/")[1])
    if up and path != up[1]:
        out.append(up)
    return [*out, (name, path)]


def crumbs(items: list[tuple[str, str]]) -> dict[str, Any]:
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": n, "item": SITE + u} for i, (n, u) in enumerate(items, 1)]}


def head(title: str, desc: str, path: str, *, og: str = "og.jpg", extra_ld: list[dict[str, Any]] | None = None,
         og_type: str = "website", meta: str = "", crumb: list[tuple[str, str]] | None = None) -> str:
    url = SITE + path
    blocks = ([ORG, WEBSITE] if path == "/" else [crumbs(crumb)] if crumb else []) + (extra_ld or [])
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(desc)}">
<link rel="canonical" href="{url}">
<meta name="theme-color" content="#FDFEFD">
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
<link rel="preload" href="{V}/fonts/poppins-latin-600-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="{V}/fonts/poppins-latin-400-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="{V}/scrumple.css?v={BUILD}">
{meta}
{"".join(ld(b) for b in blocks)}
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
"""


def header(active: str = "") -> str:
    def a(name: str, href: str, note: str = "") -> str:
        return f'<a href="{href}"{" aria-current=page" if href == active else ""}>{name}{f"<small>{note}</small>" if note else ""}</a>'
    prods = "".join(a(*p) for p in PRODUCTS)
    links, read = "".join(a(*n) for n in NAV), "".join(a(*n) for n in READ)
    at = " on" if active in [r[1] for r in READ] else ""
    on = " on" if active in [p[1] for p in PRODUCTS] else ""
    return f"""<header class="hdr"><div class="wrap">
<a class="brand" href="/">{MARK}Scrumple</a>
<nav class="navl" aria-label="Main"><details class="drop{on}"><summary>Products</summary><div class="pop">{prods}</div></details>{"".join(a(*n) for n in NAV[:2])}<details class="drop{at}"><summary>Research</summary><div class="pop">{read}</div></details>{"".join(a(*n) for n in NAV[2:])}</nav>
<a class="btn go sm" href="/company/#contact">Partner with us</a>
<details class="menu"><summary>Menu</summary><nav class="pop" aria-label="Menu"><p>Products</p>{prods}<p>Research</p>{read}<p>More</p>{a("Start", "/start/")}{links}{a("Partner with us", "/company/#contact")}</nav></details>
</div></header>
"""


def footer(scripts: str = "") -> str:
    return f"""<footer class="ftr"><div class="wrap">
<div class="cols">
<nav aria-label="Products"><p>Products</p><a href="/sandbox/">Sandbox</a><a href="/network/">Network</a><a href="/audit/">Audit</a><a href="/gate/">Gate</a><a href="/drills/">Drills</a><a href="/replicas/">Replicas</a><a href="/pricing/">Pricing</a></nav>
<nav aria-label="Research"><p>Research</p><a href="/tests/">Tests</a><a href="/models/">Models</a><a href="/lab/">Payment lab</a><a href="/research/">Papers</a><a href="/journal/">Journal</a><a href="/results/">Results</a><a href="/leaderboard/">Leaderboard</a><a href="/research/#claims">Claims and sources</a></nav>
<nav aria-label="Use it"><p>Use it</p><a href="/start/">Start</a><a href="/demo/">Demo</a><a href="/docs/">Docs</a><a href="/changelog/">Changelog</a><a href="{GITHUB}">GitHub</a><a href="/feed.xml">Atom feed</a></nav>
<nav aria-label="Company"><p>Company</p><a href="/company/">About</a><a href="/people/dhruv-hegde/">Dhruv Hegde</a><a href="/security/">Security</a><a href="/privacy/">Privacy</a><a href="/terms/">Terms</a></nav>
</div>
<p class="word" aria-hidden="true">Scrumple</p>
<div class="base"><span class="brand">{MARK}Scrumple</span><span>© 2027 Scrumple</span><a href="mailto:{EMAIL}">{EMAIL}</a>{f'<a href="{LINKEDIN}">LinkedIn</a>' if LINKEDIN else ""}</div>
</div></footer>
<script src="{V}/app.js?v={BUILD}" defer></script>
{scripts}
</body>
</html>
"""


def page(title: str, desc: str, path: str, body: str, *, active: str = "", scripts: str = "", name: str = "", **kw: Any) -> str:
    """A whole page. `name` is its breadcrumb; the home page and the 404 have none."""
    items = trail(path, name) if name else None
    bar = ""
    if items:
        lis = "".join(f'<li><a href="{u}">{n}</a></li>' for n, u in items[:-1])
        bar = f'<nav class="crumbs wrap" aria-label="Breadcrumb"><ol>{lis}<li aria-current="page">{items[-1][0]}</li></ol></nav>\n'
    return head(title, desc, path, crumb=items, **kw) + header(active) + '<main id="main">\n' + bar + body + "\n</main>\n" + footer(scripts)


def photo(key: str, *, ratio: str = "3/2", eager: bool = False, alt: str = "", sizes: str = "(max-width:720px) 100vw, 380px") -> str:
    """One of the site's photographs. Decorative unless given alt text."""
    base = f"{V}/img/photo/{key}"
    return (f'<img class="pic" src="{base}-s.webp" srcset="{base}-s.webp 800w, {base}.webp 1536w" sizes="{sizes}" alt="{escape(alt)}" '
            f'width="800" height="{round(800 * int(ratio.split("/")[1]) / int(ratio.split("/")[0]))}" {"fetchpriority=high" if eager else "loading=lazy"} decoding="async">')


def shot(name: str, alt: str, cap: str = "") -> str:
    """A Ledgerline screenshot, recorded from the demo at 1440 by 900."""
    return (f'<figure class="shot"><img src="{V}/img/{name}.webp?v={BUILD}" width="1440" height="900" alt="{escape(alt)}" loading="lazy" decoding="async">'
            f'{f"<figcaption>{cap}</figcaption>" if cap else ""}</figure>')


def plate(key: str, title: str, small: str = "", foot: str = "", cls: str = "") -> str:
    """A payment card lying on its side: the picture of a page, a product or a model."""
    return (f'<span class="pl {ink(key)} {cls}" style="background-image:url({V}/cards/p-{key}.svg?v={BUILD})"><small>{small}</small><b>{title}</b>'
            f'{f"<em>{foot}</em>" if foot else ""}</span>')


def intro(h1: str, lede: str, acts: str = "", rows: list[tuple[str, str]] | None = None, card: str = "", under: str = "") -> str:
    """The top of every page except home: headline, then a card with the page's facts on both sides of it."""
    top = f'<header class="intro wrap"><h1>{h1}</h1><p class="lede">{lede}</p>{f"""<div class="row">{acts}</div>""" if acts else ""}</header>'
    half = -(-len(rows or []) // 2)
    side = (facts(rows[:half]), facts(rows[half:])) if rows else ("", "")
    if card:
        top += f'<div class="wrap flank{"" if rows else " solo"}">{side[0]}<div class="tilt" data-tilt>{card}</div>{side[1]}</div>'
    return top + (f'<div class="wrap under">{under}</div>' if under else "")


def facts(rows: list[tuple[str, str]], label: str = "") -> str:
    return f'<dl class="facts"{f""" aria-label="{label}" """ if label else ""}>' + "".join(f"<div><dt>{a}</dt><dd>{b}</dd></div>" for a, b in rows) + "</dl>"


def sec(h2: str, html: str, *, sid: str = "", lede: str = "", inset: bool = False, dark: bool = False) -> str:
    return (f'<section class="sec{" inset" if inset else ""}{" dark" if dark else ""}"{f""" id="{sid}" """ if sid else ""}><div class="wrap"><div class="sh"><h2>{h2}</h2>{f"<p>{lede}</p>" if lede else ""}</div>{html}</div></section>')


def table(heads: list[str], rows: list[list[str]], caption: str = "") -> str:
    """Cells are HTML. On a phone each row becomes a card."""
    th = "".join(f'<th scope="col">{h}</th>' for h in heads)
    tr = "".join(f'<tr><th scope="row">{r[0]}</th>' + "".join(f'<td data-l="{h}">{c}</td>' for h, c in zip(heads[1:], r[1:], strict=True)) + "</tr>" for r in rows)
    return f'<div class="tw"><table class="cards">{f"<caption>{caption}</caption>" if caption else ""}<thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def btn(text: str, href: str, main: bool = False) -> str:
    return f'<a class="btn{" go" if main else ""}" href="{href}">{text}</a>'


ADDRESS = f'<p class="addr"><a href="mailto:{EMAIL}">{EMAIL}</a><button class="btn sm" type="button" data-copy="{EMAIL}" hidden>Copy address</button></p>'


def contact_form(topics: list[str], hid: str = "cf") -> str:
    opts = "".join(f"<option>{t}</option>" for t in topics)
    return f"""<form class="form" data-mail="{EMAIL}" action="mailto:{EMAIL}" method="post" enctype="text/plain">
<label>Name<input name="name" autocomplete="name" required></label>
<label>Work email<input name="email" type="email" autocomplete="email" required></label>
<label>Company<input name="company" autocomplete="organization"></label>
<label>About<select name="topic">{opts}</select></label>
<label class="full">What does your agent do, and with which systems?<textarea name="msg" rows="5"></textarea></label>
<div class="full"><button class="btn go" type="submit">Open email draft</button><p class="cap">This opens a draft in your own email app. Nothing is sent from this page, and nothing is stored.</p></div>
</form>"""


def faq(items: list[tuple[str, str]]) -> tuple[str, dict[str, Any]]:
    html = "".join(
        f'<details><summary>{escape(q)}</summary><p>{a}</p></details>'
        for q, a in items
    )

    data = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": re.sub(r"<[^>]+>", "", a)}}
            for q, a in items
        ],
    }
    return f'<div class="faq">{html}</div>', data


def product_ld(name: str, desc: str, path: str, offers: list[dict[str, Any]]) -> dict[str, Any]:
    return {"@context": "https://schema.org", "@type": "Service", "name": name, "description": desc, "url": SITE + path,
            "provider": {"@type": "Organization", "@id": SITE + "/#org", "name": "Scrumple", "url": SITE + "/"}, "offers": offers}
