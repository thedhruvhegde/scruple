#!/usr/bin/env python3
"""Check every local link and asset in the deployed pages.

    python3 tools/check_links.py

For each HTML page the site deploys, every href, src, srcset, poster and
data-src that points inside the site must name a file that exists, and a
#fragment must name an id on the target page. External links are listed, not
fetched. Exits 1 when anything is broken.
"""
import glob, os, re, sys
from html.parser import HTMLParser
from urllib.parse import urlsplit, unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP = ("tools/", "engine/", "node_modules/", ".claude/", ".github/")
ATTRS = {"href", "src", "poster", "data-src", "srcset", "content"}


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.ids = [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("name"):
            self.ids.add(a["name"])
        for k, v in attrs:
            if k not in ATTRS or not v:
                continue
            if k == "content" and not (tag == "meta" and re.fullmatch(r"(og|twitter):image", a.get("property", "") or a.get("name", ""))):
                continue
            for u in ([s.strip().split(" ")[0] for s in v.split(",")] if k == "srcset" else [v]):
                self.refs.append((tag, k, u))


def pages():
    for f in sorted(glob.glob(os.path.join(ROOT, "**", "*.html"), recursive=True)):
        rel = os.path.relpath(f, ROOT)
        if not rel.startswith(SKIP) and not rel.startswith("assets/"):
            yield rel


def parse(rel, cache={}):
    if rel not in cache:
        p = Page()
        p.feed(open(os.path.join(ROOT, rel), encoding="utf-8").read())
        cache[rel] = p
    return cache[rel]


def resolve(src, url):
    parts = urlsplit(url)
    if parts.scheme in ("http", "https"):
        if parts.netloc in ("scrumple.org", "www.scrumple.org"):
            path = parts.path
        else:
            return "external", None, None
    elif parts.scheme in ("mailto", "tel", "data", "javascript"):
        return "skip", None, None
    else:
        path = parts.path
    if not path:
        return "local", src, parts.fragment
    path = unquote(path)
    base = ROOT if path.startswith("/") else os.path.dirname(os.path.join(ROOT, src))
    full = os.path.normpath(os.path.join(base, path.lstrip("/")))
    if os.path.isdir(full):
        full = os.path.join(full, "index.html")
    return "local", os.path.relpath(full, ROOT), parts.fragment


def main():
    bad, ext, n = [], set(), 0
    for rel in pages():
        for tag, attr, url in parse(rel).refs:
            kind, target, frag = resolve(rel, url)
            if kind == "external":
                ext.add(url)
                continue
            if kind == "skip":
                continue
            n += 1
            if not os.path.isfile(os.path.join(ROOT, target)):
                bad.append(f"{rel}: <{tag} {attr}> {url} -> missing {target}")
            elif frag and target.endswith(".html") and frag not in parse(target).ids:
                bad.append(f"{rel}: <{tag} {attr}> {url} -> no #{frag} in {target}")
    print(f"{n} local references checked, {len(ext)} distinct external links (not fetched)")
    for b in bad:
        print("BROKEN", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
