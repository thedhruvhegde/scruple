"""The control library: framework requirements mapped to Scrumple evidence and tests.

`load_library()` reads and validates `data/controls.yaml` (extra keys refused; every
control's framework and artefacts must exist; ids unique). `check_references(root)`
checks every artefact's module, file and tests exist in a source checkout (the tests
in tests/bank run it, so no reference dangles). `gap_analysis(lib, pack=...)` reports
per framework how many controls are covered, partially covered or the customer's
responsibility, and, given an evidence pack, downgrades a control whose pack evidence
is missing from that pack. `render_markdown` writes docs/controls/.

Coverage is about evidence, never compliance (see the library's disclaimer).
"""

from __future__ import annotations

import importlib
from collections import Counter
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scruple.hashing import content_hash

LIBRARY_PATH = Path(__file__).parent / "data" / "controls.yaml"
Coverage = Literal["covered", "partial", "customer"]
COVERAGES: tuple[Coverage, ...] = ("covered", "partial", "customer")
ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"


class Framework(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=ID)
    name: str = Field(min_length=3)
    issuer: str
    citation: str
    url: str = Field(pattern=r"^https://")
    status: str


class Artefact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^A-[A-Z0-9-]+$")
    title: str
    kind: Literal["pack", "code", "file"]
    pack_path: str | None = None
    module: str | None = None
    file: str | None = None
    optional: bool = False  # a pack section present only when its input was supplied
    tests: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> Artefact:
        if self.kind == "pack" and not (self.pack_path and self.module):
            raise ValueError(f"{self.id}: a pack artefact needs pack_path and module")
        if self.kind == "code" and not self.module:
            raise ValueError(f"{self.id}: a code artefact needs module")
        if self.kind == "file" and not self.file:
            raise ValueError(f"{self.id}: a file artefact needs file")
        for t in self.tests:
            if not (t.startswith("tests/") and t.endswith(".py")) or ".." in t:
                raise ValueError(f"{self.id}: test reference {t!r} must be tests/....py")
        return self


class Control(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=ID)
    framework: str
    ref: str = Field(min_length=3)
    title: str = Field(min_length=3)
    objective: str = Field(min_length=10)
    coverage: Coverage
    artefacts: tuple[str, ...] = Field(min_length=1)
    tests: tuple[str, ...] = ()
    customer_actions: tuple[str, ...] = Field(min_length=1)
    notes: str = ""


class Library(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    library_id: str
    version: str = Field(pattern=r"^\d{4}\.\d{2}\.\d+$")
    as_of: str
    disclaimer: str
    frameworks: tuple[Framework, ...]
    artefacts: tuple[Artefact, ...]
    controls: tuple[Control, ...]

    @model_validator(mode="after")
    def _refs(self) -> Library:
        for what, ids in (
            ("framework", [f.id for f in self.frameworks]),
            ("artefact", [a.id for a in self.artefacts]),
            ("control", [c.id for c in self.controls]),
        ):
            dup = [k for k, v in Counter(ids).items() if v > 1]
            if dup:
                raise ValueError(f"duplicate {what} ids: {dup}")
        fw = {f.id for f in self.frameworks}
        art = {a.id for a in self.artefacts}
        for c in self.controls:
            if c.framework not in fw:
                raise ValueError(f"{c.id}: unknown framework {c.framework!r}")
            missing = [a for a in c.artefacts if a not in art]
            if missing:
                raise ValueError(f"{c.id}: unknown artefacts {missing}")
        used = {a for c in self.controls for a in c.artefacts}
        unused = sorted(art - used)
        if unused:
            raise ValueError(f"artefacts no control uses: {unused}")
        empty = sorted(fw - {c.framework for c in self.controls})
        if empty:
            raise ValueError(f"frameworks without controls: {empty}")
        return self

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))

    def framework(self, fid: str) -> Framework:
        for f in self.frameworks:
            if f.id == fid:
                return f
        raise KeyError(f"unknown framework {fid!r}; choose from {', '.join(self.framework_ids)}")

    @property
    def framework_ids(self) -> tuple[str, ...]:
        return tuple(f.id for f in self.frameworks)

    def artefact(self, aid: str) -> Artefact:
        for a in self.artefacts:
            if a.id == aid:
                return a
        raise KeyError(f"unknown artefact {aid!r}")

    def control(self, cid: str) -> Control:
        for c in self.controls:
            if c.id == cid:
                return c
        raise KeyError(f"unknown control {cid!r}")

    def controls_for(self, fid: str | None = None) -> list[Control]:
        if fid is not None:
            self.framework(fid)
        return [c for c in self.controls if fid is None or c.framework == fid]

    def tests_of(self, c: Control) -> list[str]:
        """Every test file that exercises a control's evidence (its own and its artefacts')."""
        out = list(c.tests)
        for a in c.artefacts:
            out += list(self.artefact(a).tests)
        return sorted(set(out))


def parse_library(text: str) -> Library:
    from scruple.security.safeyaml import safe_load

    raw = safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError("control library: expected a mapping")
    return Library.model_validate(raw)


@cache
def load_library(path: Path | None = None) -> Library:
    return parse_library((path or LIBRARY_PATH).read_text(encoding="utf-8"))


def library_ref(lib: Library) -> dict[str, str]:
    return {"library_id": lib.library_id, "version": lib.version, "sha256": lib.digest}


# --- reference checks (source checkout) -------------------------------------------------------


def resolve_module(spec: str) -> Any:
    """Import `pkg.mod` or `pkg.mod:attr` (dotted attr allowed); raises on failure."""
    mod, _, attr = spec.partition(":")
    obj: Any = importlib.import_module(mod)
    for part in attr.split(".") if attr else ():
        obj = getattr(obj, part)
    return obj


def check_references(lib: Library, root: Path) -> list[str]:
    """Problems with the library's references, resolved against an engine checkout:
    modules that do not import, files and test files that do not exist."""
    probs: list[str] = []
    for a in lib.artefacts:
        if a.module:
            try:
                resolve_module(a.module)
            except (ImportError, AttributeError) as exc:
                probs.append(f"{a.id}: module {a.module} does not resolve ({exc})")
        if a.file and not (root / a.file).is_file():
            probs.append(f"{a.id}: file {a.file} does not exist")
        for t in a.tests:
            if not (root / t).is_file():
                probs.append(f"{a.id}: test {t} does not exist")
    for c in lib.controls:
        for t in c.tests:
            if not (root / t).is_file():
                probs.append(f"{c.id}: test {t} does not exist")
    return probs


# --- pack paths -------------------------------------------------------------------------------


_MISSING = object()


def get_path(obj: Any, path: str) -> Any:
    """`a.b.c` into nested dicts; `_MISSING` sentinel-free: raises KeyError."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            raise KeyError(path)
        cur = cur[part]
    return cur


def has_evidence(pack: Mapping[str, Any], path: str) -> bool:
    """A pack section is evidence when present and not empty (None, {}, [] are absent)."""
    try:
        v = get_path(pack, path)
    except KeyError:
        return False
    return v is not None and v != {} and v != []


# --- gap analysis -----------------------------------------------------------------------------


def control_status(
    lib: Library, c: Control, pack: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """One control's row. With a pack, `evidence_missing` lists pack artefacts absent
    from it, and a covered control with missing evidence is reported as partial."""
    missing: list[str] = []
    present: list[str] = []
    for aid in c.artefacts:
        a = lib.artefact(aid)
        if a.kind != "pack" or a.pack_path is None:
            continue
        if pack is None:
            continue
        (present if has_evidence(pack, a.pack_path) else missing).append(aid)
    status: Coverage = c.coverage
    if pack is not None and status == "covered" and missing:
        status = "partial"
    return {
        "control_id": c.id,
        "framework": c.framework,
        "ref": c.ref,
        "title": c.title,
        "library_coverage": c.coverage,
        "status": status,
        "artefacts": list(c.artefacts),
        "pack_sections": sorted(
            {str(lib.artefact(a).pack_path) for a in c.artefacts if lib.artefact(a).kind == "pack"}
        ),
        "evidence_missing": missing,
        "evidence_present": present,
        "customer_actions": list(c.customer_actions),
        "tests": lib.tests_of(c),
    }


def gap_analysis(
    lib: Library,
    *,
    frameworks: Sequence[str] | None = None,
    pack: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    fids = list(frameworks) if frameworks else list(lib.framework_ids)
    for f in fids:
        lib.framework(f)
    rows = [control_status(lib, c, pack) for c in lib.controls if c.framework in fids]
    summary = []
    for f in fids:
        fr = [r for r in rows if r["framework"] == f]
        cnt = Counter(r["status"] for r in fr)
        by_cov: dict[str, int] = {k: cnt.get(k, 0) for k in COVERAGES}
        summary.append(
            {
                "framework": f,
                "name": lib.framework(f).name,
                "controls": len(fr),
                **by_cov,
                "evidence_share": round(
                    (cnt.get("covered", 0) + 0.5 * cnt.get("partial", 0)) / len(fr), 4
                )
                if fr
                else 0.0,
            }
        )
    return {
        "library": library_ref(lib),
        "disclaimer": lib.disclaimer,
        "against_pack": pack is not None,
        "legend": {
            "covered": "Scrumple produces evidence aimed at the objective; a human must "
            "still review and own the conclusion.",
            "partial": "Some evidence; the customer actions list the rest.",
            "customer": "The institution's responsibility; Scrumple gives context at most.",
            "evidence_share": "(covered + half of partial) / controls: an evidence measure, "
            "not a compliance score.",
        },
        "summary": summary,
        "controls": rows,
    }


def artefact_map(lib: Library) -> list[dict[str, Any]]:
    """Each artefact with the controls (by framework) that rely on it."""
    out = []
    for a in lib.artefacts:
        users = [c for c in lib.controls if a.id in c.artefacts]
        out.append(
            {
                "artefact": a.id,
                "title": a.title,
                "kind": a.kind,
                "pack_path": a.pack_path,
                "module": a.module,
                "file": a.file,
                "tests": list(a.tests),
                "controls": [c.id for c in users],
                "frameworks": sorted({c.framework for c in users}),
            }
        )
    return out


# --- rendering --------------------------------------------------------------------------------


def _md_escape(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def render_framework_md(lib: Library, fid: str) -> str:
    f = lib.framework(fid)
    gaps = gap_analysis(lib, frameworks=[fid])
    s = gaps["summary"][0]
    lines = [
        f"# {f.name}",
        "",
        f"<!-- generated by `scrumple controls map --framework {fid} --format markdown`; "
        f"library {lib.version}; do not edit by hand -->",
        "",
        f"- **Issuer:** {f.issuer}",
        f"- **Citation:** {f.citation}",
        f"- **Source:** <{f.url}>",
        f"- **Status (as of {lib.as_of}):** {f.status}",
        "",
        f"> {lib.disclaimer}",
        "",
        f"Controls: {s['controls']} | covered {s['covered']} | partial {s['partial']} | "
        f"customer {s['customer']}",
        "",
        "| Control | Requirement (paraphrased) | Coverage | Scrumple evidence | "
        "What the bank must still do |",
        "|---|---|---|---|---|",
    ]
    for c in lib.controls_for(fid):
        ev = "<br>".join(
            f"{a}: {_md_escape(lib.artefact(a).title)}"
            + (f" (`{lib.artefact(a).pack_path}`)" if lib.artefact(a).pack_path else "")
            for a in c.artefacts
        )
        todo = "<br>".join(_md_escape(x) for x in c.customer_actions)
        lines.append(
            f"| **{c.id}**<br>{_md_escape(c.ref)} | {_md_escape(c.title)}: "
            f"{_md_escape(c.objective)} | {c.coverage} | {ev} | {todo} |"
        )
    lines += [
        "",
        "Tests exercising this framework's evidence: "
        + ", ".join(
            f"`{t}`" for t in sorted({t for c in lib.controls_for(fid) for t in lib.tests_of(c)})
        ),
        "",
    ]
    return "\n".join(lines)


def render_index_md(lib: Library) -> str:
    gaps = gap_analysis(lib)
    lines = [
        "# Control mappings",
        "",
        f"<!-- generated by `scrumple controls gaps --format markdown`; library {lib.version} -->",
        "",
        f"Library `{lib.library_id}` version {lib.version} (as of {lib.as_of}), "
        f"sha256 `{lib.digest}`. Machine-readable source: "
        "`engine/scruple/bank/data/controls.yaml`.",
        "",
        f"> {lib.disclaimer}",
        "",
        "| Framework | Controls | Covered | Partial | Customer | Evidence share |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in gaps["summary"]:
        lines.append(
            f"| [{_md_escape(s['name'])}]({s['framework']}.md) | {s['controls']} | "
            f"{s['covered']} | {s['partial']} | {s['customer']} | {s['evidence_share']:.0%} |"
        )
    tot = Counter(r["status"] for r in gaps["controls"])
    lines += [
        f"| **All** | {len(gaps['controls'])} | {tot['covered']} | {tot['partial']} | "
        f"{tot['customer']} | |",
        "",
        "Evidence share = (covered + half of partial) / controls. It measures how much of the "
        "evidence the objectives need Scrumple produces; it is not a compliance score.",
        "",
        "## Artefacts",
        "",
        "| Artefact | Kind | Where | Controls |",
        "|---|---|---|---|",
    ]
    for a in artefact_map(lib):
        where = (a["pack_path"] and f"pack `{a['pack_path']}`") or a["module"] or a["file"]
        lines.append(
            f"| {a['artefact']}: {_md_escape(a['title'])} | {a['kind']} | {where} | "
            f"{len(a['controls'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_markdown(lib: Library) -> dict[str, str]:
    """file name -> markdown, for docs/controls/."""
    out = {"README.md": render_index_md(lib)}
    for f in lib.frameworks:
        out[f"{f.id}.md"] = render_framework_md(lib, f.id)
    return out


__all__ = [
    "COVERAGES",
    "LIBRARY_PATH",
    "Artefact",
    "Control",
    "Framework",
    "Library",
    "artefact_map",
    "check_references",
    "control_status",
    "gap_analysis",
    "get_path",
    "has_evidence",
    "library_ref",
    "load_library",
    "parse_library",
    "render_markdown",
    "resolve_module",
]
