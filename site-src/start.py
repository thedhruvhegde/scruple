"""The start page: engine/docs/pay/START.md in the site's own layout. Commands and times are read from that file, never typed here."""

from __future__ import annotations

import re
from html import escape
from pathlib import Path

import faults
from layout import GITHUB, SITE, btn, facts, intro, page, plate, sec, table

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "engine/docs/pay/START.md"
TITLE = "Start: put a check in front of your agent’s payments – Scrumple"
DESC = "Nine steps from nothing to a payment tool that is checked, tested and leaves a signed receipt. With measured machine times, and what the check does not protect."
_cut = re.split(r"^## (.+)\n", SOURCE.read_text(), flags=re.M)[1:]
PARTS = dict(zip(_cut[::2], _cut[1::2], strict=True))
NUMBERED = [h for h in PARTS if re.match(r"\d+\. ", h)]


def part(heading: str) -> str:
    """The Markdown under one heading. A heading that is gone stops the build."""
    if heading not in PARTS:
        raise SystemExit(f"start page: {SOURCE.name} has no heading '{heading}'")
    return PARTS[heading]


def section(n: int) -> str:
    """The Markdown of step n."""
    return part(next((h for h in NUMBERED if h.startswith(f"{n}. ")), f"{n}. …"))


def branch() -> str:
    """The branch that the install line in START.md uses. Links to the documents use it too."""
    if not (found := re.search(r"git\+https://github\.com/[\w/-]+@([\w./-]+)#", section(1))):
        raise SystemExit(f"start page: no install line with a branch in step 1 of {SOURCE.name}")
    return found[1]


def github(path: str) -> str:
    """A file of this repository on GitHub. One that does not exist stops the build."""
    if not (ROOT / path).is_file():
        raise SystemExit(f"link to a missing file: {path}")
    return f"{GITHUB}/blob/{branch()}/{path}"


def inline(text: str) -> str:
    """One line of Markdown: code, bold, links and curly quotes."""
    code = re.findall(r"`([^`]+)`", text)
    spans = iter(range(len(code)))
    text = re.sub(r"`[^`]+`", lambda _: f"\0{next(spans)}\0", text)
    text = re.sub(r'"([^"]+)"', r"“\1”", escape(text, quote=False)).replace("'", "’")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(
        r"\[([^]]+)\]\(([^)]+)\)",
        lambda m: (
            f'<a href="{m[2] if "://" in m[2] else github(str((SOURCE.parent / m[2]).resolve().relative_to(ROOT)))}">{m[1]}</a>'
        ),
        text,
    )
    return re.sub(
        r"\0(\d+)\0", lambda m: f"<code>{escape(code[int(m[1])], quote=False)}</code>", text
    )


def render(text: str) -> str:
    """The small part of Markdown that START.md uses."""

    def code(t: str) -> str:
        copy = (
            f'<button class="btn sm" type="button" data-copy="{escape(t.strip())}" hidden>Copy the command</button>'
            if t.startswith("pip install")
            else ""
        )  # too long to select on a phone
        return (
            '<pre class="code" style="white-space:pre-wrap;overflow-wrap:anywhere">'
            + re.sub(
                r"(?m)(?<!\S)#.*$", r'<span class="c">\g<0></span>', escape(t.rstrip(), quote=False)
            )
            + "</pre>"
            + copy
        )

    def block(t: str) -> str:
        lines = t.split("\n")
        if t.startswith("    "):
            return code(re.sub("(?m)^    ", "", t))
        if t.startswith("|"):
            head, _, *rows = ([inline(c.strip()) for c in r.strip("|").split("|")] for r in lines)
            return f"<div>{table(head, rows)}</div>"
        for mark, tag in ((r"- ", "ul"), (r"\d+\. ", "ol")):
            if all(re.match(mark, x) for x in lines):
                return (
                    f"<{tag}>"
                    + "".join(
                        f"<li><div>{inline(re.sub(f'^{mark}', '', x))}</div></li>" for x in lines
                    )
                    + f"</{tag}>"
                )
        return f"<p>{inline(t)}</p>"

    parts = re.split(r"^```\w*\n(.*?)^```$", text, flags=re.M | re.S)
    return "".join(
        code(p)
        if i % 2
        else "".join(block(b.strip("\n")) for b in re.split(r"\n\s*\n", p) if b.strip())
        for i, p in enumerate(parts)
    )


def prose(text: str) -> str:
    return f'<div class="prose">{render(text)}</div>'


def times() -> str:
    return re.sub(
        r'(<th scope="row">)(\d+)(\. .*?)(</th>)',
        r'\1<a href="#step-\2">\2\3</a>\4',
        prose(part("How long it takes")),
    )


def access() -> str:
    return (
        '<div class="prose">'
        + facts(
            [
                ("Where it is", f'In our <a href="{GITHUB}">public repository</a>. No sign-up'),
                (
                    "Licence",
                    "None chosen yet. Reading the code gives you no right to ship it in something of yours",
                ),
                (
                    "Installing",
                    "From git. It is not on a package index, and will not be before it has a licence",
                ),
                (
                    "Version",
                    f"The branch <code>{branch()}</code>. It is new and still changes, so write down the commit you tried",
                ),
                (
                    "The command",
                    'It is called <code>scrumple</code>. So is the command of the full engine on our <a href="/docs/">docs page</a>, which is a separate program. Keep them in separate environments',
                ),
                ("In a product", "Ask about a pilot first. We agree the terms in writing"),
                (
                    "Real money",
                    "We have tried it with a pretend provider only. Begin with a sandbox account at yours",
                ),
            ]
        )
        + f"<p>{btn('Ask about a pilot', '/company/#contact')}</p></div>"
    )


def steps() -> str:
    clock = {
        r.split(". ")[0]: (m, y)
        for r, m, y in re.findall(
            r"^\| (\d+\. .+?) \| (.+?) \| (.+?) \|$", part("How long it takes"), re.M
        )
    }
    if [h.split(". ")[0] for h in NUMBERED] != list(clock) or len(clock) != 9:
        raise SystemExit(
            f"start page: the steps and the time table of {SOURCE.name} do not match, or there are no longer nine"
        )
    return (
        "".join(
            f'<article class="prose" id="step-{n}"><h3>{inline(h)}</h3><p class="cap">Our machine: {clock[n][0]}, measured. You: about {clock[n][1]}, our estimate.</p>{render(section(int(n)))}</article>'
            for h in NUMBERED
            for n in [h.split(". ")[0]]
        )
        + f'<div class="prose"><h3>Exit codes</h3>{render(part("Exit codes"))}</div>'
    )


def known() -> str:
    """START.md says that each bill is paid once. This names where that fails today."""
    return (
        '<div class="prose mt"><p>Some faults are known and not fixed yet. In a few cases one bill can be paid twice. <a href="/network/#open">Read the list</a> before you use this with real money.</p></div>'
        if faults.listed()[0]
        else ""
    )


def frameworks() -> str:
    return f'{prose(part("Frameworks"))}<div class="prose"><h3>Payment servers</h3>{render(part("Payment servers"))}</div>'


SECTIONS = [  # id, title, lede, body, in the order of START.md, because its text says "below"
    (
        "time",
        "How long it takes",
        "The seconds were measured. The minutes are our estimate, and nobody has been timed yet.",
        times,
    ),
    (
        "access",
        "Before you install",
        "The code is public, so you can read and try it. It has no licence yet, so ask us before you use it in a product.",
        access,
    ),
    (
        "steps",
        "The nine steps",
        "Nothing moves real money until step 5, where your own agent pays the way it does today.",
        steps,
    ),
    (
        "limits",
        "What this does not protect",
        "",
        lambda: prose(part("What this does not protect")) + known(),
    ),
    (
        "provider",
        "Let the check ask your provider",
        "For the payment that got no clear answer.",
        lambda: prose(part("Let the check ask your provider")),
    ),
    (
        "frameworks",
        "Agent frameworks we ran it with",
        "Through each framework’s own tool call, with no AI model and no real provider.",
        frameworks,
    ),
]


def start() -> str:
    top = intro(
        "Your first checked payment",
        "You have an agent, and a function it pays with. At the end of this page a check stands in front of that function. It takes nine steps, and about half an hour by our estimate. You need no account and no database.",
        btn("Go to step 1", "#step-1", True)
        + btn("Open the code", "https://github.com/thedhruvhegde/scruple"),
        [
            ("You need", "Python 3.11 or later, and a function that pays"),
            (
                "You end with",
                "Limits, a list of checked suppliers, and a receipt for every decision",
            ),
            ("Tried on", "Linux only"),
            ("Real money", "Not before step 5"),
            ("To undo it", "One command takes the last change back"),
            ("Licence", "None chosen yet. Ask before product use"),
        ],
        plate("start", "Start", "Nine steps"),
    )
    shown = [(i, t, d, html) for i, t, d, f in SECTIONS if (html := f())]
    body = top + "".join(
        sec(t, html, sid=i, lede=d, inset=n % 2 == 0) for n, (i, t, d, html) in enumerate(shown)
    )
    body += sec(
        "Stuck, or ready for more?",
        '<div class="row">'
        + btn("Write to us", "/company/#contact", True)
        + btn("Practise in the sandbox", "/sandbox/")
        + "</div>",
        sid="help",
        inset=len(shown) % 2 == 0,
        lede="Tell us what your agent pays for, and where you got stuck. Dhruv Hegde, the founder, reads every message.",
    )
    ld = {
        "@context": "https://schema.org",
        "@type": "TechArticle",
        "headline": "Put a check in front of your agent’s payments",
        "url": SITE + "/start/",
        "description": DESC,
        "datePublished": "2027-01-01",
        "author": {"@id": SITE + "/#org"},
    }
    return page(TITLE, DESC, "/start/", body, active="/start/", name="Start", extra_ld=[ld])
