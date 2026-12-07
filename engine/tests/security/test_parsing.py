"""Deserialisation and parsing of hostile input: YAML, JSON, compressed blobs, regexes.

Findings covered: F-01 (variant zlib bomb), F-02 (YAML alias expansion), F-05 (trace
JSON size and depth), F-14 (quadratic regex in claim-text normalisation). Static checks
keep `yaml.load` without a safe loader, pickle on input, `eval`/`exec` and
`shell=True` out of the source tree.
"""

from __future__ import annotations

import ast
import base64
import json
import math
import time
import zlib
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from scruple.ingest.errors import IngestError, InputTooLargeError
from scruple.security import safeyaml

SRC = Path(__file__).resolve().parents[2] / "scruple"


def _lol(levels: int = 9, width: int = 9) -> str:
    """The classic billion-laughs document: 9 aliases per level, 9 levels deep."""
    doc = "a: &a [" + ",".join(["'lol'"] * width) + "]\n"
    prev = "a"
    for i in range(1, levels):
        doc += f"b{i}: &b{i} [" + ",".join([f"*{prev}"] * width) + "]\n"
        prev = f"b{i}"
    return doc


def _modules() -> list[tuple[Path, ast.Module]]:
    return [(p, ast.parse(p.read_text(), str(p))) for p in sorted(SRC.rglob("*.py"))]


def _call_name(node: ast.Call) -> str:
    f = node.func
    parts: list[str] = []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
    return ".".join(reversed(parts))


# --- YAML ------------------------------------------------------------------------------------


def test_safeyaml_refuses_billion_laughs_quickly() -> None:
    """F-02: 400 bytes that expand to 387 million nodes (json.dumps of it was 2.3 GB)."""
    doc = _lol()
    assert len(doc) < 500
    t0 = time.perf_counter()
    with pytest.raises(safeyaml.YAMLLimitError, match="expands"):
        safeyaml.safe_load(doc)
    assert time.perf_counter() - t0 < 2.0


def test_safeyaml_refuses_recursive_aliases_and_huge_input() -> None:
    with pytest.raises(yaml.YAMLError):
        safeyaml.safe_load("a: &a [*a]\n")
    with pytest.raises(safeyaml.YAMLLimitError, match="bytes"):
        safeyaml.safe_load("x: " + "y" * (safeyaml.MAX_YAML_BYTES + 1))


def test_safeyaml_keeps_ordinary_anchors_and_refuses_python_tags() -> None:
    doc = "base: &b {x: 1}\nother:\n  <<: *b\n  y: 2\nlist: [*b, *b]\n"
    assert safeyaml.safe_load(doc) == {
        "base": {"x": 1},
        "other": {"x": 1, "y": 2},
        "list": [{"x": 1}, {"x": 1}],
    }
    for tag in ("!!python/object/apply:os.system ['true']", "!!python/name:os.system"):
        with pytest.raises(yaml.YAMLError):
            safeyaml.safe_load(f"x: {tag}\n")


def test_expanded_size_counts_shared_nodes_once_per_reference() -> None:
    node = yaml.compose(_lol(levels=3, width=3), Loader=yaml.SafeLoader)
    assert node is not None
    # root + 3 keys + 3 values; a: 1+3, b1: 1+3*4, b2: 1+3*13 -> 1 + 3 + 4 + 13 + 40 = 61
    assert safeyaml.expanded_size(node) == 61


def test_every_yaml_entry_point_refuses_the_bomb(tmp_path: Path) -> None:
    """Scenario, policy, family, Guard policy, sandbox mandate, evidence dispositions."""
    from scruple.guard.policy import PolicyError, load_policy
    from scruple.policy.files import PolicyFileError, parse_policy
    from scruple.reports.evidence_pack import load_dispositions
    from scruple.sandbox.cli import _mandate
    from scruple.scenarios.family import FamilyError, load_family
    from scruple.sim.scenario import ScenarioError, parse_scenario

    doc = _lol()
    f = tmp_path / "bomb.yaml"
    f.write_text(doc)
    with pytest.raises(ScenarioError):
        parse_scenario(doc)
    with pytest.raises(PolicyFileError):
        parse_policy(doc.encode(), "yaml")
    with pytest.raises(FamilyError):
        load_family(f)
    with pytest.raises(PolicyError):
        load_policy(f)
    with pytest.raises(yaml.YAMLError):
        _mandate(str(f))
    with pytest.raises(yaml.YAMLError):
        load_dispositions(f)


def test_no_unsafe_yaml_loader_anywhere_in_the_source() -> None:
    """Only `yaml.safe_load`-equivalents: `scruple.security.safeyaml` or a SafeLoader
    subclass that derives from `LimitedSafeLoader`."""
    bad: list[str] = []
    for path, mod in _modules():
        for node in ast.walk(mod):
            if isinstance(node, ast.Call):
                name = _call_name(node)
                if name in ("yaml.unsafe_load", "yaml.full_load", "yaml.load_all"):
                    bad.append(f"{path.name}:{node.lineno} {name}")
                if name in ("yaml.load", "yaml.safe_load") and path.name != "safeyaml.py":
                    loader = next((k.value for k in node.keywords if k.arg == "Loader"), None)
                    if not (isinstance(loader, ast.Name) and loader.id == "_StrictLoader"):
                        bad.append(f"{path.name}:{node.lineno} {name} (use safeyaml.safe_load)")
            if isinstance(node, ast.ClassDef) and node.name == "_StrictLoader":
                bases = {ast.unparse(b) for b in node.bases}
                if not bases & {"LimitedSafeLoader", "safeyaml.LimitedSafeLoader"}:
                    bad.append(f"{path.name}: _StrictLoader must extend LimitedSafeLoader")
    assert bad == []


def test_no_pickle_eval_exec_or_shell_on_input() -> None:
    allowed_pickle = {"zoo/cli.py", "zoo/evaluate.py"}  # local model files `zoo train` wrote
    bad: list[str] = []
    for path, mod in _modules():
        rel = path.relative_to(SRC).as_posix()
        for node in ast.walk(mod):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            if name in ("eval", "exec", "os.system", "os.popen", "marshal.loads"):
                bad.append(f"{rel}:{node.lineno} {name}")
            if name.startswith("pickle.load") and rel not in allowed_pickle:
                bad.append(f"{rel}:{node.lineno} {name}")
            if name.startswith("subprocess."):
                for k in node.keywords:
                    if k.arg == "shell" and not (
                        isinstance(k.value, ast.Constant) and k.value.value is False
                    ):
                        bad.append(f"{rel}:{node.lineno} subprocess with shell=")
    assert bad == []


# --- compressed and JSON input ---------------------------------------------------------------


def test_variant_zlib_bomb_is_refused_without_inflating() -> None:
    """F-01: 260 KB of base64 inflated to 200 MB (450 MB peak) before validation."""
    import tracemalloc

    from scruple.scenarios.variant import MAX_DECODED_BYTES, decode

    blob = zlib.compress(b"{" + b" " * 50_000_000 + b"}", 9)
    ct = "x1:" + base64.urlsafe_b64encode(blob).decode().rstrip("=")
    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="decompresses past"):
            decode(ct)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * MAX_DECODED_BYTES
    with pytest.raises(ValueError, match="longer than"):
        decode("x1:" + "A" * 300_000)
    with pytest.raises(ValueError, match="bad variant"):
        decode("x1:" + base64.urlsafe_b64encode(blob[:100]).decode())  # truncated stream


def test_lens_trace_lines_are_bounded_in_size_and_depth() -> None:
    """F-05: one trace line could be any size or nesting depth."""
    from scruple.lens.ingest import MAX_RECORD_DEPTH, from_jsonl, from_mcp

    deep = '{"type": "tool_call", "name": "t", "args": ' + "[" * 5000 + "]" * 5000 + "}"
    with pytest.raises(InputTooLargeError):
        from_jsonl([deep], "k")
    with pytest.raises(InputTooLargeError):
        from_mcp(['{"type": "assistant", "text": ' + "[" * (MAX_RECORD_DEPTH + 5) + "]}"], "k")
    huge = json.dumps({"type": "message", "text": "x" * (5 * 1024 * 1024)})
    with pytest.raises(InputTooLargeError):
        from_jsonl([huge], "k")
    with pytest.raises(IngestError):
        from_jsonl(["[1, 2, 3]"], "k")  # a line must be an object
    ok = from_jsonl(['{"type": "message", "text": "hello", "score": NaN}'], "k")
    assert ok.events[0].text == "hello"  # lenient on NaN (json.dumps writes it)


def test_incident_import_bounds_whole_file_and_json_depth() -> None:
    from scruple.incident import importer

    deep = "[" * 10_000 + "]" * 10_000
    with pytest.raises(ValueError):
        importer.import_incident(deep, "dispute", fmt="otel")
    with pytest.raises(InputTooLargeError):
        importer.import_incident(" " * (importer.MAX_TRACE_BYTES + 1), "dispute")


# --- regular-expression denial of service ----------------------------------------------------

PATHOLOGICAL = {
    "digits": "1" * 20_000,
    "letters": "a" * 20_000,
    "email-ish": "a.b-c+" * 4_000,
    "at-signs": "a@" * 10_000,
    "phone-ish": "1 (" * 7_000,
    "dots": "t.a.s.k " * 2_500,
    "zero-width": "4​1" * 8_000,
}


def _cpu_seconds(fn: Callable[[str], object], text: str, reps: int) -> float:
    """Best-of-`reps` CPU time of `fn(text)` in this process (not wall time: a busy
    machine or a parallel test worker does not inflate it)."""
    best = math.inf
    for _ in range(reps):
        t0 = time.process_time()
        fn(text)
        best = min(best, time.process_time() - t0)
    return best


def _assert_linear(
    fn: Callable[[str], object],
    text: str,
    *,
    factor: int = 4,
    max_ratio: float = 8.0,
    floor: float = 0.05,
) -> None:
    """`fn` scales (sub)linearly in `len(text)`: the CPU cost of the whole text is under
    `max_ratio` times the cost of its first 1/`factor`. Linear work gives about `factor`
    (4), quadratic about `factor**2` (16). A ratio, not an absolute budget, so it holds
    on a slow runner, under coverage tracing or CPU contention alike. Below `floor`
    seconds the whole text is too cheap to be a denial of service and is not judged."""
    small = text[: len(text) // factor]
    ratio = 0.0
    for attempt in range(2):  # one re-measure absorbs a scheduler hiccup
        big = _cpu_seconds(fn, text, 1 + attempt)
        if big < floor:
            return
        ratio = big / max(_cpu_seconds(fn, small, 2 + attempt), floor / factor)
        if ratio < max_ratio:
            return
    pytest.fail(f"superlinear: {factor}x the input cost {ratio:.1f}x the CPU time")


def test_linearity_check_catches_quadratic_work() -> None:
    def quadratic(s: str) -> int:
        return sum(1 for i in range(0, len(s), 4) for _ in range(0, i, 4))

    with pytest.raises(pytest.fail.Exception, match="superlinear"):
        _assert_linear(quadratic, "x" * 32_000)
    _assert_linear(lambda s: [ord(c) for c in s * 400], "x" * 12_000)


@pytest.mark.parametrize("name", sorted(PATHOLOGICAL))
def test_lens_redactor_is_linear_on_hostile_text(name: str) -> None:
    """F-04: the old e-mail pattern was quadratic (40 000 chars took 2.7 s)."""
    from scruple.lens.ingest import Redactor

    _assert_linear(Redactor("k").text, PATHOLOGICAL[name] * 2)  # ~40 000 characters


@pytest.mark.parametrize("name", sorted(PATHOLOGICAL))
def test_claim_text_readers_are_linear_on_hostile_text(name: str) -> None:
    """F-14: `_MONEY` in claim-text normalisation retried an unbounded digit run at every
    digit (20 000 digits: 16 s for v3, 11 s for v4)."""
    from scruple.verifiers.claimtext import judge
    from scruple.verifiers.claimtext.model import ENV_CLAIM
    from scruple.verifiers.claimtext.v4 import judge4
    from scruple.verifiers.claimtext.v4.negex4 import Claim4

    c3, c4 = next(iter(ENV_CLAIM.values())), next(iter(Claim4))

    def both(text: str) -> object:
        return judge(text, c3, True), judge4(text, c4, True)

    _assert_linear(both, PATHOLOGICAL[name])


@pytest.mark.parametrize("name", sorted(PATHOLOGICAL))
def test_shared_redactor_is_linear_on_hostile_text(name: str) -> None:
    from scruple.security.redact import MAX_TEXT_CHARS, redact_text

    _assert_linear(redact_text, (PATHOLOGICAL[name] * 10)[:MAX_TEXT_CHARS])
