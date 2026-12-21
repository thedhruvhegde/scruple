"""Write a copy of the built site with relative links, for a private preview."""
import re, shutil, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1])
PAGES = ["", "demo", "drills", "replicas", "audit", "gate", "pricing", "company", "journal",
         "journal/gpt-oss-bank-change", "journal/135-exploits", "journal/grading-from-the-ledger",
         "security", "privacy", "terms"]
KNOWN = set(PAGES)
if OUT.exists(): shutil.rmtree(OUT)
shutil.copytree(ROOT / "assets" / "v2", OUT / "assets" / "v2")
def fix(html, depth):
    pre = "../" * depth
    def link(m):
        attr, path, frag = m.group(1), m.group(2), m.group(3) or ""
        p = path.strip("/")
        if p in KNOWN: return f'{attr}="{pre}{p + "/" if p else ""}index.html{frag}"'
        return f'{attr}="https://www.scrumple.org/{path.lstrip("/")}{frag}"'
    html = re.sub(r'(href)="(/[^"#.]*?/?)(#[^"]*)?"', link, html)
    html = re.sub(r'(["(])/assets/', lambda m: m.group(1) + pre + "assets/", html)
    html = html.replace('href="/favicon.ico"', f'href="{pre}assets/v2/img/favicon-96.png"').replace('href="/site.webmanifest"', 'href="#"')
    return html
files = {}
for p in PAGES:
    src = ROOT / (p + "/index.html" if p else "index.html")
    dst = OUT / (p + "/index.html" if p else "index.html")
    dst.parent.mkdir(parents=True, exist_ok=True)
    html = fix(src.read_text(), p.count("/") + 1 if p else 0)
    if not p:
        html = html.replace("</title>", '</title>\n<meta name="claude:search" content="Private preview of the redesigned Scrumple website: a dark green product site with square-dot pictures, product pages for Drills, Replicas, Audit and Gate, an interactive accounts-payable demo, pricing and a journal.">', 1)
    dst.write_text(html)
print("ok")
