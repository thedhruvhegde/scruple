"""`scrumple ci init`: run the same checks on every pull request."""

from __future__ import annotations

from pathlib import Path

from .project import CliError

WHERE = Path(".github", "workflows", "scrumple.yml")
SOURCE = ("scrumple @ git+https://github.com/thedhruvhegde/scruple@site-redesign"
          "#subdirectory=engine/packaging/scrumple")  # fmt: skip
WORKFLOW = """\
name: scrumple
on: [push, pull_request]
permissions:
  contents: read
jobs:
  payments:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
{install}      # scrumple is not on a package index yet
      - run: pip install "{source}"
      - run: scrumple doctor
      - run: scrumple test  # simulated cases: no payment is made and no key is needed
"""


def write(folder: Path) -> Path:
    path = folder / WHERE
    if path.exists():
        raise CliError(f"{WHERE} is already there. Delete it first to write it again.")
    install = ""
    if (folder / "requirements.txt").exists():
        install = "      - run: pip install -r requirements.txt\n"
    elif (folder / "pyproject.toml").exists():
        install = "      - run: pip install .\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(WORKFLOW.format(install=install, source=SOURCE), "utf-8")
    return path
