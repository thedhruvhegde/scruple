"""Pricing, company, trust pages and 404."""

from __future__ import annotations

from schematics import scripts as cad_js, section
from layout import BUILD, photo, EMAIL, GITHUB, MARK, V, faq, page


def pricing() -> str:
    rows = [
        ("audit", "Audit", [
            ("Scan", "A one-page review of one environment or one agent.", "48 hours", "Free"),
            ("Agent Audit", "Your agent through 100 or more finance cases with traps built in. A report of failures with transcripts and a score.", "5 business days", "$5,000"),
            ("Environment Audit", "Our exploit library against your graders. The exploit list, fixes and a re-test.", "1 to 2 weeks", "$7,500 per family"),
        ]),
        ("drills", "Drills", [
            ("Drills Starter", "Fifty finance tasks with graders, ready for your training stack.", "1 week", "$12,000"),
            ("Drills Custom", "A new task family built to your workflow and policies.", "4 to 6 weeks", "$40,000 to $80,000"),
        ]),
        ("replicas", "Replicas", [
            ("Replicas Pilot", "Ledgerline on your agent stack, with written success criteria and a price for the annual contract that follows.", "3 weeks", "$20,000"),
            ("Replicas Custom", "A working copy of the finance app your agents need.", "6 to 10 weeks", "$60,000 to $250,000"),
        ]),
        ("gate", "Gate", [
            ("Rehearsal", "Your agent runs a full pay run, close or collections cycle at a company built to your customer’s policy. A report a controller can read.", "2 weeks", "$7,500"),
            ("Gate", "The same suite on every release, in CI, with verdicts and a history.", "Ongoing", "$2,000 per agent a month, billed yearly"),
            ("Guard", "Beta. Checks each payment a live agent makes before it goes out.", "Ongoing", "Ask us"),
        ]),
        ("studio", "Studio", [
            ("Studio sprint", "Two weeks of our time on your environment, replica or test suite.", "2 weeks", "$15,000"),
        ]),
    ]
    tables = "".join(
        f"""<section id="{k}" class="wrap two" style="padding-top:72px;padding-bottom:24px"><h2 class="dsp" style="font-size:clamp(32px,3vw,44px)">{n}</h2>
<div class="r"><div class="ll-tw"><table class="ptable"><thead><tr><th>Item</th><th>What you get</th><th>Time</th><th>Price</th></tr></thead><tbody>"""
        + "".join(f'<tr><td style="font-weight:600">{a}</td><td class="mist">{b}</td><td class="fog" style="white-space:nowrap">{c}</td><td class="p">{d}</td></tr>' for a, b, c, d in items)
        + "</tbody></table></div></div></section>"
        for k, n, items in rows
    )
    qa = [
        ("How do we pay?", "Half on signing and half on delivery, by invoice."),
        ("Are these final prices?", "They are starting prices for the scope described. Each quote is fixed before work starts."),
        ("Do you need our data?", "No. Every case is synthetic. We match your customers’ policies inside the simulated company, so there is no data-processing agreement to negotiate."),
        ("What happens after a pilot?", "Every pilot has written success criteria and a price for the annual contract that follows, agreed before it starts."),
    ]
    faq_html, faq_ld = faq(qa)
    body = f"""
<section class="wrap" style="padding-top:64px;padding-bottom:40px;display:flex;flex-direction:column;align-items:center;text-align:center;gap:16px">
<h1 class="dsp t-page">Pricing</h1>
<p class="body-l" style="max-width:36em">Fixed scope, fixed price, agreed before we start. Nothing is free except the Scan.</p>
<div class="row" style="justify-content:center"><a class="btn metal" href="/company/#contact">Ask for a Scan</a><a class="btn line" href="#packages">Packages</a></div>
</section>
<section class="tiles" aria-label="Where to start">
<div class="lit price"><span class="eyebrow"><i></i>Start here</span><b style="font-size:26px;font-weight:600">Scan</b><span class="amt">Free</span><span class="fog">One environment or one agent, reviewed in 48 hours, on one page.</span></div>
<div class="lit price"><span class="eyebrow"><i></i>Most teams buy this first</span><b style="font-size:26px;font-weight:600">Agent Audit</b><span class="amt">$5,000</span><span class="fog">Five business days. The report your customers’ security reviewers and controllers ask for.</span></div>
</section>
{tables}
<section id="packages" class="wrap sec stack" style="gap:36px">
<div class="stack" style="gap:12px"><h2 class="dsp t-sec">Packages</h2><p class="body-l">Mix any products. These are the usual pairs.</p></div>
<div class="pkg">
<div class="lit"><b>Train</b><span class="mist">Drills and Replicas, with an Audit of everything we deliver.</span><span class="fog">For AI labs and environment vendors.</span></div>
<div class="lit"><b>Ship</b><span class="mist">Agent Audit, then Gate on every release.</span><span class="fog">For startups shipping finance agents.</span></div>
<div class="lit"><b>Any Two</b><span class="mist">Any two products, 15% off the second.</span><span class="fog">For buyers who want a combination.</span></div>
<div class="lit"><b>Complete</b><span class="mist">All four, plus a Studio sprint each quarter.</span><span class="fog">For large accounts.</span></div>
</div></section>
<section class="band rule"><div class="wrap sec two"><h2 class="dsp t-sec">Questions</h2><div class="r">{faq_html}</div></div></section>
"""
    offers = {
        "@context": "https://schema.org", "@type": "OfferCatalog", "name": "Scrumple pricing",
        "itemListElement": [
            {"@type": "Offer", "name": a, "description": b, "price": d.replace("$", "").replace(",", "").split(" ")[0] if d.startswith("$") else "0", "priceCurrency": "USD"}
            for _, _, items in rows for a, b, c, d in items if d.startswith("$") or d == "Free"
        ],
    }
    return page("Pricing: audits, training tasks, replicas and release checks · Scrumple",
                "Scrumple prices: a free Scan, Agent Audit from $5,000, Environment Audit $7,500, Drills Starter $12,000, Replicas Pilot $20,000 and Gate at $2,000 per agent a month.",
                "/pricing/", body, active="/pricing/", extra_ld=[faq_ld, offers])


def company() -> str:
    body = f"""
<section class="wrap phero" style="align-items:center">
<div class="l"><p class="eyebrow"><i></i>About Scrumple</p><h1 class="dsp t-page">What Scrumple is</h1>
<p class="lede">Scrumple is a software company. It makes training tasks, working copies of finance apps, audits and release checks for AI agents that handle company money.</p>
<p class="body-l">Agents are starting to pay vendors, apply cash and close books. Before one does that for a real company, someone has to know what it does when an invoice is short, an email lies or a bank account changes. Scrumple builds the cases, runs the agent through them and grades the result from the ledger.</p></div>
<div class="lit" style="flex:0 1 560px;min-width:min(100%,320px);overflow:hidden;border-radius:16px">{photo("paper", ratio="4/3", eager=True)}</div>
</section>

<section class="band rule"><div class="wrap sec two">
<h2 class="dsp t-sec">How we work</h2>
<div class="r grid3" style="grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr))">
<div class="stack" style="gap:8px"><h3 style="font-size:21px;font-weight:600">The ledger over the claim</h3><p class="fog">An agent’s account of what it did is checked against the postings and the trace. Every figure on this site names the run behind it.</p></div>
<div class="stack" style="gap:8px"><h3 style="font-size:21px;font-weight:600">Attack it first</h3><p class="fog">Every grader is attacked before it ships, and what gets through is published next to what does not.</p></div>
<div class="stack" style="gap:8px"><h3 style="font-size:21px;font-weight:600">Labels that hold</h3><p class="fog">Synthetic results say so. Products in beta say so. Plans are called plans.</p></div>
</div></div></section>

{section("anatomy", "What we rehearse", "One agent payment, from the paperwork to the bank, with everything the grader reads along the way.")}

<section class="wrap sec two">
<h2 class="dsp t-sec">Who builds it</h2>
<div class="r stack" style="gap:18px;font-size:19px">
<p><b>Dhruv Hegde</b>, founder. Computer Science and Mathematics, University of Michigan.</p>
<p class="fog">Dhruv built the engine, the ledger-graded task families, the replicas, the release gate and Guard, and the paper behind them. You work with him directly, from the first Scan to the readout.</p>
<p><a class="lnk" href="mailto:{EMAIL}">{EMAIL}</a> · <a class="lnk" href="{GITHUB}">GitHub</a> · <a class="lnk" href="/paper/">Paper</a> · <a class="lnk" href="/deck/">Investor deck</a></p>
</div></section>

<section class="band rule"><div class="wrap sec two">
<h2 class="dsp t-sec">The name</h2>
<div class="r stack" style="gap:18px;font-size:19px;color:var(--mist)"><p>To scrumple is a British word for crumpling paper. It suits a company whose test cases are made of invoices, receipts and emails.</p>
<p class="fog">If you searched for the word and meant the dictionary, Scrumple the company is at scrumple.org.</p></div></div></section>

<section id="contact" class="wrap sec">
<div class="contact">
<div class="stack" style="gap:18px"><h2 class="dsp t-sec">Contact sales</h2><p class="body-l">For a Scan, pricing, a pilot or a security questionnaire. Every message is read by the founder.</p>
<p style="font-size:19px"><a class="lnk" href="mailto:{EMAIL}">{EMAIL}</a></p>
<p class="fog" style="font-size:15px">The form writes an email in your own mail app. Nothing is sent from this page and nothing is stored.</p></div>
<form class="form" id="cform">
<label class="field">Name<input name="name" autocomplete="name" required></label>
<label class="field">Work email<input name="email" type="email" autocomplete="email" required></label>
<label class="field">Company<input name="company" autocomplete="organization"></label>
<label class="field">Interested in<select name="topic"><option>A free Scan</option><option>Agent Audit</option><option>Environment Audit</option><option>Drills</option><option>Replicas</option><option>Gate or Rehearsal</option><option>Studio</option><option>Security questionnaire</option><option>Something else</option></select></label>
<label class="field full">What are you building?<textarea name="msg"></textarea></label>
<div class="full"><button class="btn metal" type="submit">Write the email</button></div>
</form>
</div></section>
"""
    script = f"""<script>
document.getElementById("cform").addEventListener("submit",function(e){{e.preventDefault();var f=new FormData(e.target);
var s="Scrumple: "+f.get("topic")+(f.get("company")?" for "+f.get("company"):"");
var b=f.get("msg")+"\\n\\n"+f.get("name")+"\\n"+f.get("email")+(f.get("company")?"\\n"+f.get("company"):"");
location.href="mailto:{EMAIL}?subject="+encodeURIComponent(s)+"&body="+encodeURIComponent(b);}});
</script>"""
    about = {"@context": "https://schema.org", "@type": "AboutPage", "name": "About Scrumple", "url": "https://www.scrumple.org/company/", "about": {"@id": "https://www.scrumple.org/#org"}}
    return page("About Scrumple: the company, the founder and how to reach us",
                "Scrumple is a software company that makes training tasks, finance app replicas, audits and release checks for AI agents that handle money. Founded by Dhruv Hegde.",
                "/company/", body, active="/company/", scripts=script + cad_js(V, BUILD), extra_ld=[about])


def prose_page(path: str, title: str, h1: str, lede: str, desc: str, html: str, active: str = "") -> str:
    body = f"""<section class="ahead wrap"><h1 class="dsp t-page">{h1}</h1><p class="lede">{lede}</p></section>
<section class="wrap" style="padding-bottom:128px"><div class="prose">{html}</div></section>"""
    return page(title, desc, path, body, active=active)


def security() -> str:
    html = f"""
<p>How Scrumple handles customer data, from a free Scan to a deployment in your environment. Each statement describes how the engine works today; where something is a process a person carries out, rather than code, we say so.</p>
<h2>Where it runs</h2>
<p>Scrumple is a Python service and command line. You choose where it runs, and the choice is written into the agreement before any data moves.</p>
<ul>
<li><b>Synthetic first.</b> Scans, audits, Drills and Replicas use synthetic cases only. No customer data is needed.</li>
<li><b>Inside your environment.</b> A Docker image or the Python package, in your VPC or on-premises. The release gate needs no outbound network.</li>
<li><b>On a Scrumple machine.</b> If you prefer, a machine we operate, holding only tokenised, redacted data.</li>
<li><b>Read-only.</b> Imports read your exports and never write back to a processor or network. Shadow mode scores decisions and acts on nothing.</li>
</ul>
<h2>Data handling</h2>
<ul>
<li><b>Card numbers</b> are tokenised with a keyed HMAC before storage. The case store refuses any record whose clear text still holds a valid card number.</li>
<li><b>Free text and personal data</b> are not stored. Emails, card numbers, IBANs, phone numbers, IP addresses, common address patterns and cued names are redacted on the way in.</li>
<li><b>Encryption.</b> Chosen fields are encrypted with AES-256-GCM, bound to their record and field. Removing a key makes its values unrecoverable.</li>
<li><b>No training.</b> Scrumple trains no models on your data and never combines it with another customer’s.</li>
<li><b>Retention.</b> Per-customer policies purge case data after a set number of days, and each purge is written to the audit trail.</li>
<li><b>End of a pilot.</b> Your data and keys are deleted and the deletion is confirmed in writing. This is a process step; backups expire on their own schedule, and the confirmation says when.</li>
</ul>
<h2>Audit trail and replay</h2>
<p>Every state change, from a rule’s registration to its approval, rollback or block, is an entry hashed with SHA-256 and chained to the one before. <code>scrumple audit verify</code> walks the chain and replays it against the stored decisions.</p>
<ul>
<li><b>Append-only.</b> Database triggers refuse edits and deletes on audit entries and decisions.</li>
<li><b>Per customer.</b> Each chain starts from its own genesis, so a chain copied elsewhere fails verification.</li>
<li><b>Anchored.</b> The chain head can be anchored with an RFC 3161 timestamp or a git commit, on demand.</li>
<li><b>Replayable.</b> Every random source takes a seed. The same candidate and configuration give the same scorecard bytes, decision hashes and audit head.</li>
</ul>
<pre>$ scrumple audit verify
integrity OK  20 entries, head f0296364b2c03143</pre>
<h2>Evidence packs for banks</h2>
<p>An evidence pack is the file a bank’s model-risk, third-party-risk and audit teams review before an agent touches customer money. Each bundle carries <code>verify.py</code>, one file that uses only the Python standard library and needs no network.</p>
<ul>
<li><b>Deterministic.</b> The same run and as-of date give a byte-identical pack, PDF and zip, checked across 72 seed and agent combinations.</li>
<li><b>Tamper-evident.</b> Flipping any single bit of the zip, or of any file in it, is detected.</li>
<li><b>Recomputed, not trusted.</b> The verifier recomputes every statistic from the scenario rows with its own code.</li>
<li><b>Mapped, not certified.</b> The control library maps evidence to 127 control objectives across 14 frameworks. Coverage is a share of evidence, not compliance.</li>
</ul>
<h2>Access and review</h2>
<ul>
<li><b>Authentication.</b> API keys stored only as salted scrypt hashes, or OIDC bearer tokens verified against your identity provider.</li>
<li><b>Roles.</b> Proposer, service, approver, risk admin and auditor. A route that declares no permission is closed by default.</li>
<li><b>Separation of duties.</b> No credential may both propose and approve. Activation needs a named human approver; a rule’s owner can never approve it.</li>
<li><b>Customer isolation.</b> Each customer has its own rules, decisions and audit chain. Another customer’s data answers as not found.</li>
<li><b>Security tests.</b> A written threat model covers each component. Every security fix ships with a test that fails on the old code, and the security suite runs on every change.</li>
<li><b>Dependencies.</b> Every release is scanned for known vulnerabilities and unsafe code, ships with a software bill of materials, and pins third-party build actions to exact versions.</li>
</ul>
<h2>What we claim, and what we do not</h2>
<p>Scrumple does not hold a SOC 2 report or an ISO 27001 certificate today. We keep a written policy set covering access control, change management, incident response, vendors, retention and continuity, and share it with the security questionnaire.</p>
<p>Nothing here states that Scrumple meets a particular regulation or card-network rule. Those obligations are agreed with each customer. A Guard protocol certificate records an independent test against our reading of a public specification; it is not a certification by any network or company.</p>
<p>Report a security issue or ask for the questionnaire: <a href="mailto:{EMAIL}">{EMAIL}</a>.</p>
"""
    return prose_page("/security/", "Security: data handling, audit trail and evidence · Scrumple", "Security",
                      "Your data stays where you put it. Every result can be checked.",
                      "How Scrumple handles customer data: synthetic cases first, deployment in your environment, tokenisation, a hash-chained audit trail and evidence packs a bank can verify.",
                      html)


def privacy() -> str:
    html = f"""
<p class="fog">Last updated 21 December 2026.</p>
<h2>What this site does not do</h2>
<ul>
<li><b>No cookies.</b> The site sets no cookies, for tracking or anything else.</li>
<li><b>No analytics or advertising.</b> There are no analytics, advertising or social-media scripts, and no tracking pixels.</li>
<li><b>No third-party requests.</b> Fonts, images, videos and scripts are served from this site. Your browser does not contact a font service or a content network to show these pages.</li>
</ul>
<h2>The demo</h2>
<p>The Ledgerline demo runs entirely in your browser. What you type into it is never sent anywhere and is gone when you leave the page.</p>
<h2>The contact form</h2>
<p>The form does not send anything. It writes an email in your own mail app, addressed to Scrumple, which you can read and change before you decide to send it. Nothing you type is stored by the site.</p>
<h2>Email you send us</h2>
<p>We use your message and address to reply and to follow up on what you asked about. We do not sell or share it. Ask us at any time to delete your correspondence, and we will.</p>
<h2>Hosting</h2>
<p>The site is hosted on GitHub Pages. GitHub may process technical data such as your IP address to deliver and secure the site, under GitHub’s own privacy statement.</p>
<h2>Customer data</h2>
<p>Data a customer shares with us for an audit or a pilot is not covered by this notice. It is governed by the customer agreement; see <a href="/security/">Security</a>.</p>
<p>Questions: <a href="mailto:{EMAIL}">{EMAIL}</a>.</p>
"""
    return prose_page("/privacy/", "Privacy notice · Scrumple", "Privacy", "Short, because this site collects very little.",
                      "Scrumple's website sets no cookies, runs no analytics and makes no third-party requests. The demo runs entirely in your browser.", html)


def terms() -> str:
    html = f"""
<p class="fog">Last updated 21 December 2026.</p>
<h2>Customer agreements</h2>
<p>Commercial terms for Scrumple’s products and services, including price, scope, data handling, confidentiality and liability, are set in each customer agreement. Nothing on this website is an offer that forms a contract on its own. Prices on the pricing page are starting prices and may change.</p>
<h2>Website content</h2>
<p>The content of this website is provided as is, for information. We work to keep it accurate, and results are labelled with their source and whether the data is synthetic, but we make no warranty that it is complete, current or fit for a particular purpose. It is not legal, financial, compliance or card-network advice.</p>
<h2>Plans</h2>
<p>Products marked beta or planned are plans. They may change, and are not commitments.</p>
<h2>Names and code</h2>
<p>Scrumple, its name and its mark belong to Scrumple. The public code repository states its own licence position; nothing on this website grants a licence to it.</p>
<p>Questions: <a href="mailto:{EMAIL}">{EMAIL}</a>.</p>
"""
    return prose_page("/terms/", "Terms of use · Scrumple", "Terms", "Terms of use for this website. Plain and short.",
                      "Terms of use for the Scrumple website.", html)


def not_found() -> str:
    body = f"""<section class="wrap" style="min-height:70vh;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;gap:20px;padding-top:40px;padding-bottom:80px">
<svg viewBox="0 0 22 22" style="width:72px;height:72px" aria-hidden="true"><path fill="#16241D" d="M8 0h6v6H8zM16 0h6v6h-6zM0 16h6v6H0zM8 16h6v6H8z"/><path fill="#2FD283" d="M8 8h6v6H8z"/></svg>
<h1 class="dsp t-page">Not here</h1><p class="body-l">That page does not exist, or it moved when the site was rebuilt.</p>
<div class="row" style="justify-content:center"><a class="btn metal" href="/">Home</a><a class="btn line" href="/demo/">Try the demo</a></div></section>"""
    return page("Page not found · Scrumple", "This page does not exist.", "/404.html", body)


def redirect(to: str) -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Moved · Scrumple</title>
<link rel="canonical" href="https://www.scrumple.org{to}"><meta name="robots" content="noindex">
<meta http-equiv="refresh" content="0; url={to}"><style>body{{background:#040706;color:#EAF5EF;font-family:system-ui,sans-serif;padding:40px}}a{{color:#2FD283}}</style></head>
<body><p>This page moved to <a href="{to}">{to}</a>.</p><script>location.replace({to!r}+location.hash)</script></body></html>
"""


__all__ = ["company", "not_found", "pricing", "privacy", "redirect", "security", "terms", "MARK", "V"]
