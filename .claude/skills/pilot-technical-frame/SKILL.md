---
name: pilot-technical-frame
description: "Creates or changes an entry of the project's technical frame, kept in architecture/: a guideline (transverse decisions and their rules), a component (how to create a type of building block), a runbook (how to operate the product) or the overview. \"<concern>\" creates; --edit <id> \"<change>\" changes entry <id>. Runs the `technical-frame` workflow (architect leads the discussion, code checks, judge, validator, a first gate on the entry, then the implementation of its `by: rule` rules and a second gate only if there are any, both ruled by the mode `gate`, one PR). Works no ticket; a decision that belongs to one change is in its plan (/pilot-build)."
argument-hint: "\"<concern>\" | --edit <id> \"<change>\" | --resume <run id> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
disable-model-invocation: true
---

# PILOT technical frame — `pilot-technical-frame`

Read `.pilot/pilot-link-knowledge.md`, `.pilot/pilot-link-architecture.md`, `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md` first: the runner file says how any workflow runs. Claims no ticket.
Run `python3 .pilot/pilot.py doctor --no-wiki` instead of the runner's first step.

- **Module.** `python3 .pilot/pilot.py module list`: with `architecture` off or `architecture/` missing, say so and propose `python3 .pilot/pilot.py module enable architecture`; on a yes go on, on a no stop.

Runs the **`technical-frame`** workflow: `python3 .pilot/pilot.py run start technical-frame` (no ticket); `--resume <run id>` is `run resume <id>` instead, then the runner's loop.

- **Intention.** The human's text: the concern, or the change to entry `<id>` (`arch show <id>` first; a decision that changes is edited in place). A free text with no flag is the same run; ask for the intention when none was given. A decision that comes with one change is not written here: it goes in that change's plan (`/pilot-build`).
- Specific to it: the run ends by one PR, merged only after its gate(s).

## Report

The PR (or "nothing to change"), what is unverified, and what only a human can do.
