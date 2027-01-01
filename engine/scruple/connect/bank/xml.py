"""XML from strangers, with the standard library. No doctype means no entities: nothing to
expand and nothing to fetch. The refusal sits in the parser, because a text search for
`<!DOCTYPE` misses the same words in UTF-16."""

from __future__ import annotations

from typing import Any, NoReturn
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers import expat

from ..model import ConnectError

MAX_DEPTH = 64
MAX_ELEMENTS = 1_000_000


def parse(data: bytes, *, limit: int = 20_000_000) -> Element:
    if len(data) > limit:
        raise ConnectError("too_large", f"The file is over {limit} bytes")
    tree = TreeBuilder()
    depth = count = 0

    def start(tag: str, attributes: dict[str, str]) -> None:
        nonlocal depth, count
        depth, count = depth + 1, count + 1
        if depth > MAX_DEPTH:
            raise ConnectError("too_deep", "The file is nested too deeply")
        if count > MAX_ELEMENTS:
            raise ConnectError("too_large", f"The file has over {MAX_ELEMENTS} elements")
        tree.start(tag, attributes)

    def end(tag: str) -> None:
        nonlocal depth
        depth -= 1
        tree.end(tag)

    def doctype(*_: Any) -> NoReturn:
        raise ConnectError("doctype", "The file has a document type, which bank files never need")

    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = tree.data
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, ValueError, LookupError):
        raise ConnectError("bad_xml", "The file is not valid XML") from None
    return tree.close()
