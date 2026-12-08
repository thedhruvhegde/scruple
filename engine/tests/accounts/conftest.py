from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.accounts._support import Server, make_server


@pytest.fixture
def server() -> Iterator[Server]:
    yield from make_server()
