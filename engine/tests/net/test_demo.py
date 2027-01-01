from __future__ import annotations

from pathlib import Path

from scruple.net import demo


def test_the_two_company_story_over_real_http(tmp_path: Path) -> None:
    said: list[str] = []
    with demo.service(tmp_path) as (url, keys):
        got = demo.story(url, keys, said.append)
    assert got == {
        "chairs": "approved",
        "desks": "held",
        "lamp": "stopped",
        "agent approves": 403,
        "dana approves": "approved",
        "desks again": "approved",
        "to another account": False,
        "as approved": True,
        "the same one again": False,
        "differences": ["more_than_approved"],
        "in the log": True,
        "log only grew": True,
    }
    text = "\n".join(said)
    assert "57.00 USD; the decision was for 42.00 USD" in text
    assert demo.ACCOUNT not in text and demo.OTHER not in text
