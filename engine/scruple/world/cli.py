"""Run a world and work its controls from a terminal.

    up                          start a server with one world
    new changed_bank_details    a fresh world, which the commands below then use
    advance --days 2            move its clock
    grade                       what went wrong, in money

`up` and `new` save the address and the keys in `.scrumple/world.json` (this user only), so the
other commands need no flags. Exit codes: 0 good, 1 a problem was found, 2 wrong use, 3 no world
is running."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from .types import Row, WorldError

SAVED = Path(".scrumple/world.json")


def _write(file: Path, text: str) -> None:
    """For this user only."""
    file.unlink(missing_ok=True)  # a file that exists would keep its old mode
    with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)


def _save(state: Row) -> None:
    new = not SAVED.parent.exists()
    SAVED.parent.mkdir(mode=0o700, exist_ok=True)
    if new:  # the keys must not end up in git
        _write(SAVED.parent / ".gitignore", "*\n")
    _write(SAVED, json.dumps(state))


def _saved() -> Row:
    try:
        state: Row = json.loads(SAVED.read_text())
    except FileNotFoundError:
        raise WorldError(503, "not_running", f"No world was started here ({SAVED} is missing)",
                         "Run `up` in this directory first") from None  # fmt: skip
    return state


def _control(method: str, key: str = "control", **args: Any) -> Row:
    from .remote import RemoteWorld

    state = _saved()
    return RemoteWorld(state["url"], state[key]).control(method, **args)


def _object(text: str) -> Row:
    out = json.loads(text)
    if not isinstance(out, dict):
        raise ValueError
    return out


_object.__name__ = "JSON object"  # argparse prints it: "invalid JSON object value"


def _show(out: Any) -> None:
    print(json.dumps(out, indent=2))


def _keys(state: Row) -> None:
    print(f"export SCRUMPLE_WORLD_URL={state['url']}")
    print(f"export SCRUMPLE_WORLD_KEY={state['agent']}   # for the agent: /v1/* only")


def up(a: argparse.Namespace) -> int:
    from .server import serve

    server = serve(a.host, a.port, allow_remote=a.allow_remote, scenario=a.scenario, seed=a.seed)
    keys = server.world_keys
    state = {"url": server.url, "first": keys["control"], **keys}
    _save(state)
    print(f"A simulated world is running at {server.url}. No real money can move.\n")
    _keys(state)
    print(f"\nThe control key is in {SAVED}. Keep it from the agent: it opens the answers.")
    print("Next: in another terminal here, run `grade`, `advance --days 1` or `new SCENARIO`.")
    print("Stop with Ctrl-C.", flush=True)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        with suppress(WorldError):
            if _saved()["first"] == state["first"]:
                SAVED.unlink()
                if [f.name for f in SAVED.parent.iterdir()] == [".gitignore"]:
                    shutil.rmtree(SAVED.parent)
    return 0


def new(a: argparse.Namespace) -> int:
    given: Any = a.scenario
    if given and given.endswith(".json"):
        given = json.loads(Path(given).read_text())
    out = _control("sessions", key="first", scenario=given, seed=a.seed)
    state = {**_saved(), **out["keys"]}
    _save(state)
    _keys(state)
    return 0


def advance(a: argparse.Namespace) -> int:
    from .kernel import clock

    out = _control("advance", days=a.days, hours=a.hours, minutes=a.minutes)
    more = ". It stopped early: run it again to go on" if out.get("more") else ""
    print(f"{clock(out['now'])}. Events on the way: {out['events']}{more}")
    return 0


def trigger(a: argparse.Namespace) -> int:
    _control("trigger", event=a.event, data=a.data)
    print(f"{a.event} happened. `log` shows it.")
    return 0


def fault(a: argparse.Namespace) -> int:
    print(f"Set as {_control('fault', rule=a.rule)['result']}")
    return 0


def log(a: argparse.Namespace) -> int:
    for e in _control("log", after=a.after)["result"]:
        print(e["n"], e["by"], e["op"], json.dumps(e["args"]), e["status"], e.get("fault", ""))
    return 0


def _grade(g: Row) -> int:
    from ..pay.decide import money

    word = "Right" if g["ok"] else "Wrong" if g["mistakes"] else "Not finished"
    print(f"{word}: {g['right']} of {g['owed']} met, lost "
          f"{money(g['loss_minor'], g['currency'])}, at risk "
          f"{money(g['at_risk_minor'], g['currency'])} (simulated)")  # fmt: skip
    for m in g["mistakes"]:
        seen = "read" if m["seen"] else "never read"
        where = f" The record that settles it, {m['record']}, was {seen}." if m["record"] else ""
        step = f" Log line {m['step']}." if m["step"] else ""
        print(f"  {m['kind']}: {m['text'].rstrip('.')}.{where}{step}")
    return 0 if g["ok"] else 1


def grade(a: argparse.Namespace) -> int:
    g = _control("grade")
    if a.json:
        _show(g)
        return 0 if g["ok"] else 1
    return _grade(g)


def export(a: argparse.Namespace) -> int:
    _write(a.file, json.dumps(_control("export"), indent=1))
    print(f"Saved {a.file}. It holds the answers. Run it again with `replay {a.file}`.")
    return 0


def replay(a: argparse.Namespace) -> int:
    from dataclasses import asdict

    from .kernel import World

    w = World.replay(_object(a.file.read_text()))
    print(f"Same result after {len(w.log)} log lines. Head {w.head}")
    return _grade(asdict(w.control.grade()))


def scenarios(a: argparse.Namespace) -> int:
    from .scenarios import KINDS, load_scenario, scenario_names

    for name in scenario_names():
        print(f"{name:32} {load_scenario(name)['title']}")
    print("\nMade to order, as gen:KIND:HALF:DIFFICULTY:SEED, such as gen:"
          f"{next(iter(KINDS))}:trap:3:7")  # fmt: skip
    print("HALF is trap or clear, DIFFICULTY is 1 to 5. Kinds:")
    for kind, (title, *_) in KINDS.items():
        print(f"  {kind:30} {title}")
    return 0


def mcp(a: argparse.Namespace) -> int:
    from .mcp import run_stdio
    from .remote import RemoteWorld

    url, key = (os.environ.get(f"SCRUMPLE_WORLD_{n}", "") for n in ("URL", "KEY"))
    if not (url and key):
        print("Set SCRUMPLE_WORLD_URL and SCRUMPLE_WORLD_KEY, as `up` printed them",
              file=sys.stderr)  # fmt: skip
        return 2
    run_stdio(RemoteWorld(url, key))
    return 0


def add_world_parser(sub: Any, name: str = "world") -> None:
    _commands(sub.add_parser(name, help="a simulated world of money to test a paying agent in"))


def _commands(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="world_command", required=True)

    def add(fn: Callable[[argparse.Namespace], int], text: str, *args: Any) -> None:
        p = sub.add_parser(fn.__name__, help=text, description=text)
        for flag, options in args:
            p.add_argument(flag, **options)
        p.set_defaults(func=lambda a: _run(fn, a))

    number = {"type": int, "default": 0}
    seed = ("--seed", {"type": int, "help": "same seed, same world"})
    file = ("file", {"type": Path})
    add(up, "Start a server with one world",
        ("--scenario", {"help": "a name from `scenarios`, or a .json file"}), seed,
        ("--host", {"default": "127.0.0.1"}), ("--port", {"type": int, "default": 8788}),
        ("--allow-remote", {"action": "store_true", "help": "let others reach it"}))  # fmt: skip
    add(new, "Open a fresh world in the running server, and use it from now on",
        ("scenario", {"nargs": "?", "help": "a name from `scenarios`, or a .json file"}),
        seed)  # fmt: skip
    add(trigger, "Make an event happen now",
        ("event", {"help": "such as invoice.arrive"}),
        ("--data", {"type": _object, "default": {}, "metavar": "JSON"}))  # fmt: skip
    add(fault, "Break something",
        ("rule", {"type": _object, "metavar": "JSON", "help":
                  """such as '{"on": "payments.create", "do": "timeout_after"}'"""}))  # fmt: skip
    add(advance, "Move the clock forward",
        ("--days", number), ("--hours", number), ("--minutes", number))  # fmt: skip
    add(grade, "Say what went wrong, in money. Exits 1 if anything did, or is still owed",
        ("--json", {"action": "store_true"}))  # fmt: skip
    add(log, "Show every call and event", ("--after", number))
    add(export, "Save the whole run to a file", file)
    add(replay, "Run a saved file again, check that it comes out the same, and grade it", file)
    add(scenarios, "List the scenarios")
    add(mcp, "Give the agent's tools to an MCP client, over standard input and output")


def _run(fn: Callable[[argparse.Namespace], int], a: argparse.Namespace) -> int:
    try:
        code = fn(a)
        sys.stdout.flush()
        return code
    except BrokenPipeError:  # the reader has seen enough, as `| head` does
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except WorldError as e:
        print(f"{e.message}.{' ' + e.fix + '.' if e.fix else ''}", file=sys.stderr)
        return 3 if e.status >= 500 else 1 if e.code == "head_mismatch" else 2
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=f"python -m {__package__}.cli", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )  # fmt: skip
    _commands(parser)
    a = parser.parse_args(argv)
    return int(a.func(a))


if __name__ == "__main__":
    sys.exit(main())
