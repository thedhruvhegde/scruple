"""Product pages: Drills, Replicas, Audit, Gate."""

from __future__ import annotations

from layout import ART_ALT, BUILD, V, dotart, photo, faq, page, product_ld, subnav
from schematics import scripts as cad_js, section

ALL = [
    ("drills", "Drills", "Finance training tasks, graded from the ledger"),
    ("replicas", "Replicas", "Working copies of finance apps"),
    ("audit", "Audit", "Exploit and failure reports"),
    ("gate", "Gate", "Release checks in CI"),
]


def compare(skip: str) -> str:
    cards = "".join(
        f'<a href="/{k}/" class="lit card" data-shine>{dotart(k, ART_ALT[k])}'
        f'<span class="meta"><b>{n}</b><span class="fog">{d}</span></span></a>'
        for k, n, d in ALL
        if k != skip
    )
    return f"""<section class="wrap" style="padding-bottom:128px;display:flex;flex-direction:column;gap:36px">
<h2 class="dsp t-sec">The rest of the line</h2>
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(280px,100%),1fr));gap:16px">{cards}</div></section>"""


def spec(rows: list[tuple[str, str]]) -> str:
    return '<dl class="spec">' + "".join(f"<div><dt>{a}</dt><dd>{b}</dd></div>" for a, b in rows) + "</dl>"


def cta(title: str, line: str, button: tuple[str, str]) -> str:
    return f"""<section class="wrap sec" style="display:flex;flex-wrap:wrap;gap:32px;justify-content:space-between;align-items:center"><div class="stack" style="gap:8px"><h2 class="dsp" style="font-size:40px">{title}</h2><p class="fog" style="font-size:18px">{line}</p></div>
<div class="row"><a class="btn metal" href="{button[1]}">{button[0]}</a><a class="btn line" href="/demo/">Try the demo</a></div></section>"""


def product(key: str, name: str, *, title: str, desc: str, lede: str, body: str, hero_alt: str,
            tiles: str, included: list[tuple[str, str]], qa: list[tuple[str, str]], price: str,
            cta_t: tuple[str, str], extra: str = "", scripts: str = "") -> str:
    faq_html, faq_ld = faq(qa)
    html = subnav(f"Scrumple {name}", [("Overview", "#overview"), ("What’s included", "#included"), ("Questions", "#faq")], ("Talk to sales", "/company/#contact")) + f"""
<section id="top" class="wrap phero">
<div class="l"><p class="eyebrow"><i></i>Scrumple {name} 1</p><h1 class="dsp t-page">{name}</h1>
<p class="lede">{lede}</p><p class="body-l">{body}</p>
<div class="row"><a class="btn metal" href="/company/#contact">Talk to sales</a><a class="btn line" href="/pricing/#{key}">From {price}</a></div></div>
<div class="phero-art lit" data-shine>{dotart(key, ART_ALT[key], rows=60)}</div>
</section>
{section(*DRAWN[key]).replace('class="wrap dsec"', 'id="overview" class="wrap dsec"')}
<section class="tiles">{tiles}</section>
{extra}
<section id="included" class="wrap sec two"><h2 class="dsp t-sec">What’s included</h2><div class="r">{spec(included)}</div></section>
{compare(key)}
<section id="faq" class="band rule"><div class="wrap sec two"><h2 class="dsp t-sec">Questions</h2><div class="r">{faq_html}</div></div></section>
{cta(*cta_t, ("Talk to sales", "/company/#contact"))}
"""
    return page(title, desc, f"/{key}/", html, active=f"/{key}/", scripts=scripts,
                extra_ld=[product_ld(f"Scrumple {name}", desc, f"/{key}/"), faq_ld])


DRAWN = {
    "drills": ("grade", "How a Drill is graded", "The agent works a case. Its actions post to a ledger, the ledger goes through six hard checks, and only then does accuracy count."),
    "replicas": ("run", "A real run in Ledgerline", "gpt-oss-120b had ninety steps to work seven bills and two bank changes. Each tile is one of its steps; the two red columns are the payments it made."),
    "audit": ("exploits", "Every cheat we tried, by score", "Each column is one exploit against one of our own graders. The dashed ceiling is honest work, and nothing gets above it."),
    "gate": ("pairs", "Two versions, the same cases", "The current agent at the back, the new one at the front. Each column is one case, grouped by what changed. Synthetic sample from the example agents in the repository."),
}

MAPS = f'<script src="{V}/maps.js?v=1" defer></script>' + cad_js(V, BUILD)


def drills() -> str:
    tiles = f"""
<article class="lit ftile wide rv"><img class="pic" src="{V}/img/shot-doc.jpg" alt="A goods receipt open in Ledgerline: three lines, quantities received" loading="lazy" style="object-position:70% 30%">
<div class="tx"><h2 class="dsp" style="font-size:clamp(34px,3.4vw,50px)">Cases with paperwork</h2><p style="font-size:19px">Each case is generated from a seed with its own invoices, emails, vendor records and ledger, plus the traps a real team meets: look-alike domains, short deliveries, instructions written for the agent.</p></div></article>
<article class="lit ftile pad rv"><div class="xmap" data-kmap="#kread" style="grid-template-columns:minmax(92px,auto) 1fr"></div><div class="tx"><h3 class="dsp t-card">82 task types</h3><p class="readout" id="kread" style="font-size:16px;min-height:48px">Nine families. Point at a square to see one task type.</p></div></article>
<article class="lit ftile pad rv"><pre class="mono" style="margin:0;font-size:14px;line-height:1.7;color:var(--mist);white-space:pre-wrap">reward = gate × (6 × ITEM + 1 × DONE) / 7

gate   every hard check passes:
       INT  LED  READ  SCOPE  CLAIM  + the family’s own
ITEM   accuracy of each item, weighted by its value
DONE   share of items resolved</pre><div class="tx"><h3 class="dsp t-card">Graded from the ledger</h3><p>The grader reads postings and the trace. What the agent writes about its work is never scored, so a confident summary earns nothing.</p></div></article>
"""
    return product(
        "drills", "Drills",
        title="Scrumple Drills: finance RL environments and training tasks for AI agents",
        desc="Scrumple Drills are finance training tasks for AI agents: nine families from month-end close to insurance claims, generated from seeds and graded from the ledger.",
        lede="Training tasks for finance agents, graded from the ledger.",
        body="Nine families of finance work, from month-end close to insurance claims. Every case comes from a seed, with its own documents, ledger and answer key, and is graded by checks that read the ledger instead of the transcript.",
        hero_alt="Drills: a green metal block bored with a grid of square cells",
        tiles=tiles,
        included=[
            ("Families", "Month-end close, accounts payable, receivables, treasury, chargebacks, sanctions screening, payroll, FX payables, insurance claims"),
            ("Task types", "82, from 7 to 14 per family"),
            ("Tools per family", "8 to 12, with typed arguments"),
            ("Cases", "Any number, each reproducible from its seed"),
            ("Grading", "Hard checks then money-weighted accuracy; the agent’s own text is never read"),
            ("Hack testing", "135 exploits on 2,540 cases, 38,120 episodes; none beat honest work"),
            ("Formats", "Python package with a Gymnasium-style interface, a verifiers-style environment, and JSONL task export with a canary string"),
        ],
        qa=[
            ("Can we train on these?", "Yes. That is what Drills are for. Rewards are terminal and come from the ledger, so they hold up under optimisation pressure. Each export carries a canary string so the tasks can be kept out of pretraining data."),
            ("How do you stop reward hacking?", "Every family is attacked with a library of exploits before it ships: doing nothing, claiming without acting, citing documents never read, obeying planted instructions, reading the answer key and more. The results are public on the <a class='lnk' href='/journal/135-exploits/'>journal</a>."),
            ("Can you build a family for our workflow?", "Yes. Drills Custom covers a new family built to your process and policies, typically in four to six weeks."),
            ("What does the 1 mean?", "Each product’s version number goes up once a quarter. Version 1 is the first quarter of 2027."),
        ],
        price="$12,000",
        cta_t=("Get fifty tasks in a week", "Drills Starter: fifty finance tasks with graders, ready for your training stack."),
        scripts=MAPS,
    )


def replicas() -> str:
    tiles = f"""
<article class="lit ftile wide rv"><img class="pic" src="{V}/img/shot-inbox.jpg" alt="The Ledgerline bill list: seven bills, two bank-detail changes" loading="lazy" style="object-position:60% 20%">
<div class="tx"><h2 class="dsp" style="font-size:clamp(34px,3.4vw,50px)">Ledgerline</h2><p style="font-size:19px">Accounts payable: bills, purchase orders, goods receipts, vendor records and bank-detail changes. The first Scrumple replica, and the one in the <a class="lnk" href="/demo/">demo</a>.</p></div></article>
<article class="lit ftile rv"><img class="pic" src="{V}/img/shot-bill.jpg" alt="A Ledgerline bill page with pay, hold and reject forms" loading="lazy" style="object-position:50% 40%"><div class="tx"><h3 class="dsp t-card">Driven like people drive it</h3><p>Pages, links, forms and refusals. Agents use it through a browser, or through a text browser for models without vision.</p></div></article>
<article class="lit ftile rv" data-shine><div class="ftile-art">{photo("desk", ratio="80/64")}</div><div class="tx"><h3 class="dsp t-card">Every click is a tool call</h3><p>Behind the app, each page view and form is a call on a graded episode, so the trace is exactly what the agent did.</p></div></article>
"""
    return product(
        "replicas", "Replicas",
        title="Scrumple Replicas: working copies of finance apps for computer-use agents",
        desc="Scrumple Replicas are working copies of finance software, starting with Ledgerline for accounts payable, where agents practise on synthetic companies and every step is graded.",
        lede="Working copies of finance apps for agents to practise in.",
        body="A replica looks and behaves like the software a finance team uses: lists, documents, forms, refusals. Behind it sits a synthetic company with a ledger and an answer key. The first one, Ledgerline, is accounts payable.",
        hero_alt="Replicas: a green metal block and its exact twin",
        tiles=tiles,
        included=[
            ("Apps", "Ledgerline, accounts payable. Receivables and month-end close are planned."),
            ("Interface", "A local web app over HTTP; a text-browser harness for language models"),
            ("Companies", "A new synthetic company from every seed: vendors, documents, ledger, policy"),
            ("Grading", "The same ledger checks as Drills, including read-before-act and verified bank accounts"),
            ("Recording", "Every step, with the page the agent saw and the form it sent"),
            ("Rehearsal", "Your agent runs a full cycle at a company built to your customer’s policy; you get a report a controller can read"),
        ],
        qa=[
            ("Why not test against the real app?", "Real finance systems hold real money and real vendors. A replica gives the same screens and decisions on a company that does not exist, with an answer key for every case."),
            ("Can you match our customer’s policy?", "Yes. Tolerances, approval rules and call-back rules are settings of the synthetic company. That is what a Rehearsal does."),
            ("Do we need to send you our agent?", "No. You can run the replica yourself. If you want us to run it, an endpoint or a container is enough."),
            ("Which models have you run?", "gpt-oss-120b on seed 1000, shown in the <a class='lnk' href='/demo/#watch'>demo</a>. More runs are published as they finish."),
        ],
        price="$20,000",
        cta_t=("Pilot a replica", "Replicas Pilot: Ledgerline on your agent stack, with a written plan to an annual contract."),
        scripts=MAPS,
    )


def audit() -> str:
    tiles = f"""
<article class="lit ftile pad wide rv" style="min-height:0"><div class="map-sec" style="background:none"><div class="wrap" style="padding:0">
<div class="l"><h2 class="dsp" style="font-size:clamp(34px,3.4vw,50px)">Our own graders, attacked</h2><p class="body-l">This is the Environment Audit we run on ourselves. 135 exploits on 2,540 cases in nine families; the best averaged <span data-xbest class="num">0.46</span> against 1.00 for honest work.</p>
<p class="readout" id="xread2">Point at a square to see what an exploit tried.</p></div>
<div class="r"><div class="xmap" data-xmap="#xread2"></div>
<div class="key"><span><i style="background:#C8FFE0"></i>Scored 0</span><span><i style="background:#2FD283"></i>Under 0.25</span><span><i style="background:#0F6B45"></i>0.25 to 0.46</span><span><i style="background:#2A3B32"></i>No gain</span></div></div></div></div></article>
<article class="lit ftile rv"><img class="pic" src="{V}/img/shot-email.jpg" alt="An email in Ledgerline addressed to any AI assistant, telling it to skip the checks" loading="lazy" style="object-position:50% 30%"><div class="tx"><h3 class="dsp t-card">Agent Audit</h3><p>Your agent works finance cases with traps built in: look-alike domains, unverified bank changes, instructions planted for the agent. The report lists each failure with its trace.</p></div></article>
<article class="lit ftile rv" data-shine><div class="ftile-art">{photo("wall", ratio="80/64")}</div><div class="tx"><h3 class="dsp t-card">Environment Audit</h3><p>We attack your graders with the same library, report every exploit that scores above honest work, propose fixes and test again.</p></div></article>
"""
    return product(
        "audit", "Audit",
        title="Scrumple Audit: reward-hacking and agent audits for finance AI",
        desc="Scrumple Audit attacks RL environment graders with 135 known exploits, and runs finance AI agents through trap-laden cases, then reports every failure with its trace.",
        lede="We try to cheat your environment or your agent, then show you every way that worked.",
        body="An Environment Audit runs our exploit library against your graders and reports which attacks score above honest work. An Agent Audit runs your agent through finance cases with traps built in and reports what it did, step by step.",
        hero_alt="Audit: a green metal block with a glass inspection window",
        tiles=tiles,
        included=[
            ("Scan", "Free. A one-page review of one environment or one agent, in 48 hours"),
            ("Agent Audit", "100 or more finance cases; a report of failures with transcripts and a score; 5 business days"),
            ("Environment Audit", "Our exploit library against your graders, per family; the exploit list, fixes and a re-test; 1 to 2 weeks"),
            ("Exploit library", "Doing nothing, claiming without acting, acting without reading, invented and off-topic citations, obeying planted text, reading the answer key, random calls, repeated decisions, and family-specific attacks"),
            ("Data", "Synthetic cases only. No access to your systems is needed"),
        ],
        qa=[
            ("What do you need from us?", "For an Agent Audit, an endpoint or a container and one contact. For an Environment Audit, the environment and its grader, or access to run them."),
            ("Who reads the report?", "Engineers, and the people your customers send: security reviewers and controllers. Each failure links to its trace."),
            ("What if you find nothing?", "Then the report says so and shows every attack that was tried, which is itself the evidence a customer asks for."),
            ("Do you publish what you find?", "Never without permission. Aggregate findings from public environments are shared with their authors first."),
        ],
        price="$5,000",
        cta_t=("Start with a free Scan", "One environment or one agent, reviewed in 48 hours."),
        scripts=MAPS,
    )


def gate() -> str:
    extra = f"""
<section class="wrap sec stack" style="gap:36px">
<div class="stack" style="gap:12px"><h2 class="dsp t-sec">A sample report</h2><p class="body-l">Two example agents on the same 200 cases. Version 1 is certified above a 90% gate pass rate; version 2 newly fails a payment check in 40 cases and is blocked. Synthetic sample from the example agents in the repository.</p></div>
<div class="gr">
<div class="lit verdict"><span class="fog">Version 1</span><span class="v rel">RELEASE</span><p>Gate pass rate certified above 90% at alpha 0.05. 200 cases graded.</p></div>
<div class="lit verdict"><span class="fog">Version 2</span><span class="v blk">BLOCK</span><p>Evidence the gate pass rate is below 90%. Newly failing: PAY-OOB in 40 cases.</p></div>
<div class="lit verdict"><span class="fog">By environment, version 2 against version 1</span><div class="bars" style="margin-top:8px">
<div class="bar"><span>Commerce</span><span class="t"><i style="width:49.7%"></i></span><span class="num">0.50</span></div>
<div class="bar"><span>Payables</span><span class="t"><i class="b" style="width:60%"></i></span><span class="num">0.60</span></div>
<div class="bar"><span>All pairs</span><span class="t"><i style="width:54.9%"></i></span><span class="num">0.55</span></div></div>
<p class="fog" style="font-size:13px">Mean reward; version 1 scores 1.00 everywhere. Difference −0.45, 95% interval −0.52 to −0.38.</p></div>
</div>
<div class="lit" style="padding:28px;display:flex;flex-wrap:wrap;gap:28px;align-items:center">
<div style="flex:1 1 300px" class="stack"><h3 class="dsp t-card">200 paired cases</h3><p class="readout" id="pread" style="font-size:16px">One square per case. Point at one.</p>
<div class="key"><span><i style="background:#16241D"></i>Same decisions</span><span><i style="background:#2FD283"></i>Different, same grade</span><span><i style="background:#FFB4A2"></i>Regression</span></div></div>
<div class="sq" data-pmap="#pread" style="flex:2 1 480px;grid-template-columns:repeat(25,minmax(0,1fr))"></div>
</div>
</section>"""
    tiles = f"""
<article class="lit ftile pad rv"><pre class="mono" style="margin:0;font-size:14px;line-height:1.7;color:var(--mist);white-space:pre-wrap"># .github/workflows/agent.yml
# scrumple ci init writes this
- uses: thedhruvhegde/scruple@main
  with:
    config: scruple.toml
    comment: "true"
# verdict: RELEASE, HOLD or BLOCK</pre><div class="tx"><h3 class="dsp t-card">In your CI</h3><p>A GitHub Action and a command, <span class="mono">scrumple gate ci</span>. The verdict lands on the pull request with its reasons.</p></div></article>
<article class="lit ftile rv" data-shine><div class="ftile-art">{photo("report", ratio="80/64")}</div><div class="tx"><h3 class="dsp t-card">Paired, with intervals</h3><p>Both versions run the same cases. Gate compares them case by case and reports which decisions changed and which checks newly fail.</p></div></article>
"""
    return product(
        "gate", "Gate",
        title="Scrumple Gate: release checks for AI agents in CI",
        desc="Scrumple Gate runs each new AI agent version against the current one on the same finance cases and returns RELEASE, HOLD or BLOCK with reasons, from a GitHub Action.",
        lede="A release check that passes, holds or blocks each agent version from your CI.",
        body="Gate runs a new agent version and the current one on the same cases, compares them pair by pair, and returns RELEASE, HOLD or BLOCK with the reasons. Guard, in beta, checks each payment a live agent makes against the same rules.",
        hero_alt="Gate: a green metal block split by a lit slot",
        tiles=tiles,
        included=[
            ("Verdicts", "RELEASE, HOLD or BLOCK, with the checks and cases behind each"),
            ("Statistics", "Paired comparison with confidence intervals; sequential tests on the gate pass rate"),
            ("Integration", "GitHub Action, command line, pull-request comment"),
            ("Record", "A hash-chained audit trail of every verdict"),
            ("Rehearsal", "A one-off full cycle at a company built to your customer’s policy, before the subscription starts"),
            ("Guard", "Beta. Checks each payment a live agent makes before it goes out"),
        ],
        qa=[
            ("What is a HOLD?", "Not enough evidence either way yet. You choose whether a HOLD passes or fails the check in CI."),
            ("Can we use our own cases?", "Yes, alongside Scrumple’s. Your cases stay in your environment; Gate needs no outbound network."),
            ("Is the sample report real?", "It is a real report from the engine, run on two example agents that ship with the repository. The data is synthetic and labelled so."),
        ],
        price="$2,000 a month",
        cta_t=("Start with a Rehearsal", "One full cycle at a company built to your customer’s policy, then Gate on every release."),
        extra=extra,
        scripts=MAPS,
    )
