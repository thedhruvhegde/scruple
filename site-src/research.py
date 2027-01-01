"""Research: the papers, each with a page carrying Google Scholar (Highwire) tags and ScholarlyArticle data."""

from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path

import claims
import wallet
from home import JOURNAL
from layout import EMAIL, PERSON_ID, SITE, V, btn, intro, page, plate, sec

# Every field below is copied from the papers themselves.
PAPERS = [
    {
        "slug": "how-long-does-a-clean-audit-last",
        "title": "How Long Does a Clean Audit Last? Audit Budgets for Reinforcement Learning under Policy Drift",
        "desc": "Full text and PDF. How much auditing keeps reward hacking from spreading as a reinforcement-learning policy drifts, with proofs and 90,000 simulated runs.",
        "short": "How long does a clean audit last?",
        "sub": "Audit budgets for reinforcement learning under policy drift",
        "date": "2026-12-25", "date_text": "December 25, 2026",
        "pdf": "/research/how-long-does-a-clean-audit-last/hegde-2026-how-long-does-a-clean-audit-last.pdf",
        "pages": 24, "img": "paper",
        "keywords": ["reinforcement learning", "reward hacking", "sequential testing", "policy drift", "verifier error"],
        "abstract": (
            "A verifier may reward incorrect answers so rarely that an initial audit finds none. Reinforcement learning can then make those "
            "errors common. How much inspection is needed to detect the change by the time a specified fraction of attempts exploits the "
            "verifier? For a fixed exploit event and an auditor with known minimum sensitivity, we derive sharp limits on how far a policy "
            "can move after a clean audit. Under a bound on the largest increase in log likelihood, the required initial sample grows "
            "exponentially with drift. Replenishing the audit after each update instead gives a cost bound linear in cumulative drift and "
            "controls the probability of any missed crossing over training. We give a finite-horizon lower bound, an exact rule for integer "
            "batches and a sampled test for updates that exceed the proposed drift bound. In 90,000 simulated training paths, drift-based "
            "auditing had the lowest miss rate among five schedules in each of nine settings calibrated to similar spending. At the largest "
            "step size and horizon, it missed a crossing in 0.81% of paths versus 16.29% for upfront inspection. Experiments with arithmetic "
            "policies and a pendulum illustrate where the assumptions hold and where they fail. The guarantee concerns detection on the "
            "monitored distribution. It does not guarantee task accuracy or transfer to new prompts."
        ),
        "figures": [("0.81%", "of simulated paths missed an exploit crossing under drift-based auditing, at the largest step size and horizon"),
                    ("16.29%", "missed under upfront inspection with similar spending, in the same setting"),
                    ("90,000", "simulated training paths across nine settings and five audit schedules")],
        "bars": [("Drift-based auditing", 0.81), ("Upfront inspection", 16.29)],
        "bars_note": "Share of simulated paths with a missed crossing, largest step size and horizon. From the abstract.",
        "post": "/journal/how-long-does-a-clean-audit-last-explained/",
        "bibkey": "hegde2026cleanaudit",
        "gist": "A verifier can reward wrong answers so rarely that a first audit finds none, and training can then make those errors common. The paper derives how much re-checking catches that in time.",
        "more": "In simulation, auditing by drift missed 0.81% of crossings; inspecting everything at the start missed 16.29%.",
        "limits": ["The guarantee covers detection on the monitored distribution. It does not cover task accuracy or new prompts.",
                   "The 90,000 training paths are simulated. The arithmetic and pendulum experiments show where the assumptions hold and where they fail.",
                   "It needs an auditor whose minimum sensitivity is known.", "It is a preprint and has not been peer reviewed."],
    },
    {
        "slug": "verifiers-that-do-not-trust-the-agent",
        "title": "Verifiers That Do Not Trust the Agent: Anytime-Valid Release Gates and Hacking Bounds for AI Agents That Move Money",
        "desc": "Full text and PDF. A release gate for AI agents that move money: ledger-anchored verifiers, anytime-valid tests, hacking bounds and four experiments.",
        "short": "Verifiers that do not trust the agent",
        "sub": "Anytime-valid release gates and hacking bounds for AI agents that move money",
        "date": "2026-11-11", "date_text": "November 11, 2026",
        "pdf": "/research/verifiers-that-do-not-trust-the-agent/hegde-2026-verifiers-that-do-not-trust-the-agent.pdf",
        "pages": 31, "img": "grader",
        "keywords": ["AI agents", "reward hacking", "anytime-valid inference", "release gates", "verifiers", "card disputes"],
        "abstract": (
            "AI agents that handle card disputes move money: they decide when to refund, when to fight and with which evidence. Changes to "
            "them are usually judged by win rates and by the agent’s own reports, and both can be gamed. We describe a release gate whose "
            "verifiers never credit the agent’s claims: cost is recomputed from double-entry ledger postings, and every action is checked "
            "against a hash-chained trace written by the environment. Its statistics are anytime-valid. We prove that if each hacked case is "
            "caught with conditional probability at least ρ, whatever the agent knows, an accepted change carries a proxy-over-ledger gap "
            "Γ ≥ γ with probability at most (1 − ρ)<sup>⌈nγ/ε⌉</sup>; we give ρ for audits that leak, the audit rate at which hacking stops "
            "paying when the verifier errs both ways, and what the composed promote decision guarantees. On a frozen synthetic benchmark of "
            "10,000 disputes, one of four pre-registered experiments passed (narrowly), two failed their primary hypothesis and one found no "
            "effect; we report why. An optimiser on a naive proxy learned forgery that the simulated ledger rated cheaper. Five learners used "
            "no exploit when trained on the scorecard; on the proxy all five claimed false wins and three learned forgery. Real Claude models "
            "exposed three verifier false positives."
        ),
        "figures": [("5 of 5", "learners trained on the naive proxy claimed false wins; none used an exploit when trained on the scorecard"),
                    ("1 of 4", "pre-registered experiments passed, narrowly; two failed their main hypothesis and one found no effect"),
                    ("10,000", "disputes in the frozen synthetic benchmark")],
        "bars": [],
        "bars_note": "",
        "post": "/journal/anytime-valid-release-gates-explained/",
        "bibkey": "hegde2026verifiers",
        "gist": "A release gate whose checks never credit what the agent says about itself. Cost is recomputed from ledger postings, and every action is checked against a trace.",
        "more": "Of four pre-registered experiments, one passed narrowly, two failed and one found no effect. The paper reports why.",
        "limits": ["One of four pre-registered experiments passed, narrowly. Two failed their primary hypothesis and one found no effect.",
                   "The benchmark is synthetic: 10,000 simulated card disputes.", "Real Claude models exposed three false positives in the verifiers.", "It is a preprint and has not been peer reviewed."],
        "code": "https://github.com/thedhruvhegde/scruple",
    },
]


TEXT = Path(__file__).resolve().parent / "papers"  # written by papers2html.py from the LaTeX
for _p in PAPERS:
    _p["full"] = json.loads((TEXT / f"{_p['slug']}.json").read_text())
    assert _p["pages"] == _p["full"]["pages"], f"{_p['slug']}: the PDF has {_p['full']['pages']} pages"


def plain(t: str) -> str:
    return t.replace("<sup>", "^").replace("</sup>", "")


def bibtex(p: dict) -> str:
    y, m, _ = p["date"].split("-")
    mon = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"][int(m) - 1]
    return (f"@misc{{{p['bibkey']},\n  author       = {{Hegde, Dhruv}},\n  title        = {{{p['title']}}},\n"
            f"  year         = {{{y}}},\n  month        = {mon},\n  howpublished = {{Preprint, University of Michigan}},\n"
            f"  url          = {{{SITE}/research/{p['slug']}/}}\n}}")


def ris(p: dict) -> str:
    y, m, d = p["date"].split("-")
    rows = [("TY", "UNPB"), ("AU", "Hegde, Dhruv"), ("TI", p["title"]), ("PY", y), ("DA", f"{y}/{m}/{d}"), ("PB", "University of Michigan"),
            ("M3", "Preprint"), ("AB", plain(p["abstract"])), *(("KW", k) for k in p["keywords"]), ("LA", "en"),
            ("UR", f"{SITE}/research/{p['slug']}/"), ("L1", SITE + p["pdf"]), ("ER", "")]
    return "".join(f"{k}  - {v}\r\n" for k, v in rows)


def files() -> dict[str, str]:
    """Citation downloads that sit beside each paper."""
    out = {}
    for p in PAPERS:
        out[f"/research/{p['slug']}/citation.bib"] = bibtex(p) + "\n"
        out[f"/research/{p['slug']}/citation.ris"] = ris(p)
    return out


def scholar_meta(p: dict) -> str:
    y, m, d = p["date"].split("-")
    tags = [("citation_title", p["title"]), ("citation_author", "Hegde, Dhruv"),
            ("citation_author_institution", "University of Michigan"), ("citation_author_email", EMAIL),
            ("citation_publication_date", f"{y}/{m}/{d}"), ("citation_online_date", f"{y}/{m}/{d}"),
            ("citation_technical_report_institution", "University of Michigan"),
            ("citation_pdf_url", SITE + p["pdf"]), ("citation_abstract_html_url", f"{SITE}/research/{p['slug']}/"),
            ("citation_fulltext_html_url", f"{SITE}/research/{p['slug']}/"),
            ("citation_language", "en"), *(("citation_keywords", k) for k in p["keywords"]),
            ("citation_firstpage", "1"), ("citation_lastpage", str(p["pages"])),
            ("dc.title", p["title"]), ("dc.creator", "Hegde, Dhruv"), ("dc.date", p["date"]), ("dc.type", "Preprint"),
            ("dc.publisher", "University of Michigan"), ("dc.language", "en"), ("dc.identifier", f"{SITE}/research/{p['slug']}/"),
            ("dc.description", plain(p["abstract"])), *(("dc.subject", k) for k in p["keywords"]),
            *(("citation_reference", r) for r in p["full"]["references"])]
    return "\n".join(f'<meta name="{k}" content="{escape(v)}">' for k, v in tags)


def article_ld(p: dict, refs: bool = False) -> dict:
    ld = {
        "@context": "https://schema.org", "@type": "ScholarlyArticle", "headline": p["title"][:110], "name": p["title"],
        "abstract": plain(p["abstract"]), "datePublished": p["date"], "inLanguage": "en", "keywords": ", ".join(p["keywords"]),
        "author": {"@type": "Person", "@id": PERSON_ID, "name": "Dhruv Hegde",
                   "affiliation": {"@type": "CollegeOrUniversity", "name": "University of Michigan"}},
        "publisher": {"@id": SITE + "/#org"}, "url": f"{SITE}/research/{p['slug']}/",
        "encoding": {"@type": "MediaObject", "contentUrl": SITE + p["pdf"], "encodingFormat": "application/pdf"},
        "image": f"{SITE}{V}/img/photo/{p['img']}.webp", "creativeWorkStatus": "Preprint",
        "@id": f"{SITE}/research/{p['slug']}/#paper", "mainEntityOfPage": f"{SITE}/research/{p['slug']}/",
        "isAccessibleForFree": True, "pageStart": 1, "pageEnd": p["pages"],
        "about": [{"@type": "Thing", "name": k} for k in p["keywords"]],
    }
    if refs:
        ld["citation"] = [{"@type": "CreativeWork", "name": r} for r in p["full"]["references"]]
    return ld


def paper_row(p: dict, abstract: bool = False) -> str:
    return f"""<article class="paper"><h3><a href="/research/{p['slug']}/">{escape(p['title'])}</a></h3>
<p class="paper-m">Dhruv Hegde, University of Michigan. Preprint, {p['date_text']}, {p['pages']} pages</p>{f'<p>{p["abstract"]}</p>' if abstract else f"<p>{p['gist']}</p>"}
<p class="paper-l"><a href="/research/{p['slug']}/">Full text</a><a href="{p['pdf']}">PDF</a><a href="/research/{p['slug']}/#cite">Cite</a><a href="{p['post']}">Plain-language article</a></p></article>"""


def index() -> str:
    from journal import BY_TEAM, listing
    rows = "".join(paper_row(p, abstract=True) for p in PAPERS)
    uses = """<ul class="list"><li><a href="/gate/">Gate</a> uses the release statistics from the Verifiers paper.</li><li><a href="/drills/">Drills</a> and <a href="/replicas/">Replicas</a> are graded by its ledger checks.</li>
<li><a href="/audit/">Audit</a> uses the drift results to set how often a grader is checked again.</li></ul>"""
    body = (intro("Research", "How to check an agent that moves money without trusting what it says, and how long a clean audit stays valid as training changes the policy. The <a href='/journal/'>journal</a> explains the papers with worked examples.", btn("Read the papers", "#papers", True) + btn("Open the lab", "/lab/"),
                  [("Papers", f"{len(PAPERS)} preprints, in full text and PDF"), ("Benchmarks", f"{len(wallet.SETS)}, all open source"), ("Attempts", f"{wallet.ATTEMPTS:,} by AI models, each with its steps"), ("Cheats tried", f"{claims.STUDY['exploits']} on our own graders"), ("Peer review", "None yet"), ("Author", '<a href="/people/dhruv-hegde/">Dhruv Hegde</a>')], plate("research", "Research", "Papers and data"))
            + sec("Papers", rows, sid="papers") + sec("Claims and sources", claims.table(), sid="claims", inset=True, lede="The figures this site relies on, what each one covers, and where it stops. The site does not build if a source is missing or a number changes.")
            + sec("Data and results", """<ul class="plist"><li><a href="/lab/">Payment lab</a><span>A checkout benchmark for AI agents, and a check that runs before the money moves.</span></li><li><a href="/results/">Results</a><span>Public complaints scored against real outcomes, and models replayed call by call.</span></li><li><a href="/leaderboard/">Leaderboard</a><span>Models and scripted baselines on the same synthetic cases.</span></li>
<li><a href="/demo/#events">The Ledgerline run</a><span>Every event of the case on the home page.</span></li></ul>""") + sec("Articles on the methods", listing([j for j in JOURNAL if j[2] in ("Research", "Method")]), inset=True)
            + sec("Where the research is used", uses))
    ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": "Scrumple research", "url": SITE + "/research/",
          "hasPart": [{"@type": "ScholarlyArticle", "@id": f"{SITE}/research/{p['slug']}/#paper", "name": p["title"], "url": f"{SITE}/research/{p['slug']}/"} for p in PAPERS]}
    return page("Research papers on verifying AI agents – Scrumple",
                "Papers by Dhruv Hegde, University of Michigan, in full text and PDF: release gates for AI agents that move money, and audit budgets for RL under policy drift.",
                "/research/", body, active="/research/", name="Research", extra_ld=[ld])


def paper_page(p: dict):
    """The whole paper as a plain page: header, abstract, contents, full text, references, citation."""
    def render() -> str:
        full = (TEXT / f"{p['slug']}.html").read_text()
        toc = "".join(f'<li><a href="#{a}">{t}</a></li>' for a, t in p["full"]["toc"])
        figs = "".join(f"<li><b>{escape(v)}</b> {escape(t)}.</li>" for v, t in p["figures"])
        other = [q for q in PAPERS if q is not p]
        base = f"/research/{p['slug']}"
        links = [("Download the PDF", p["pdf"]), ("Cite", "#cite"), ("BibTeX", base + "/citation.bib"), ("RIS", base + "/citation.ris")]
        if p.get("code"):
            links.append(("Code and data", p["code"]))
        if p.get("post"):
            links.append(("Plain-language article", p["post"]))
        body = f"""<article class="ptext">
<header class="ahead wrap"><h1>{escape(p['title'])}</h1>
<p>By <a rel="author" href="/people/dhruv-hegde/">Dhruv Hegde</a>, University of Michigan</p>
<p class="meta">Preprint, version of <time datetime="{p['date']}">{p['date_text']}</time>. {p['pages']} pages. Not peer reviewed.</p>
<p class="paper-l">{"".join(f'<a href="{h}">{t}</a>' for t, h in links)}</p>
</header>
<div class="wrap"><div class="prose end">
<section id="abstract" class="prose"><h2>Abstract</h2><p>{p['abstract']}</p>
<p class="meta"><b>Keywords:</b> {escape(", ".join(p['keywords']))}</p></section>
<section id="key-results" class="prose"><h2>Key results</h2><ul>{figs}</ul></section>
<section id="limitations" class="prose"><h2>Limits of this work</h2><ul>{"".join(f"<li>{x}</li>" for x in p['limits'])}</ul></section>
<nav id="contents" class="prose" aria-label="Contents"><h2>Contents</h2><ul class="toc">{toc}<li><a href="#cite">Cite this paper</a></li></ul></nav>
{full}
<section id="cite" class="prose"><h2>Cite this paper</h2>
<p>Dhruv Hegde. {escape(p['title'])}. Preprint, University of Michigan, {p['date_text']}. <a href="{base}/">{SITE}{base}/</a></p>
<pre><code>{escape(bibtex(p))}</code></pre>
<p>Download: <a href="{base}/citation.bib">BibTeX</a>, <a href="{base}/citation.ris">RIS</a> for Zotero, Mendeley and EndNote, or the <a href="{p['pdf']}">PDF</a>.</p>
<h2>Corrections and affiliation</h2><p>Send corrections to <a href="mailto:{EMAIL}">{EMAIL}</a>. The author founded Scrumple, which sells products that use this method. The university affiliation is the author’s and does not mean the university endorses Scrumple.</p></section>
</div></div>
</article>
{sec("Also from Scrumple research", "".join(paper_row(q) for q in other), inset=True)}"""
        short = p["title"].split("? ")[0] + "?" if "? " in p["title"] else p["title"].split(":")[0]
        return page(f"{short} – Scrumple",
                    p["desc"], f"/research/{p['slug']}/", body, active="/research/", name=short, extra_ld=[article_ld(p, True)], og_type="article",
                    meta=scholar_meta(p) + f'\n<meta property="article:published_time" content="{p["date"]}">\n<meta name="author" content="Dhruv Hegde">')
    return render


def person() -> str:
    from journal import BY_TEAM, listing
    from layout import PERSON
    soft = """<ul class="plist"><li><a href="https://github.com/thedhruvhegde/scruple">The Scrumple engine and website, on GitHub</a></li><li><a href="/demo/">Ledgerline, the accounts-payable replica</a></li><li><a href="/leaderboard/">The finance-agent leaderboard</a></li><li><a href="/results/">Results on real complaints and real models</a></li></ul>"""
    body = (intro("Dhruv Hegde", "Founder of Scrumple. Computer Science and Mathematics, University of Michigan. Works on verifiers, release gates and reinforcement-learning environments for AI agents that move money.",
                  btn("Email Dhruv", "mailto:" + EMAIL, True) + btn("GitHub", "https://github.com/thedhruvhegde"), None, plate("person", "Dhruv Hegde", "Founder", "Scrumple"))
            + sec("Papers", "".join(paper_row(p) for p in PAPERS)) + sec("Articles", listing([j for j in JOURNAL if j[0] not in BY_TEAM]), inset=True) + sec("Software and data", soft))
    prof = {"@context": "https://schema.org", "@type": "ProfilePage", "mainEntity": {k: v for k, v in PERSON.items() if k != "@context"}, "url": SITE + "/people/dhruv-hegde/"}
    return page("Dhruv Hegde, founder – Scrumple",
                "Dhruv Hegde founded Scrumple and studies at the University of Michigan: verifiers, release gates and RL environments for AI agents that move money.",
                "/people/dhruv-hegde/", body, active="/company/", name="Dhruv Hegde", extra_ld=[prof])
