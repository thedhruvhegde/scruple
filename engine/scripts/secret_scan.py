"""Scan tracked files (and any extra directories, such as freshly generated reports) for
credentials and key material that must never be committed or shipped.

    python scripts/secret_scan.py                 # every file git tracks under engine/
    python scripts/secret_scan.py results/ out/   # plus these directories

Exit status 1 lists each hit as path:line:rule. A line can opt out with the marker
`secret-scan: allow` and a reason (test fixtures that must look like a key).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES: dict[str, re.Pattern[str]] = {
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|github_pat_[0-9A-Za-z_]{40,}"
    ),
    "Anthropic key": re.compile(r"\bsk-ant-(?:api|admin)\d{2}-[A-Za-z0-9_-]{40,}"),
    "OpenAI key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{40,}\b"),
    "Stripe live key": re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b"),
    "Slack token": re.compile(r"\bxox[abposr]-[0-9A-Za-z-]{20,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "generic secret assignment": re.compile(
        r"(?i)\b(?:password|passwd|secret|api_key|apikey|token)\s*[:=]\s*['\"][A-Za-z0-9+/_-]{32,}['\"]"
    ),
}
ALLOW = "secret-scan: allow"
# (path, rule) pairs reviewed as not secret, with the reason.
REVIEWED = {
    ("tests/test_auth_saml.py", "generic secret assignment"): "a test-only session secret",
}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".gz", ".zip", ".whl", ".ico", ".lock"}
MAX_BYTES = 5 * 1024 * 1024


def tracked() -> list[Path]:
    out = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(ROOT), "ls-files", "-z"],  # noqa: S607 - git from PATH
        capture_output=True,
        check=True,
    ).stdout
    return [ROOT / p for p in out.decode().split("\0") if p]


def scan(paths: list[Path]) -> list[str]:
    hits: list[str] = []
    for p in paths:
        if p.suffix in SKIP_SUFFIXES or not p.is_file() or p.stat().st_size > MAX_BYTES:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if ALLOW in line:
                continue
            for name, rx in RULES.items():
                rel = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)
                if rx.search(line) and (rel, name) not in REVIEWED:
                    hits.append(f"{rel}:{n}:{name}")
    return hits


def main(argv: list[str]) -> int:
    paths = tracked()
    for extra in argv:
        paths += [q for q in Path(extra).rglob("*") if q.is_file()]
    hits = scan(paths)
    for h in hits:
        print(h)
    print(f"secret scan: {len(paths)} files, {len(hits)} findings", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
