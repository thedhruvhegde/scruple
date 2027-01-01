"""The `scrumple` command. Arguments and printing only; the work is in the files beside it.

Exit codes: 0 good, 1 a problem was found, 2 used wrongly, 3 something could not be reached."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ..canon import plain
from ..decide import money
from ..model import PayError
from .project import GOOD, PROBLEM, UNREACHABLE, WRONG_USE, CliError, load

HOME = ".scrumple"
Args = argparse.Namespace


def out(text: str = "") -> None:
    print(text, flush=True)


def as_json(x: Any) -> None:
    out(json.dumps(x, indent=2, default=str))


def init(a: Args) -> int:
    from . import init as work

    folder = Path.cwd().resolve()
    if a.undo:
        names = work.undo(folder)
        out(f"Taken back: {', '.join(names) or 'nothing was left to change'}")
        out("Your receipts are still in .scrumple/.")
        return GOOD
    plan = work.plan(folder, a.tool)
    files = plan.pop("files")
    go = a.yes and not a.dry_run
    if go and files:
        work.apply(files, folder)
    if a.json:
        names = [str(p.relative_to(folder)) for p in files]
        as_json({**plan, "files": names, "diff": work.show(files, folder), "written": go})
        return GOOD if plan["tools"] else PROBLEM
    out(f"Agent framework: {', '.join(plan['frameworks']) or 'none found'}")
    for t in plan["tools"]:
        f = t["fields"]
        out(f"Payment tool: {t['target']}{' (already has the check)' if t['guarded'] else ''}")
        out("  " + ", ".join(f"{k}={v}" for k, v in f.items()))
        if t["unchecked"]:
            out(f"  not checked: {', '.join(t['unchecked'])}")
        if "reference" not in f:
            out("  No argument looks like the invoice or order. Without one, the same amount to")
            out("  the same payee is paid once and then always stopped. Add one if you can.")
    for s in plan["needs_you"]:
        out(f"Not touched: {s['tool']}: {s['why']}")
    for name in plan["unread"]:
        out(f"Could not read {name}")
    if not plan["tools"]:
        out("\nNo payment tool was found that could be wrapped for you. Nothing was written.")
        out("Put this above the function that pays, with your own argument names:\n")
        out('    @scrumple.guard(pay, scrumple.Fields(amount="...", payee="...", reference="..."))')
        out("\nNext: see docs/pay/START.md, or run `scrumple trigger` to see the check work.")
        return PROBLEM
    if not files:
        out("\nEverything is already in place. Next: scrumple test")
        return GOOD
    out("\n" + work.show(files, folder) + "\n")
    out("Check the argument names, the unit and the rail above: they are guesses from the code.")
    out("If an argument that is not checked says who gets the money, name it in Fields.")
    out('unit="major" means 12.50 is 12.50; unit="minor" means 1250 is 12.50.')
    if a.dry_run:
        out("\nNothing was written. Next: scrumple init --yes")
        return GOOD
    if not go:
        if not _agreed("Write these changes? [y/N] "):
            out("Nothing was written.")
            return GOOD
        work.apply(files, folder)
    out("Written. `scrumple init --undo` takes it back.")
    out("The mode is watch: your payments still go through as before.")
    out("Next: scrumple test")
    return GOOD


def _agreed(question: str) -> bool:
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        raise CliError("\nNobody is here to answer. Use --yes, or --dry-run to look") from None


def test(a: Args) -> int:
    from . import test as work

    found = work.check(load(), a.case)
    failed = [r for _, r in found if r.ok is False]
    if a.json:
        as_json(work.as_json(found))
        return PROBLEM if failed else GOOD
    out(work.table(found, steps=bool(a.case)))
    ran = sum(r.ok is not None for _, r in found)
    out(f"\n{ran - len(failed)} of {ran} passed, {len(found) - ran} skipped. All simulated: the "
        "code inside your function did not run, and no money moved.")  # fmt: skip
    out("This tests your argument mapping, your mandate and the check. It does not test the "
        "provider call.")  # fmt: skip
    if failed:
        out("Next: fix Fields(...) above the function, or the mandate in scrumple_setup.py")
        return PROBLEM
    out("Next: run your agent once, then scrumple verify")
    return GOOD


def doctor(a: Args) -> int:
    from .doctor import look

    checks = look(load(), time.time_ns() // 1_000_000)
    bad = [c for c in checks if c.ok is False]
    if a.json:
        as_json([{"ok": c.ok, "text": c.text, "fix": c.fix} for c in checks])
        return PROBLEM if bad else GOOD
    for c in checks:
        out(f"{ {True: 'ok  ', False: 'BAD ', None: 'note'}[c.ok] }  {c.text}")
        if c.fix:
            out(f"      {c.fix}")
    out(f"\n{len(bad)} problem(s). This reads Python files only. An agent with a shell, or with "
        "the provider's key, can still go round a check that runs in its own process.")  # fmt: skip
    out(f"Next: {'fix the lines marked BAD' if bad else 'scrumple ci init'}")
    return PROBLEM if bad else GOOD


def verify(a: Args) -> int:
    from . import receipts as work

    path = Path(a.receipt) if a.receipt else None
    if path is not None and path.exists():
        if not a.key:
            raise CliError("Say whose key it should be signed with: --key PUBLIC_KEY")
        found, public, whole = work.from_file(path), a.key, False
    else:
        pay = load().pay()
        found, public, whole = pay.receipts, a.key or pay.signer.public, True
        if a.receipt:
            found, whole = [work.find(found, a.receipt)], False
    if not found:
        out("No receipts yet. Next: run your agent once, or make a payment with your tool.")
        return GOOD
    scales = {r.body["intent"]["id"]: r.body["intent"].get("scale")
              for r in found if "currency" in r.body["intent"]}  # fmt: skip
    for r in found[-10:]:
        out(f"{r.digest[:12]}  {work.title(r, scales)}")
        for why in work.reasons(r):
            out(f"{'':14}{why}")
    bad = work.wrong(found, public, whole)
    if bad is not None:
        out(f"\nReceipt {found[bad].digest[:12]} does NOT verify: it was changed, signed with "
            "another key, or one before it is missing.")  # fmt: skip
        return PROBLEM
    out(f"\n{len(found)} receipt(s) verify. Public key: {public}")
    if whole:
        out("Nothing was changed or taken out between them. Receipts cut from the end, or a chain "
            "signed again with the key in .scrumple, would not show.")  # fmt: skip
        out("Next: scrumple holds shows what waits for a person.")
    return GOOD


def holds(a: Args) -> int:
    from . import receipts as work

    pay = load().pay()
    waiting, sent = [h.receipt for h in work.holds(pay)], work.unfinished(pay)
    if a.json:
        as_json({"held": [r.to_dict() for r in waiting], "unfinished": [plain(s) for s in sent]})
        return GOOD
    for s in sent:
        out(f"{s.intent[:12]}  no final answer yet: {money(s.amount_minor, s.currency, s.scale)} "
            f"to {s.payee} for {s.reference or 'no reference'}")  # fmt: skip
    if sent:
        out("Ask the provider what became of each one, and then: "
            "scrumple settle ID paid|failed --by YOUR_NAME\n")  # fmt: skip
    for r in waiting:
        out(f"{r.body['intent']['id'][:12]}  {work.title(r)}")
        for why in work.reasons(r):
            out(f"{'':14}{why}")
    if not waiting:
        out("Nothing waits for a person." + (
            " In watch mode nothing is held." if pay.mode == "watch" else ""))  # fmt: skip
        return GOOD
    out("\nNext: scrumple approve ID --by YOUR_NAME")
    return GOOD


def approve(a: Args) -> int:
    from . import receipts as work

    r = work.approve(load().pay(), a.id, a.by)
    out(f"Approved by {a.by}: {work.title(r).split(maxsplit=1)[1]}")
    out("It covers this exact payment and the reasons shown. Nothing has been paid yet.")
    out("Next: let the agent make the same call again.")
    return GOOD


def settle(a: Args) -> int:
    from . import receipts as work

    s = work.settle(load().pay(), a.id, a.result == "paid", a.by)
    what = f"{money(s.amount_minor, s.currency, s.scale)} to {s.payee}"
    out(f"{what}: {a.by} says {a.result}. That is signed and written down.")
    out("It will not be paid again." if a.result == "paid" else
        "The budget is free again. Next: let the agent make the same call again.")  # fmt: skip
    return GOOD


def listen(a: Args) -> int:
    from . import listen as work

    url, project = work.check_url(a.forward_to), load()
    pay, key = project.pay(), work.signing_secret(project.folder / HOME)
    out(f"Signing secret: {key}")
    seen = 0 if a.once else len(pay.receipts)
    if a.once:
        return GOOD if work.deliver(pay.receipts, url, key, say=out) else UNREACHABLE
    out(f"Sending new receipts to {url}. Stop with Ctrl-C.")
    try:
        while True:
            new = pay.receipts[seen:]
            seen += len(new)
            work.deliver(new, url, key, say=out)
            time.sleep(0.5)
    except KeyboardInterrupt:
        return GOOD


def ci(a: Args) -> int:
    from .ci import write

    path = write(load().folder)
    out(f"Wrote {path}. It runs `scrumple doctor` and `scrumple test` on every push.")
    out("Next: commit it with scrumple.json and scrumple_setup.py.")
    return GOOD


def mcp(a: Args) -> int:
    from ..adapters import mcp as proxy

    command = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not command:
        raise CliError("Say how to start the payment server: "
                       "scrumple mcp proxy --config FILE -- COMMAND")  # fmt: skip
    return asyncio.run(proxy.run(a.config, command))


def up(a: Args) -> int:
    from ...world import cli as world

    out("The commands named below start with `scrumple world`, such as `scrumple world grade`.\n")
    return world.main(["up", *(["--scenario", a.scenario] if a.scenario else []),
                       "--port", str(a.port)])  # fmt: skip


def trigger(a: Args) -> int:
    from .trigger import names, play

    if not a.scenario:
        for name, title in names():
            out(f"{name:<32} {title}")
        out("\nNext: scrumple trigger changed_bank_details")
        return GOOD
    for line in play(a.scenario):
        out(line)
    return GOOD


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scrumple", description="One check before an agent's payment, and a simulated world "
        "to test it in.", epilog="Exit codes: 0 good, 1 a problem was found, 2 used wrongly, "
        "3 something could not be reached.")  # fmt: skip
    sub = p.add_subparsers(required=True, metavar="COMMAND")

    def add(name: str, run: Callable[[Args], int], text: str, to: Any = sub) -> Any:
        c = to.add_parser(name, help=text, description=text)
        c.set_defaults(run=run)
        return c

    c = add("init", init, "find your payment tools and put the check in front of them")
    c.add_argument("--dry-run", action="store_true", help="show the changes and write nothing")
    c.add_argument("--yes", action="store_true", help="write without asking")
    c.add_argument("--json", action="store_true", help="print JSON; writes only with --yes")
    c.add_argument("--undo", action="store_true", help="take the last init back")
    c.add_argument("--tool", action="append", default=[], metavar="MODULE:FUNCTION",
                   help="only this tool; may be given again")  # fmt: skip
    c = add("test", test, "run simulated cases against your own tool's mapping and mandate")
    c.add_argument("--case", action="append", default=[], help="only this case, step by step")
    c.add_argument("--json", action="store_true")
    c = add("doctor", doctor, "find payments that go round the check")
    c.add_argument("--json", action="store_true")
    c = add("verify", verify, "check the signature on a receipt, or on all of them")
    c.add_argument("receipt", nargs="?", help="the start of a receipt's id, or a file")
    c.add_argument("--key", help="the public key it must be signed with; yours if left out")
    c = add("holds", holds, "list the payments that wait for a person, and those with no answer")
    c.add_argument("--json", action="store_true")
    c = add("approve", approve, "say yes to one held payment")
    c.add_argument("id", help="the start of the id shown by `scrumple holds`")
    c.add_argument("--by", required=True, metavar="NAME", help="who approves it")
    c = add("settle", settle, "say what became of a payment that got no answer")
    c.add_argument("id", help="the start of the id shown by `scrumple holds`")
    c.add_argument("result", choices=("paid", "failed"), help="what the provider told you")
    c.add_argument("--by", required=True, metavar="NAME", help="who asked the provider")
    c = add("listen", listen, "send every new receipt to your webhook handler, signed")
    c.add_argument("--forward-to", required=True, metavar="URL")
    c.add_argument("--once", action="store_true", help="send all receipts so far, then stop")
    c = add("trigger", trigger, "play one simulated payment, with the check and without")
    c.add_argument("scenario", nargs="?", help="leave out to list them")
    c = add("up", up, "start the simulated world on this machine")
    c.add_argument("--scenario")
    c.add_argument("--port", type=int, default=8788)
    _world(sub)
    inner = sub.add_parser("ci", help="run the checks on every pull request")
    add("init", ci, "write a GitHub Actions file", inner.add_subparsers(required=True))
    inner = sub.add_parser("mcp", help="put the check in front of a payment MCP server")
    c = add("proxy", mcp, "pass everything through, and check the payment tools",
            inner.add_subparsers(required=True))  # fmt: skip
    c.add_argument("--config", required=True, help="a JSON file that names the payment tools")
    c.add_argument("command", nargs=argparse.REMAINDER, help="-- and how to start the server")
    return p


def _world(sub: Any) -> None:
    from ...world.cli import add_world_parser

    add_world_parser(sub)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["verify"] and "--key" in args[:-1]:  # one key in 64 starts with a dash
        n = args.index("--key")
        args[n : n + 2] = [f"--key={args[n + 1]}"]
    a = parser().parse_args(args)
    run = getattr(a, "run", None) or a.func
    try:
        return int(run(a))
    except CliError as e:
        print(e, file=sys.stderr)
        return e.exit_code
    except PayError as e:
        print(f"{e} ({e.code})", file=sys.stderr)
        return WRONG_USE
    except BrokenPipeError:  # `| head`: what is left to say has no reader
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        return PROBLEM


__all__ = ["GOOD", "PROBLEM", "UNREACHABLE", "WRONG_USE", "main"]
