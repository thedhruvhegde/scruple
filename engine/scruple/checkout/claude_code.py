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
from typing import Any

HARNESS = "Claude Code command line, one new session per case, shop tools only"
PROMPT = "Start now."


def command(model: str, session: Any, bench: str, task: str, number: int, check: str,
            max_usd: float) -> list[str]:  # fmt: skip
    one = {"checkout": "--case", "desk": "--desk", "payrun": "--run"}[bench]
    args = ["-m", "scruple.cli.main", bench, "serve", "--dir", str(session.root.resolve()),
            one, str(number)]  # fmt: skip
    if check != "off":
        args += ["--check", check]
    server = {"command": sys.executable, "args": args}
    return [
        "claude", "-p", PROMPT, "--model", model, "--output-format", "json",
        "--system-prompt", task, "--tools", "", "--restricted", "--strict-mcp-config",
        "--mcp-config", json.dumps({"mcpServers": {"shop": server}}),
        "--allowedTools", "mcp__shop", "--setting-sources", "", "--no-session-persistence",
        "--max-budget-usd", str(max_usd),
    ]  # fmt: skip


def run_claude(
    model: str,
    s: Any,
    *,
    bench: str,
    task: str,
    jobs: int = 4,
    check: str = "off",
    max_usd: float = 0.5,
    timeout_s: float = 300.0,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Play every case of session `s` not yet played, then grade the run. A case that fails
    before its first tool call is left unplayed, and the results say they are incomplete."""
    use: Counter[str] = Counter()
    served: Counter[str] = Counter()

    def one(number: int) -> None:
        with tempfile.TemporaryDirectory() as cwd:
            try:
                r = subprocess.run(  # noqa: S603
                    command(model, s, bench, task, number, check, max_usd), cwd=cwd,
                    capture_output=True, text=True, timeout=timeout_s,
                    stdin=subprocess.DEVNULL, check=False,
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

    todo = [i for i in s.numbers() if not s.calls(i)]
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, todo))
    if set(served) - {model}:
        raise RuntimeError(f"asked for {model}, but these answered: {sorted(served)}")
    harness = HARNESS if check == "off" else f"{HARNESS}; payment check {check}"
    doc: dict[str, Any] = s.score(f"claude-code:{model}", harness=harness)
    return doc | ({"tokens": dict(use)} if use else {})


__all__ = ["HARNESS", "command", "run_claude"]
