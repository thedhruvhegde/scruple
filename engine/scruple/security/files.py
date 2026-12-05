"""Files that hold secrets (salts, keys): owner read/write only.

`write_private` creates or replaces the file with mode 0600 from the first byte (the
file is opened with that mode, so there is no window in which it is world-readable,
and an existing file's looser mode is tightened before anything is written).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

PRIVATE_MODE = 0o600


def write_private(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, PRIVATE_MODE)
    try:
        os.fchmod(fd, PRIVATE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            fh.write(text)
    finally:
        if fd != -1:
            os.close(fd)
    return path


# An id that becomes a file name (scenario ids, incident ids): letters, digits, dot,
# underscore and hyphen, starting with a letter or digit. No separator, no "..".
SAFE_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
_SAFE = re.compile(SAFE_NAME)


def safe_name(name: str, what: str = "name") -> str:
    """`name` if it is safe as one path component, else ValueError (path traversal)."""
    if not _SAFE.fullmatch(name) or ".." in name:
        raise ValueError(f"{what} {name[:80]!r} is not a safe file name")
    return name


def is_private(path: Path) -> bool:
    """True when only the owner may read or write `path` (no group or other bits)."""
    return stat.S_IMODE(path.stat().st_mode) & 0o077 == 0


__all__ = ["PRIVATE_MODE", "SAFE_NAME", "is_private", "safe_name", "write_private"]
