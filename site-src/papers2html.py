"""Turn each paper's LaTeX source into a web page body: the full text, with MathML, SVG figures and linked references.

    python3 site-src/papers2html.py        (needs pandoc, pdflatex, bibtex, pdftocairo)

Writes site-src/papers/<slug>.html and <slug>.json, and the figures into research/<slug>/. build.py only reads those
files, so the site itself builds without TeX. Theorem, equation, figure and section numbers are counted here and checked
against the .aux file that LaTeX wrote, so the web page and the PDF always agree.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "engine/docs/paper"
OUT = ROOT / "site-src/papers"
PAPERS = {
    "verifiers-that-do-not-trust-the-agent": (SRC, "scruple_paper", True),
    "how-long-does-a-clean-audit-last": (SRC / "clean_audit", "clean_audit", False),
}
THMS = {"theorem": "Theorem", "proposition": "Proposition", "lemma": "Lemma", "corollary": "Corollary",
        "definition": "Definition", "assumption": "Assumption", "remark": "Remark", "example": "Example"}
CREF = {"equation": "Equation", "figure": "Figure", "table": "Table", "section": "Section", "subsection": "Section",
        "appendix": "Appendix", "algorithm": "Algorithm", **THMS}


def run(cmd: list[str], cwd: Path, **kw) -> str:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", **kw).stdout


def braces(s: str, i: int) -> int:
    """Index just past the group that opens at s[i]."""
    d = 0
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        d += {"{": 1, "}": -1}.get(s[i], 0)
        i += 1
        if d == 0:
            return i
    raise ValueError("unbalanced braces")


def command(s: str, name: str, fn) -> str:
    """Replace every \\name{arg} with fn(arg)."""
    out, pat = "", re.compile(r"\\" + name + r"(?![a-zA-Z])\*?\s*\{")
    while m := pat.search(s):
        e = braces(s, m.end() - 1)
        out, s = out + s[: m.start()] + fn(s[m.end(): e - 1]), s[e:]
    return out + s


def tid(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def convert(slug: str, src: Path, name: str, by_section: bool) -> None:
    tmp = Path(tempfile.mkdtemp())
    for f in src.iterdir():
        if f.is_file():
            shutil.copy(f, tmp)
    tex = (tmp / f"{name}.tex").read_text()
    for step in ("pdflatex", "bibtex", "pdflatex", "pdflatex"):
        run([step, *(["-interaction=nonstopmode"] if step == "pdflatex" else []), name], tmp)
    aux = (tmp / f"{name}.aux").read_text(errors="replace")
    labels = {m[1]: (m[2], m[3]) for m in re.finditer(r"\\newlabel\{([^}]+)@cref\}\{\{\[(\w+)\]\[[^\]]*\]\[[^\]]*\]([^}]*)\}", aux)}
    pre, body = tex.split(r"\begin{document}", 1)
    body = body.split(r"\end{document}")[0]
    body = re.sub(r"\\input\{([^}]+)\}", lambda m: (tmp / m[1]).read_text(), body)
    body = re.sub(r"(?<!\\)%[^\n]*\n", "\n", body)
    body = body.split(r"\end{abstract}", 1)[1]
    body = re.sub(r"\\bibliographystyle\{[^}]*\}|\\bibliography\{[^}]*\}|\\centering|\\(tiny|scriptsize|footnotesize|small)(?![a-zA-Z])", "", body)
    verb: list[str] = []
    body = re.sub(r"\\begin\{verbatim\}(.*?)\\end\{verbatim\}", lambda m: (verb.append(m[1]), f"\n\nZZVERB{len(verb) - 1}ZZ\n\n")[1], body, flags=re.S)

    # figures: every tikz picture becomes one page of a cropped PDF, then an SVG
    out = ROOT / "research" / slug
    out.mkdir(parents=True, exist_ok=True)
    pics: list[str] = []
    body = re.sub(r"\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}",
                  lambda m: (pics.append(m[0]), f"\\includegraphics{{drawing-{len(pics)}.svg}}")[1], body, flags=re.S)
    if pics:
        (tmp / "pics.tex").write_text(pre + "\\usepackage[active,tightpage]{preview}\\PreviewEnvironment{tikzpicture}\\setlength\\PreviewBorder{4pt}\n\\begin{document}\n"
                                      + "\n\n".join(pics) + "\n\\end{document}")
        shutil.copy(tmp / f"{name}.aux", tmp / "pics.aux")  # so references inside a drawing resolve
        run(["pdflatex", "-interaction=nonstopmode", "pics"], tmp)
        assert "undefined" not in (tmp / "pics.log").read_text(errors="replace"), "undefined reference in a drawing"
        for i in range(1, len(pics) + 1):
            run(["pdftocairo", "-svg", "-f", str(i), "-l", str(i), "pics.pdf", str(out / f"drawing-{i}.svg")], tmp)
    for f in sorted(tmp.glob("fig_*.pdf")):
        n = f.stem.split("_")[1]
        run(["pdftocairo", "-svg", f.name, str(out / f"drawing-{n}.svg")], tmp)
        body = re.sub(r"\\includegraphics(\[[^\]]*\])?\{" + f.stem + r"(\.pdf)?\}", rf"\\includegraphics{{drawing-{n}.svg}}", body)

    # one pass in reading order: number and anchor everything
    cnt = {k: 0 for k in ("sec", "sub", "thm", "equation", "figure", "table", "algorithm")}
    appendix, heads, seen = False, [], {}
    secno = ""

    def anchor(chunk: str) -> tuple[str, str]:
        m = re.search(r"\\label\{([^}]+)\}", chunk)
        return re.sub(r"\s*\\label\{[^}]+\}", "", chunk), m[1] if m else ""

    toks = re.compile(r"\\appendix(?![a-z])|\\(sub)?section\{|\\begin\{(" + "|".join([*THMS, "equation", "align", "figure", "table", "algorithm"]) + r")\}")
    res, pos = "", 0
    while m := toks.search(body, pos):
        res += body[pos: m.start()]
        if m[0] == r"\appendix":
            appendix, cnt["sec"], pos = True, 0, m.end()
            continue
        if "section" in m[0]:
            e = braces(body, m.end() - 1)
            title = body[m.end(): e - 1]
            lm = re.match(r"\s*\\label\{([^}]+)\}", body[e:])
            if m[1]:
                cnt["sub"] += 1
            else:
                cnt["sec"] += 1
                cnt["sub"] = 0
                if by_section:
                    cnt["thm"] = 0
            s = chr(64 + cnt["sec"]) if appendix else str(cnt["sec"])
            secno = s
            no = f"{s}.{cnt['sub']}" if m[1] else s
            lab = lm[1] if lm else f"sec-{no}"
            seen[lab] = no
            res += f"\n\n\\{'sub' if m[1] else ''}section{{{no}. {title}}}\n\nZZID{tid(lab)}ZZ\n\n"
            pos = e + (lm.end() if lm else 0)
            continue
        env = m[2]
        end = body.index(f"\\end{{{env}}}", m.end())
        inner, pos = body[m.end(): end], end + len(f"\\end{{{env}}}")
        if env in THMS:
            opt = ""
            if inner.startswith("["):
                k = inner.index("]")
                opt, inner = inner[1:k], inner[k + 1:]
            lm = re.match(r"\s*\\label\{([^}]+)\}", inner)
            if lm:
                inner = inner[lm.end():]
            cnt["thm"] += 1
            no = f"{secno}.{cnt['thm']}" if by_section else str(cnt["thm"])
            lab = lm[1] if lm else f"{env}-{no}"
            seen[lab] = no
            head = f"\\textbf{{{THMS[env]} {no}{f' ({opt})' if opt else ''}.}} "
            # the inside may hold equations, so it is scanned as well
            body = body[:pos] + body[pos:]
            body = res + f"\n\nZZTHM{env}QQ{tid(lab)}ZZ\n\n{head}" + inner.lstrip() + f"\n\nZZENDTHMZZ\n\n" + body[pos:]
            pos = len(res) + len(f"\n\nZZTHM{env}QQ{tid(lab)}ZZ\n\n{head}")
            res = body[:pos]
            continue
        if env == "equation":
            cnt["equation"] += 1
            inner, lab = anchor(inner)
            lab = lab or f"eq-{cnt['equation']}"
            seen[lab] = str(cnt["equation"])
            res += f"\\[{inner.strip()}\\]ZZEQ{cnt['equation']}QQ{tid(lab)}ZZ"
        elif env == "align":
            for row in re.split(r"\\\\(?!\w)", inner):
                cnt["equation"] += 1
                row, lab = anchor(row)
                seen[lab] = str(cnt["equation"])
                res += f"\\[{row.replace('&', '').strip()}\\]ZZEQ{cnt['equation']}QQ{tid(lab)}ZZ"
        else:
            cnt[env] += 1
            no = str(cnt[env])
            inner, lab = anchor(re.sub(r"^\[[^\]]*\]", "", inner))
            lab = lab or f"{env}-{no}"
            seen[lab] = no
            ci = inner.index(r"\caption{")
            ce = braces(inner, ci + 8)
            cap = f"\\textbf{{{env.capitalize()} {no}.}} " + inner[ci + 9: ce - 1]
            rest = inner[:ci] + inner[ce:]
            if env == "figure":
                rest = "\n\n".join(re.findall(r"\\includegraphics\{[^}]+\}", rest))
            elif env == "algorithm":
                rest = algorithm(rest)
            else:
                rest = re.sub(r"\\begin\{tabular\*\}\{\\textwidth\}", r"\\begin{tabular}", rest).replace(r"\end{tabular*}", r"\end{tabular}")
                rest = re.sub(r"\\begin\{tabularx\}\{\\linewidth\}", r"\\begin{tabular}", rest).replace(r"\end{tabularx}", r"\end{tabular}")
                k = rest.index(r"\begin{tabular}") + 15
                ke = braces(rest, k)
                spec = command(command(rest[k + 1: ke - 1], "extracolsep", lambda a: ""), "hsize", lambda a: "")
                spec = re.sub(r"X", "l", "".join(c for c in strip_groups(spec) if c in "lcrX"))
                rest = rest[:k] + "{" + spec + "}" + rest[ke:]
            res += f"\n\nZZFLOAT{env}QQ{tid(lab)}ZZ\n\n{rest}\n\nZZCAPZZ\n\n{cap}\n\nZZENDFLOATZZ\n\n"
    body = res + body[pos:]
    for lab, no in seen.items():
        if lab in labels:
            assert labels[lab][1] == no, f"{lab}: counted {no}, LaTeX says {labels[lab][1]}"
    missing = set(labels) - set(seen)
    assert not missing, f"labels never placed: {missing}"

    def cref(arg: str) -> str:
        parts = [x.strip() for x in arg.split(",")]
        kind = CREF[labels[parts[0]][0]]
        nos = [f"\\hyperref[{tid(x)}]{{{'(' + seen[x] + ')' if kind == 'Equation' else seen[x]}}}" for x in parts]
        same = all(CREF[labels[x][0]] == kind for x in parts)
        if not same:
            return " and ".join(f"{CREF[labels[x][0]]}~{n}" for x, n in zip(parts, nos))
        plural = {"Corollary": "Corollaries"}.get(kind, kind + "s")
        return (kind if len(nos) == 1 else plural) + "~" + (nos[0] if len(nos) == 1 else ", ".join(nos[:-1]) + " and " + nos[-1])

    body = command(body, "[cC]ref", cref)
    body = command(body, "eqref", lambda a: f"(\\hyperref[{tid(a)}]{{{seen[a]}}})")
    body = command(body, "ref", lambda a: f"\\hyperref[{tid(a)}]{{{seen[a]}}}")
    body = command(body, "status", lambda a: f"\n\nZZSTATUSZZ [{a}]\n\n")
    body = command(body, "nolinkurl", lambda a: r"\texttt{" + re.sub(r"(?<!\\)_", r"\\_", a) + "}")
    body = command(body, "paragraph", lambda a: r"\textbf{" + a.rstrip(".") + ".} ")
    body = body.replace("-{}-", "ZZDASHZZ")
    macros = "\n".join(x for x in pre.splitlines() if x.startswith((r"\newcommand{\E}", r"\renewcommand{\P}", r"\newcommand{\F}", r"\newcommand{\G}", r"\newcommand{\KL",
                       r"\newcommand{\kl", r"\newcommand{\1}", r"\newcommand{\eps}", r"\newcommand{\beps}", r"\newcommand{\mup}", r"\newcommand{\Kinf}", r"\DeclareMathOperator")))
    macros = macros.replace(r"\newcommand{\1}{\mathbf{1}}", "")
    body = re.sub(r"\\1(?![0-9])", r"\\mathbf{1}", body)
    body = re.sub(r"\\([bB]igg?)[lr](?![a-zA-Z])", r"\\\1", body)  # pandoc knows \big but not \bigl
    body = body.replace(r"\allowbreak", "")
    (tmp / "web.tex").write_text(macros + "\n\\begin{document}\n" + body + "\n\\end{document}")
    p = subprocess.run(["pandoc", "web.tex", "-f", "latex", "-t", "html5", "--mathml", "--citeproc", f"--bibliography={name}.bib", "-M", "link-citations=true",
                        "--shift-heading-level-by=1", "--wrap=none"], cwd=tmp, capture_output=True, text=True)
    if p.stderr.strip():
        print(slug, "pandoc:", p.stderr.strip()[:1500])
    h = p.stdout

    # tokens back into elements
    h = re.sub(r"<(h[23]) id=\"[^\"]*\">(.*?)</\1>\s*<p>ZZID(.*?)ZZ</p>", lambda m: (heads.append((m[1], m[3], m[2])), f'<{m[1]} id="{m[3]}">{m[2]}</{m[1]}>')[1], h, flags=re.S)
    h = re.sub(r"<p>ZZTHM(\w+?)QQ(.*?)ZZ</p>", r'<div class="thm \1" id="\2">', h).replace("<p>ZZENDTHMZZ</p>", "</div>")
    h = re.sub(r"<p>ZZSTATUSZZ\s*(.*?)</p>", r'<p class="status"><em>\1</em></p>', h, flags=re.S)
    h = re.sub(r"(<math display=\"block\"(?:(?!</math>).)*</math>)\s*ZZEQ(\d+)QQ(.*?)ZZ", lambda m: f'<span class="eqn" id="{m[3]}">{m[1]}<span class="eqno">({m[2]})</span></span>', h, flags=re.S)
    h = re.sub(r"<p>ZZFLOAT(\w+?)QQ(.*?)ZZ</p>(.*?)<p>ZZCAPZZ</p>\s*<p>(.*?)</p>\s*<p>ZZENDFLOATZZ</p>",
               lambda m: f'<figure class="float {m[1]}" id="{m[2]}">{m[3]}<figcaption>{m[4]}</figcaption></figure>', h, flags=re.S)

    def img(m: re.Match) -> str:
        svg = (out / m[1]).read_text()
        w, ht = re.search(r'<svg[^>]*?width="([\d.]+)', svg)[1], re.search(r'<svg[^>]*?height="([\d.]+)', svg)[1]
        return f'<img src="/research/{slug}/{m[1]}" width="{round(float(w) * 1.35)}" height="{round(float(ht) * 1.35)}" loading="lazy" alt="ZZALTZZ"'
    h = re.sub(r'<img src="(drawing-\d+\.svg)"[^>/]*', img, h)

    def alt(m: re.Match) -> str:
        cap = html.unescape(re.sub(r"<annotation.*?</annotation>|<[^>]+>", "", re.search(r"<figcaption>(.*?)</figcaption>", m[0], re.S)[1]))
        cap = re.sub(r"\s+", " ", cap).strip()
        return m[0].replace("ZZALTZZ", html.escape(cap if len(cap) < 260 else cap[:257].rsplit(" ", 1)[0] + "…", quote=True))
    h = re.sub(r"<figure class=\"float.*?</figure>", alt, h, flags=re.S)
    h = re.sub(r"<p>ZZVERB(\d+)ZZ</p>", lambda m: f"<pre><code>{html.escape(verb[int(m[1])].strip())}</code></pre>", h)
    h = re.sub(r"(<table.*?</table>)", r'<div class="tbl">\1</div>', h, flags=re.S).replace("ZZDASHZZ", "--")
    h = re.sub(r' style="text-align: left;"', "", h)
    h = re.sub(r"<annotation.*?</annotation>", "", h, flags=re.S)  # raw TeX would read as noise to a crawler
    assert 'class="math' not in h, "a formula was left as TeX"
    h = h.replace("<span>,</span>", ",").replace('<div class="proof">', '<div class="pf">')
    # a long inline formula gets a wrapper so it can scroll on a phone instead of being cut off
    h = re.sub(r'<math display="inline"(?:(?!</math>).)*</math>', lambda m: f'<span class="im">{m[0]}</span>' if len(re.sub(r"<[^>]+>|\s", "", m[0])) > 26 else m[0], h, flags=re.S)
    left = sorted(set(re.findall(r"ZZ\w+", h)))
    assert not left, f"tokens left over: {left[:8]}"
    ids = set(re.findall(r'id="([^"]+)"', h))
    dead = {x for x in re.findall(r'href="#([^"]+)"', h) if x not in ids}
    assert not dead, f"dead links inside the paper: {dead}"

    text, refs = h.split('<div id="refs"', 1)
    refs = '<div id="refs"' + refs
    # the entries themselves come from the .bbl, so names, titles and links are the PDF's own (citeproc shortens author lists)
    bbl = (tmp / f"{name}.bbl").read_text()
    items = re.findall(r"\\bibitem\[(?:.|\n)*?\]\{([^}]+)\}\n((?:.|\n)*?)(?=\n\n)", bbl)
    src_ = "\n\n".join(f"ZZBIB{k}ZZ {t}" for k, t in items).replace("\\newblock", " ").replace("\\penalty0", "")
    src_ = re.sub(r"\\doi\{([^}]+)\}", r"doi: \\href{https://doi.org/\1}{\1}", src_)
    got = subprocess.run(["pandoc", "-f", "latex", "-t", "html5", "--mathml", "--wrap=none"], input=src_, capture_output=True, text=True).stdout
    full = {k: re.sub(r"\s+", " ", t).strip() for k, t in re.findall(r"<p>ZZBIB(.*?)ZZ(.*?)</p>", got, re.S)}
    used = set(re.findall(r'id="ref-([^"]*)" class="csl-entry"', refs))
    assert used == set(full), f"reference lists differ: {used ^ set(full)}"
    refs = re.sub(r'(<div id="ref-([^"]*)" class="csl-entry"[^>]*>).*?(</div>)', lambda m: m[1] + full[m[2]] + m[3], refs, flags=re.S)
    refs = re.sub(r"<annotation.*?</annotation>", "", refs, flags=re.S)
    entries = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", x))).strip() for x in re.findall(r'<div id="ref-[^"]*" class="csl-entry"[^>]*>(.*?)</div>', refs, re.S)]
    # the reference list belongs before the appendix, where the PDF prints it
    ap = next((i for i in (text.find(f'<h2 id="{hid}">A. ') for lv, hid, _ in heads if lv == "h2") if i >= 0), len(text))
    text = text[:ap] + f'<h2 id="references">References</h2>\n{refs}\n' + text[ap:]
    nav = [(a, re.sub(r"</?a\b[^>]*>|<annotation.*?</annotation>", "", t)) for lv, a, t in heads if lv == "h2"]
    k = next((i for i, (_, t) in enumerate(nav) if t.startswith("A. ")), len(nav))
    nav.insert(k, ("references", "References"))
    pages = int(re.search(r"Output written on .*?\((\d+) pages", (tmp / f"{name}.log").read_text(errors="replace"))[1])
    OUT.mkdir(exist_ok=True)
    (OUT / f"{slug}.html").write_text(text)
    (OUT / f"{slug}.json").write_text(json.dumps({"pages": pages, "toc": nav, "references": entries, "counts": cnt | {"drawings": len(pics) or len(list(tmp.glob("fig_*.pdf")))}}, ensure_ascii=False, indent=1))
    print(slug, "pages", pages, "refs", len(entries), "words", len(re.sub(r"<annotation.*?</annotation>|<[^>]+>", " ", text).split()), cnt)
    shutil.rmtree(tmp)


def strip_groups(s: str) -> str:
    out, i = "", 0
    while i < len(s):
        if s[i] in "@>" and s[i + 1: i + 2] == "{":
            i = braces(s, i + 1)
        else:
            out, i = out + s[i], i + 1
    return out


def algorithm(s: str) -> str:
    """algorithmicx to indented lines."""
    s = re.sub(r"\\(begin|end)\{algorithmic\}(\[\d\])?", "", s)
    s = command(s, "Comment", lambda a: f" \\emph{{({a})}}")
    parts = re.split(r"\\(Require|State|For|EndFor|If|EndIf)(?![a-zA-Z])", s)
    depth, lines = 0, []
    for kw, arg in zip(parts[1::2], parts[2::2]):
        arg = arg.strip()
        if kw in ("EndFor", "EndIf"):
            depth -= 1
            continue
        if kw in ("For", "If"):
            e = braces(arg, 0)
            cond, tail = arg[1: e - 1], arg[e:].strip()
            t = f"\\textbf{{{kw.lower()}}} {cond} \\textbf{{{'do' if kw == 'For' else 'then'}}} {tail}"
        else:
            t = (r"\textbf{Require:} " if kw == "Require" else "") + arg
        t = t.replace(r"\Return", r"\textbf{return}").replace(r"\quad", " ")
        lines.append(r"~~~~" * depth + t)
        depth += kw in ("For", "If")
    return "\\begin{enumerate}\n" + "\n".join(r"\item " + x for x in lines) + "\n\\end{enumerate}"


if __name__ == "__main__":
    for slug, a in PAPERS.items():
        convert(slug, *a)
