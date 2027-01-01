from __future__ import annotations

from scruple.connect.packs import Clause, Given, Pack, PackFacts
from scruple.pay import Intent, Term


def test_a_pack_puts_its_objections_to_the_core() -> None:
    def consent(intent: Intent, given: Given) -> tuple[Term, ...]:
        ok = given.get("consent") is True
        return () if ok else (Term("approval", "deny", True, "principal", "1", "No consent"),)

    pack = Pack("p", "Checks based on a test rule", "https://example.com", "2027-01-01",
                (Clause("1", "1", "Consent is needed", consent),))  # fmt: skip
    i = Intent("i", "a", "m", 1, "USD", "p")
    assert PackFacts(pack, lambda _: {"consent": True}).terms(i) == ()
    assert [t.text for t in PackFacts(pack, lambda _: {}).terms(i)] == ["No consent"]
