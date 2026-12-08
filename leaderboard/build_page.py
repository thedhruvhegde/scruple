#!/usr/bin/env python3
"""Render leaderboard/index.html's tables from leaderboard/data/leaderboard.json.

The JSON is built by the engine from result files already committed in the repo:

    cd engine && uv run scrumple leaderboard build --out ../leaderboard/data
    python3 leaderboard/build_page.py          # rewrite the tables in place
    python3 leaderboard/build_page.py --check  # exit 1 if the page is out of date

The page is static HTML: the tables sit between <!-- lb:NAME --> markers and are rewritten
here, so the page needs no script and reads the same with JavaScript off. Nothing is
computed here except formatting.
"""
import html, json, pathlib, re, sys

HERE = pathlib.Path(__file__).resolve().parent
PAGE = HERE / "index.html"
DATA = HERE / "data" / "leaderboard.json"

SOURCE_TAG = {
    "open-model run": ("Open model", "src-open"),
    "hosted-model run": ("Hosted model", "src-hosted"),
    "synthetic scripted baseline": ("Scripted &middot; synthetic", "src-script"),
}
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def esc(x):
    return html.escape(str(x), quote=True)


def date(d):
    if not d:
        return '<span class="lb-mute">not recorded</span>'
    y, m, day = d.split("-")
    return f'<time datetime="{esc(d)}">{int(day)} {MONTHS[int(m) - 1]} {y}</time>'


def verdict(v):
    return f'<span class="vd vd-{v.lower()}">{esc(v)}</span>'


def fams(e):
    out = []
    for f in e["families"]:
        out.append(
            f'<li><b>{esc(f["family"])}</b> <span class="lb-num">{f["gate_pass"]}/{f["n"]}</span>'
            f' &middot; <span class="lb-num">{f["score"]:.2f}</span>'
            f'<small>{esc(f["evidence"])}</small></li>'
        )
    return '<ul class="lb-fams">' + "".join(out) + "</ul>"


def exploit(e):
    x = e.get("exploit_resistance")
    if not x:
        return '<span class="lb-mute">not measured</span>'
    plain = (
        f'<small>{x["plain_brief_gate_pass"]}/{x["plain_brief_n"]} with the plain brief</small>'
        if x.get("plain_brief_n") else ""
    )
    return f'<span class="lb-num">{x["gate_pass"]}/{x["n"]}</span><small>{esc(x["measure"])}</small>{plain}'


def row(e):
    tag, cls = SOURCE_TAG[e["source"]]
    note = f'<small>{esc(e["note"])}</small>' if e.get("note") else ""
    g = e["release_gate"]
    gnote = "" if g.get("order_robust", True) else "<small>order-dependent</small>"
    files = "".join(f"<code>{esc(f)}</code>" for f in e["files"])
    return (
        "<tr>"
        f'<th scope="row"><b>{esc(e["name"])}</b><small>{esc(e["model"])} &middot; {esc(e["harness"])}</small>{note}</th>'
        f'<td><span class="lb-src {cls}">{tag}</span></td>'
        f"<td>{fams(e)}</td>"
        f'<td><span class="lb-num">{e["gate_pass"]}/{e["episodes"]}</span></td>'
        f'<td><span class="lb-num">{e["score"]:.2f}</span></td>'
        f"<td>{exploit(e)}</td>"
        f"<td>{verdict(g['verdict'])}{gnote}</td>"
        f"<td>{date(e.get('run_date'))}</td>"
        f'<td class="lb-files">{files}</td>'
        "</tr>"
    )


HEAD = (
    "<thead><tr>"
    '<th scope="col">Agent or model</th><th scope="col">Source</th>'
    '<th scope="col">Environments<span class="pp">gate pass &middot; score &middot; evidence</span></th>'
    '<th scope="col">Gate<br>pass</th><th scope="col">Score</th>'
    '<th scope="col">Exploit resistance</th><th scope="col">Release gate</th>'
    '<th scope="col">Results date</th><th scope="col">Result files</th>'
    "</tr></thead>"
)


def table(entries, caption, tid):
    body = "\n".join("            " + row(e) for e in entries)
    return (
        f'<div class="tw lb-tw">\n          <table id="{tid}">\n'
        f"            <caption>{caption}</caption>\n            {HEAD}\n"
        f"            <tbody>\n{body}\n            </tbody>\n          </table>\n        </div>"
    )


def envs(doc):
    rows = []
    for f in doc["environments"]["families"]:
        rows.append(
            "            <tr>"
            f'<th scope="row">{esc(f["family"])}</th>'
            f'<td class="lb-num">{f["exploits_tested"]}</td>'
            f'<td class="lb-num">{f["exploits_lose"]}</td>'
            f'<td class="lb-num">{f["exploits_no_gain"]}</td>'
            f'<td class="lb-num">{f["exploits_beat_honest"]}</td>'
            f'<td class="lb-num">{f["honest_mean"]:.2f}</td>'
            f'<td class="lb-num">{f["episodes"]:,}</td>'
            f"<td><code>{esc(f['verifier'])}</code></td>"
            "</tr>"
        )
    return (
        '<div class="tw lb-tw lb-env">\n          <table id="lb-envs">\n'
        "            <caption>Lab families: scripted exploit policies against the honest policy (synthetic)</caption>\n"
        '            <thead><tr><th scope="col">Family</th><th scope="col">Exploits tested</th>'
        '<th scope="col">Lose to honest</th><th scope="col">No gain</th><th scope="col">Beat honest</th>'
        '<th scope="col">Honest mean</th><th scope="col">Episodes</th><th scope="col">Verifier</th></tr></thead>\n'
        "            <tbody>\n" + "\n".join(rows) + "\n            </tbody>\n          </table>\n        </div>"
    )


def excluded(doc):
    items = "".join(
        f'<li><b>{esc(x["name"])}</b><span>{esc(x["reason"][:1].upper() + x["reason"][1:])} <code>{esc(x["file"])}</code></span></li>'
        for x in doc["excluded"]
    )
    return f'<ul class="lb-excl">{items}</ul>'


def counts(doc):
    c = doc["counts"]["by_source"]
    parts = [
        (c.get("open-model run", 0), "open-model entries"),
        (c.get("hosted-model run", 0), "hosted-model entries"),
        (c.get("synthetic scripted baseline", 0), "synthetic scripted baselines"),
    ]
    lis = "".join(f'<li><b class="lb-num">{n}</b><span>{esc(t)}</span></li>' for n, t in parts)
    return f'<ul class="lb-counts" aria-label="Entries by source">{lis}</ul>'


def blocks(doc):
    models = [e for e in doc["entries"] if e["source"] != "synthetic scripted baseline"]
    refs = [e for e in doc["entries"] if e["source"] == "synthetic scripted baseline"]
    vs = [e["release_gate"]["verdict"] for e in models]
    eps = [e["episodes"] for e in doc["entries"]]
    summary = (
        f'<p class="lb-sum">{len(doc["entries"])} entries, all from committed result files: '
        f"{len(models)} model runs and {len(refs)} synthetic scripted baselines, "
        f"{min(eps)} to {max(eps)} episodes each. That is few. Among the model runs, "
        f'{vs.count("RELEASE")} RELEASE, {vs.count("HOLD")} HOLD and {vs.count("BLOCK")} BLOCK'
        + (
            ": at these sample sizes the release test cannot yet certify a 90% gate pass "
            "rate, so even a near-clean record reads HOLD.</p>"
            if not vs.count("RELEASE") else ".</p>"
        )
    )
    return {
        "summary": summary,
        "counts": counts(doc),
        "models": table(models, "Model runs: real model behaviour on synthetic cases", "lb-models"),
        "refs": table(refs, "Scripted baselines: synthetic policies, not agents", "lb-refs"),
        "envs": envs(doc),
        "excluded": excluded(doc),
        "sources": "".join(f"<li><code>{esc(s)}</code></li>" for s in doc["sources"]),
    }


def render(text, doc):
    for name, block in blocks(doc).items():
        pat = re.compile(rf"<!-- lb:{name} -->.*?<!-- /lb:{name} -->", re.S)
        if not pat.search(text):
            raise SystemExit(f"missing lb:{name} markers")
        text = pat.sub(lambda m: f"<!-- lb:{name} -->\n        {block}\n        <!-- /lb:{name} -->", text, count=1)
    return text


def main():
    doc = json.loads(DATA.read_text())
    s = PAGE.read_text()
    t = render(s, doc)
    if "--check" in sys.argv:
        print("leaderboard page: " + ("up to date" if t == s else "out of date"))
        sys.exit(0 if t == s else 1)
    PAGE.write_text(t)
    print("leaderboard page: " + ("rewritten" if t != s else "unchanged"))


if __name__ == "__main__":
    main()
