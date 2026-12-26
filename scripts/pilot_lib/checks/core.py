"""The shape of a problem."""
import re


"""PILOT's code checks: what a workflow's `check` steps verify, with no judgment (assets/docs/pilot-process.md §3).

`pilot.py check <id> --arg key=value …` runs one of them; `CHECKS` is the registry the workflows' `check` ids resolve to.
A check reads what it needs through a `Ctx` (the documents, the previous version of one, the vocabulary, the run's data, a
ticket) and returns a list of problems, each `{"code": …}`; none means it passes. Formats are `assets/formats.json`.
"""


DESIGN_FILE = "design/design-system.md"  # written by `proto` alone
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
XREF_RE = re.compile(r"^[a-z0-9-]+#[A-Z]\d+$")
HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def problem(code, **extra):
    return {"code": code, **extra}
