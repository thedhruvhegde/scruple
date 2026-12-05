"""YAML for untrusted files: `yaml.SafeLoader` plus size and alias-expansion limits.

`yaml.safe_load` already refuses tags that build Python objects, but it does not stop a
"billion laughs" document: a few hundred bytes of nested anchors and aliases that
expand to billions of nodes once the result is walked (validated, hashed, dumped to
JSON). PyYAML shares aliased nodes, so the load itself is cheap; the damage happens in
whatever touches the result next.

`LimitedSafeLoader` counts the nodes the document would have with every alias expanded
(memoised per node, so the count costs one pass over the distinct nodes) and refuses a
document above `MAX_YAML_NODES`, and refuses recursive aliases outright. `safe_load`
also caps the input at `MAX_YAML_BYTES`. Both raise `YAMLLimitError`, a
`yaml.YAMLError`, so callers that already catch YAML errors handle it unchanged.

Every YAML read in scruple goes through this module or through a `LimitedSafeLoader`
subclass (`tests/security/test_parsing.py` checks the source tree).
"""

from __future__ import annotations

from typing import Any

import yaml

MAX_YAML_BYTES = 8 * 1024 * 1024
MAX_YAML_NODES = 1_000_000


class YAMLLimitError(yaml.YAMLError):
    """The document is too large, expands too far, or aliases itself."""


def expanded_size(root: yaml.Node, limit: int = MAX_YAML_NODES) -> int:
    """Nodes in `root` with every alias expanded; raises past `limit` or on a cycle."""
    sizes: dict[int, int] = {}
    on_path: set[int] = set()
    # iterative post-order walk: (node, children visited?)
    stack: list[tuple[yaml.Node, bool]] = [(root, False)]
    while stack:
        node, done = stack.pop()
        key = id(node)
        if done:
            on_path.discard(key)
            total = 1
            for child in _children(node):
                total += sizes[id(child)]
                if total > limit:
                    raise YAMLLimitError(
                        f"YAML document expands to more than {limit} nodes (alias bomb?)"
                    )
            sizes[key] = total
            continue
        if key in sizes:
            continue
        if key in on_path:
            raise YAMLLimitError("YAML document contains a recursive alias")
        on_path.add(key)
        stack.append((node, True))
        for child in _children(node):
            if id(child) in on_path:
                raise YAMLLimitError("YAML document contains a recursive alias")
            if id(child) not in sizes:
                stack.append((child, False))
    return sizes[id(root)]


def _children(node: yaml.Node) -> list[yaml.Node]:
    if isinstance(node, yaml.SequenceNode):
        return list(node.value)
    if isinstance(node, yaml.MappingNode):
        return [x for pair in node.value for x in pair]
    return []


class LimitedSafeLoader(yaml.SafeLoader):
    """`yaml.SafeLoader` that refuses documents expanding past `max_nodes` nodes."""

    max_nodes = MAX_YAML_NODES

    def compose_document(self) -> yaml.Node | None:
        node: yaml.Node | None = super().compose_document()
        if node is not None:
            expanded_size(node, self.max_nodes)
        return node


def check_size(text: str | bytes, max_bytes: int = MAX_YAML_BYTES) -> None:
    n = len(text.encode("utf-8")) if isinstance(text, str) else len(text)
    if n > max_bytes:
        raise YAMLLimitError(f"YAML input is {n} bytes, limit is {max_bytes}")


def safe_load(text: str | bytes, *, max_bytes: int = MAX_YAML_BYTES) -> Any:
    """`yaml.safe_load` with the byte cap and the expansion limit."""
    check_size(text, max_bytes)
    return yaml.load(text, Loader=LimitedSafeLoader)  # noqa: S506  # SafeLoader subclass  # nosec B506


__all__ = [
    "MAX_YAML_BYTES",
    "MAX_YAML_NODES",
    "LimitedSafeLoader",
    "YAMLLimitError",
    "check_size",
    "expanded_size",
    "safe_load",
]
