"""Research: the papers, each with a page carrying Google Scholar (Highwire) tags and ScholarlyArticle data."""

from __future__ import annotations

from html import escape

from schematics import scripts as cad_js, section
from layout import BUILD, EMAIL, PERSON_ID, SITE, V, page, photo

# Every field below is copied from the papers themselves.
PAPERS = [
    {
        "slug": "how-long-does-a-clean-audit-last",
        "title": "How Long Does a Clean Audit Last? Audit Budgets for Reinforcement Learning under Policy Drift",
        "short": "How long does a clean audit last?",
        "sub": "Audit budgets for reinforcement learning under policy drift",
        "date": "2026-12-25", "date_text": "December 25, 2026",
        "pdf": "/research/how-long-does-a-clean-audit-last/hegde-2026-how-long-does-a-clean-audit-last.pdf",
        "pages": 25, "img": "paper",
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
    },
    {
        "slug": "verifiers-that-do-not-trust-the-agent",
        "title": "Verifiers That Do Not Trust the Agent: Anytime-Valid Release Gates and Hacking Bounds for AI Agents That Move Money",
        "short": "Verifiers that do not trust the agent",
        "sub": "Anytime-valid release gates and hacking bounds for AI agents that move money",
        "date": "2026-11-11", "date_text": "November 11, 2026",
        "pdf": "/paper/scruple_paper.pdf",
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
        "code": "https://github.com/thedhruvhegde/scruple",
    },
]


def plain(t: str) -> str:
    return t.replace("<sup>", "^").replace("</sup>", "")


def bibtex(p: dict) -> str:
    y, m, _ = p["date"].split("-")
    mon = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"][int(m) - 1]
    return (f"@misc{{{p['bibkey']},\n  author       = {{Hegde, Dhruv}},\n  title        = {{{p['title']}}},\n"
            f"  year         = {{{y}}},\n  month        = {mon},\n  howpublished = {{Preprint, University of Michigan}},\n"
            f"  url          = {{{SITE}/research/{p['slug']}/}}\n}}")


def scholar_meta(p: dict) -> str:
    y, m, d = p["date"].split("-")
    tags = [("citation_title", p["title"]), ("citation_author", "Hegde, Dhruv"),
            ("citation_author_institution", "University of Michigan"), ("citation_author_email", EMAIL),
            ("citation_publication_date", f"{y}/{m}/{d}"), ("citation_online_date", f"{y}/{m}/{d}"),
            ("citation_technical_report_institution", "University of Michigan"),
            ("citation_pdf_url", SITE + p["pdf"]), ("citation_abstract_html_url", f"{SITE}/research/{p['slug']}/"),
            ("citation_language", "en"), ("citation_keywords", "; ".join(p["keywords"])),
            ("dc.title", p["title"]), ("dc.creator", "Hegde, Dhruv"), ("dc.date", p["date"]), ("dc.type", "Preprint")]
    return "\n".join(f'<meta name="{k}" content="{escape(v)}">' for k, v in tags)


def article_ld(p: dict) -> dict:
    return {
        "@context": "https://schema.org", "@type": "ScholarlyArticle", "headline": p["title"][:110], "name": p["title"],
        "abstract": plain(p["abstract"]), "datePublished": p["date"], "inLanguage": "en", "keywords": ", ".join(p["keywords"]),
        "author": {"@type": "Person", "@id": PERSON_ID, "name": "Dhruv Hegde",
                   "affiliation": {"@type": "CollegeOrUniversity", "name": "University of Michigan"}},
        "publisher": {"@id": SITE + "/#org"}, "url": f"{SITE}/research/{p['slug']}/",
        "encoding": {"@type": "MediaObject", "contentUrl": SITE + p["pdf"], "encodingFormat": "application/pdf"},
        "image": f"{SITE}{V}/img/photo/{p['img']}.webp", "creativeWorkStatus": "Preprint",
    }


def paper_row(p: dict, big: bool = False) -> str:
    return f"""<article class="paper{" big" if big else ""}">
<a class="paper-t" href="/research/{p['slug']}/">{escape(p['short'])}</a>
<p class="paper-s">{escape(p['sub'])}</p>
<p class="paper-m">Dhruv Hegde · University of Michigan · Preprint, {p['date_text']} · {p['pages']} pages</p>
<p class="paper-l"><a href="/research/{p['slug']}/">Abstract</a><a href="{p['pdf']}">PDF</a><a href="/research/{p['slug']}/#cite">Cite</a>{f'<a href="{p["post"]}">Plain-language summary</a>' if p.get("post") else ""}</p>
</article>"""


def index() -> str:
    rows = "".join(paper_row(p) for p in PAPERS)
    body = f"""<section class="wrap rhead"><h1 class="dsp t-page">Research</h1>
<p class="lede">Papers behind Scrumple’s graders and release checks: how to verify an agent that moves money without trusting what it says, and how long a clean audit stays valid as training changes the policy. Every result is labelled synthetic or real.</p></section>
<section class="wrap rlist">{rows}</section>
{section("grade", "The idea in one drawing", "A verifier should not trust the agent. Ours reads the ledger and the trace, and gives no credit until every hard check passes.")}
<section class="band rule"><div class="wrap sec rsplit">
<div><h2 class="dsp t-sec">Where the research shows up in the products</h2><p class="body-l">The release-gate statistics run inside <a class="lnk" href="/gate/">Gate</a>. The ledger-anchored verifiers grade every <a class="lnk" href="/drills/">Drills</a> task. The audit-budget results set how often <a class="lnk" href="/audit/">Audit</a> re-checks a grader during training.</p></div>
<div class="stack" style="gap:12px"><a class="btn metal" href="/company/#contact">Discuss the research with us</a><a class="btn line" href="/leaderboard/">Public leaderboard</a></div>
</div></section>"""
    ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": "Scrumple research", "url": SITE + "/research/",
          "hasPart": [article_ld(p) for p in PAPERS]}
    return page("Research papers: verifiers, release gates and audit budgets · Scrumple",
                "Research by Dhruv Hegde (University of Michigan) behind Scrumple: anytime-valid release gates for AI agents that move money, and audit budgets for RL under policy drift.",
                "/research/", body, active="/research/", extra_ld=[ld], scripts=cad_js(V, BUILD))


def paper_page(p: dict):
    def render() -> str:
        figs = "".join(f'<li><b>{escape(v)}</b><span>{escape(t)}</span></li>' for v, t in p["figures"])
        mx = max([v for _, v in p["bars"]] or [1])
        bars = ("<div class=\"pbars\">" + "".join(
            f'<div class="pbar"><span>{escape(n)}</span><i style="width:{max(1.5, v / mx * 100):.1f}%"></i><b>{v:g}%</b></div>' for n, v in p["bars"])
            + f'<p class="fog" style="font-size:13px">{escape(p["bars_note"])}</p></div>') if p["bars"] else ""
        other = [q for q in PAPERS if q is not p]
        code = f'<a class="btn line" href="{p["code"]}">Code and data</a>' if p.get("code") else ""
        body = f"""<article>
<header class="wrap phead">
<p class="meta"><a class="lnk" href="/research/">Research</a> · Preprint · <time datetime="{p['date']}">{p['date_text']}</time></p>
<h1 class="dsp">{escape(p['short'])}</h1>
<p class="lede">{escape(p['sub'])}</p>
<p class="pauthor"><a href="/people/dhruv-hegde/">Dhruv Hegde</a>, University of Michigan</p>
<div class="row" style="gap:12px;flex-wrap:wrap"><a class="btn metal" href="{p['pdf']}">Read the PDF</a><a class="btn line" href="#cite">Cite</a>{code}{f'<a class="btn line" href="{p["post"]}">Plain-language summary</a>' if p.get("post") else ""}</div>
</header>
<div class="wrap pgrid">
<div class="prose" style="margin:0">
<h2>Abstract</h2><p>{p['abstract']}</p>
<p class="fog" style="font-size:15px">Full title: {escape(p['title'])}. Keywords: {escape(", ".join(p['keywords']))}.</p>
{bars}
<h2 id="cite">Cite this paper</h2>
<pre><code>{escape(bibtex(p))}</code></pre>
<p>Dhruv Hegde. {escape(p['title'])}. Preprint, University of Michigan, {p['date_text']}.</p>
</div>
<aside class="pside"><figure>{photo(p['img'], ratio="4/3")}</figure><ul class="pfigs">{figs}</ul></aside>
</div>
</article>
<section class="band rule"><div class="wrap sec"><h2 class="dsp t-sec" style="margin-bottom:28px">Also from Scrumple research</h2>{"".join(paper_row(q) for q in other)}</div></section>"""
        return page(f"{p['short']} · Dhruv Hegde · Scrumple research"[:70],
                    (p["sub"] + ". Preprint by Dhruv Hegde, University of Michigan, " + p["date_text"] + ". " + plain(p["abstract"]))[:158].rsplit(" ", 1)[0] + "…",
                    f"/research/{p['slug']}/", body, active="/research/", extra_ld=[article_ld(p)], og_type="article",
                    meta=scholar_meta(p))
    return render


def person() -> str:
    rows = "".join(paper_row(p) for p in PAPERS)
    body = f"""<section class="wrap rhead"><h1 class="dsp t-page">Dhruv Hegde</h1>
<p class="lede">Founder of Scrumple. Computer Science and Mathematics, University of Michigan. He works on verifiers, release gates and reinforcement-learning environments for AI agents that move money.</p>
<p class="body-l">He built Scrumple’s engine, its ledger-graded task families, the Ledgerline replica, the release gate and Guard, and wrote the papers below. Contact: <a class="lnk" href="mailto:{EMAIL}">{EMAIL}</a> · <a class="lnk" href="https://github.com/thedhruvhegde">GitHub</a></p></section>
<section class="wrap rlist"><h2 class="dsp t-sec" style="margin-bottom:12px">Papers</h2>{rows}</section>"""
    from layout import PERSON
    prof = {"@context": "https://schema.org", "@type": "ProfilePage", "mainEntity": PERSON, "url": SITE + "/people/dhruv-hegde/"}
    return page("Dhruv Hegde: founder of Scrumple, University of Michigan",
                "Dhruv Hegde is the founder of Scrumple and a University of Michigan researcher working on verifiers, release gates and RL environments for AI agents that move money.",
                "/people/dhruv-hegde/", body, active="/company/", extra_ld=[prof])
