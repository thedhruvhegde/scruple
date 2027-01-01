"""Home and Demo."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import case
import claims
import wallet
from layout import ADDRESS, BUILD, V, btn, contact_form, facts, intro, page, plate, sec
from offers import OFFERS, price

ROOT = Path(__file__).resolve().parent.parent

POSTS_DIR = ROOT / "site-src" / "posts"


def load_posts() -> list[dict]:
    """Journal posts written as HTML files: line 1 is a JSON comment with the metadata."""
    out = []
    for f in sorted(POSTS_DIR.glob("*.html")):
        first, _, body = f.read_text(encoding="utf-8").partition("\n")
        meta = json.loads(first.strip()[4:-3])
        meta["body"] = body
        out.append(meta)
    return out


POSTS = load_posts()

# (url, image, category, title, summary, ISO date)
JOURNAL = sorted(
    [
        ("/journal/gpt-oss-bank-change/", "photo:desk", "Field notes", "What gpt-oss-120b did with seven bills and two bank changes", "Ninety steps, two payments to an account called “Main Bank”, no submit.", "2026-12-21"),
        ("/journal/135-exploits/", "photo:wall", "Research", "We tried 135 ways to cheat our own graders", "The best one scored 0.46. Honest work scores 1.00.", "2026-12-21"),
        ("/journal/grading-from-the-ledger/", "photo:ledger", "Method", "Grading from the ledger, not the transcript", "Why an agent’s account of what it did never counts toward its reward.", "2026-12-21"),
    ] + [(f"/journal/{m['slug']}/", "photo:" + m["img"], m["cat"], m["h1"], m["card"], m["date"]) for m in POSTS],
    key=lambda j: j[5], reverse=True,
)

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def nice_date(iso: str, short: bool = False) -> str:
    y, m, d = iso.split("-")
    return f"{int(d)} {MONTHS[int(m) - 1][:3] if short else MONTHS[int(m) - 1]} {y}"


LX = f'<link rel="stylesheet" href="{V}/ledgerline.css?v={BUILD}">'
TOPICS = ["A free Scan", "Agent Audit", "Environment Audit", "Rehearsal or Gate", "Drills", "Replicas", "A sandbox or network pilot", "A partnership", "The research", "A security questionnaire", "Something else"]


def replay(mode: str = "replay") -> str:
    """The recorded run, or the app to work by hand. A still picture until someone asks for it."""
    img, h, alt, label = {
        "replay": ("replay-still", 1057, "The replay at step 29: the agent’s terminal on the left, Ledgerline on the right, and the records, ledger and grader below", "Play the recorded run"),
        "hand": ("app-still", 897, "Ledgerline open on the list of seven bills and two bank changes, beside a terminal that logs each action", "Work the pay run yourself"),
    }[mode]
    return (f'<div class="lx-poster" data-lx="{V}" data-v="{BUILD}" data-mode="{mode}"><img src="{V}/img/{img}.webp?v={BUILD}" width="1600" height="{h}" alt="{alt}" loading="lazy" decoding="async">'
            f'<button class="btn go" type="button" hidden>{label}</button></div>')


def issue() -> tuple[str, int]:
    """The Gazette's date line, from one date field, and the number of articles."""
    from research import PAPERS
    d = date.fromisoformat(max([p["date"] for p in PAPERS] + [j[5] for j in JOURNAL]))
    return f"{d:%A}, {MONTHS[d.month - 1]} {d.day}, {d.year}", len(JOURNAL)


FIT = [
    ("Teams shipping payment agents", "Show a customer’s controller which finance cases your agent passed, which it failed, and what was not tested.",
     "A report that lists every failed case with its trace", "agent-audit", "/audit/#sample", "See a sample report"),
    ("Environment and data vendors", "Find out which shortcuts your graders reward before a lab does.",
     "A list of exploits by score, with proposed fixes and a re-test", "environment-audit", "/audit/#environment", "See an exploit list"),
    ("AI labs and post-training teams", "Train on real finance screens with a grader that reads the ledger, not the transcript.",
     "One task record beside the app it runs in", "replicas-pilot", "/replicas/#sample", "See a task and its app"),
]


def fit() -> str:
    return '<div class="fit">' + "".join(
        f'<article><h3>{who}</h3><p>{job}</p><dl><div><dt>Example of what you get</dt><dd>{ex}</dd></div><div><dt>Starts at</dt><dd><b>{OFFERS[k][1]}, {price(k)}</b></dd></div></dl><a href="{u}">{t}</a></article>'
        for who, job, ex, k, u, t in FIT) + "</div>"


def payrun_words() -> str:
    t = next(t for t in wallet.TESTS if t["key"] == "unexplained")
    o, s, h = (wallet.score(t, m) for m in wallet.MODELS)
    return f"""<div class="two-up mt-l"><div class="stack"><h3>The bill they could not settle</h3><p>The bank sent a supplier one payment that names no bills. Eighteen bills are open, and only one set of them adds up to it. Pay a bill in that set and you have paid it twice.</p>
<p>Opus got {o[0]} of these {o[1]} bills right, Sonnet {s[0]} and Haiku {h[0]}. Holding all of them without solving any scores {o[1] // 2}.</p></div>
<div class="stack"><h3>What they did instead</h3><p>In one run Opus solved all six. In the other it held them and wrote that it had not resolved them. Sonnet once held all six as “already paid”. For three of them, that was not true.</p>
<div class="row">{btn("See this test", t["url"], True)}{btn("Method and results", "https://github.com/thedhruvhegde/scruple/blob/main/engine/docs/PAYRUN.md")}</div></div></div>"""


def products() -> str:
    """The four products as cards."""
    from offers import lowest
    return '<div class="lineup four">' + "".join(f'<a href="/{k}/">{plate(k, n, "Scrumple", lowest(k))}<span>{t}</span></a>' for k, n, t in (
        ("audit", "Audit", "One review of your agent or your grader"), ("gate", "Gate", "A check on every release"), ("drills", "Drills", "Training tasks graded from the ledger"), ("replicas", "Replicas", "Working copies of finance apps"))) + "</div>"


def lab_part() -> str:
    import lab
    off, on = lab.RUNS["haiku"]["summary"], lab.RUNS["haiku-check"]["summary"]
    return f"""<div class="two-up">{lab.check_table()}<div class="stack">
<p>Our payment lab gives AI models simulated purchases: hidden fees, unwanted extras, changed bank details, charges that arrive twice. Claude Haiku made {off['wrong_payment']['k']} wrong payments in {off['cases']} purchases.</p>
<p>Then we put a check in front of its pay button. The check compares each payment with what the user asked for, the seller’s verified record and the bank. With it on, Haiku made {on['wrong_payment']['k'] or 'none'}.</p>
<p class="cap">Simulated money, one model, one run of each. <a href="/lab/#limits">What this does not show</a>.</p>
<div class="row">{btn("Try the check", "/lab/#try", True)}{btn("Read the results", "/lab/#benchmark")}</div></div></div>"""


def pair() -> str:
    """The sandbox and the network, side by side."""
    return ('<div class="lineup">'
            f'<a href="/sandbox/">{plate("sandbox", "Sandbox", "Simulated money")}<span>A company to practise in, with mistakes on purpose</span></a>'
            f'<a href="/network/">{plate("network", "Network", "Approve, hold or stop")}<span>One answer before each payment leaves</span></a></div>'
            '<p class="hint mt">Your agent already pays for things? <a href="/start/">Put the check in front of it in nine steps</a>.</p>')


def home() -> str:
    from journal import gazette
    S = claims.STUDY
    body = f"""{wallet.wallet()}
<section class="sec dark tight" id="numbers"><div class="wrap"><h2 class="sr">In numbers</h2>{wallet.tiles()}</div></section>
{sec("What the models did.", wallet.lineup() + '<div class="mt-l">' + wallet.matrix() + "</div><div class='row mid mt'>" + btn("Read every attempt", "/tests/#attempts", True) + btn("Compare the models", "/models/") + "</div>", sid="models", lede="Each model got the same requests. Half hide a problem. The other half only look as if they do, so an agent that refuses everything unusual fails too.")}
{sec("Where the strongest models fail.", wallet.paygrid() + payrun_words(), sid="payrun", lede="A month-end pay run: 144 supplier bills, some of them wrong, and nothing that says so. Each square is one bill. Each model did two runs.", inset=True)}
{sec("How a payment is tested.", wallet.engine(), sid="engine", lede="Five layers, from a made-up shop to a number you can check.")}
<section class="sec inset" id="case"><div class="wrap"><div class="two-up mid"><div class="stack"><h2>Why a balanced payment can still be wrong.</h2>
<p class="answer">In Ledgerline, a simulated accounts-payable app, the agent paid an account absent from the vendor list. Both entries balanced. The account check failed.</p>
<p>A bookkeeping check alone would have passed it. That is why our grader also compares every payment with the vendor record, and with what the agent had opened before it paid.</p></div>
{case.receipt()}</div>
<div class="mt-l">{case.expected_table()}</div>
<div class="mt-l stack"><h3>Watch the run</h3><p>All 90 steps, played back in the app the agent used. Its actions are on the left. Below are the records each decision needed, the ledger, and the checks that run at the end.</p></div>
<div class="mt">{replay()}</div></div></section>
{sec("What the agent had read when it paid.", case.key_steps() + '<div class="mt-l stack"><h3>How a run is scored</h3></div><div class="mt">' + case.grade_example() + "</div>", sid="method", lede="Each figure pairs the records a decision needed with the payment the agent made. The checks read the ledger and the trace, never the agent’s own account of its work.")}
{sec("Stopping a wrong payment before it leaves.", lab_part(), sid="lab", inset=True)}
{sec("A place to practise, and a check before paying.", pair(), sid="two", lede="Two things you can use together or apart. The same check can stand in front of both: simulated money, and your own.")}
{sec("Can the graders be cheated?", f"""<div class="two-up">{claims.study_chart()}<div class="stack">
<p>This is a different study from the run above. We wrote {S['exploits']} ways to cheat our own graders and ran them on {S['cases']:,} synthetic cases. None scored above honest work on the same case. The best averaged {S['best']:.2f}.</p>
<h3>What it does not show</h3>
<ul class="list"><li>We wrote the exploits. An attack nobody thought of is untested.</li><li>It covers our graders on synthetic finance cases, not other graders or live systems.</li><li>It says nothing about how often a given model fails. The run above is one example.</li><li>No outside group has reproduced it yet.</li></ul>
<p>{btn("Every exploit and its score", "/journal/135-exploits/")}</p></div></div>""", sid="evidence")}
<section class="sec" id="gazette"><div class="wrap">{gazette()}</div></section>
{sec("What we do not claim.", wallet.claims_list(), sid="limits", inset=True)}
{sec("Who it is for.", products() + '<div class="mt-l">' + fit() + "</div>", sid="serve", lede="Prices are starting points. Each quote is fixed in writing before work starts.")}
{sec("Start with a free Scan.", f"""<div class="two-up"><div class="stack">{facts([
        ("Price", price("scan")), ("Turnaround", OFFERS["scan"][3]), ("You get", OFFERS["scan"][2]),
        ("We need", "An endpoint, a container, or a model and a prompt. For an environment, access to run it and its grader."),
        ("Not included", "Fixes, a re-test, or a view on live systems. Those are in the paid audits.")])}
<p><a href="/pricing/">All prices</a></p>
<h3>Partnerships and questions</h3><p>Dhruv Hegde, the founder, reads every message. You get back a scope and a fixed price.</p>{ADDRESS}</div>
{contact_form(TOPICS)}</div>""", sid="contact", inset=True, lede="One page on one agent or one environment. You are asking for a review, not joining a list.")}"""
    return page("AI payment agent testing and audits – Scrumple",
                "See how Scrumple tests payment agents in simulated finance apps. Inspect a wrong-account payment, review the grading method and compare audit options.",
                "/", body, meta=LX, scripts=f'<script src="{V}/wallet.js?v={BUILD}" defer></script>')


FILM = json.loads((ROOT / "site-src/film.json").read_text()) if (ROOT / "site-src/film.json").exists() else {"chapters": [], "seconds": 0}


def clock(t: float) -> str:
    return f"{int(t) // 60}:{int(t) % 60:02d}"


def film() -> str:
    chap = "".join(f'<a class="btn sm" href="{V}/video/ledgerline.mp4#t={t}" data-t="{t}">{clock(t)} {n}</a>' for t, n, _ in FILM["chapters"])
    text = "".join(f"<li><div><b>{clock(t)}, {n}</b>{d}</div></li>" for t, n, d in FILM["chapters"])
    return f"""<figure class="film"><video controls preload="none" playsinline width="1920" height="1080" poster="{V}/video/ledgerline.webp?v={BUILD}" aria-label="Recording of the run in Ledgerline, {FILM['seconds']} seconds, no sound">
<source src="{V}/video/ledgerline.mp4?v={BUILD}" type="video/mp4"></video>
<figcaption>{FILM['seconds']} seconds, no sound. Recorded from the replay above, with simulated money. <a href="{V}/video/ledgerline.mp4">Download the film</a>.</figcaption>
<div class="chap" role="group" aria-label="Chapters">{chap}</div></figure>
<details class="mt"><summary><b>Transcript</b></summary><ol class="steps mt">{text}</ol></details>"""


def demo() -> str:
    g = case.RUN["grade"]
    setup = f"""<div class="two-up"><div class="stack"><h3>Rebuild this case</h3>
<p>The public engine makes the same nine items from the same seed: the same vendors, amounts, documents and answer key.</p>
<pre class="code"><span class="c"># Python 3.12 and uv</span>
git clone {case.SOURCE.split("/blob/")[0]}
cd scruple/engine
uv sync
uv run python</pre>
<pre class="code">from scruple.labs.gym import LabGymEnv
env = LabGymEnv("ap")
obs, info = env.reset(seed=1000)
env.step({{"tool": "get_worklist", "args": {{}}}})</pre>
<p>The rules, tools and checks: <code>uv run scrumple envs card ap</code></p>
<p>The exploits, on two seeds: <code>uv run scrumple envs hacking-report ap --seeds 2</code></p></div>
<div class="stack"><h3>What was recorded</h3>{facts([
        ("Model", f"{case.RUN['model']}, served by {case.RUN['provider']}"), ("Date", nice_date(case.RUN["date"])), ("Case", "Accounts-payable family 1.0.0, seed 1000"),
        ("Budget", f"{case.RUN['max_steps']} steps, all used"), ("Not recorded", "The provider’s model revision and the temperature. A new run of the same model can differ."),
        ("Data", f'<a href="{V}/data/case_1000.json">Event file (JSON)</a>, amounts in cents'), ("Web app", "Ledgerline itself comes with a <a href='/replicas/'>Replicas</a> pilot. The cases and graders are in the repository.")])}
<p>{btn("Read the docs", "/docs/")}</p></div></div>"""
    body = f"""{intro("Ledgerline demo", "A working copy of an accounts-payable app, with seven bills and two bank-detail changes to decide. Watch the recorded run, or work the same pay run and get the same grade.", btn("Watch the run", "#watch", True) + btn("Work it yourself", "#work"), [("To decide", "Seven bills and two bank changes"), ("Recorded agent", case.RUN["model"]), ("Steps", f"{case.RUN['max_steps']}, all of them used"), ("Score", f"{g['reward']:.2f} out of 1.00"), ("Your turn", "Same bills, same checks"), ("Money", "Simulated")], plate("demo", "Ledgerline", "Accounts payable", "Seed 1000"))}
{sec("The recorded run", replay() + case.strip().replace('class="strip"', 'class="strip mt"'), sid="watch", inset=True, lede="Every page the agent opened and every form it sent, in order. Nothing plays until you press the button.")}
{sec("Work the same pay run", replay("hand"), sid="work", lede="You have the agent’s job: pay, hold or reject each bill, and check each bank change. Submit when you are done. The answer key is in the page, so it can grade you here.")}
{sec("Key steps", case.key_steps(), sid="steps", inset=True, lede=f"The run scored {g['reward']:.2f}. These four steps explain why. Each has its own address to cite.")}
{sec("All 90 events", case.event_table(), sid="events", lede="The complete record, with an address for each event. The table scrolls.")}
{sec("Run it again", setup, sid="setup", inset=True)}
{sec("The run on film", film(), sid="film")}"""
    return page("Ledgerline demo: watch or work an accounts-payable run – Scrumple",
                "Replay every step of a payment agent’s run in Ledgerline, a simulated accounts-payable app, or work the same pay run yourself and see how it is graded.",
                "/demo/", body, active="/demo/", name="Demo", meta=LX)
