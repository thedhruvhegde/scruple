"""`scrumple init`: put the check in front of the project's payment tools, and take it out."""

from __future__ import annotations

import ast
import difflib
import hashlib
import io
import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .project import CONFIG, PROBLEM, SETUP, CliError
from .source import Found, Module, import_root, read, tools

UNDO = Path(".scrumple", "undo.json")
TEMPLATE = '''\
"""Who may spend what. `scrumple init` wrote this file; it is yours to edit."""

from pathlib import Path

from scrumple import Intent, Mandate, Term, local

MANDATE = Mandate(
    id="first", principal="you", agent="my-agent", currency="USD",
    per_payment_minor=500_00,  # 500.00 is the most for one payment
    total_minor=5_000_00,  # 5,000.00 is the most in any 30 days
    period_ms=30 * 24 * 60 * 60 * 1000,
    ask_over_minor=200_00,  # over 200.00 a person must say yes
    valid_from={start}, valid_until={end},  # {start_day} to {end_day}
)

# Who you pay, and the account you have checked for each. Nobody is trusted until they are here.
# An invoice can ask for a new account; only this list can set one.
SUPPLIERS: dict[str, str | None] = {{
    # "Acme Paper": "acct_acme_001",
}}


class Suppliers:
    """Your own records. Read them from your database or accounts system when you are ready."""

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        if intent.payee not in SUPPLIERS:
            return ()
        account, ref = SUPPLIERS[intent.payee], f"suppliers/{{intent.payee}}"
        out = [Term("payee", "is", intent.payee, "record", ref)]
        if account is not None and intent.account is not None:
            text = f"The account is not the one on file for {{intent.payee}}"
            out.append(Term("account", "is", account, "record", ref, text))
        return tuple(out)


# watch: let every payment through and say what would have happened. enforce: act on it.
# The check runs inside your program: code that can reach the provider another way goes round it.
HOME = Path(__file__).resolve().{up} / ".scrumple"
pay = local(MANDATE, facts=[Suppliers()], mode="watch", home=HOME)
'''


def plan(folder: Path, only: Sequence[str] = ()) -> dict[str, Any]:
    """What `init` would do. `files` maps a path to its text before (None: no file) and after."""
    modules, unread = read(folder)
    found = [(m, t) for m in modules for t in tools(m)]
    roots = {m.file: import_root(m.file, folder, modules) for m, _ in found}
    named = {id(t): _target(t, roots[m.file]) for m, t in found}
    if unknown := set(only) - set(named.values()):
        raise CliError(f"No payment tool called {sorted(unknown)[0]}. Found: "
                       f"{', '.join(sorted(named.values())) or 'none'}")  # fmt: skip
    picked = [(m, t) for m, t in found if not only or named[id(t)] in only]
    ready = [(m, t) for m, t in picked if not t.problem]
    root = roots[ready[0][0].file] if ready else folder
    skipped = [{"tool": f"{t.file.relative_to(folder)}:{t.line} {t.name}",
                "why": t.problem or "it is in another source folder; run init there"}
               for m, t in picked if t.problem or roots[m.file] != root]  # fmt: skip
    ready = [(m, t) for m, t in ready if roots[m.file] == root]

    files: dict[Path, tuple[str | None, str]] = {}
    for m in {id(m): m for m, _ in ready}.values():
        mine = [t for other, t in ready if other is m and not t.guarded]
        if mine:
            files[m.file] = (m.text, _wrap(m, mine, _in_framework(m, modules)))
    if ready:
        _support(files, folder, root, [named[id(t)] for _, t in ready])
    return {
        "frameworks": sorted({f for m in modules for f in m.frameworks}),
        "tools": [{"target": named[id(t)], "guarded": t.guarded, "fields": dict(t.fields),
                   "unchecked": list(t.unchecked)}
                  for _, t in ready],
        "needs_you": skipped,
        "unread": unread,
        "files": files,
    }  # fmt: skip


def _target(t: Found, root: Path) -> str:
    parts = t.file.relative_to(root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts) + f":{t.name}"


def _in_framework(m: Module, modules: Sequence[Module]) -> bool:
    """An agent framework calls these tools, so a reason must come back as text: in most of
    them an exception ends the run, and the model never learns why."""
    return bool(m.frameworks) or any(
        o.frameworks and any(m.file.stem in i.split(".") for i in o.imports) for o in modules
    )


def _support(
    files: dict[Path, tuple[str | None, str]], folder: Path, root: Path, targets: list[str]
) -> None:
    """The setup file, the config and the line in .gitignore."""
    setup, config, ignore = root / f"{SETUP}.py", folder / CONFIG, folder / ".gitignore"
    if not setup.exists():
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        end = today + timedelta(days=90)
        up = len(root.relative_to(folder).parts)
        files[setup] = (None, TEMPLATE.format(
            start=f"{int(today.timestamp()) * 1000:_}", end=f"{int(end.timestamp()) * 1000:_}",
            start_day=f"{today:%-d %B %Y}", end_day=f"{end:%-d %B %Y}",
            up=f"parents[{up}]" if up else "parent"))  # fmt: skip
    before = config.read_text("utf-8") if config.exists() else None
    old = json.loads(before) if before else {}
    doc = {**old, "version": 1, "root": root.relative_to(folder).as_posix(),
           "tools": sorted({*old.get("tools", []), *targets})}  # fmt: skip
    files[config] = (before, json.dumps(doc, indent=2) + "\n")
    before = ignore.read_bytes().decode("utf-8") if ignore.exists() else None
    if ".scrumple/" not in (before or "").splitlines():
        gap = "" if not before or before.endswith("\n") else "\n"
        files[ignore] = (before, f"{before or ''}{gap}.scrumple/\n")
    for path in [p for p, (a, b) in files.items() if a == b]:
        del files[path]


def _wrap(m: Module, found: Sequence[Found], as_text: bool) -> str:
    """The module with the check in front of each tool. Lines it does not add stay as they
    were, down to the line endings."""
    lines = list(io.StringIO(m.text, newline=""))  # where Python ends a line, and nowhere else
    end = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    for t in sorted(found, key=lambda t: -t.line):
        given = ", ".join(f'{k}="{v}"' for k, v in t.fields.items())
        fields = f"scrumple.Fields({given})"
        if t.dict_tool:
            new = [
                "", "",
                f"{t.name} = scrumple_claude.guard_tool(",
                "    scrumple.Gate(",
                f"        {SETUP}.pay,",
                f"        {fields},",
                "    ),",
                f"    {t.name},",
                ")",
            ]  # fmt: skip
            if not lines[t.end - 1].endswith("\n"):
                lines[t.end - 1] += end
            lines[t.end : t.end] = [x + end for x in new]
        else:
            name = "guard_text" if as_text else "guard"
            new = [f"@scrumple.{name}({SETUP}.pay, {fields})"]
            if len(new[0]) > 99:
                new = [f"@scrumple.{name}(", f"    {SETUP}.pay,", f"    {fields},", ")"]
            lines[t.line - 1 : t.line - 1] = [x + end for x in new]
    imports = ["import scrumple", f"import {SETUP}"]
    if any(t.dict_tool for t in found):
        imports.append("from scrumple.pay.adapters import claude as scrumple_claude")
    at = _import_line(m.tree, min(t.line for t in found))
    new = [i + end for i in imports if i not in m.text.splitlines()]
    if new and lines[at].strip() and not lines[at].startswith(("import ", "from ")):
        new += [end, end]
    lines[at:at] = new
    made = "".join(lines)
    try:
        ast.parse(made.removeprefix("\ufeff"))
    except SyntaxError as e:
        raise CliError(f"{m.file.name} cannot be changed for you. Nothing was written. Add the "
                       "decorator by hand", PROBLEM) from e  # fmt: skip
    return made


def _import_line(tree: ast.Module, before: int) -> int:
    """After the imports at the top, or after the docstring."""
    at = 0
    for n, node in enumerate(tree.body):
        doc = n == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if (doc or isinstance(node, (ast.Import, ast.ImportFrom))) and node.lineno < before:
            at = node.end_lineno or node.lineno
    return at


def show(files: dict[Path, tuple[str | None, str]], folder: Path) -> str:
    out: list[str] = []
    for path, (before, after) in files.items():
        name = path.relative_to(folder).as_posix()
        out += difflib.unified_diff(
            (before or "").splitlines(), after.splitlines(),
            "/dev/null" if before is None else f"a/{name}", f"b/{name}", lineterm="")  # fmt: skip
    return "\n".join(out)


def _hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def apply(files: dict[Path, tuple[str | None, str]], folder: Path) -> None:
    """Write everything, and remember how to take it back. Undo is written first: a run that
    stops halfway can still be undone."""
    for path, (before, _) in files.items():
        now = path.read_bytes() if path.exists() else None
        if now != (None if before is None else before.encode()):
            raise CliError(f"{path.name} changed while you were reading. Run init again.", PROBLEM)
    steps = _steps(folder)
    step = {path.relative_to(folder).as_posix(): {
                "before": before, "after": hashlib.sha256(after.encode()).hexdigest()}
            for path, (before, after) in files.items()}  # fmt: skip
    (folder / UNDO).parent.mkdir(mode=0o700, exist_ok=True)
    (folder / UNDO).write_text(json.dumps([*steps, {"at": int(time.time()), "files": step}]))
    for path, (_, after) in files.items():
        path.write_bytes(after.encode())


def _steps(folder: Path) -> list[dict[str, Any]]:
    path = folder / UNDO
    return json.loads(path.read_text()) if path.exists() else []


def undo(folder: Path) -> list[str]:
    """Take the last `init` back, to the exact bytes. Refuses if you have edited a file since."""
    steps = _steps(folder)
    if not steps:
        raise CliError("There is nothing to undo here.")
    todo = []
    for name, was in steps[-1]["files"].items():
        path, before = folder / name, was["before"]
        now = _hash(path)
        if now == (None if before is None else hashlib.sha256(before.encode()).hexdigest()):
            continue  # never written, or already taken back
        if now != was["after"]:
            raise CliError(f"{name} has changed since `scrumple init`, so nothing was undone. "
                           "Take out the scrumple lines by hand.", PROBLEM)  # fmt: skip
        todo.append((path, before))
    for path, before in todo:
        if before is None:
            path.unlink()
        else:
            path.write_bytes(before.encode())
    if steps[:-1]:
        (folder / UNDO).write_text(json.dumps(steps[:-1]))
    else:
        (folder / UNDO).unlink()
    return [p.relative_to(folder).as_posix() for p, _ in todo]
