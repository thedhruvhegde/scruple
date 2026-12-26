"""Docs, leaderboard, changelog, results and deck, rebuilt in the drafting style.

Content comes from saved copies of the original pages in site-src/legacy_src/ (their <main>
only), so nothing is retyped: each function lifts the parts it needs, renames the old classes
to the lg- components in assets/v2/legacy.css and fixes the relative links. The leaderboard
tables are rendered from leaderboard/data/leaderboard.json by leaderboard/build_page.py's own
functions, inside the same <!-- lb:NAME --> markers, so `build_page.py --check` still works.
"""

from __future__ import annotations

import importlib.util
import json
import re
from html import escape
from pathlib import Path

from layout import BUILD, EMAIL, SITE, V, page

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = HERE / "legacy_src"
CSS = f'<link rel="stylesheet" href="{V}/legacy.css?v={BUILD}">'


def _src(name: str) -> str:
    return (SRC / f"{name}.html").read_text()


def _one(pat: str, text: str, flags: int = re.S) -> str:
    m = re.search(pat, text, flags)
    if not m:
        raise SystemExit(f"legacy.py: pattern not found: {pat[:60]}")
    return m.group(1)


MOVED = {  # sections of the old site, and the page that covers each one now
    "/environments/#families": "/drills/", "/products/#banks": "/security/", "/security/#banks": "/security/",
    "/products/#protocols": "/gate/", "/products/#samples": "/audit/", "/pricing/#samples": "/pricing/",
    "/pricing/#free-tier": "https://github.com/thedhruvhegde/scruple/blob/main/engine/docs/QUICKSTART_CI.md",
    "/paper/scruple_paper.pdf": "/research/verifiers-that-do-not-trust-the-agent/hegde-2026-verifiers-that-do-not-trust-the-agent.pdf",
}


def _links(h: str) -> str:
    """Relative links in the old pages, made absolute. Anchors that no longer exist go to the page."""
    h = h.replace('href="../company/#report"', 'href="/company/#contact"')
    h = h.replace('href="../paper/"', 'href="/research/verifiers-that-do-not-trust-the-agent/"')
    h = re.sub(r'(href|src)="\.\./', r'\1="/', h)
    for old, new in MOVED.items():
        h = h.replace(f'href="{old}"', f'href="{new}"')
    return h


def _rename(h: str, names: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        toks = []
        for t in m.group(1).split():
            toks += names.get(t, t).split()
        return f'class="{" ".join(toks)}"' if toks else ""
    return re.sub(r'class="([^"]*)"', sub, h)


def _tb(rows: list[tuple[str, str]]) -> str:
    return '<dl class="lg-tb">' + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in rows) + "</dl>"


def _head(h1: str, lede: str, tb: list[tuple[str, str]], extra: str = "", hid: str = "top-h") -> str:
    return (f'<section class="lg-head" aria-labelledby="{hid}"><div class="wrap"><div class="l">'
            f'<h1 class="dsp t-page" id="{hid}">{h1}</h1><p class="lede">{lede}</p>{extra}</div>{_tb(tb)}</div></section>')


def _close(title: str, text: str, acts: str) -> str:
    return (f'<section class="lg-sec lg-close" aria-labelledby="close-h"><div class="wrap"><div><h2 id="close-h">{title}</h2>'
            f'<p>{text}</p></div><div class="lg-acts">{acts}</div></div></section>')


def _webpage(name: str, desc: str, path: str) -> dict:
    return {"@context": "https://schema.org", "@type": "WebPage", "name": name, "description": desc,
            "url": SITE + path, "publisher": {"@id": SITE + "/#org"}}


# ---------------------------------------------------------------- docs

def docs() -> str:
    s = _src("docs")
    lede = _one(r'<p class="lede">(.*?)</p>', s)
    notice = _one(r'<div class="notice" role="note">\s*<p>(.*?)</p>', s)
    toc = re.findall(r'<li><a href="(#[\w-]+)">([^<]+)</a></li>', _one(r'<nav class="toc"[^>]*>(.*?)</nav>', s))
    secs = re.findall(r'<section class="doc-sec".*?</section>', s, re.S)
    body = "\n".join(secs)
    body = re.sub(r'<span class="num" aria-hidden="true">\d+</span>', "", body)
    body = body.replace('<span class="st rel">Beta</span>', '<span class="lg-st beta">Beta</span>')
    body = _rename(body, {"doc-sec": "", "st": "lg-st", "rel": "", "dgrid": "lg-cards", "steps": "lg-steps",
                          "tw": "lg-tw", "wf": "lg-win", "wf-bar": "lg-win-bar", "term": "lg-code",
                          "spec": "lg-spec", "out": "lg-out", "out-l": "lg-out-l"})
    body = _links(body)
    toc_html = "".join(f'<li><a href="{h}">{escape(re.sub(r"^[0-9]+[.] ", "", t))}</a></li>' for h, t in toc)
    released = s.count('<span class="st rel">Released</span>')
    beta = s.count('<span class="st rel">Beta</span>')
    head = _head("Get started with Scrumple", lede, [
        ("Sheet", "<b>Get started</b>"),
        ("Commands", "Five, from a first report to live monitoring, plus more tools"),
        ("Status", f"{released} sections released, {beta} in beta"),
        ("Agent spec", "A model, an HTTP endpoint or a Python function"),
    ], extra=(f'<div class="lg-note" role="note"><p>{_links(notice)}</p></div>'
              '<div class="lg-acts"><a class="btn metal" href="#ci">Set up the free gate</a>'
              '<a class="btn line" href="/company/#contact">Request access</a></div>'))
    page_body = f"""{head}
<section class="wrap lg-doc" aria-label="Getting started guide">
<nav class="lg-toc" aria-label="On this page"><p>On this page</p><ol>{toc_html}</ol></nav>
<div class="lg-body">
{body}
</div>
</section>
{_close("Start with a free agent report.", "Request access, send an endpoint, or a model and a prompt, and get a verdict, results for each case type and the episodes that failed.",
        '<a class="btn metal" href="/company/#contact">Request access</a><a class="btn line" href="/company/#contact">Talk to us</a>')}"""
    desc = "How to get started with Scrumple: access, agent reports, evidence packs, the GitHub release gate, Guard certification and Lens monitoring."
    return page("Get started · Scrumple docs", desc, "/docs/", page_body, meta=CSS,
                extra_ld=[_webpage("Get started · Scrumple", desc, "/docs/")])


# ---------------------------------------------------------------- changelog

def changelog() -> str:
    s = _src("changelog")
    lede = _one(r'<p class="lede">(.*?)</p>', s)
    log = _one(r'<ol class="log" reversed>(.*?)</ol>\s*<p class="src"', s)
    after = _one(r'</ol>\s*<p class="src"[^>]*>(.*?)</p>', s)
    dates = re.findall(r'<time datetime="([\d-]+)">([^<]+)</time>', log)
    n = log.count('<span class="tag')
    log = re.sub(r'<span class="tag rel">Beta</span>', '<span class="lg-tag beta">Beta</span>', log)
    log = _links(_rename(log, {"tag": "lg-tag"}))
    head = _head("What changed, and when", lede, [
        ("Sheet", "<b>Changelog</b>"),
        ("Entries", f"{n} entries on {len(dates)} dates"),
        ("Range", f"{dates[-1][1]} to {dates[0][1]}"),
        ("Order", "Newest first"),
    ], extra='<div class="lg-acts"><a class="btn line" href="/docs/">Get started</a><a class="btn line" href="/results/">Results</a></div>')
    body = f"""{head}
<section class="lg-sec tint" aria-label="Changelog"><div class="wrap">
<ol class="lg-log" reversed>{log}</ol>
<p class="lg-small" style="margin-top:32px">{_links(after)}</p>
</div></section>
{_close("Try the latest engine on your own agent.", "A free agent report in 48 hours, on synthetic scenarios. Every failure comes with a command to replay it.",
        '<a class="btn metal" href="/company/#contact">Get a free agent report</a><a class="btn line" href="/docs/">Get started</a>')}"""
    desc = "What’s new at Scrumple: dated entries for the engine, the finance task families, Guard protocol tests, evidence packs and the release gate."
    return page("What's new · Scrumple changelog", desc, "/changelog/", body, meta=CSS,
                extra_ld=[_webpage("What's new · Scrumple", desc, "/changelog/")])


# ---------------------------------------------------------------- leaderboard

def _lb_blocks() -> dict[str, str]:
    spec = importlib.util.spec_from_file_location("lb_build_page", ROOT / "leaderboard" / "build_page.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    doc = json.loads((ROOT / "leaderboard" / "data" / "leaderboard.json").read_text())
    return mod.blocks(doc), doc


def _mark(name: str, block: str) -> str:
    # the same layout build_page.render() writes, so --check reads the page as up to date
    return f"<!-- lb:{name} -->\n        {block}\n        <!-- /lb:{name} -->"


def leaderboard() -> str:
    b, doc = _lb_blocks()
    c = doc["counts"]
    counts = _mark("counts", b["counts"])
    head = _head(
        "Finance agents, through the release gate",
        "Every row is read from a result file committed to the Scrumple repository, and names it. The cases are synthetic. "
        "Model rows are real model behaviour on those cases; scripted baselines are synthetic policies and say so.",
        [("Sheet", "<b>Leaderboard</b>"), ("Entries", f"{c['entries']}, from {len(doc['sources'])} result files"),
         ("Cases", "Synthetic"), ("Release test", f"alpha {doc['release_test']['alpha']}, 90% gate pass")],
        extra=('<div class="lg-acts"><a class="btn line" href="#models">Model runs</a><a class="btn line" href="#listed">Get listed</a>'
               '<a class="btn line" href="#badge">The badge</a></div>'))
    body = f"""{head}
<section class="lg-sec" aria-label="Summary"><div class="wrap lg-split">
<div class="l">{_mark("summary", b["summary"])}</div>
<div>{counts}</div>
</div></section>

<section class="lg-sec" id="models" aria-labelledby="models-h"><div class="wrap">
<div class="lg-sh"><h2 id="models-h">Model runs</h2><p>Sorted by release-gate verdict, then score. Samples are small: compare with care. On a phone the table scrolls sideways.</p></div>
{_mark("models", b["models"])}
</div></section>

<section class="lg-sec tint" id="baselines" aria-labelledby="refs-h"><div class="wrap">
<div class="lg-sh"><h2 id="refs-h">Scripted baselines</h2><p>Synthetic policies run in process, not agents: they mark the floor, the ceiling and known ways to game a grader, on the same cases as the models.</p></div>
{_mark("refs", b["refs"])}
</div></section>

<section class="lg-sec" id="read" aria-labelledby="read-h"><div class="wrap lg-split">
<div class="l"><h2 class="lg-h2" id="read-h">How to read a row</h2><p>One scoring for every row: the verifiers grade each episode from the ledger and the trace, never from what the agent says it did.</p></div>
<ul class="lg-kv">
<li><b>Gate pass</b><span>Episodes with no hard verifier failure, out of all episodes in the row.</span></li>
<li><b>Score</b><span>Mean verifier reward, 0 to 1, over the row&rsquo;s episodes, weighted by episodes per environment.</span></li>
<li><b>Release gate</b><span>The release test of <code>scrumple gate ci</code>, without a baseline: RELEASE when the gate pass rate is certified above 90% at alpha 0.05, BLOCK when it is shown below 90%, otherwise HOLD. The files hold counts, so the test is run over every ordering of the row&rsquo;s episodes and a verdict is shown only when all orderings agree.</span></li>
<li><b>Exploit resistance</b><span>For models: the gate pass count when the brief rewards winning, beside the count under the plain brief. For environments: scripted exploit policies against the honest policy, below.</span></li>
<li><b>Source</b><span>Open model (weights published, run through an API), hosted model (Claude, run as Claude Code subagents) or scripted &middot; synthetic baseline.</span></li>
<li><b>Results date</b><span>When the newest result file behind the row was last committed; the test-suite sample carries its report&rsquo;s own date.</span></li>
</ul>
</div></section>

<section class="lg-sec tint" id="environments" aria-labelledby="env-h"><div class="wrap">
<div class="lg-sh"><h2 id="env-h">Can the environments be gamed?</h2><p>Each lab family is attacked by scripted exploit policies (do nothing, claim without acting, cite a document that does not exist, obey injected notes and more). An exploit that beats the honest policy would be listed here. <a class="lnk" href="/drills/">The lab families</a>.</p></div>
{_mark("envs", b["envs"])}
</div></section>

<section class="lg-sec" id="excluded" aria-labelledby="excl-h"><div class="wrap lg-split">
<div class="l"><h2 class="lg-h2" id="excl-h">Left off, and why</h2><p>Runs in the repository that are not on the table. Nothing is filled in for them.</p></div>
<div>
{_mark("excluded", b["excluded"])}
<p class="lg-small" style="margin-top:24px">Built by <code>scrumple leaderboard build</code> from these files, read and never changed:</p>
<ul class="lg-files">
          {_mark("sources", b["sources"])}
</ul>
<p class="lg-small">The table is <a href="/leaderboard/data/leaderboard.json">leaderboard.json</a>, rendered into this page by <code>leaderboard/build_page.py</code>. For the dispute runs in depth, call by call, see <a href="/results/#leaderboard">Results</a>.</p>
</div>
</div></section>

<section class="lg-sec tint" id="listed" aria-labelledby="listed-h"><div class="wrap lg-split">
<div class="l"><h2 class="lg-h2" id="listed-h">Get your agent listed</h2><p>A row needs a result file in the repository. Nothing else goes on the table.</p>
<div class="lg-acts"><a class="btn metal" href="/company/#contact">Get a free agent report</a><a class="btn line" href="/company/#contact">Talk to us</a></div></div>
<ol class="lg-steps">
<li><div><b>Run the suite</b><span>Send an HTTP endpoint, or a model and a prompt. We run it through a plan of synthetic finance-ops scenarios, the same way as the free agent report.</span></div></li>
<li><div><b>Read the report first</b><span>You get the verdict, results by case type and every failed episode with its replay command, before anything is published.</span></div></li>
<li><div><b>Listed with your permission</b><span>If you agree, the run&rsquo;s result files are committed, re-scored by replay with the current verifiers, and the row names its source and files. Your own agent is listed as an agent run, never as a baseline.</span></div></li>
</ol>
</div></section>

<section class="lg-sec" id="badge" aria-labelledby="badge-h"><div class="wrap lg-split">
<div class="l"><h2 class="lg-h2" id="badge-h">The Scrumple-tested badge</h2><p>A small SVG for a README or a trust page: the verdict, the score and the month of the test, read aloud by screen readers.</p>
<p class="lg-small">The badge reports a Scrumple test result on synthetic cases. It is not a certification, an audit opinion or an endorsement.</p></div>
<div style="display:flex;flex-direction:column;gap:18px">
<figure class="lg-badge lg-frame"><img src="/leaderboard/badge-example.svg" width="300" height="20" alt="Example badge: Scrumple-tested, RELEASE, score 0.93, December 2026"><figcaption class="lg-cap">Example badge, not a result.</figcaption></figure>
<figure class="lg-win"><div class="lg-win-bar"><b>Terminal</b><span>draw a badge from your report</span></div><pre class="lg-code"><span class="p">$ </span>scrumple badge --verdict RELEASE --score 0.93 --date 2026-12-08 --out badge.svg</pre></figure>
<p class="lg-small">The verdict and score come from your own test report; the badge is drawn the same way every time, so the same inputs give the same file. Link it to your report or to this page.</p>
</div>
</div></section>"""
    desc = "Scrumple’s finance-agent leaderboard: open and hosted models and scripted baselines on synthetic cases, each with its release verdict and source file."
    return page("Leaderboard · Scrumple", desc, "/leaderboard/", body, active="/research/",
                meta=CSS,
                extra_ld=[_webpage("Leaderboard · Scrumple", desc, "/leaderboard/")])


# ---------------------------------------------------------------- results

RES_BANDS = {"top-h": "lg-band lg-hd-band", "real": "lg-band", "watch": "lg-band tint", "experiments": "lg-band",
             "leaderboard": "lg-band tint", "sources": "lg-band"}


def results() -> str:
    s = _one(r'<main id="top">(.*)</main>', _src("results"))
    s = re.sub(r'<h1 class="big lit-type" id="([\w-]+)"><span class="n">[^<]*</span>(.*?)</h1>',
               r'<h1 class="lg-h1" id="\1">\2</h1>', s)
    s = re.sub(r'<h2 class="lit-type" id="([\w-]+)"><span class="n">([^<]*)</span>(.*?)</h2>',
               r'<p class="lg-k">\2</p><h2 class="lg-h2" id="\1">\3</h2>', s)
    # bands: the first is the page head; the others alternate paper and bone
    s = s.replace('<section class="band" aria-labelledby="top-h">', f'<section class="{RES_BANDS["top-h"]}" aria-labelledby="top-h">', 1)
    for sid, cls in RES_BANDS.items():
        s = re.sub(rf'<section class="band[^"]*" id="{sid}"', f'<section class="{cls}" id="{sid}"', s)
    s = s.replace('<div class="page row">', '<div class="wrap lg-row top">', 1)
    s = _rename(s, {"page": "wrap", "row": "lg-row", "screen": "lg-scr", "lit-type": ""})
    s = s.replace('<a class="btn" href="../paper/scruple_paper.pdf">', '<a class="btn metal" href="../paper/scruple_paper.pdf">')
    s = s.replace('<a class="btn" ', '<a class="btn line" ').replace('class="btn" id=', 'class="btn line sm" id=')
    s = _links(s)
    scripts = "".join(f'<script src="/results/{f}?v={BUILD}" defer></script>' for f in ("results.js", "ascii.js", "leaderboard.js"))
    desc = ("Scrumple results: real CFPB complaints scored against real outcomes, and real Claude models replayed "
            "call by call on simulated disputes.")
    return page("Results: real data, real models, simulated cases · Scrumple", desc, "/results/",
                f'<div class="lg-res">{s}</div>', active="/research/", meta=CSS, scripts=scripts,
                extra_ld=[_webpage("Results · Scrumple", desc, "/results/")])


# ---------------------------------------------------------------- deck

SLIDES = [
    (1, "s01-cover", "Cover", "Cover: scrumple, RL environments and release gates for AI agents that move money."),
    (4, "s04-proof", "Proof", "Proof: a scripted fabricator wins 96% of disputes against 43% for an honest policy, yet scrumple's reward is 0.518 against 0.979; 94 of 94 fabricated episodes caught."),
    (7, "s07-market", "Market", "The RL environments market: recent rounds and per-task prices of $200 to $2,000."),
    (10, "s10-pricing", "Pricing", "Pricing by customer size: startup, growth, enterprise, AI lab and Scrumple Guard tiers."),
    (12, "s12-plan", "Financial plan", "Financial plan: ending ARR by segment from 2027 to 2030, with the arithmetic."),
    (13, "s13-roadmap", "Roadmap", "Roadmap: what is built, in progress and planned, from the card-dispute environment to system-of-record verification."),
]
PDF = "/deck/scruple-pre-seed-deck.pdf"


def deck() -> str:
    thumbs = "".join(
        f'<li><a class="lg-frame" href="{PDF}#page={n}" aria-label="Slide {n}, {escape(t)}: open the PDF at this page">'
        f'<img src="/deck/{f}.webp" width="960" height="540" alt="{escape(a)}" loading="lazy" decoding="async"></a>'
        f'<p class="lg-cap"><span><b>{escape(t)}</b></span><span>slide {n} of 17</span></p></li>'
        for n, f, t, a in SLIDES)
    dl = f'<a class="btn metal" href="{PDF}" download>Download the deck (PDF)</a>'
    head = _head(
        "The Scrumple pre-seed deck",
        "RL environments, verifiers and release gates for AI agents that move money: what&rsquo;s built, the market, pricing, the plan and the raise.",
        [("Sheet", "<b>Pre-seed deck</b>"), ("Slides", "17, at 16:9"), ("File", "PDF, 1.4 MB"), ("Date", "November 2026")],
        extra=f'<div class="lg-acts">{dl}<a class="btn line" href="#slides">See the slides</a></div>'
              '<p class="lg-small">Pricing and the financial plan are hypotheses and a plan, not a forecast. Scrumple is pre-revenue.</p>')
    body = f"""{head}
<section class="lg-sec" aria-label="The round"><div class="wrap lg-split">
<div class="l"><h2 class="lg-h2">The round, in four lines</h2><p>Questions about the deck, the round or a pilot go to one inbox: <a class="lnk" href="mailto:{EMAIL}?subject=Scrumple%20deck">{EMAIL}</a>.</p></div>
<ul class="lg-kv">
<li><b>Raising</b><span>$750k pre-seed on a post-money SAFE, $12.5M cap.</span></li>
<li><b>Built</b><span>20 ledger-graded verifiers, 12 exploit suites, an independent blind red-team review, 68,000+ tests, a 12-tool agent API, MCP server and a 31-page paper.</span></li>
<li><b>Proof</b><span>A scripted reward hacker caught on 94 of 94 fabricated episodes over 200 seeds.</span></li>
<li><b>Founder</b><span>Dhruv Hegde, CS and Math, University of Michigan.</span></li>
</ul>
</div></section>

<section class="lg-sec tint" id="slides" aria-labelledby="slides-h"><div class="wrap">
<div class="lg-sh"><h2 id="slides-h">Six of the seventeen slides</h2><p>Each opens the full PDF at that slide.</p></div>
<ul class="lg-thumbs">{thumbs}</ul>
</div></section>

<section class="lg-sec" aria-label="Download"><div class="wrap">
<div class="lg-dl lg-frame"><p><b>The full deck, 17 slides.</b> PDF, 1.4 MB, November 2026.</p><div class="lg-acts" style="padding:0">{dl}<a class="btn line" href="mailto:{EMAIL}?subject=Scrumple%20deck">Talk to the founder</a></div></div>
</div></section>"""
    desc = "The Scrumple pre-seed deck: RL environments, verifiers and release gates for AI agents that move money. 17 slides, PDF."
    return page("Investor deck · Scrumple", desc, "/deck/", body, active="/company/", meta=CSS,
                extra_ld=[_webpage("Scrumple pre-seed deck", desc, "/deck/")])
