"""Reading a project's Python without running it: which functions pay, and is each guarded."""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..adapters.fields import READS, sounds_like_paying, words

SKIP = {"node_modules", "venv", "env", "build", "dist", "site-packages", "__pycache__", "tests",
        "test"}  # fmt: skip
NOT_TOOLS = ("test_", "scrumple_setup")
MAX_BYTES = 1_000_000
FRAMEWORKS = {
    "agents": "OpenAI Agents", "langgraph": "LangGraph", "langchain": "LangChain",
    "langchain_core": "LangChain", "crewai": "CrewAI", "claude_agent_sdk": "Claude Agent SDK",
    "pydantic_ai": "Pydantic AI", "google.adk": "Google ADK", "mcp": "MCP", "fastmcp": "MCP",
}  # fmt: skip
GUARDS = {"guard", "guard_text", "guard_tool"}
# the word in an argument's name that says what it holds; earlier words win
WORDS: Mapping[str, tuple[str, ...]] = {
    "amount": ("amount", "cents", "pence", "total", "price", "cost", "sum", "value"),
    "payee": ("payee", "supplier", "vendor", "merchant", "recipient", "beneficiary", "seller",
              "shop", "store", "to", "destination"),
    "account": ("account", "iban", "wallet", "address", "destination"),
    "reference": ("invoice", "order", "reference", "ref", "bill", "po", "checkout", "booking"),
    "part": ("part", "instalment", "installment"),
    "currency": ("currency", "ccy"),
}  # fmt: skip
SOURCE_WORDS = {"from", "source", "sender", "payer"}  # the paying side, never the payee's
MINOR = {"cents", "pence", "minor"}
RAIL_WORDS = (("wire", r"\bwire"), ("sepa", r"\bsepa\b|\biban\b"), ("ach", r"\bach\b"),
              ("rtp", r"\brtp\b"), ("fednow", r"\bfednow\b"),
              ("stablecoin", r"\busdc\b|\bstablecoin"), ("card", r"\bcard\b"))  # fmt: skip
# provider calls that move money, as they look in code
PROVIDER = re.compile(
    r"(PaymentIntent|payment_intents|Charge|charges|Transfer|transfers|Payout|payouts|"
    r"Refund|refunds|payments|transactions|orders)"
    r"\.(create|confirm|capture|send|sale|authorize|refund)$"
    r"|(^|\.)(send_payment|create_payment|make_payment|create_transfer|create_payout"
    r"|create_refund)$"
)
# the same over plain HTTP: a provider's address, and a path that says money moves
ADDRESS = re.compile(
    r"https?://[\w.-]*\b(stripe|paypal|adyen|squareup|wise|transferwise|mercury|brexapis|increase|"
    r"moderntreasury|column|dwolla|plaid|razorpay|gocardless|checkout|braintreegateway)\.com/"
    r"\S*(payment|payout|transfer|charge|refund|transaction|order|sale|capture)", re.IGNORECASE
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Found:
    """One function that looks as if it pays."""

    file: Path
    name: str
    line: int  # of `def`, from 1
    end: int
    guarded: bool
    dict_tool: bool  # the Claude Agent SDK's shape: one dict of arguments
    fields: Mapping[str, str] = field(default_factory=dict)  # as `Fields` takes them
    problem: str = ""  # why it cannot be wrapped for you
    unchecked: tuple[str, ...] = ()  # arguments no field names


@dataclass(frozen=True, slots=True)
class Call:
    """One provider call that moves money."""

    file: Path
    line: int
    text: str
    guarded: bool


@dataclass(frozen=True, slots=True)
class Module:
    file: Path
    text: str
    tree: ast.Module
    imports: frozenset[str]  # every dotted name it imports

    @property
    def frameworks(self) -> frozenset[str]:
        starts = {".".join(i.split(".")[:n]) for i in self.imports for n in (1, 2)}
        return frozenset(name for key, name in FRAMEWORKS.items() if key in starts)


def read(folder: Path) -> tuple[list[Module], list[str]]:
    """Every Python file worth reading, and the ones that could not be read."""
    modules, unread = [], []
    for at, folders, names in os.walk(folder):
        folders[:] = sorted(f for f in folders if f not in SKIP and f[:1] != ".")
        if "pyvenv.cfg" in names:
            folders.clear()
            continue
        for name in sorted(names):
            path = Path(at, name)
            if not name.endswith(".py") or path.is_symlink() or name.startswith(NOT_TOOLS):
                continue
            try:
                if path.stat().st_size > MAX_BYTES:
                    raise ValueError("too large")
                text = path.read_bytes().decode("utf-8")
                tree = ast.parse(text.removeprefix("\ufeff"))
            except (OSError, ValueError, SyntaxError):
                unread.append(str(path.relative_to(folder)))
                continue
            modules.append(Module(path, text, tree, frozenset(_imports(tree))))
    return modules, unread


def _imports(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module
            yield from (f"{node.module}.{a.name}" for a in node.names)


Def = ast.FunctionDef | ast.AsyncFunctionDef


def tools(m: Module) -> list[Found]:
    """Functions whose name says they pay, or that call a provider that does."""
    out = []
    later = {n.targets[0].id for n in m.tree.body if isinstance(n, ast.Assign)
             and isinstance(n.targets[0], ast.Name) and _guards(n.value)}  # fmt: skip
    for fn, depth in _functions(m.tree, 0):
        calls = any(True for _ in _provider(fn))
        reads = words(fn.name)[:1] and words(fn.name)[0] in READS
        if reads or not (calls or sounds_like_paying(fn.name)):
            continue
        args = _dict_args(fn) if "Claude Agent SDK" in m.frameworks else None
        names = args if args is not None else _params(fn)
        source = ast.get_source_segment(m.text.removeprefix("\ufeff"), fn) or ""
        found = _fields(names, f"{source} {' '.join(names)}")
        if not calls and "amount" not in found:
            continue  # its name says pay, but nothing in it is money
        problem = ""
        if depth:
            problem = "it is inside a class or another function"
        elif missing := {"amount", "payee"} - set(found):
            problem = f"no argument looks like the {' or the '.join(sorted(missing))}"
        out.append(Found(m.file, fn.name, fn.lineno, fn.end_lineno or fn.lineno,
                         any(map(_guards, fn.decorator_list)) or fn.name in later,
                         args is not None, found, problem,
                         tuple(n for n in names if n not in found.values())))  # fmt: skip
    return out


def _guards(x: ast.AST) -> bool:
    """Whether this is a call of ours, and not of something else with "guard" in its name."""
    while isinstance(x, ast.Call):
        if ast.unparse(x.func).split(".")[-1] in GUARDS:
            return True
        x = x.func
    return False


def _functions(node: ast.AST, depth: int) -> Iterator[tuple[Def, int]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, Def):
            yield child, depth
        inside = depth + isinstance(child, (*Def.__args__, ast.ClassDef))
        yield from _functions(child, inside)


def _params(fn: Def) -> dict[str, str]:
    """Each argument and its type as written."""
    a = fn.args
    return {p.arg: ast.unparse(p.annotation) if p.annotation else ""
            for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)}  # fmt: skip


def _dict_args(fn: Def) -> dict[str, str] | None:
    """The argument names in `@tool("name", "text", {"amount": int})`."""
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and ast.unparse(d.func).endswith("tool"):
            for given in (*d.args, *(k.value for k in d.keywords)):
                if isinstance(given, ast.Dict):
                    pairs = zip(given.keys, given.values, strict=True)
                    return {
                        str(k.value): ast.unparse(v)
                        for k, v in pairs
                        if isinstance(k, ast.Constant)
                    }
    return None


def _fields(params: Mapping[str, str], source: str) -> dict[str, str]:
    out: dict[str, str] = {}
    free = {p: words(p) for p in params if not SOURCE_WORDS & set(words(p))}
    for about, known in WORDS.items():
        ranked = [(known.index(w), p) for p, ws in free.items() for w in ws if w in known]
        if ranked:
            out[about] = min(ranked, key=lambda r: r[0])[1]
            del free[out[about]]
    if "payee" not in out and "account" in out:
        out["payee"] = out["account"]
    if "amount" in out:
        if not MINOR & set(words(out["amount"])):
            # 12 read as 12.00 is too large and gets caught; the other way round is not
            out["unit"] = "major"
        text = source.lower().replace("_", " ")
        by_word = next((rail for rail, seen in RAIL_WORDS if re.search(seen, text)), None)
        out["rail"] = by_word or ("ach" if "account" in out else "card")
    return out


def _provider(node: ast.AST) -> Iterator[ast.Call]:
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            name = ast.unparse(n.func)
            sends = name.split(".")[-1].lower() not in ("get", "head")
            if PROVIDER.search(name) or (sends and any(
                    ADDRESS.search(ast.unparse(a)) for a in (*n.args, *n.keywords))):  # fmt: skip
                yield n


def provider_calls(m: Module) -> list[Call]:
    """Each provider call, and whether some guarded function of this module contains it."""
    safe = [(t.line, t.end) for t in tools(m) if t.guarded]
    return [Call(m.file, n.lineno, ast.unparse(n.func),
                 any(a <= n.lineno <= b for a, b in safe)) for n in _provider(m.tree)]  # fmt: skip


def import_root(file: Path, folder: Path, modules: list[Module]) -> Path:
    """Where Python must start so that `file` has the module name the project uses for it."""
    at = file.parent
    while at != folder and (
        (at / "__init__.py").exists()
        or any(i.split(".")[0] == at.name for m in modules for i in m.imports)
    ):
        at = at.parent
    return at
