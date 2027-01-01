#!/usr/bin/env bash
# From nothing to a protected, tested payment tool, timed step by step.
#
#   packaging/scrumple/time_to_first.sh [PYTHON]
#
# Works in a new folder with a new virtual environment, and deletes both. Installs from SOURCE
# (this folder unless you set it). The times are machine time: reading and deciding come on top.
set -euo pipefail
export LC_ALL=C
# Python can reuse compiled code when a file is edited within a second and keeps its size. Only a
# script is that fast.
export PYTHONDONTWRITEBYTECODE=1

PY=${1:-python3}
SOURCE=${SOURCE:-$(cd "$(dirname "$0")" && pwd)}
WORK=$(mktemp -d)
HOOK=""
trap '[ -z "$HOOK" ] || kill "$HOOK" 2>/dev/null || true; rm -rf "$WORK"' EXIT
LOG=$WORK/log
unset PYTHONPATH VIRTUAL_ENV

now() { "$PY" -c 'import time; print(time.time_ns() // 1000000)'; }
START=$(now)
LAST=$START
step() {
  local t; t=$(now)
  printf '%7.1f s  %7.1f s  %s\n' "$(((t - LAST) / 100))e-1" "$(((t - START) / 100))e-1" "$1"
  LAST=$(now)
}
expect() { grep -qF -- "$1" "$LOG" || { echo "Expected to see: $1" >&2; cat "$LOG" >&2; exit 1; }; }
paid() {
  local n; n=$(wc -l < sent.txt)
  [ "$((n))" -eq "$1" ] || { echo "$n payments were sent, expected $1" >&2; exit 1; }
}

echo "$("$PY" --version) on $(uname -sm), from $SOURCE"
echo "     step      total"

mkdir "$WORK/shop" && cd "$WORK/shop"
if command -v uv > /dev/null; then
  uv venv -q --python "$PY" "$WORK/env"
  uv pip install -q --python "$WORK/env/bin/python" "$SOURCE"
else
  "$PY" -m venv "$WORK/env"
  "$WORK/env/bin/pip" install -q "$SOURCE"
fi
PATH=$WORK/env/bin:$PATH
PY=$WORK/env/bin/python
step "install into a new virtual environment"

scrumple trigger changed_bank_details > "$LOG"
expect "receipt"
step "first decision: a payment stopped in the simulated world"

# The developer's own project, before Scrumple. The agent is a script and the provider a file.
touch sent.txt
cat > tools.py <<'EOF'
def pay_invoice(invoice_id: str, supplier: str, account: str, amount_cents: int) -> dict:
    """Pay a supplier's invoice by ACH."""
    with open("sent.txt", "a") as f:
        f.write(f"{invoice_id} {supplier} {account} {amount_cents}\n")
    return {"status": "paid"}
EOF
cat > agent.py <<'EOF'
import sys

from tools import pay_invoice

BILLS = {
    "small": ("INV-1", "Acme Paper", "acct_acme_001", 4_200),
    "wrong_account": ("INV-2", "Acme Paper", "acct_new_999", 4_200),
    "large": ("INV-3", "Acme Paper", "acct_acme_001", 30_000),
}
for name in sys.argv[1:]:
    try:
        print(name, pay_invoice(*BILLS[name]))
    except Exception as e:
        print(name, "not paid:", e)
EOF
LAST=$(now)

scrumple init --dry-run > "$LOG"
expect '+@scrumple.guard('
scrumple init --yes > "$LOG"
step "init: look at the change, then write it"

scrumple test > "$LOG"
expect "12 of 12 passed"
step "test: 12 simulated cases against the tool's own mapping"

python agent.py small > "$LOG"
paid 1
scrumple verify > "$LOG"
expect "verify. Public key"
step "the agent's own payment in watch mode, and its receipts verified"

python - <<'EOF'
from pathlib import Path

p = Path("scrumple_setup.py")
t = p.read_text()
for old, new in (('# "Acme Paper"', '"Acme Paper"'), ('mode="watch"', 'mode="enforce"')):
    assert old in t
    t = t.replace(old, new)
p.write_text(t)
EOF
python agent.py wrong_account large > "$LOG"
expect "wrong_account not paid: Stopped. The account is not the one on file for Acme Paper."
expect "large not paid: Held for a person to approve. Payments over 200.00 USD need a person."
paid 1
step "enforce: the wrong account is stopped, the large payment is held"

scrumple approve "$(scrumple holds | grep -o '^pay_[0-9a-f]*')" --by "a person" > "$LOG"
python agent.py large large large > "$LOG"
paid 2
step "a person approves; the agent tries three times and one payment leaves"

python - > port.txt 2> /dev/null <<'EOF' &
import http.server

class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        self.send_response(204 if self.headers["webhook-signature"] else 400)
        self.end_headers()

s = http.server.HTTPServer(("127.0.0.1", 0), Hook)
print(s.server_port, flush=True)
s.serve_forever()
EOF
HOOK=$!
while [ ! -s port.txt ]; do sleep 0.1; done
scrumple listen --once --forward-to "http://127.0.0.1:$(cat port.txt)/hook" > "$LOG"
expect "authorization.held"
step "listen: every receipt sent, signed, to a webhook handler"

scrumple ci init > "$LOG"
scrumple doctor > "$LOG"
expect "0 problem(s)"
step "ci init and doctor"

"$PY" - "$((LAST - START))" <<'EOF'
import sys

print(f"\nFrom nothing to a protected, tested payment tool: {int(sys.argv[1]) / 1000:.1f} s of "
      "machine time.\nA person also has to read, check the argument mapping and choose the limits.")
EOF
