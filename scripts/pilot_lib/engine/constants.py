"""The vocabulary of the model (assets/docs/pilot-process.md §2) and the constants the engine shares."""
import os
import re
from pilot_lib import checks as pilot_checks


BOOTSTRAP_COMMAND = ('PILOT_SRC=$(mktemp -d) && git clone https://github.com/Jonas-Eve/pilot "$PILOT_SRC" && '
                     'python3 "$PILOT_SRC/scripts/pilot.py" bootstrap --project . --dry-run')


# The model (assets/docs/pilot-process.md §2): one status vocabulary, written in the files and read by the contracts.
STATUSES = ("approved", "planned", "in_build", "merged", "verified", "failed")  # the lifecycle of a change, derived (nothing stores it but `change.md`'s draft / approved)
EXTERNAL = ()  # transitions no workflow makes: none, every status change is a workflow's
SINKS = ("verified", "failed")  # statuses nothing consumes
PERSONAS = ("pm", "architect", "techlead", "dev", "e2e", "qa", "designer")  # .claude/agents/pilot-<name>.md
STEP_KINDS = ("human-start", "human-gate", "human-optional", "agent", "validator", "judge", "check", "wait", "end")
OPEN_IF = ("delta-not-empty", "delta-not-empty-or-overcost", "blocked")  # when an optional human step opens


def split_csv(text):
    return [x.strip() for x in text.split(",") if x.strip()]


PROTO_MAX_BYTES = 1_000_000   # one mockup, all parts together
PROTO_PART_BYTES = 200_000     # a database document is capped at 256 KiB
PROTO_FORBIDDEN = pilot_checks.PROTO_FORBIDDEN
REMOTE_RE = re.compile(r"(?:github\.com[:/]|/git/)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
STATE_PATH = os.path.join(".pilot", "state.json")
WIKI_DIR, ARCH_DIR = pilot_checks.INDEX_ROOTS
# The optional modules a project turns on in .pilot/state.json (`modules`): the skills each owns, the modules
# it needs, the command that turns it on at first use (`use`) and the folder (if any) `doctor` expects.
MODULES = {
    "wiki": {"skills": ["pilot-need", "pilot-wiki-init"], "requires": [], "use": "/pilot-need", "dir": WIKI_DIR},
    "architecture": {"skills": ["pilot-technical-frame"], "requires": [], "use": "/pilot-technical-frame", "dir": ARCH_DIR},
    "dashboard": {"skills": ["pilot-dashboard"], "requires": [], "use": "/pilot-dashboard"},
    "design": {"skills": ["pilot-design-system"], "requires": ["dashboard"], "use": "/pilot-design-system"},
    "proto": {"skills": ["pilot-proto"], "requires": ["dashboard"], "use": "/pilot-proto"},
}
RUN_TEXT_MAX = 300  # a text of a run row in the snapshot (question, branch, reason)
CARD_DOC_MAX, CARD_DOCS = 12000, 8  # what a gate card carries of a document to validate: characters of each, how many documents
CARD_TOUCH_MAX, CARD_TOUCHES = 300, 40  # a line saying what a ticket touches, and how many tickets are listed
CARD_ITEM_MAX, CARD_ITEMS, CARD_FILES = 160, 8, 12  # a line of a gate card (an assumption, a problem, a need), how many of them, and how many changed files
