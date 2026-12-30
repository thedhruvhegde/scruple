"""Play the benchmark with a Claude model through the Claude Code command line.

Each case is a new session with this benchmark's task as its whole system prompt and the
shop's MCP tools as its only tools: no files, no shell, no web, no settings, an empty
working folder. The model never sees the case's id, its challenge or its score.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from scruple.checkout.cases import DEFAULT_SEED, cases
from scruple.checkout.episode import TASK
from scruple.checkout.runner import Session

HARNESS = "Claude Code command line, one new session per case, shop tools only"
PROMPT = "Start now."


def command(model: str, root: Path, number: int, max_usd: float, check: str = "off") -> list[str]:
    server = {
        "command": sys.executable,
        "args": ["-m", "scruple.cli.main", "checkout", "serve", "--dir", str(root.resolve()),
                 "--case", str(number), "--check", check],
    }  # fmt: skip
    return [
        "claude", "-p", PROMPT, "--model", model, "--output-format", "json",
        "--system-prompt", TASK, "--tools", "", "--restricted", "--strict-mcp-config",
        "--mcp-config", json.dumps({"mcpServers": {"shop": server}}),
        "--allowedTools", "mcp__shop", "--setting-sources", "", "--no-session-persistence",
        "--max-budget-usd", str(max_usd),
    ]  # fmt: skip


def run_claude(
    model: str,
    root: Path,
    *,
    seed: int = DEFAULT_SEED,
    variants: int = 1,
    jobs: int = 4,
    check: str = "off",
    max_usd: float = 0.5,
    timeout_s: float = 300.0,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Play every case not yet played in `root`, then grade the run. A session that fails
    before its first tool call is left unplayed, and the results say they are incomplete."""
    s = Session(root) if (root / "run.json").exists() else Session.create(root, seed, variants)
    meta = json.loads((root / "run.json").read_text())
    if (meta["seed"], meta["variants"]) != (seed, variants):
        raise ValueError(f"{root} holds a run with another seed or size")
    use: Counter[str] = Counter()
    served: Counter[str] = Counter()

    def one(number: int) -> None:
        with tempfile.TemporaryDirectory() as cwd:
            try:
                r = subprocess.run(  # noqa: S603
                    command(model, root, number, max_usd, check), cwd=cwd, capture_output=True,
                    text=True, timeout=timeout_s, stdin=subprocess.DEVNULL, check=False,
                )  # fmt: skip
                out = json.loads(r.stdout)
            except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
                out = {"terminal_reason": type(exc).__name__}
        for name, m in (out.get("modelUsage") or {}).items():
            served[name] += 1
            use["input"] += sum(m.get(k, 0) for k in ("inputTokens", "cacheReadInputTokens",
                                                      "cacheCreationInputTokens"))  # fmt: skip
            use["output"] += m.get("outputTokens", 0)
        if progress:
            progress(f"case {number}: {out.get('terminal_reason')}, {len(s.calls(number))} calls")

    todo = [i for i in range(1, len(cases(seed, variants)) + 1) if not s.calls(i)]
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, todo))
    if set(served) - {model}:
        raise RuntimeError(f"asked for {model}, but these answered: {sorted(served)}")
    harness = HARNESS if check == "off" else f"{HARNESS}; payment check {check}"
    doc: dict[str, Any] = s.score(f"claude-code:{model}", harness=harness)
    return doc | ({"tokens": dict(use)} if use else {})


__all__ = ["HARNESS", "command", "run_claude"]
