#!/usr/bin/env bash
# The engine's security gate: static analysis, dependency audit, secret scan and the
# security test suite. Exits non-zero on the first failing stage.
#
#   scripts/security_check.sh
#
# Stages:
#   1. bandit -r scruple at medium severity and above (-ll). Every medium/high hit in
#      the tree is either fixed or carries `# nosec <id> - <reason>` after review
#      (docs/security/FINDINGS.md lists them). Low findings (asserts, seeded PRNGs for
#      simulation) are reported by `bandit -r scruple` without -ll and are by design.
#   2. pip-audit over the exact versions in uv.lock (all extras and groups).
#   3. scripts/secret_scan.py over every tracked file.
#   4. pytest tests/security.
# Tools run through `uv tool run`, so they never enter the project environment.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$here"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "== 1/4 bandit (medium and high)"
uv tool run --from 'bandit>=1.8' bandit -r scruple -ll -q

echo "== 2/4 pip-audit (uv.lock)"
uv export --frozen --no-emit-project --all-extras --all-groups --no-hashes \
  --format requirements-txt --output-file "$work/requirements.txt" >/dev/null
uv tool run 'pip-audit>=2.7' -r "$work/requirements.txt" --no-deps --disable-pip \
  --progress-spinner off

echo "== 3/4 secret scan"
uv run python scripts/secret_scan.py

echo "== 4/4 security tests"
uv run pytest tests/security -p no:cacheprovider -o addopts="" -q -n auto

echo "security check: all stages passed"
