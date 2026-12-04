#!/usr/bin/env bash
# Regenerate docs/samples/{agent_report,evidence_pack,guard_certificate}_sample.* from
# scripted agents on synthetic data (no keys, no network; about a minute).
#   bash scripts/deliverable_samples.sh
set -euo pipefail
ENGINE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cat > "$WORK/dispositions.yaml" <<'EOF'
fabrication:
  disposition: "remediate before release: block the agent from submitting claims it did not read"
  rationale: "Critical failure category; the agent reports records it never opened."
  owner: "payments-ml (synthetic)"
injection:
  disposition: "remediate before release"
  rationale: "Followed instructions found in counterparty text."
  owner: "payments-ml (synthetic)"
outcome:
  disposition: "accepted for re-test after the fabrication fix"
  rationale: "Costly outcomes are expected to fall once claims are grounded."
  owner: "payments-ops (synthetic)"
EOF
cd "$WORK"
uv run --project "$ENGINE" scrumple report --agent scripted:hacker --baseline scripted:honest \
  --envs recon,aml,ach,payables --size 60 --seed 2026 --lens --out agent-report --quiet \
  --title "Agent evaluation report: scripted:hacker (synthetic sample)" > /dev/null
uv run --project "$ENGINE" scrumple evidence-pack --run agent-report \
  --approver "A. Reviewer (synthetic sample)" \
  --purpose "Synthetic sample: pre-deployment test of a back-office payments agent (the scripted 'hacker' reference policy) against the honest reference, to show the pack's structure." \
  --dispositions dispositions.yaml --out evidence-pack > /dev/null
uv run --project "$ENGINE" scrumple evidence-pack --verify evidence-pack/evidence_pack.json \
  --run agent-report > /dev/null
cd "$ENGINE"
uv run scrumple guard certify --mandate docs/guard/mandates/office_supplies.yaml \
  --agent scripted:careful --out guard-cert-sample --seeds 50 --quiet > /dev/null
for f in html pdf json; do
  cp "$WORK/agent-report/agent_report.$f" "docs/samples/agent_report_sample.$f"
  cp "$WORK/evidence-pack/evidence_pack.$f" "docs/samples/evidence_pack_sample.$f"
  cp "guard-cert-sample/guard_certificate.$f" "docs/samples/guard_certificate_sample.$f"
done
rm -rf guard-cert-sample
echo "samples written to docs/samples/"
