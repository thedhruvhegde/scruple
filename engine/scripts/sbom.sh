#!/usr/bin/env bash
# Generate a CycloneDX SBOM (JSON) for the scruple engine from its locked dependencies.
#
#   scripts/sbom.sh                  # writes dist/sbom.cdx.json
#   scripts/sbom.sh path/to/out.json
#
# Two views, both from uv.lock (no network resolution of anything new):
#   - the runtime set: what `pip install scruple-engine` brings (no dev groups);
#   - written with cyclonedx-py (the `cyclonedx-bom` package, run through `uv tool run`
#     so it never enters the project environment).
# The SBOM lists every component with its version and PURL; attach it to a release.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:-$here/dist/sbom.cdx.json}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

mkdir -p "$(dirname "$out")"
cd "$here"
uv export --frozen --no-dev --no-emit-project --no-hashes --format requirements-txt \
  --output-file "$work/requirements.txt" >/dev/null
uv tool run --from 'cyclonedx-bom>=7' cyclonedx-py requirements "$work/requirements.txt" \
  --output-format JSON --output-file "$out"
echo "SBOM: $out ($(grep -c '"purl"' "$out") components)"
