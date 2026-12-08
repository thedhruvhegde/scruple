"""Stamp the shared header and footer into every page of the site.

The site is static HTML with no build step; this script keeps the top bar and the company
footer identical across pages. Each page carries the blocks between markers:

  <!-- chrome:header -->  ...  <!-- /chrome:header -->
  <!-- chrome:footer -->  ...  <!-- /chrome:footer -->

and this script rewrites what sits between them, with links relative to the page and the
current page marked. Run it from anywhere after editing the menus below:

  python3 tools/site_chrome.py          # rewrite in place
  python3 tools/site_chrome.py --check  # exit 1 if any page is out of date
"""
import pathlib, re, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

# page file -> (link prefix, section key for the menu highlight)
PAGES = {
    "index.html": ("", "home"),
    "products/index.html": ("../", "products"),
    "solutions/index.html": ("../", "solutions"),
    "pricing/index.html": ("../", "pricing"),
    "security/index.html": ("../", "company"),
    "company/index.html": ("../", "company"),
    "privacy/index.html": ("../", "company"),
    "terms/index.html": ("../", "company"),
    "environments/index.html": ("../", "research"),
    "results/index.html": ("../", "research"),
    "leaderboard/index.html": ("../", "research"),
    "paper/index.html": ("../", "research"),
    "pilot/index.html": ("../", "solutions"),
    "deck/index.html": ("../", "company"),
    "docs/index.html": ("../", "research"),
    "changelog/index.html": ("../", "research"),
    "404.html": ("/", ""),
}

# the large wordmark at the foot of every page, set in characters (tools/ascii_logo.js)
ASCII = (ROOT / "assets/logos/ascii/scrumple.html").read_text().rstrip("\n")
ASCII_SM = (ROOT / "assets/logos/ascii/scrumple-sm.html").read_text().rstrip("\n")

REPORT = "company/#report"  # the free agent report: the contact form, with its topic preset
TALK = "company/#contact"

MENUS = [
    ("products", "Products", "dd-products", True, [
        ("products/#environments", "Environments for training", "Nine finance-ops lab families, graded from the ledger", ""),
        ("products/#gate", "Release gate &amp; test reports", "A release verdict on every agent change", ""),
        ("products/#banks", "Bank evidence packs", "Evidence a bank can verify offline", ""),
        ("products/#guard", "Scrumple Guard", "Payment checks on AP2, Visa, Mastercard, ACP, x402, KYAPay", '<span class="st beta">Beta</span>'),
        ("products/#lens", "Scrumple Lens", "Why an agent decided what it did", '<span class="st dev">In development</span>'),
    ], [("products/", "All products"), ("environments/", "Environment specification")]),
    ("solutions", "Solutions", "dd-solutions", False, [
        ("solutions/#fintechs", "Fintechs shipping agents", "Release agents with evidence your bank partner accepts", ""),
        ("solutions/#labs", "AI labs &amp; data vendors", "Environments and verifiers for money workflows", ""),
        ("solutions/#payments", "Agent-payment platforms", "Mandate checks before an agent pays", ""),
    ], [("pilot/", "The six-week pilot")]),
    ("pricing", "Pricing", None, None, "pricing/", None),
    ("research", "Resources", "dd-research", False, [
        ("docs/", "Get started", "Access, the five commands, CI and integrations", ""),
        ("results/", "Results", "Real complaints and real models, replayed", ""),
        ("leaderboard/", "Leaderboard", "Finance agents through the release gate", ""),
        ("paper/", "Paper", "Verifiers that do not trust the agent, 31 pages", ""),
        ("environments/", "Environment specification", "Tasks, tools, checks and evidence", ""),
    ], [("changelog/", "What&rsquo;s new")]),
    ("company", "Company", "dd-company", False, [
        ("company/", "About", "Mission, founder and how we work", ""),
        ("security/", "Security", "How customer data is handled", ""),
        ("company/#contact", "Contact", "Talk to the founder", ""),
        ("deck/", "Investors", "The pre-seed deck", ""),
    ], []),
]

FOOT = [
    ("Products", [("products/#environments", "Environments"), ("products/#gate", "Release gate"), ("products/#banks", "Bank evidence packs"), ("products/#guard", "Scrumple Guard"), ("products/#lens", "Scrumple Lens"), ("pricing/", "Pricing")]),
    ("Solutions", [("solutions/#fintechs", "Fintechs shipping agents"), ("solutions/#labs", "AI labs &amp; data vendors"), ("solutions/#payments", "Agent-payment platforms"), ("pilot/", "Pilot programme")]),
    ("Resources", [("docs/", "Get started"), ("changelog/", "What&rsquo;s new"), ("results/", "Results"), ("leaderboard/", "Leaderboard"), ("paper/", "Paper"), ("environments/", "Environment specification"), ("security/", "Security")]),
    ("Company", [("company/", "About"), ("company/#contact", "Contact"), ("deck/", "Investors"), ("https://github.com/thedhruvhegde/scruple", "GitHub")]),
]


def page_url(path):
    """the canonical directory url of a page file: products/index.html -> products/"""
    return "" if path == "index.html" else path[: -len("index.html")] if path.endswith("index.html") else path


def header(path, R, key):
    here = page_url(path)
    cur = lambda href: ' aria-current="page"' if href == here else ""
    out = ['<a class="skip" href="#top">Skip to content</a>',
           '<header class="bar band">', '  <div class="bar-in">',
           f'    <a class="brand" href="{R or "./"}" aria-label="Scrumple, home"><svg aria-hidden="true"><use href="#mark"/></svg><span>scrumple</span></a>',
           '    <nav class="nav" id="nav" aria-label="Main">', '      <ul class="nav-main">']
    for k, label, pid, wide, items, foot in MENUS:
        on = " on" if k == key else ""
        if pid is None:
            out.append(f'        <li><a href="{R}{items}"{cur(items)}>{label}</a></li>')
            continue
        out.append(f'        <li class="dd"><button type="button" class="dd-btn{on}" aria-expanded="false" aria-controls="{pid}">{label}</button>')
        out.append(f'          <div class="dd-panel{" wide" if wide else ""}" id="{pid}">')
        out.append('            <ul>')
        for href, name, desc, tag in items:
            t = f" {tag}" if tag else ""
            out.append(f'              <li><a href="{R}{href}"{cur(href)}><b>{name}{t}</b><span>{desc}</span></a></li>')
        out.append('            </ul>')
        if foot:
            out.append('            <ul class="dd-foot">' + "".join(f'<li><a href="{R}{h}"{cur(h)}>{n}<span aria-hidden="true">&rarr;</span></a></li>' for h, n in foot) + '</ul>')
        out.append('          </div></li>')
    out += ['      </ul>',
            f'      <p class="nav-acts"><a class="btn solid" href="{R}{REPORT}">Get a free agent report</a><a class="btn" href="{R}{TALK}">Talk to us</a></p>',
            '    </nav>',
            f'    <p class="bar-acts"><a class="btn bar-talk" href="{R}{TALK}">Talk to us</a><a class="btn solid" href="{R}{REPORT}">Get a free agent report</a></p>',
            '    <button type="button" class="menu" id="nav-menu" aria-expanded="false" aria-controls="nav">Menu</button>',
            '  </div>', '  <span class="bar-rule" aria-hidden="true"><i></i></span>', '</header>']
    return "\n".join(out)


def footer(path, R):
    link = lambda h: h if h.startswith("http") else R + h
    cols = "".join(
        f'<div><p>{title}</p><ul>' + "".join(f'<li><a href="{link(h)}">{n}</a></li>' for h, n in items) + '</ul></div>'
        for title, items in FOOT)
    return "\n".join([
        '<footer class="sf">', '  <div class="sf-in">', '    <div class="sf-top">', '      <div class="sf-brand">',
        f'        <a class="brand" href="{R or "./"}" aria-label="Scrumple, home"><svg aria-hidden="true"><use href="#mark"/></svg><span>scrumple</span></a>',
        '        <p>Testing, release gates and payment controls for AI agents that move money.</p>',
        f'        <p class="sf-acts"><a class="btn solid" href="{R}{REPORT}">Get a free agent report</a><a class="btn" href="{R}{TALK}">Talk to us</a></p>',
        '      </div>',
        f'      <nav class="sf-cols" aria-label="Footer">{cols}</nav>',
        '    </div>', '    <div class="sf-base">', '      <p>&copy; 2026 Scrumple</p>',
        f'      <ul><li><a href="{R}privacy/">Privacy</a></li><li><a href="{R}terms/">Terms</a></li><li><a href="{R}security/">Security</a></li><li><a href="mailto:dhegde@umich.edu">dhegde@umich.edu</a></li></ul>',
        '      <p class="sf-note">Figures come from synthetic simulations and public data, and are labelled where shown.</p>',
        '    </div>', '  </div>',
        f'  <a class="sf-word" href="{R or "./"}" aria-label="Scrumple, home"><pre class="sf-lg" aria-hidden="true">{ASCII}</pre><pre class="sf-sm" aria-hidden="true">{ASCII_SM}</pre></a>',
        '</footer>'])


def stamp(text, name, block):
    pat = re.compile(rf"<!-- chrome:{name} -->.*?<!-- /chrome:{name} -->", re.S)
    if not pat.search(text):
        raise SystemExit(f"missing chrome:{name} markers")
    return pat.sub(lambda m: f"<!-- chrome:{name} -->\n{block}\n<!-- /chrome:{name} -->", text, count=1)


def main():
    check = "--check" in sys.argv
    stale = []
    for path, (R, key) in PAGES.items():
        f = ROOT / path
        if not f.exists():
            continue
        s = f.read_text()
        t = stamp(stamp(s, "header", header(path, R, key)), "footer", footer(path, R))
        if t != s:
            stale.append(path)
            if not check:
                f.write_text(t)
    print(("out of date: " if check else "stamped: ") + (", ".join(stale) or "none"))
    sys.exit(1 if check and stale else 0)


if __name__ == "__main__":
    main()
