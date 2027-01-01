"""See why an agent lost money in a simulated world, and keep it from happening again.

    open                     a local page for a live world, or for a saved run
    incident FILE --out S    turn a production incident into a scenario
    check --before A --after B --pairs 50
                             compare two agents or policies, and fail on a real regression

Exit codes: 0 good, 1 a regression, 2 wrong use or bad input, 3 the port is in use."""

from __future__ import annotations

import argparse
import errno
import json
import os
import signal
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from scruple.world import WorldError

from .types import DebugError


def _read(file: Path) -> dict[str, Any]:
    try:
        doc = json.loads(file.read_text())
    except (OSError, ValueError, RecursionError) as e:
        raise DebugError("bad_file", f"Cannot read {file}: {e}") from e
    if not isinstance(doc, dict):
        raise DebugError("bad_file", f"{file} does not hold one JSON object")
    return doc


def _new(*files: Path | None) -> None:
    """Refuse to overwrite, before any work is done."""
    for f in files:
        if f and f.exists():
            raise DebugError("file_exists", f"{f} is already there", "Choose another name")


def _write(file: Path, doc: Any) -> None:
    with file.open("x") as f:
        f.write(json.dumps(doc, indent=1) + "\n")


def open_page(a: argparse.Namespace) -> int:
    from .server import serve
    from .tape import load

    sessions = [load(_read(a.file))] if a.file else []
    try:
        server = serve(port=a.port, scenario=a.scenario, seed=a.seed, sessions=sessions)
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        print(f"Port {a.port} is in use. Choose another with --port, or 0 for any.",
              file=sys.stderr)  # fmt: skip
        return 3
    print("A simulated world is running. No real money can move.\n")
    print(f"Open this page:  {server.page}")
    print("Its address holds the control key, which opens the answers: keep it from the agent.\n")
    print("Point your agent here:")
    print(f"export SCRUMPLE_WORLD_URL={server.url}")
    print(f"export SCRUMPLE_WORLD_KEY={server.world_keys['agent']}   # for the agent: /v1/* only")
    print("\nStop with Ctrl-C.", flush=True)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def incident(a: argparse.Namespace) -> int:
    from .incident import make

    _new(a.out, a.session)
    if a.session and a.session.resolve() == a.out.resolve():
        raise DebugError("same_file", "--out and --session name the same file")
    made = make(_read(a.file))
    _write(a.out, made.scenario)
    print(f"Saved {a.out}: {made.scenario['title']} ({made.scenario['name']})")
    print(f"It shows: {', '.join(made.mistakes)}")
    if a.session:
        from .tape import dump

        _write(a.session, dump(made.session))
        print(f"Saved {a.session}: the recorded payments. Look at them with `open {a.session}`")
    print("\nBefore you share it:", *made.notes, sep="\n- ")
    return 0


def check(a: argparse.Namespace) -> int:
    from .check import agent, check, saved, scenarios

    _new(a.out)
    over, named = scenarios(a.names, a.pairs), scenarios(a.names) if a.names else {}
    report = check(agent(a.before), agent(a.after), over, runs=a.runs, named=named)
    text = report.text
    if a.out:
        _write(a.out, saved(report))
        text += f"\nSaved {a.out}"
    try:
        print(text, flush=True)
    except BrokenPipeError:  # `| head` has read enough. The exit code still counts
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return 0 if report.ok else 1


def add_debug_parser(sub: Any, name: str = "debug") -> None:
    _commands(sub.add_parser(
        name, help="see why an agent lost money, and keep it from happening again"))  # fmt: skip


def _commands(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="debug_command", required=True)

    def add(name: str, fn: Callable[[argparse.Namespace], int], text: str, *args: Any) -> None:
        p = sub.add_parser(name, help=text, description=text)
        for flag, options in args:
            p.add_argument(flag, **options)
        p.set_defaults(func=lambda a: _run(fn, a))

    spec = {"required": True, "metavar": "AGENT",
            "help": "naive, careful, python:MODULE:FUNCTION or policy:FILE.json"}  # fmt: skip
    add("open", open_page, "Show a live world, or a saved run, on a local page",
        ("file", {"nargs": "?", "type": Path, "help": "a saved run"}),
        ("--scenario", {"help": "a scenario name, or a .json file"}),
        ("--seed", {"type": int, "help": "same seed, same world"}),
        ("--port", {"type": int, "default": 8788}))  # fmt: skip
    add("incident", incident, "Turn a production incident into a scenario",
        ("file", {"type": Path, "help": "a scrumple.incident/1 file"}),
        ("--out", {"type": Path, "required": True, "metavar": "SCENARIO.json"}),
        ("--session", {"type": Path, "metavar": "FILE", "help": "also save the run"}),
        )  # fmt: skip
    add("check", check, "Compare two agents or policies. Exits 1 on a regression",
        ("--before", spec), ("--after", spec),
        ("names", {"nargs": "*", "metavar": "SCENARIO",
                   "help": "a scenario name, a .json file or saved run, or a directory of them"}),
        ("--pairs", {"type": int, "default": 0, "help": "also this many generated pairs"}),
        ("--runs", {"type": int, "default": 1, "help": "runs of each, for an agent that varies"}),
        ("--out", {"type": Path, "metavar": "REPORT.json"}))  # fmt: skip


def _run(fn: Callable[[argparse.Namespace], int], a: argparse.Namespace) -> int:
    try:
        return fn(a)
    except (DebugError, WorldError) as e:
        print(f"{e.message.rstrip('.')}.{' ' + e.fix.rstrip('.') + '.' if e.fix else ''}",
              file=sys.stderr)  # fmt: skip
    except OSError as e:
        print(e, file=sys.stderr)
    except RecursionError:
        print("That file is nested too deeply.", file=sys.stderr)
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
