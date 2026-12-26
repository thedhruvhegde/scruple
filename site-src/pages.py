"""Pricing, company, trust pages and 404."""

from __future__ import annotations

import offers
from home import TOPICS
from layout import ADDRESS, EMAIL, GITHUB, SITE, btn, contact_form, facts, faq, intro, page, sec


def pricing() -> str:
    q, faq_ld = faq([
        ("How do we pay?", "Half on signing and half on delivery, by invoice."),
        ("Are these final prices?", "They are starting prices for the scope described. Each quote is fixed before work starts."),
        ("Do you need our data?", "No. Every case is synthetic. We set up your customers’ policies inside the simulated company."),
        ("What happens after a pilot?", "Every pilot has written success criteria and a price for the annual contract that follows, agreed before it starts."),
    ])
    tables = "".join(sec(n, offers.table(k), sid=k + "-prices", lede=d + ".", inset=i % 2 == 1) for i, (k, n, d) in enumerate(offers.GROUPS))
    packs = [("Train", "Drills and Replicas, with an Audit of everything we deliver.", "AI labs and environment vendors"), ("Ship", "Agent Audit, then Gate on every release.", "Teams shipping finance agents"),
             ("Any two", "Any two products, 15% off the second.", "Buyers who want a combination"), ("Complete", "All four, and a Studio sprint each quarter.", "Large accounts")]
    rows = "".join(f'<tr><th scope="row">{a}</th><td>{b}</td><td>{c}</td></tr>' for a, b, c in packs)
    scan = facts([("Price", offers.price("scan")), ("Turnaround", "48 hours"), ("You get", offers.OFFERS["scan"][2]), ("We need", "An endpoint, a container, or a model and a prompt. For an environment, access to run it and its grader."),
                  ("Not included", "Fixes, a re-test, or a view on live systems")], "The free Scan")
    body = (intro("Pricing", "Fixed scope and fixed price, agreed before we start. Only the Scan is free.", btn("Ask for a Scan", "/company/#contact", True) + btn("See all prices", "#audit-prices"), scan)
            + tables + sec("Packages", f'<div class="tw"><table><thead><tr><th scope="col">Package</th><th scope="col">What is in it</th><th scope="col">Who buys it</th></tr></thead><tbody>{rows}</tbody></table></div>', sid="packages", inset=True, lede="Mix any products. These are the usual pairs.")
            + sec("Questions", q, sid="faq"))
    cat = {"@context": "https://schema.org", "@type": "OfferCatalog", "name": "Scrumple pricing", "url": SITE + "/pricing/", "itemListElement": offers.ld()}
    return page("Pricing: audits, release checks, tasks and replicas – Scrumple",
                "Every Scrumple price: a free one-page Scan in 48 hours, Agent Audit from $5,000, Environment Audit $7,500 per family, Drills, Replicas and Gate.",
                "/pricing/", body, active="/pricing/", name="Pricing", extra_ld=[faq_ld, cat])


def company() -> str:
    how = """<div class="two-up"><div class="stack"><h3>The ledger over the claim</h3><p>We check an agent’s account of its work against the postings and the trace. Each figure on this site has <a href="/research/#claims">a source file and stated limits</a>.</p>
<h3>Attack it first</h3><p>We attack every grader before it ships, and publish what got through next to what did not.</p></div>
<div class="stack"><h3>Plain labels</h3><p>Synthetic results say so. Products in beta say so. Plans are called plans.</p><h3>Corrections</h3><p>If something here is wrong, write to the address below. Changes to the product are listed in the <a href="/changelog/">changelog</a>.</p></div></div>"""
    who = f"""<div class="stack"><p><b><a href="/people/dhruv-hegde/">Dhruv Hegde</a></b>, founder. Computer Science and Mathematics, University of Michigan.</p>
<p>Dhruv made the engine, the task families, the replicas, the release gate and Guard, and wrote the papers behind them. You work with him directly, from the first Scan to the final report.</p>
<p class="cap">University of Michigan is Dhruv’s affiliation. It does not mean the university endorses Scrumple.</p>
<p><a href="{GITHUB}">GitHub</a> · <a href="/research/">Papers</a> · <a href="/deck/">Investor deck</a></p>
<h3>The name</h3><p>To scrumple is a British word for crumpling paper. It suits a company whose test cases are invoices, receipts and emails.</p></div>""".replace("with him directly", "with the founder directly")
    contact = f"""<div class="two-up"><div class="stack">{ADDRESS}{facts([("Good for", "A Scan, a quote, a pilot, a partnership or a security questionnaire"), ("Who reads it", "Dhruv Hegde, the founder"), ("What comes back", "A scope and a fixed price, or an answer"), ("Free Scan", "One page on one agent or environment, 48 hours")])}</div>{contact_form(TOPICS)}</div>"""
    body = (intro("What Scrumple is", "Scrumple is a software company. It makes training tasks, working copies of finance apps, audits and release checks for AI agents that handle company money.", btn("Contact us", "#contact", True) + btn("See the case", "/#case"))
            + sec("What we do", '<div class="stack"><p>Agents are starting to pay vendors, apply cash and close books. Before one does that for a real company, someone has to know what it does when a delivery is short, an email lies or a bank account changes. We make those cases, run the agent through them and grade the result from the ledger.</p></div>')
            + sec("How we work", how, inset=True) + sec("Who makes it", who, sid="team") + sec("Contact", contact, sid="contact", inset=True))
    about = {"@context": "https://schema.org", "@type": "AboutPage", "name": "About Scrumple", "url": SITE + "/company/", "about": {"@id": SITE + "/#org"}}
    return page("About Scrumple: the company, the founder and contact – Scrumple",
                "Scrumple makes audits, release checks, training tasks and finance app replicas for AI agents that handle money. Founded by Dhruv Hegde. Contact details inside.",
                "/company/", body, active="/company/", name="Company", extra_ld=[about])


def prose_page(path: str, title: str, h1: str, lede: str, desc: str, html: str, active: str = "") -> str:
    body = f"""<article class="wrap"><header class="ahead"><h1>{h1}</h1><p class="lede">{lede}</p></header><div class="prose end">{html}</div></article>"""
    return page(title, desc, path, body, active=active, name=h1)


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
    return prose_page("/security/", "Security: data handling, audit trail and evidence – Scrumple", "Security",
                      "Your data stays where you put it. Every result can be checked.",
                      "How Scrumple handles customer data: synthetic cases first, deployment in your environment, a hash-chained audit trail and evidence a bank can verify.",
                      html)


def privacy() -> str:
    html = f"""
<p class="meta">Last updated 21 December 2026.</p>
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
    return prose_page("/privacy/", "Privacy notice – Scrumple", "Privacy", "Short, because this site collects very little.",
                      "Scrumple's website sets no cookies, runs no analytics and makes no third-party requests. The demo runs entirely in your browser.", html)


def terms() -> str:
    html = f"""
<p class="meta">Last updated 21 December 2026.</p>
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
    return prose_page("/terms/", "Terms of use – Scrumple", "Terms", "Terms of use for this website. Plain and short.",
                      "Terms of use for the Scrumple website: customer agreements, website content, products in beta or planned, and how to reach us with questions.", html)


def not_found() -> str:
    body = intro("Page not found", "That page does not exist, or it moved. These are the usual destinations.", btn("Home", "/", True) + btn("Research", "/research/") + btn("Demo", "/demo/") + btn("Pricing", "/pricing/"))
    return page("Page not found – Scrumple", "This page does not exist.", "/404.html", body, meta='<meta name="robots" content="noindex">')


def redirect(to: str) -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Moved – Scrumple</title>
<link rel="canonical" href="https://www.scrumple.org{to}"><meta name="robots" content="noindex">
<meta http-equiv="refresh" content="0; url={to}"><style>body{{background:#F8FAF8;color:#172B25;font-family:system-ui,sans-serif;padding:40px}}a{{color:#125640}}</style></head>
<body><p>This page moved to <a href="{to}">{to}</a>.</p><script>location.replace({to!r}+location.hash)</script></body></html>
"""


__all__ = ["company", "not_found", "pricing", "privacy", "redirect", "security", "terms"]
